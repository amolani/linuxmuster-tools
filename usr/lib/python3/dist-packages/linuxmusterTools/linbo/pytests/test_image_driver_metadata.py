"""Driver assignments follow an image through rename, duplicate and delete.

A profile is assigned to one image by its image.conf, and that image's
<image>.driverpostsync dispatcher deploys it. Clients source the dispatcher
by the image name, so both have to follow the image's name.
"""

from pathlib import Path

import pytest

import linuxmusterTools.linbo as linbo_package
import linuxmusterTools.linbo.drivers as drivers_module
import linuxmusterTools.linbo.images as images_module
from linuxmusterTools.linbo.drivers import (
    DriverAssignmentError,
    LinboDriverManager,
    WindowsDrivers,
)
from linuxmusterTools.linbo.images import LinboImageManager, timestamp2date


@pytest.fixture
def environment(tmp_path, monkeypatch):
    images_root = tmp_path / "images"
    images_root.mkdir()
    monkeypatch.setattr(images_module, "LINBO_PATH", str(images_root))
    monkeypatch.setattr(images_module, "LINBO_LOG_PATH", str(tmp_path / "log"))
    # rename() stops and starts linbo-torrent: not in a test.
    monkeypatch.setattr(images_module.subprocess, "Popen", lambda *args, **kwargs: None)
    monkeypatch.setattr(images_module.subprocess, "check_output", lambda *args, **kwargs: b"")
    drivers = LinboDriverManager(tmp_path / "drivers")
    return images_root, drivers, LinboImageManager(driver_manager=drivers)


def _image(images_root, name):
    image_dir = images_root / name
    image_dir.mkdir()
    (image_dir / f"{name}.qcow2").touch()
    (image_dir / f"{name}.qcow2.info").write_text(
        "timestamp=202612020000\n"
        f"image={name}.qcow2\n"
        "imagesize=0\n"
        "partition=/dev/sda1\n"
        "partitionsize=0\n"
    )
    return image_dir


def _images(environment, *names):
    images_root, drivers, images = environment
    for name in names:
        _image(images_root, name)
    images.list()
    return images


def _assign(drivers, images, image, *profiles):
    for profile in profiles:
        if drivers.get_profile(profile) is None:
            drivers.create_profile(profile, "Vendor", profile)
        images.assign_driver_profile(profile, image)


def _assignment(drivers, profile):
    return WindowsDrivers.get_profile_image(drivers, profile)


def _hooks(image_dir):
    return sorted(path.name for path in Path(image_dir).glob("*.driverpostsync"))


def _dispatcher_lines(path):
    return [
        line for line in Path(path).read_text().splitlines()
        if line.startswith(("# Image:", "linbo_driverpostsync "))
    ]


def _break_profile(drivers, name="broken", content="garbage\n"):
    drivers.create_profile(name, "Vendor", "Product")
    (drivers.base / name / "match.conf").write_text(content)


def _diff(images_root, name):
    image_dir = images_root / name
    (image_dir / f"{name}.qdiff").touch()
    (image_dir / f"{name}.qdiff.info").write_text(
        "timestamp=202612030000\n"
        f"image={name}.qdiff\n"
        "imagesize=0\n"
        "partition=/dev/sda1\n"
        "partitionsize=0\n"
    )


def _backup(images_root, name, timestamp="202601010000"):
    backup = images_root / name / "backups" / timestamp
    backup.mkdir(parents=True)
    (backup / f"{name}.qcow2").touch()
    return backup


class Switch:
    """Makes a patched function fail until the test turns it off."""

    def __init__(self, error):
        self.error = error
        self.on = True

    def check(self):
        if self.on:
            raise self.error


HAND_WRITTEN_HOOK = "#!/bin/sh\n# written by the administrator\nreturn 0\n"
LEGACY_DISPATCHER = (
    "#!/bin/sh\n"
    "# =============================================================================\n"
    "# Auto-generated driverpostsync script for image: {image}\n"
    f"{drivers_module.DRIVERPOSTSYNC_LEGACY_HEADER}\n"
    "old content\n"
)


def test_driver_assignment_error_is_exported_and_an_os_error():
    # linuxmuster-api reports an OSError as a failed operation (500): after
    # the image operation has happened, nothing about the request was wrong.
    assert linbo_package.DriverAssignmentError is DriverAssignmentError
    assert issubclass(DriverAssignmentError, OSError)


