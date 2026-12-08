"""
Create a new school: its share, its entry in sophomorix.conf, its
configuration and its OU in the AD.

Every sophomorix command stops if a school of sophomorix.conf has no share
or no school.conf, so both come first. A creation that failed half way can
be run again: share and sophomorix.conf are only completed, the two
sophomorix commands run again (they keep what exists, sophomorix-postinst
rewrites the lmn netlogon scripts).
"""

import logging
import os
import re
import subprocess
import tempfile

from ..lmnconfig.locking import locked


__all__ = [
    'SchoolCreateError', 'SchoolExistsError', 'check_fileserver', 'check_school_name',
    'create_school',
]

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

    # log of the creation up to the error, set by create_school()
    log = ''


class SchoolExistsError(SchoolCreateError):
    """Raised when the school exists already and exist_ok is not set."""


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

    if not isinstance(fileserver, str) or not FILESERVER_PATTERN.fullmatch(fileserver.lower()):
        raise ValueError('The fileserver must be a fully qualified host name, e.g. file01.example.lan.')


def _run(args, log, timeout=1800):
    """
    Run a command, without a shell.

    :param timeout: Seconds, a hanging command would hold the job forever
    :raises SchoolCreateError: exit code not 0, sophomorix printed an ERROR,
        or the command did not end in time
    """

    log(f'$ {" ".join(args)}')
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise SchoolCreateError(f'{args[0]} did not end within {timeout} seconds') from error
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
                            stderr=subprocess.DEVNULL, text=True, errors='replace', timeout=60)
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


# Parameters addshare sets, which a DFS link does not keep
ADDSHARE_ONLY = ('guest ok', 'read only', 'path')


def create_share(school, fileserver=None, workgroup=None, log=logger.info):
    """
    Create the share of the school, or complete the one already there.

    A share left half done by an interrupted run (addshare done, some
    setparm not) is completed. A parameter set to another value means the
    share is something else, and is refused.

    :raises SchoolCreateError: a share with this name exists with other settings
    """

    if not fileserver and not workgroup:
        raise SchoolCreateError('The samba workgroup is unknown, is /etc/samba/smb.conf readable?')

    wanted = share_parameters(school, fileserver, workgroup)
    existing = read_share(school)
    path = f'{SCHOOLS_ROOT}/{school}'

    if existing is not None:
        different = sorted(
            key for key, value in wanted.items()
            if key in existing and existing[key].lower() != value.lower()
        )
        if fileserver and existing.get('msdfs root', 'no').lower() != 'yes' and existing.get('path'):
            # a local share, unless it is the DFS link of an interrupted run,
            # which always leaves an empty directory (or none)
            if existing['path'].rstrip('/') != path:
                different.append('path')
            elif os.path.isdir(path) and os.listdir(path):
                raise SchoolCreateError(
                    f'The share {school} is a local share with data in {path}, it is not turned into a DFS link.'
                )
        if different:
            raise SchoolCreateError(
                f'The share {school} exists already with other settings ({", ".join(different)}).'
            )
        log(f'Share {school} exists already.')
        created = False
    else:
        # net conf addshare needs an existing path, even for a DFS link
        created_dir = not os.path.isdir(path)
        os.makedirs(path, mode=0o755, exist_ok=True)
        added = False
        try:
            _run(['net', 'conf', 'addshare', school, path, 'writeable=y', 'guest_ok=n', f'Share for school {school}'], log, 60)
            added = True
        finally:
            # a DFS link needs no directory, a failed addshare none either
            if created_dir and (fileserver or not added):
                try:
                    os.rmdir(path)
                except OSError:
                    pass
        existing = read_share(school) or {}
        created = True

    if fileserver:
        for parameter in ADDSHARE_ONLY:
            if parameter in existing:
                _run(['net', 'conf', 'delparm', school, parameter], log, 60)

    for key, value in wanted.items():
        if existing.get(key, '').lower() != value.lower():
            _run(['net', 'conf', 'setparm', school, key, value], log, 60)

    return created


def read_configured_schools(path=SOPHOMORIX_CONF):
    """
    :return: Schools of SCHOOLS= in the [global] section of sophomorix.conf
    :rtype: list
    """

    index, lines = _schools_line(path)
    if index is None:
        return []
    return _split_schools(lines[index])


# sophomorix reads the file with Config::IniFiles and handle_trailing_comment
TRAILING_COMMENT = re.compile(r'\s+[#;].*\Z')


def _split_line(line):
    """
    :return: Value and trailing comment (with its blanks) of a key=value line
    """

    value = line.rstrip('\r\n').split('=', 1)[1]
    match = TRAILING_COMMENT.search(value)
    if match:
        return value[:match.start()], match.group(0)
    return value, ''


def _split_schools(line):
    value, _ = _split_line(line)
    return [school.strip() for school in value.split(',') if school.strip()]


