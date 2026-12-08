import pytest

from linuxmusterTools.lmnconfig import locking
from linuxmusterTools.schools import create
from linuxmusterTools.schools.create import (
    SchoolCreateError, add_to_sophomorix_conf, check_fileserver, check_school_name,
    create_share, read_configured_schools, share_parameters,
)


@pytest.fixture(autouse=True)
def lock_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(locking, 'LOCK_DIR', str(tmp_path))


@pytest.mark.parametrize('name', ['agy', 'kbrs', 'school12', 'ab'])
def test_valid_names(name):
    check_school_name(name)


@pytest.mark.parametrize('name', [
    '', 'a', 'Agy', '1agy', 'default-school', 'a-b', 'a_b', 'a.b', 'toolongname1', 'global', 'netlogon', None, 5,
])
def test_invalid_names(name):
    with pytest.raises(ValueError):
        check_school_name(name)


@pytest.mark.parametrize('host', ['file01.example.lan', 'a.b'])
def test_valid_fileserver(host):
    check_fileserver(host)


@pytest.mark.parametrize('host', ['file01', '//file01.lan/x', 'file01.lan/x', 'file 01.lan', '-a.lan', '', None])
def test_invalid_fileserver(host):
    with pytest.raises(ValueError):
        check_fileserver(host)


CONF = '# This file must be utf8 encoded äöüß\n[global]\n\tLANG=DE\n\tSCHOOLS={}\n[other]\n\tSCHOOLS=x\n'


@pytest.mark.parametrize('before, after', [
    ('', 'agy'), ('kbrs', 'kbrs,agy'), ('kbrs, abc', 'kbrs,abc,agy'),
])
def test_add_to_conf(tmp_path, before, after):
    path = tmp_path / 'sophomorix.conf'
    path.write_text(CONF.format(before), encoding='utf-8')
    assert add_to_sophomorix_conf('agy', path=str(path), log=lambda m: None)
    assert path.read_text(encoding='utf-8') == CONF.format(after)
    assert read_configured_schools(str(path)) == after.split(',')


def test_add_twice(tmp_path):
    path = tmp_path / 'sophomorix.conf'
    path.write_text(CONF.format('agy'), encoding='utf-8')
    assert not add_to_sophomorix_conf('agy', path=str(path), log=lambda m: None)
    assert path.read_text(encoding='utf-8') == CONF.format('agy')


def test_add_without_schools_line(tmp_path):
    path = tmp_path / 'sophomorix.conf'
    path.write_text('[global]\n\tLANG=DE', encoding='utf-8')
    add_to_sophomorix_conf('agy', path=str(path), log=lambda m: None)
    assert path.read_text(encoding='utf-8') == '[global]\n\tSCHOOLS=agy\n\tLANG=DE\n'


def test_add_without_global(tmp_path):
    path = tmp_path / 'sophomorix.conf'
    path.write_text('[other]\n', encoding='utf-8')
    with pytest.raises(SchoolCreateError):
        add_to_sophomorix_conf('agy', path=str(path), log=lambda m: None)


