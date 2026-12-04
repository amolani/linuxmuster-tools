"""
Create a new school: its share, its entry in sophomorix.conf, its
configuration and its OU in the AD.

Every sophomorix command stops if a school of sophomorix.conf has no share,
so the share comes first. Every step is skipped if it was already done, so a
creation that failed half way can be run again.
"""

import logging
import os
import re
import subprocess
import tempfile

from ..lmnconfig.locking import locked


logger = logging.getLogger(__name__)

SOPHOMORIX_CONF = '/etc/linuxmuster/sophomorix/sophomorix.conf'
SCHOOLS_ROOT = '/srv/samba/schools'

# The school name is a share, an OU and the prefix of the groups and devices
# of the school (<school>-teachers, <school>-pc01): no '-', and short, since a
# computer account is limited to 15 characters.
SCHOOL_PATTERN = re.compile(r'[a-z][a-z0-9]{1,9}')
RESERVED_NAMES = {
    'global', 'linuxmuster', 'netlogon', 'sysvol', 'printers', 'homes', 'linbo',
    'schools', 'default', 'admin', 'administrator',
}
HOST_LABEL = r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?'
FILESERVER_PATTERN = re.compile(rf'(?=.{{1,253}}\Z){HOST_LABEL}(\.{HOST_LABEL})+')


class SchoolCreateError(RuntimeError):
    """Raised when a step of the creation failed."""


def check_school_name(school):
    """
    :raises ValueError: the name can not be used for a new school
    """

    if not isinstance(school, str) or not SCHOOL_PATTERN.fullmatch(school):
        raise ValueError(
            'The school name must have 2 to 10 characters, lower case letters and digits, '
            'and start with a letter.'
        )
    if school in RESERVED_NAMES:
        raise ValueError(f'{school} is reserved and can not be used as school name.')


def check_fileserver(fileserver):
    """
    :param fileserver: Fully qualified name of the fileserver, e.g. file01.example.lan
    :raises ValueError: not a fully qualified host name
    """

    if not isinstance(fileserver, str) or not FILESERVER_PATTERN.fullmatch(fileserver):
        raise ValueError('The fileserver must be a fully qualified host name, e.g. file01.example.lan.')


def _run(args, log):
    """
    Run a command, without a shell.

    :raises SchoolCreateError: exit code not 0, or sophomorix printed an ERROR
    """

    log(f'$ {" ".join(args)}')
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
    output = result.stdout.strip()
    if output:
        log(output)
    errors = [line.strip() for line in output.splitlines() if line.strip().startswith('ERROR')]
    if result.returncode != 0 or errors:
        raise SchoolCreateError(errors[0] if errors else f'{args[0]} failed with exit code {result.returncode}')
    return output


def read_share(school):
    """
    :return: Parameters of the share in the registry, None if there is no share
    :rtype: dict
    """

    result = subprocess.run(['net', 'conf', 'showshare', school], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, errors='replace')
    if result.returncode != 0:
        return None

    params = {}
    for line in result.stdout.splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            params[key.strip().lower()] = value.strip()
    return params


def share_parameters(school, fileserver=None, workgroup=None):
    """
    The parameters a school share gets.

    A local share is set up like linuxmuster-setup sets up the share of
    default-school. A share on a fileserver is a DFS link: the server only
    sends the clients on to //<fileserver>/<school>.

    :return: Parameter name -> value
    :rtype: dict
    """

    if fileserver:
        return {
            'msdfs root': 'yes',
            'msdfs proxy': f'//{fileserver}/{school}',
            'hide unreadable': 'yes',
        }

    return {
        'path': f'{SCHOOLS_ROOT}/{school}',
        'hide unreadable': 'yes',
        'msdfs root': 'no',
        'strict allocate': 'yes',
        'valid users': f'{workgroup}\\administrator, @{workgroup}\\SCHOOLS',
    }


def create_share(school, fileserver=None, workgroup=None, log=logger.info):
    """
    Create the share of the school, or check the one already there.

    :raises SchoolCreateError: a share with this name exists with other settings
    """

    wanted = share_parameters(school, fileserver, workgroup)
    existing = read_share(school)

    if existing is not None:
        different = sorted(
            key for key, value in wanted.items()
            if existing.get(key, '').lower() != value.lower()
        )
        if different:
            raise SchoolCreateError(
                f'The share {school} exists already with other settings ({", ".join(different)}).'
            )
        log(f'Share {school} exists already.')
        return False

    path = f'{SCHOOLS_ROOT}/{school}'
    # net conf addshare needs an existing path, even for a DFS link
    created_dir = not os.path.isdir(path)
    os.makedirs(path, mode=0o755, exist_ok=True)

    _run(['net', 'conf', 'addshare', school, path, 'writeable=y', 'guest_ok=n', f'Share for school {school}'], log)

    if fileserver:
        for parameter in ('guest ok', 'read only', 'path'):
            _run(['net', 'conf', 'delparm', school, parameter], log)
        if created_dir:
            try:
                os.rmdir(path)
            except OSError:
                pass

    for key, value in wanted.items():
        _run(['net', 'conf', 'setparm', school, key, value], log)

    return True