def _schools_line(path):
    # newline='' keeps CRLF line endings as they are
    with open(path, encoding='utf-8', newline='') as f:
        lines = f.read().splitlines(keepends=True)

    section = None
    found = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            # sophomorix only knows [global], in lower case
            section = stripped[1:-1].strip()
        elif section == 'global' and re.match(r'SCHOOLS\s*=', stripped):
            found.append(index)
    if len(found) > 1:
        raise SchoolCreateError(f'{path} has SCHOOLS= {len(found)} times in [global], please merge them.')
    return (found[0] if found else None), lines


def add_to_sophomorix_conf(school, path=SOPHOMORIX_CONF, log=logger.info):
    """
    Add the school to SCHOOLS= in the [global] section, leaving the rest of
    the file as it is.

    :return: False if the school was there already
    :rtype: bool
    :raises SchoolCreateError: the file has no [global] section
    """

    # a symlink stays a symlink, its target is written
    path = os.path.realpath(path)

    with locked(path):
        index, lines = _schools_line(path)
        newline = '\r\n' if lines and lines[0].endswith('\r\n') else '\n'

        if index is not None:
            schools = _split_schools(lines[index])
            if school in schools:
                log(f'{school} is in {path} already.')
                return False
            line = lines[index]
            indent = line[:len(line) - len(line.lstrip())]
            _, comment = _split_line(line)
            lines[index] = f'{indent}SCHOOLS={",".join(schools + [school])}{comment}{newline}'
        else:
            headers = [i for i, line in enumerate(lines) if line.strip() == '[global]']
            if not headers:
                raise SchoolCreateError(f'{path} has no [global] section.')
            lines.insert(headers[0] + 1, f'\tSCHOOLS={school}{newline}')

        if lines and not lines[-1].endswith('\n'):
            lines[-1] += newline

        # Written in one go: sophomorix must never read half a file
        stat = os.stat(path)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.sophomorix.conf.')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
                f.writelines(lines)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, stat.st_mode & 0o7777)
            os.chown(tmp, stat.st_uid, stat.st_gid)
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    log(f'{school} added to {path}.')
    return True


# Key of the lock of a whole creation: not the path of sophomorix.conf,
# which add_to_sophomorix_conf() locks on its own
CREATE_LOCK = 'linuxmuster-tools/schools.create'


def create_school(school, fileserver=None, exist_ok=False, log=logger.info):
    """
    Create a new school.

    1. the share, on this server or as DFS link to a fileserver
    2. sophomorix-postinst <school>: <school>.school.conf and netlogon scripts
    3. the school in SCHOOLS= of sophomorix.conf
    4. sophomorix-school --create: OU, groups and directories in the AD

    Every sophomorix command stops while a school of SCHOOLS= has no share
    or no school.conf, so both come before SCHOOLS=.

    Run again with exist_ok=True after a failure: share and SCHOOLS= are
    only completed, the two sophomorix commands run again. They keep what
    exists; sophomorix-postinst rewrites the lmn netlogon scripts of the
    school (the custom ones stay).

    A share on a fileserver must exist there before, with the same
    administrator password and quotas, as sophomorix writes to it.

    One creation runs at a time on the server.

    :param school: Name of the new school
    :param fileserver: Fully qualified name of the fileserver, None for a
        share on this server
    :param exist_ok: Run even if the school is in the AD already, to
        complete a creation that failed after sophomorix-school created it
    :param log: Called with every step and the output of the commands
    :return: The log of the creation
    :rtype: basestring
    :raises ValueError: invalid school name or fileserver
    :raises SchoolExistsError: the school is in the AD and exist_ok is False
    :raises SchoolCreateError: a step failed, the steps before it stay
        done; its log attribute has the log up to the error
    """

    check_school_name(school)
    if fileserver is not None:
        check_fileserver(fileserver)
        fileserver = fileserver.lower()

    from ..lmnconfig import samba
    from ..ldapconnector.checks.schools import is_valid_school

    lines = []

    def _log(message):
        lines.append(message)
        log(message)

    with locked(CREATE_LOCK):
        try:
            if not exist_ok and is_valid_school(school):
                raise SchoolExistsError(f'The school {school} exists already.')

            _log(f'# 1/4 share {school}' + (f' on {fileserver}' if fileserver else ''))
            create_share(school, fileserver, samba.SAMBA_WORKGROUP, _log)
            samba.load_shares()

            _log('# 2/4 sophomorix-postinst')
            _run(['sophomorix-postinst', school], _log)

            _log(f'# 3/4 {SOPHOMORIX_CONF}')
            add_to_sophomorix_conf(school, log=_log)

            _log('# 4/4 sophomorix-school --create')
            _run(['sophomorix-school', '--create', '--school', school], _log)

            if not is_valid_school(school):
                raise SchoolCreateError(f'sophomorix-school did not create the school {school} in the AD.')
        except SchoolCreateError as error:
            # what was done before the failing step, to show with the error
            error.log = '\n'.join(lines)
            raise
        except Exception as error:
            wrapped = SchoolCreateError(f'{type(error).__name__}: {error}')
            wrapped.log = '\n'.join(lines)
            raise wrapped from error

    _log(f'School {school} created.')
    return '\n'.join(lines)