# --- rename ---------------------------------------------------------------


def test_rename_moves_assignments_and_dispatcher(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11", "win10")
    _assign(drivers, images, "win11", "alpha", "beta")
    _assign(drivers, images, "win10", "gamma")

    images.rename("win11", "win12")

    assert _assignment(drivers, "alpha") == "win12"
    assert _assignment(drivers, "beta") == "win12"
    assert _assignment(drivers, "gamma") == "win10"
    assert _hooks(images_root / "win12") == ["win12.driverpostsync"]
    assert _dispatcher_lines(images_root / "win12" / "win12.driverpostsync") == [
        "# Image: win12",
        'linbo_driverpostsync "win12" "alpha" "beta"',
    ]
    assert images.get_image_driver_profiles("win12") == ["alpha", "beta"]
    assert images.get_image_driver_profiles("win10") == ["gamma"]
    assert "win11" not in images.groups


def test_rename_without_assigned_profiles_only_drops_the_cleanup_dispatcher(environment):
    # After the last profile was unassigned, a cleanup dispatcher stays. No
    # client sources it under the old name, and one under the new name would
    # clean a cache nobody has: it is removed, without checking profiles.
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    images.unassign_driver_profile("alpha")
    _break_profile(drivers)

    images.rename("win11", "win12")

    assert _hooks(images_root / "win12") == []
    assert _assignment(drivers, "alpha") is None


def test_rename_without_driver_profiles_does_not_create_the_driver_base(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")

    images.rename("win11", "win12")

    assert not drivers.base.exists()
    assert _hooks(images_root / "win12") == []


def test_rename_of_an_image_without_assignments_leaves_drivers_alone(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11", "win10")
    _assign(drivers, images, "win10", "gamma")
    # An unreadable profile only matters to images with driver profiles.
    _break_profile(drivers)
    lock = drivers.base / drivers_module.MUTATION_LOCK_FILENAME
    lock.unlink()

    images.rename("win11", "win12")

    assert _hooks(images_root / "win12") == []
    assert not lock.exists()
    assert _assignment(drivers, "gamma") == "win10"


def test_rename_keeps_a_hand_written_hook_it_does_not_own(environment):
    # The administrator replaced the dispatcher after assigning a profile.
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    (images_root / "win11" / "win11.driverpostsync").write_text(HAND_WRITTEN_HOOK)

    images.rename("win11", "win12")

    assert _hooks(images_root / "win12") == ["win11.driverpostsync", "win12.driverpostsync"]
    assert (images_root / "win12" / "win11.driverpostsync").read_text() == HAND_WRITTEN_HOOK
    assert _assignment(drivers, "alpha") == "win12"


def test_rename_and_duplicate_treat_a_legacy_dispatcher_as_their_own(environment):
    # Written by the former standalone package, before the first assignment
    # through this module replaced it.
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    hook = images_root / "win11" / "win11.driverpostsync"
    hook.write_text(LEGACY_DISPATCHER.format(image="win11"))
    assert WindowsDrivers.owns_driverpostsync(hook)

    images.duplicate("win11", "win11copy")
    assert _hooks(images_root / "win11copy") == []

    images.rename("win11", "win12")
    assert _hooks(images_root / "win12") == ["win12.driverpostsync"]


def test_remove_stale_driverpostsync_keeps_a_legacy_hook_of_another_image(environment):
    # The legacy header names the image; one for another image is foreign.
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    stale = images_root / "win11" / "win10.driverpostsync"
    stale.write_text(LEGACY_DISPATCHER.format(image="win9"))

    images.groups["win11"].windows_drivers.remove_stale_driverpostsync("win10")

    assert stale.exists()
    stale.write_text(LEGACY_DISPATCHER.format(image="win10"))
    images.groups["win11"].windows_drivers.remove_stale_driverpostsync("win10")
    assert not stale.exists()


def test_rename_is_refused_before_any_change_if_a_profile_cannot_be_read(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    hook = images_root / "win11" / "win11.driverpostsync"
    dispatcher = hook.read_text()
    _break_profile(drivers)

    with pytest.raises(RuntimeError, match="Cannot rename image win11: driver profile broken cannot be read"):
        images.rename("win11", "win12")

    assert sorted(path.name for path in images_root.iterdir()) == ["win11"]
    assert (images_root / "win11" / "win11.qcow2").exists()
    assert hook.read_text() == dispatcher
    assert _assignment(drivers, "alpha") == "win11"
    assert "win11" in images.groups


def test_the_refusal_names_a_profile_whose_error_does_not(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    # "match.conf must contain exactly one [match] section." names no profile.
    _break_profile(drivers, "other", "[other]\nkey = value\n")

    with pytest.raises(RuntimeError, match=r"driver profile other cannot be read \(match\.conf must contain"):
        images.rename("win11", "win12")


def test_rename_is_refused_for_a_name_the_driver_runtime_rejects(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")

    with pytest.raises(RuntimeError, match=r"Driver image names must contain only"):
        images.rename("win11", "win.12")

    assert sorted(path.name for path in images_root.iterdir()) == ["win11"]
    assert _assignment(drivers, "alpha") == "win11"


def test_rename_is_refused_if_the_new_dispatcher_name_is_taken_by_hand(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    (images_root / "win11" / "win12.driverpostsync").write_text(HAND_WRITTEN_HOOK)

    with pytest.raises(RuntimeError, match="unmanaged driverpostsync hook"):
        images.rename("win11", "win12")

    assert sorted(path.name for path in images_root.iterdir()) == ["win11"]
    assert (images_root / "win11" / "win12.driverpostsync").read_text() == HAND_WRITTEN_HOOK
    assert _assignment(drivers, "alpha") == "win11"


def test_rename_reports_a_failed_dispatcher_and_keeps_the_rename(environment, monkeypatch):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    regenerate = WindowsDrivers._regenerate_driverpostsync
    switch = Switch(OSError("disk full"))

    def fail(self):
        switch.check()
        return regenerate(self)

    monkeypatch.setattr(WindowsDrivers, "_regenerate_driverpostsync", fail)

    with pytest.raises(DriverAssignmentError) as raised:
        images.rename("win11", "win12")

    message = str(raised.value)
    assert "Image win11 was renamed to win12" in message
    assert "disk full" in message
    assert "Assign one of its driver profiles to win12 again" in message
    assert sorted(path.name for path in images_root.iterdir()) == ["win12"]
    assert "win12" in images.groups and "win11" not in images.groups
    assert _assignment(drivers, "alpha") == "win12"
    # The dispatcher written under the old name went with the folder, and
    # no client sources it under that name.
    assert _hooks(images_root / "win12") == []

    # What the message asks for.
    switch.on = False
    images.assign_driver_profile("alpha", "win12")

    assert _dispatcher_lines(images_root / "win12" / "win12.driverpostsync") == [
        "# Image: win12",
        'linbo_driverpostsync "win12" "alpha"',
    ]


def test_rename_says_what_is_left_if_no_assignment_moved(environment, monkeypatch):
    images_root, drivers, _ = environment
    images = _images(environment, "win11", "win10")
    _assign(drivers, images, "win11", "alpha", "beta")
    _assign(drivers, images, "win10", "gamma")
    win10_dispatcher = (images_root / "win10" / "win10.driverpostsync").read_text()
    mutation = LinboDriverManager._mutation
    switch = Switch(OSError("lock not available"))

    def fail(self):
        switch.check()
        return mutation(self)

    monkeypatch.setattr(LinboDriverManager, "_mutation", fail)

    with pytest.raises(
        DriverAssignmentError,
        match=r"lock not available\)\. Assign every driver profile still assigned to win11 to win12\.$",
    ):
        images.rename("win11", "win12")

    assert _assignment(drivers, "alpha") == "win11"
    assert _assignment(drivers, "beta") == "win11"
    assert _assignment(drivers, "gamma") == "win10"
    assert _hooks(images_root / "win12") == []
    assert (images_root / "win10" / "win10.driverpostsync").read_text() == win10_dispatcher

    switch.on = False
    for profile in ("alpha", "beta"):
        assert images.get_driver_profile_image(profile) == "win11"
        images.assign_driver_profile(profile, "win12")

    assert images.get_image_driver_profiles("win12") == ["alpha", "beta"]
    assert _dispatcher_lines(images_root / "win12" / "win12.driverpostsync")[1] == (
        'linbo_driverpostsync "win12" "alpha" "beta"'
    )
    assert (images_root / "win10" / "win10.driverpostsync").read_text() == win10_dispatcher


def test_rename_names_the_profiles_it_could_not_move(environment, monkeypatch):
    images_root, drivers, _ = environment
    images = _images(environment, "win11", "win10")
    _assign(drivers, images, "win11", "alpha", "beta", "gamma")
    _assign(drivers, images, "win10", "delta")
    win10_dispatcher = (images_root / "win10" / "win10.driverpostsync").read_text()
    original = WindowsDrivers._write_profile_assignment
    switch = Switch(OSError("read-only file system"))

    def fail_for_beta(driver_manager, profile, image):
        if profile["name"] == "beta":
            switch.check()
        original(driver_manager, profile, image)

    monkeypatch.setattr(WindowsDrivers, "_write_profile_assignment", staticmethod(fail_for_beta))

    with pytest.raises(DriverAssignmentError, match="Assign beta, gamma to win12 again."):
        images.rename("win11", "win12")

    assert _assignment(drivers, "alpha") == "win12"
    assert _assignment(drivers, "beta") == "win11"
    assert _assignment(drivers, "gamma") == "win11"
    assert "win12" in images.groups
    # The other image keeps its profile and its dispatcher.
    assert _assignment(drivers, "delta") == "win10"
    assert (images_root / "win10" / "win10.driverpostsync").read_text() == win10_dispatcher
    assert _hooks(images_root / "win12") == []

    switch.on = False
    images.assign_driver_profile("beta", "win12")
    images.assign_driver_profile("gamma", "win12")

    assert _dispatcher_lines(images_root / "win12" / "win12.driverpostsync")[1] == (
        'linbo_driverpostsync "win12" "alpha" "beta" "gamma"'
    )
    assert _assignment(drivers, "delta") == "win10"


def test_a_failed_reload_does_not_hide_why_the_rename_failed(environment, monkeypatch):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")

    def fail(self):
        raise OSError("disk full")

    def broken_reload(self, name):
        raise ValueError("unparsable info file")

    monkeypatch.setattr(WindowsDrivers, "_regenerate_driverpostsync", fail)
    monkeypatch.setattr(LinboImageManager, "_new_group", broken_reload)

    with pytest.raises(DriverAssignmentError, match="disk full"):
        images.rename("win11", "win12")

    assert "win11" not in images.groups
    assert images.groups["win12"].name == "win12"


def test_rename_is_refused_if_profiles_are_assigned_to_the_new_name(environment):
    # Left over from an earlier delete, or written by hand. The image being
    # renamed has no profiles, so nothing else would look at drivers.
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    drivers.create_profile("stale", "Vendor", "stale")
    (drivers.base / "stale" / "image.conf").write_text("[image]\nname = win12\n")

    with pytest.raises(
        RuntimeError,
        match=r"driver profiles stale are already assigned to win12\. Unassign them first\.",
    ):
        images.rename("win11", "win12")

    assert sorted(path.name for path in images_root.iterdir()) == ["win11"]
    assert _assignment(drivers, "stale") == "win12"

    images.unassign_driver_profile("stale")
    images.rename("win11", "win12")

    assert sorted(path.name for path in images_root.iterdir()) == ["win12"]
    assert images.get_image_driver_profiles("win12") == []
    assert _hooks(images_root / "win12") == []


def test_a_file_next_to_the_profiles_does_not_block_a_rename(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    (drivers.base / "README.txt").write_text("notes of the administrator\n")

    images.rename("win11", "win12")

    assert _dispatcher_lines(images_root / "win12" / "win12.driverpostsync")[1] == (
        'linbo_driverpostsync "win12" "alpha"'
    )
    assert [profile["name"] for profile in drivers.list_profiles(strict=True)] == ["alpha"]


def test_rename_with_backups_and_a_differential_image_moves_the_assignments(environment):
    images_root, drivers, _ = environment
    _image(images_root, "win11")
    _diff(images_root, "win11")
    _backup(images_root, "win11")
    images = _images(environment)
    assert images.groups["win11"].diff_image is not None
    assert len(images.groups["win11"].backups) == 1
    _assign(drivers, images, "win11", "alpha")

    images.rename("win11", "win12")

    image_dir = images_root / "win12"
    assert (image_dir / "win12.qdiff").exists()
    assert (image_dir / "backups" / "202601010000" / "win12.qcow2").exists()
    assert _assignment(drivers, "alpha") == "win12"
    assert _hooks(image_dir) == ["win12.driverpostsync"]
    assert images.groups["win12"].diff_image is not None


def test_group_rename_to_its_own_name_keeps_the_dispatcher(environment):
    # duplicate() finishes the copy with rename(new_name, new_name): "write
    # the new dispatcher, remove the old one" must not remove what it wrote.
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    hook = images_root / "win11" / "win11.driverpostsync"
    dispatcher = hook.read_text()

    images.groups["win11"].rename("win11")

    assert hook.read_text() == dispatcher
    assert _assignment(drivers, "alpha") == "win11"

    images.rename("win11", "win11")

    assert "win11" in images.groups
    assert hook.read_text() == dispatcher


# --- duplicate ------------------------------------------------------------


def test_duplicate_gives_the_copy_no_drivers(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    hook = images_root / "win11" / "win11.driverpostsync"
    dispatcher = hook.read_text()

    images.duplicate("win11", "win11copy")

    assert _hooks(images_root / "win11copy") == []
    assert images.get_image_driver_profiles("win11copy") == []
    assert hook.read_text() == dispatcher
    assert _assignment(drivers, "alpha") == "win11"


def test_duplicate_does_not_touch_driver_metadata(environment):
    # An assignment an older delete left behind names the copy. duplicate()
    # finishes with rename(new_name, new_name), which must not act on it.
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    drivers.create_profile("alpha", "Vendor", "alpha")
    (drivers.base / "alpha" / "image.conf").write_text("[image]\nname = win11copy\n")

    images.duplicate("win11", "win11copy")

    assert _hooks(images_root / "win11copy") == []
    assert (drivers.base / "alpha" / "image.conf").read_text() == "[image]\nname = win11copy\n"


def test_duplicate_leaves_stale_dispatchers_of_other_images_behind(environment):
    # A dispatcher an older rename left under the previous image name.
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    stale = images_root / "win11" / "win10.driverpostsync"
    stale.write_text((images_root / "win11" / "win11.driverpostsync").read_text())

    images.duplicate("win11", "win11copy")

    assert _hooks(images_root / "win11copy") == []


def test_duplicate_leaves_a_dispatcher_being_published_behind(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    (images_root / "win11" / ".win11.driverpostsync.k2j4x8.tmp").write_text("half written")

    images.duplicate("win11", "win11copy")

    assert sorted(path.name for path in (images_root / "win11copy").iterdir() if path.name.startswith(".")) == []


def test_duplicate_copies_a_hand_written_hook_like_a_postsync(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    (images_root / "win11" / "win11.driverpostsync").write_text(HAND_WRITTEN_HOOK)

    images.duplicate("win11", "win11copy")

    assert _hooks(images_root / "win11copy") == ["win11copy.driverpostsync"]
    assert (images_root / "win11copy" / "win11copy.driverpostsync").read_text() == HAND_WRITTEN_HOOK
    assert not drivers.base.exists()


# --- delete ---------------------------------------------------------------


def test_delete_unassigns_the_profiles_of_the_deleted_image(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11", "win10")
    _assign(drivers, images, "win11", "alpha", "beta")
    _assign(drivers, images, "win10", "gamma")
    (drivers.base / "alpha" / "network.inf").write_text("driver")

    images.delete("win11")

    assert "win11" not in images.groups
    assert _assignment(drivers, "alpha") is None
    assert _assignment(drivers, "beta") is None
    assert _assignment(drivers, "gamma") == "win10"
    assert (drivers.base / "alpha" / "network.inf").read_text() == "driver"
    assert drivers.delete_profile("beta") is True


def test_a_new_image_of_a_deleted_name_inherits_no_profiles(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")

    images.delete("win11")
    _image(images_root, "win11")
    images.list()

    assert images.get_image_driver_profiles("win11") == []


def test_delete_of_a_broken_image_unassigns_too(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    (images_root / "win11" / "win11.qcow2.info").unlink()
    images.list()
    assert images.groups["win11"].base is None

    images.delete("win11")

    assert not (images_root / "win11").exists()
    assert _assignment(drivers, "alpha") is None


def test_an_unreadable_profile_does_not_block_deleting_an_image(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    _break_profile(drivers)

    images.delete("win11")

    assert not (images_root / "win11").exists()
    assert _assignment(drivers, "alpha") is None
    assert (drivers.base / "broken" / "match.conf").read_text() == "garbage\n"


def test_delete_without_driver_profiles_does_not_create_the_driver_base(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")

    images.delete("win11")

    assert not drivers.base.exists()


def test_delete_reports_profiles_it_could_not_unassign(environment, monkeypatch):
    images_root, drivers, _ = environment
    images = _images(environment, "win11", "win10")
    _assign(drivers, images, "win11", "alpha", "beta")
    _assign(drivers, images, "win10", "gamma")
    win10_dispatcher = (images_root / "win10" / "win10.driverpostsync").read_text()
    original = WindowsDrivers._write_profile_assignment
    switch = Switch(OSError("read-only file system"))

    def fail_for_beta(driver_manager, profile, image):
        if profile["name"] == "beta":
            switch.check()
        original(driver_manager, profile, image)

    monkeypatch.setattr(WindowsDrivers, "_write_profile_assignment", staticmethod(fail_for_beta))

    with pytest.raises(DriverAssignmentError, match=r"Image win11 was deleted.*Unassign beta\.$"):
        images.delete("win11")

    assert not (images_root / "win11").exists()
    assert "win11" not in images.groups
    assert _assignment(drivers, "alpha") is None
    assert _assignment(drivers, "beta") == "win11"
    assert _assignment(drivers, "gamma") == "win10"
    assert (images_root / "win10" / "win10.driverpostsync").read_text() == win10_dispatcher

    switch.on = False
    images.unassign_driver_profile("beta")

    assert _assignment(drivers, "beta") is None
    assert (images_root / "win10" / "win10.driverpostsync").read_text() == win10_dispatcher


def test_delete_says_what_is_left_if_no_assignment_was_removed(environment, monkeypatch):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha")
    mutation = LinboDriverManager._mutation
    switch = Switch(OSError("lock not available"))

    def fail(self):
        switch.check()
        return mutation(self)

    monkeypatch.setattr(LinboDriverManager, "_mutation", fail)

    with pytest.raises(
        DriverAssignmentError,
        match=r"lock not available\)\. Unassign every driver profile still assigned to win11\.$",
    ):
        images.delete("win11")

    assert "win11" not in images.groups
    switch.on = False
    assert images.get_driver_profile_image("alpha") == "win11"
    images.unassign_driver_profile("alpha")
    assert _assignment(drivers, "alpha") is None


def test_delete_reports_a_profile_whose_assignment_cannot_be_read(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    _assign(drivers, images, "win11", "alpha", "beta")
    (drivers.base / "beta" / "image.conf").write_text("garbage\n")

    with pytest.raises(
        DriverAssignmentError,
        match=r"image\.conf of driver profiles beta cannot be read and may still name it",
    ):
        images.delete("win11")

    assert not (images_root / "win11").exists()
    assert "win11" not in images.groups
    assert _assignment(drivers, "alpha") is None

    # What the message asks for.
    (drivers.base / "beta" / "image.conf").unlink()
    _image(images_root, "win11")
    images.list()
    assert images.get_image_driver_profiles("win11") == []


def test_deleting_the_differential_image_keeps_the_assignments(environment):
    images_root, drivers, _ = environment
    _image(images_root, "win11")
    _diff(images_root, "win11")
    images = _images(environment)
    _assign(drivers, images, "win11", "alpha")
    assert images.groups["win11"].diff_image is not None

    images.delete("win11", diff=True)

    assert not (images_root / "win11" / "win11.qdiff").exists()
    assert (images_root / "win11" / "win11.qcow2").exists()
    assert _assignment(drivers, "alpha") == "win11"
    assert _hooks(images_root / "win11") == ["win11.driverpostsync"]


def test_deleting_a_backup_keeps_the_assignments(environment):
    images_root, drivers, _ = environment
    images = _images(environment, "win11")
    backup = images_root / "win11" / "backups" / "202601010000"
    backup.mkdir(parents=True)
    (backup / "win11.qcow2").touch()
    images.list()
    _assign(drivers, images, "win11", "alpha")
    date = timestamp2date("202601010000")
    assert date in images.groups["win11"].backups

    images.delete("win11", date=date)

    assert not backup.exists()
    assert _assignment(drivers, "alpha") == "win11"
    assert _hooks(images_root / "win11") == ["win11.driverpostsync"]