def read_configured_schools(path=SOPHOMORIX_CONF):
    """
    :return: Schools of SCHOOLS= in the [global] section of sophomorix.conf
    :rtype: list
    """

    index, lines = _schools_line(path)
    if index is None:
        return []
    return _split_schools(lines[index])


def _split_schools(line):
    value = line.split('=', 1)[1]
    return [school.strip() for school in value.split(',') if school.strip()]


def _schools_line(path):
    with open(path, encoding='utf-8') as f:
        lines = f.read().splitlines(keepends=True)

    section = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            section = stripped[1:-1].strip().lower()
        elif section == 'global' and re.match(r'SCHOOLS\s*=', stripped):
            return index, lines
    return None, lines


def add_to_sophomorix_conf(school, path=SOPHOMORIX_CONF, log=logger.info):
    """
    Add the school to SCHOOLS= in the [global] section, leaving the rest of
    the file as it is.

    :return: False if the school was there already
    :rtype: bool
    :raises SchoolCreateError: the file has no [global] section
    """

    with locked(path):
        index, lines = _schools_line(path)

        if index is not None:
            schools = _split_schools(lines[index])
            if school in schools:
                log(f'{school} is in {path} already.')
                return False
            line = lines[index]
            indent = line[:len(line) - len(line.lstrip())]
            lines[index] = f'{indent}SCHOOLS={",".join(schools + [school])}\n'
        else:
            headers = [i for i, line in enumerate(lines) if line.strip().lower() == '[global]']
            if not headers:
                raise SchoolCreateError(f'{path} has no [global] section.')
            lines.insert(headers[0] + 1, f'\tSCHOOLS={school}\n')

        if lines and not lines[-1].endswith('\n'):
            lines[-1] += '\n'

        # Written in one go: sophomorix must never read half a file
        stat = os.stat(path)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.sophomorix.conf.')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.writelines(lines)
            os.chmod(tmp, stat.st_mode & 0o7777)
            os.chown(tmp, stat.st_uid, stat.st_gid)
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    log(f'{school} added to {path}.')
    return True


def create_school(school, fileserver=None, log=logger.info):
    """
    Create a new school.

    1. the share, on this server or as DFS link to a fileserver
    2. the school in SCHOOLS= of sophomorix.conf
    3. sophomorix-postinst <school>: <school>.school.conf and netlogon scripts
    4. sophomorix-school --create: OU, groups and directories in the AD

    A share on a fileserver must exist there before, with the same
    administrator password and quotas, as sophomorix writes to it.

    :param school: Name of the new school
    :param fileserver: Fully qualified name of the fileserver, None for a
        share on this server
    :param log: Called with every step and the output of the commands
    :return: The log of the creation
    :rtype: basestring
    :raises ValueError: invalid school name or fileserver
    :raises SchoolCreateError: a step failed, the steps before it stay
        done; its log attribute has the log up to the error
    """

    check_school_name(school)
    if fileserver is not None:
        fileserver = fileserver.lower()
        check_fileserver(fileserver)

    from ..lmnconfig import samba
    from ..ldapconnector.checks.schools import is_valid_school

    lines = []

    def _log(message):
        lines.append(message)
        log(message)

    try:
        _log(f'# 1/4 share {school}' + (f' on {fileserver}' if fileserver else ''))
        create_share(school, fileserver, samba.SAMBA_WORKGROUP, _log)
        samba.load_shares()

        _log(f'# 2/4 {SOPHOMORIX_CONF}')
        add_to_sophomorix_conf(school, log=_log)

        _log('# 3/4 sophomorix-postinst')
        _run(['sophomorix-postinst', school], _log)

        _log('# 4/4 sophomorix-school --create')
        _run(['sophomorix-school', '--create', '--school', school], _log)

        if not is_valid_school(school):
            raise SchoolCreateError(f'sophomorix-school did not create the school {school} in the AD.')
    except SchoolCreateError as error:
        # what was done before the failing step, to show with the error
        error.log = '\n'.join(lines)
        raise

    _log(f'School {school} created.')
    return '\n'.join(lines)
