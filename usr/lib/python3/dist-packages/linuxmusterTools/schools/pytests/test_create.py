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
    monkeypatch.setattr(create, '_run', lambda args, log: calls.append(args))
    assert create_share('agy', None, 'LMN', log=lambda m: None)
    assert (tmp_path / 'agy').is_dir()
    assert calls[0] == ['net', 'conf', 'addshare', 'agy', f'{tmp_path}/agy', 'writeable=y', 'guest_ok=n',
                        'Share for school agy']
    assert ['net', 'conf', 'setparm', 'agy', 'valid users', 'LMN\\administrator, @LMN\\SCHOOLS'] in calls
    assert not any(call[2] == 'delparm' for call in calls)


def test_fileserver_share(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(create, 'SCHOOLS_ROOT', str(tmp_path))
    monkeypatch.setattr(create, 'read_share', lambda school: None)
    monkeypatch.setattr(create, '_run', lambda args, log: calls.append(args))
    create_share('agy', 'file01.example.lan', 'LMN', log=lambda m: None)
    assert ['net', 'conf', 'delparm', 'agy', 'path'] in calls
    assert ['net', 'conf', 'setparm', 'agy', 'msdfs proxy', '//file01.example.lan/agy'] in calls
    assert ['net', 'conf', 'setparm', 'agy', 'msdfs root', 'yes'] in calls
    # the directory was only needed by addshare
    assert not (tmp_path / 'agy').exists()


def test_existing_share_is_kept(monkeypatch):
    monkeypatch.setattr(create, 'read_share', lambda school: share_parameters(school, 'file01.example.lan'))
    monkeypatch.setattr(create, '_run', lambda args, log: pytest.fail('must not run'))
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
