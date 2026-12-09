from pathlib import Path

import pytest

import linuxmusterTools.linbo as linbo_package
import linuxmusterTools.linbo.driver_status as status_module
from linuxmusterTools.linbo.driver_status import (
    LinboDriverStatusManager,
    parse_driver_install_line,
    parse_driver_status_line,
)


# As written by linbo_driverpostsync's report_status() and by
# linbo_driverresult in linuxmuster-linbo7 (tests/shell/).
STAGED = "202612021430 drivers: win11 format=1 result=staged profiles=lenovo-21l4,hp-840 inf=12 install=task rc=0 token=0123456789abcdef"
CLEANUP = "202612021430 drivers: win11 format=1 result=cleanup profiles=- inf=0 install=- rc=0 token=-"
# As written by LINBO before linbo_driverresult existed.
STAGED_WITHOUT_TOKEN = "202612021430 drivers: win11 format=1 result=staged profiles=lenovo-21l4 inf=12 install=task rc=0"
INSTALLED = "202612031015 install: win11 format=1 token=0123456789abcdef result=installed rc=0"


def use_devices(monkeypatch, records):
    schools = []

    class FakeDevices:
        def __init__(self, school):
            schools.append(school)

        def get_clients(self):
            return records

        def get_client(self, hostname):
            return next((r for r in records if r.get("hostname") == hostname), None)

    monkeypatch.setattr(status_module, "Devices", FakeDevices)
    return schools


def write(directory, name, *lines):
    path = Path(directory) / name
    path.write_text("".join(f"{line}\n" for line in lines))
    return path


def line(timestamp="202612021430", image="win11", **fields):
    values = {"format": "1", "result": "staged", "profiles": "hp-840", "inf": "3", "install": "task", "rc": "0", "token": "abc123"}
    values.update(fields)
    return f"{timestamp} drivers: {image} " + " ".join(f"{k}={v}" for k, v in values.items() if v is not None)


def install_line(timestamp="202612031015", image="win11", **fields):
    values = {"format": "1", "token": "abc123", "result": "installed", "rc": "0"}
    values.update(fields)
    return f"{timestamp} install: {image} " + " ".join(f"{k}={v}" for k, v in values.items() if v is not None)


def test_exported_from_the_linbo_package():
    assert linbo_package.LinboDriverStatusManager is LinboDriverStatusManager
    assert linbo_package.parse_driver_status_line is parse_driver_status_line
    assert linbo_package.parse_driver_install_line is parse_driver_install_line


# --- parse_driver_status_line ---------------------------------------------


def test_parses_the_line_linbo_writes():
    assert parse_driver_status_line(STAGED) == {
        "image": "win11",
        "result": "staged",
        "profiles": ["lenovo-21l4", "hp-840"],
        "infCount": 12,
        "install": "task",
        "rc": 0,
        "token": "0123456789abcdef",
        "timestamp": "202612021430",
    }


def test_parses_the_line_of_an_early_exit():
    entry = parse_driver_status_line(CLEANUP)

    assert entry["result"] == "cleanup"
    assert entry["profiles"] == []
    assert entry["install"] is None
    assert entry["token"] is None


def test_parses_lines_of_linbo_without_token():
    entry = parse_driver_status_line(STAGED_WITHOUT_TOKEN)

    assert entry is not None and entry["token"] is None


def test_ignores_fields_a_later_client_adds():
    entry = parse_driver_status_line(STAGED + " windows=installed windows_rc=0")

    assert entry is not None and entry["result"] == "staged"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "garbage",
        "202612021430 applied: win11.qcow2 \"202601271107\"",
        line(timestamp="20261202143"),
        line(timestamp="2026120214300"),
        line(image="win.11"),
        line(image="../win11"),
        line(format="2"),
        line(format=None),
        line(result="installed"),
        line(result=None),
        line(install="cron"),
        line(profiles="hp-840,../etc"),
        line(profiles="con"),
        line(profiles="hp-840,"),
        line(inf="-1"),
        line(inf="many"),
        line(rc=None),
        line(rc="1x"),
        line(token="ABC123"),
        line(token="abc-123"),
        line(token="a" * 33),
        line(token=""),
        line() + " rc=1",
        line() + " stray",
    ],
)
def test_rejects_lines_that_do_not_fit(text):
    assert parse_driver_status_line(text) is None


def test_parses_the_install_line_linbo_writes():
    assert parse_driver_install_line(INSTALLED) == {
        "image": "win11",
        "result": "installed",
        "rc": 0,
        "token": "0123456789abcdef",
        "timestamp": "202612031015",
    }


@pytest.mark.parametrize("result, rc, expected_rc", [
    ("no-change", "259", 259),
    ("failed", "-536870353", -536870353),
    ("failed", "-", None),
    ("not-run", "-", None),
])
def test_parses_every_windows_result(result, rc, expected_rc):
    entry = parse_driver_install_line(install_line(result=result, rc=rc))

    assert (entry["result"], entry["rc"]) == (result, expected_rc)