def test_local_share(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(create, 'SCHOOLS_ROOT', str(tmp_path))
    monkeypatch.setattr(create, 'read_share', lambda school: None)
    monkeypatch.setattr(create, '_run', lambda args, log, timeout=0: calls.append(args))
    assert create_share('agy', None, 'LMN', log=lambda m: None)
    assert (tmp_path / 'agy').is_dir()
    assert calls[0] == ['net', 'conf', 'addshare', 'agy', f'{tmp_path}/agy', 'writeable=y', 'guest_ok=n',
                        'Share for school agy']
    assert ['net', 'conf', 'setparm', 'agy', 'valid users', 'LMN\\administrator, @LMN\\SCHOOLS'] in calls
    assert not any(call[2] == 'delparm' for call in calls)


def test_fileserver_share(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(create, 'SCHOOLS_ROOT', str(tmp_path))
    # what addshare leaves
    shares = iter([None, {'path': f'{tmp_path}/agy', 'guest ok': 'no', 'read only': 'no', 'comment': 'x'}])
    monkeypatch.setattr(create, 'read_share', lambda school: next(shares))
    monkeypatch.setattr(create, '_run', lambda args, log, timeout=0: calls.append(args))
    create_share('agy', 'file01.example.lan', 'LMN', log=lambda m: None)
    assert ['net', 'conf', 'delparm', 'agy', 'path'] in calls
    assert ['net', 'conf', 'setparm', 'agy', 'msdfs proxy', '//file01.example.lan/agy'] in calls
    assert ['net', 'conf', 'setparm', 'agy', 'msdfs root', 'yes'] in calls
    # the directory was only needed by addshare
    assert not (tmp_path / 'agy').exists()


def test_existing_share_is_kept(monkeypatch):
    monkeypatch.setattr(create, 'read_share', lambda school: share_parameters(school, 'file01.example.lan'))
    monkeypatch.setattr(create, '_run', lambda args, log, timeout=0: pytest.fail('must not run'))
    assert not create_share('agy', 'file01.example.lan', 'LMN', log=lambda m: None)


def test_existing_share_with_other_settings(monkeypatch):
    monkeypatch.setattr(create, 'read_share', lambda school: share_parameters(school, None, 'LMN'))
    with pytest.raises(SchoolCreateError, match='msdfs'):
        create_share('agy', 'file01.example.lan', 'LMN', log=lambda m: None)


def test_run_raises_on_error_output():
    with pytest.raises(SchoolCreateError):
        create._run(['echo', 'ERROR: no share'], lambda m: None)
    with pytest.raises(SchoolCreateError):
        create._run(['false'], lambda m: None)
    assert create._run(['echo', 'ok'], lambda m: None) == 'ok'


def test_local_share_needs_the_workgroup():
    with pytest.raises(SchoolCreateError, match='workgroup'):
        create_share('agy', None, '', log=lambda m: None)


@pytest.mark.parametrize('fileserver', [None, 'file01.example.lan'])
def test_a_half_done_share_is_completed(tmp_path, monkeypatch, fileserver):
    calls = []
    monkeypatch.setattr(create, 'SCHOOLS_ROOT', str(tmp_path))
    half = {'path': f'{tmp_path}/agy', 'guest ok': 'no', 'read only': 'no', 'hide unreadable': 'yes'}
    monkeypatch.setattr(create, 'read_share', lambda school: dict(half))
    monkeypatch.setattr(create, '_run', lambda args, log, timeout=0: calls.append(args))
    assert not create_share('agy', fileserver, 'LMN', log=lambda m: None)
    assert not any(call[2] == 'addshare' for call in calls)
    # what was there already is not set again
    assert not any(call[2] == 'setparm' and call[4] == 'hide unreadable' for call in calls)
    if fileserver:
        assert ['net', 'conf', 'delparm', 'agy', 'path'] in calls
        assert ['net', 'conf', 'setparm', 'agy', 'msdfs proxy', '//file01.example.lan/agy'] in calls
    else:
        assert ['net', 'conf', 'setparm', 'agy', 'msdfs root', 'no'] in calls


def test_another_local_share_is_no_dfs_link(tmp_path, monkeypatch):
    monkeypatch.setattr(create, 'SCHOOLS_ROOT', str(tmp_path))
    monkeypatch.setattr(create, 'read_share', lambda school: {'path': '/srv/other'})
    with pytest.raises(SchoolCreateError, match='path'):
        create_share('agy', 'file01.example.lan', 'LMN', log=lambda m: None)


def test_trailing_comment_and_crlf(tmp_path):
    path = tmp_path / 'sophomorix.conf'
    path.write_bytes(b'[global]\r\n\tSCHOOLS=kbrs  # main school\r\n\tLANG=DE\r\n')
    assert read_configured_schools(str(path)) == ['kbrs']
    add_to_sophomorix_conf('agy', path=str(path), log=lambda m: None)
    assert path.read_bytes() == b'[global]\r\n\tSCHOOLS=kbrs,agy  # main school\r\n\tLANG=DE\r\n'


def test_mode_is_kept(tmp_path):
    path = tmp_path / 'sophomorix.conf'
    path.write_text('[global]\n\tSCHOOLS=\n')
    path.chmod(0o640)
    add_to_sophomorix_conf('agy', path=str(path), log=lambda m: None)
    assert path.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize('content', ['[global]\n\tSCHOOLS=a\n\tSCHOOLS=b\n', '[Global]\n\tSCHOOLS=a\n'])
def test_refused_files(tmp_path, content):
    path = tmp_path / 'sophomorix.conf'
    path.write_text(content)
    with pytest.raises(SchoolCreateError):
        add_to_sophomorix_conf('agy', path=str(path), log=lambda m: None)


@pytest.fixture
def fake_env(monkeypatch):
    """create_school() with samba, the AD and the steps replaced."""
    import sys, types
    import linuxmusterTools.lmnconfig as lmnconfig
    env = types.SimpleNamespace(steps=[], in_ad=[False, True])
    fake_samba = types.SimpleNamespace(SAMBA_WORKGROUP='LMN', load_shares=lambda: env.steps.append('load_shares'))
    monkeypatch.setattr(lmnconfig, 'samba', fake_samba, raising=False)
    monkeypatch.setitem(sys.modules, 'linuxmusterTools.lmnconfig.samba', fake_samba)
    fake_checks = types.ModuleType('linuxmusterTools.ldapconnector.checks.schools')

    def is_valid_school(school):
        env.steps.append('check')
        return env.in_ad.pop(0)

    fake_checks.is_valid_school = is_valid_school
    monkeypatch.setitem(sys.modules, 'linuxmusterTools.ldapconnector.checks.schools', fake_checks)
    monkeypatch.setattr(create, 'create_share', lambda *a, **k: env.steps.append('share'))
    monkeypatch.setattr(create, 'add_to_sophomorix_conf', lambda school, log: env.steps.append('conf'))
    monkeypatch.setattr(create, '_run', lambda args, log, timeout=0: env.steps.append(args[0]))
    return env


def test_create_school_order_and_log(fake_env):
    log = create.create_school('agy')
    assert fake_env.steps == ['check', 'share', 'load_shares', 'sophomorix-postinst', 'conf', 'sophomorix-school', 'check']
    assert log.endswith('School agy created.')


def test_an_existing_school_is_refused(fake_env):
    fake_env.in_ad = [True]
    with pytest.raises(create.SchoolExistsError):
        create.create_school('agy')
    assert fake_env.steps == ['check']


def test_exist_ok_completes_a_creation(fake_env):
    fake_env.in_ad = [True]
    create.create_school('agy', exist_ok=True)
    assert fake_env.steps[0] == 'share' and fake_env.steps[-1] == 'check'


def test_a_school_missing_in_the_ad_afterwards_is_an_error(fake_env):
    fake_env.in_ad = [False, False]
    with pytest.raises(SchoolCreateError, match='did not create') as error:
        create.create_school('agy')
    assert '# 4/4' in error.value.log


def test_a_failed_step_keeps_the_log(fake_env, monkeypatch):
    def run(args, log, timeout=0):
        if args[0] == 'sophomorix-postinst':
            raise SchoolCreateError('postinst failed')

    monkeypatch.setattr(create, '_run', run)
    with pytest.raises(SchoolCreateError, match='postinst failed') as error:
        create.create_school('agy')
    assert error.value.log.splitlines() == ['# 1/4 share agy', '# 2/4 sophomorix-postinst']


def test_create_school_keeps_the_log_of_any_error(fake_env, monkeypatch):
    def broken(*a, **k):
        raise OSError('disk full')

    monkeypatch.setattr(create, 'create_share', broken)
    with pytest.raises(SchoolCreateError, match='OSError: disk full') as error:
        create.create_school('agy')
    assert error.value.log.startswith('# 1/4 share agy')


def test_timeout():
    with pytest.raises(SchoolCreateError, match='did not end'):
        create._run(['sleep', '5'], lambda m: None, timeout=0.2)


def test_error_without_create_school_has_a_log():
    assert SchoolCreateError('x').log == ''


@pytest.mark.parametrize('fileserver', [5, ['a.b']])
def test_a_fileserver_of_another_type_is_a_value_error(fileserver):
    with pytest.raises(ValueError):
        check_fileserver(fileserver)


def test_upper_case_fileserver_is_accepted():
    check_fileserver('File01.Example.lan')


def test_a_local_share_with_data_is_not_turned_into_a_dfs_link(tmp_path, monkeypatch):
    monkeypatch.setattr(create, 'SCHOOLS_ROOT', str(tmp_path))
    (tmp_path / 'agy').mkdir()
    (tmp_path / 'agy' / 'students').mkdir()
    monkeypatch.setattr(create, 'read_share', lambda school: {'path': f'{tmp_path}/agy', 'guest ok': 'no'})
    monkeypatch.setattr(create, '_run', lambda *a, **k: pytest.fail('must not run'))
    with pytest.raises(SchoolCreateError, match='with data'):
        create_share('agy', 'file01.example.lan', 'LMN', log=lambda m: None)


@pytest.mark.parametrize('fileserver', [None, 'file01.example.lan'])
def test_a_failed_addshare_leaves_no_directory(tmp_path, monkeypatch, fileserver):
    monkeypatch.setattr(create, 'SCHOOLS_ROOT', str(tmp_path))
    monkeypatch.setattr(create, 'read_share', lambda school: None)

    def fail(*a, **k):
        raise SchoolCreateError('addshare failed')

    monkeypatch.setattr(create, '_run', fail)
    with pytest.raises(SchoolCreateError):
        create_share('agy', fileserver, 'LMN', log=lambda m: None)
    assert not (tmp_path / 'agy').exists()


def test_only_the_api_is_exported():
    import linuxmusterTools.schools as schools
    assert not hasattr(schools, 'subprocess') and not hasattr(schools, 'os')
    assert hasattr(schools, 'create_school') and hasattr(schools, 'SchoolExistsError')