@pytest.mark.parametrize(
    "text",
    [
        STAGED,
        install_line(timestamp="2026120310"),
        install_line(image="../win11"),
        install_line(format="2"),
        install_line(token=None),
        install_line(token="-"),
        install_line(token="XYZ"),
        install_line(result="staged"),
        install_line(result=None),
        install_line(rc=None),
        install_line(rc="1-"),
        install_line(rc="12345678901"),
        install_line() + " rc=1",
    ],
)
def test_rejects_install_lines_that_do_not_fit(text):
    assert parse_driver_install_line(text) is None


def test_each_parser_takes_only_its_own_lines():
    # Otherwise valid lines with the other keyword.
    assert parse_driver_install_line(install_line().replace(" install: ", " drivers: ")) is None
    assert parse_driver_status_line(line().replace(" drivers: ", " install: ")) is None


# --- LinboDriverStatusManager -----------------------------------------------


def test_list_reports_each_image_of_the_school_clients(tmp_path, monkeypatch):
    schools = use_devices(monkeypatch, [
        {"hostname": "pc01", "room": "r1", "group": "win", "mac": "x"},
        {"hostname": "pc02", "room": "r1", "group": "win"},
    ])
    write(tmp_path, "pc01_drivers.status", line(image="win11"), line(image="win10", result="no-match", profiles="-", inf="0", install="-"))
    write(tmp_path, "pc03_drivers.status", line())

    entries = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert schools == ["default-school"]
    assert [(e["hostname"], e["image"], e["result"]) for e in entries] == [
        ("pc01", "win10", "no-match"),
        ("pc01", "win11", "staged"),
    ]
    assert entries[1]["room"] == "r1" and entries[1]["group"] == "win"
    assert entries[1]["school"] == "default-school"
    assert "mac" not in entries[1]
    assert entries[1]["syncedAt"].endswith("+00:00")


def test_a_later_line_of_an_image_wins(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line(timestamp="202612021430", rc="0"), line(timestamp="202612021530", rc="1"))

    entries = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert [(e["timestamp"], e["rc"]) for e in entries] == [("202612021530", 1)]


def test_invalid_lines_are_skipped_valid_ones_kept(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", "garbage", line(image="win11"), line(image="win10", result="bogus"))

    entries = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert [e["image"] for e in entries] == ["win11"]


def test_status_files_are_found_in_any_case(tmp_path, monkeypatch):
    # Named after the client's reverse DNS name, not after devices.csv.
    use_devices(monkeypatch, [{"hostname": "PC01"}])
    write(tmp_path, "pc01_drivers.status", line(image="win11", timestamp="202612021430"))
    write(tmp_path, "PC01_drivers.status", line(image="win11", timestamp="202612011430", rc="1"), line(image="win10"))

    entries = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert [(e["image"], e["timestamp"]) for e in entries] == [
        ("win10", "202612021430"),
        ("win11", "202612021430"),
    ]


def test_branch_school_reads_prefixed_files(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line(result="failed"))
    write(tmp_path, "school2-pc01_drivers.status", line(result="staged"))

    entries = LinboDriverStatusManager(school="school2", status_dir=tmp_path).list()

    assert [(e["school"], e["result"]) for e in entries] == [("school2", "staged")]


@pytest.mark.parametrize(
    "image_status, expected",
    [
        ([], None),
        # LINBO logs "applied" before it runs the driver hook.
        (['202612021430 applied: win11.qcow2 "202601010000"'], True),
        (['202612021400 applied: win11.qcow2 "202601010000"'], True),
        # A later sync of the image that did not report its drivers.
        (['202612021500 applied: win11.qcow2 "202601010000"'], False),
        (['202612021500 applied: win11.qdiff "202601010000"'], False),
        (['202612021500 applied: win11.qdiff "1"', '202612021400 applied: win11.qcow2 "1"'], False),
        # Other images may sit on another partition: a dual-boot client.
        (['202612021500 applied: ubuntu.qcow2 "202601010000"'], None),
        (['202612021500 applied: win11-old.qcow2 "1"', '202612021400 applied: win11.qcow2 "1"'], True),
        (['202612021500 applied: win11 "1"'], None),
        (['202612021500 applied: win11.iso "1"'], None),
    ],
)
def test_current_compares_with_the_last_sync_of_the_image(tmp_path, monkeypatch, image_status, expected):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line(timestamp="202612021430"))
    if image_status:
        write(tmp_path, "pc01_image.status", *image_status)

    entry, = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert entry["current"] is expected


def test_current_is_decided_per_image(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line(image="win10"), line(image="win11"))
    write(tmp_path, "pc01_image.status", '202612021500 applied: win10.qcow2 "1"', '202612021430 applied: win11.qcow2 "1"')

    entries = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert [(e["image"], e["current"]) for e in entries] == [("win10", False), ("win11", True)]


def test_created_images_do_not_count_as_a_sync(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line(timestamp="202612021430"))
    write(tmp_path, "pc01_image.status", "202612021500 created: win11.qcow2 202612021500")
    # Creating an image reads the partition; it does not change it.

    entry, = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert entry["current"] is None


def test_windows_result_is_attached_to_the_image(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line(image="win10", token="bbb"), line(image="win11", token="ccc"))
    write(tmp_path, "pc01_drivers-install.status", install_line(image="win11", token="aaa", result="failed", rc="5"))

    win10, win11 = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert win10["windows"] is None
    assert win11["windows"] == {
        "result": "failed",
        "rc": 5,
        "token": "aaa",
        "timestamp": "202612031015",
        "reportedAt": win11["windows"]["reportedAt"],
        "sameStaging": False,
    }
    assert win11["windows"]["reportedAt"].endswith("+00:00")


def test_windows_result_of_the_staging_in_the_entry(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line(token="ccc"))
    write(tmp_path, "pc01_drivers-install.status", install_line(token="ccc"))

    entry, = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert entry["windows"]["sameStaging"] is True


def test_latest_windows_result_wins_in_any_case(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line())
    write(tmp_path, "pc01_drivers-install.status", install_line(timestamp="202612031015", result="not-run", rc="-"))
    write(tmp_path, "PC01_drivers-install.status", install_line(timestamp="202612041015", result="installed"), "garbage")

    entry, = LinboDriverStatusManager(status_dir=tmp_path).list()

    assert entry["windows"]["result"] == "installed"


def test_windows_result_alone_is_no_entry(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers-install.status", install_line())

    assert LinboDriverStatusManager(status_dir=tmp_path).list() == []


def test_oversized_status_file_is_skipped(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])
    write(tmp_path, "pc01_drivers.status", line())
    monkeypatch.setattr(status_module, "MAX_STATUS_BYTES", 10)

    assert LinboDriverStatusManager(status_dir=tmp_path).list() == []


def test_get_distinguishes_unknown_clients_from_clients_without_status(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}, {"hostname": "pc02"}])
    write(tmp_path, "pc01_drivers.status", line())
    manager = LinboDriverStatusManager(status_dir=tmp_path)

    assert [e["image"] for e in manager.get("pc01")] == ["win11"]
    assert manager.get("pc02") == []
    assert manager.get("pc99") is None
    with pytest.raises(ValueError, match="Invalid hostname"):
        manager.get("../pc01")


def test_get_reads_only_the_client_files_in_any_case(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}, {"hostname": "pc02"}])
    write(tmp_path, "PC01_drivers.status", line(image="win11", timestamp="202612021430"))
    write(tmp_path, "pc01_drivers.status", line(image="win10"))
    write(tmp_path, "Pc01_drivers-install.status", install_line(image="win11", token="abc123"))
    write(tmp_path, "PC01_image.status", '202612021500 applied: win11.qcow2 "202601010000"')
    write(tmp_path, "pc02_drivers.status", line())
    write(tmp_path, "pc02_drivers-install.status", install_line())
    write(tmp_path, "pc02_image.status", '202612021500 applied: win11.qcow2 "202601010000"')
    manager = LinboDriverStatusManager(status_dir=tmp_path)
    expected = [e for e in manager.list() if e["hostname"] == "pc01"]
    read = []
    read_entries = LinboDriverStatusManager._read_entries
    image_entries = status_module._get_image_status_entries

    def spy_entries(self, path, parse=parse_driver_status_line):
        read.append(path.name)
        return read_entries(self, path, parse)

    def spy_image(path):
        read.append(Path(path).name)
        return image_entries(path)

    monkeypatch.setattr(LinboDriverStatusManager, "_read_entries", spy_entries)
    monkeypatch.setattr(status_module, "_get_image_status_entries", spy_image)

    assert manager.get("pc01") == expected
    assert sorted(manager._log_files({"pc01_drivers.status", "pc01_image.status"})) == [
        "pc01_drivers.status",
        "pc01_image.status",
    ]
    assert [e["image"] for e in expected] == ["win10", "win11"]
    assert expected[1]["current"] is False
    assert expected[1]["windows"]["sameStaging"] is True
    assert sorted(read) == [
        "PC01_drivers.status",
        "PC01_image.status",
        "Pc01_drivers-install.status",
        "pc01_drivers.status",
    ]


def test_missing_log_directory_gives_no_entries(tmp_path, monkeypatch):
    use_devices(monkeypatch, [{"hostname": "pc01"}])

    assert LinboDriverStatusManager(status_dir=tmp_path / "missing").list() == []


def test_rejects_an_invalid_school(monkeypatch):
    use_devices(monkeypatch, [])

    with pytest.raises(ValueError, match="Invalid school name"):
        LinboDriverStatusManager(school="../etc")
