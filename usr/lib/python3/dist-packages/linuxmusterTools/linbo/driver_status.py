"""
LINBO driver status: what linbo_driverpostsync reported for each client and
image.

After every sync of an image with driver profiles, a client uploads one line,
and the server keeps the latest line per image in
/var/log/linuxmuster/linbo/<hostname>_drivers.status:

    202612021430 drivers: win11 format=1 result=staged profiles=lenovo-21l4 inf=12 install=task rc=0 token=0f3a9c1e5b7d2468

Windows installs the staged drivers at its next start. Before the next sync
of the partition removes them, linbo_driverresult reports how that ended,
for the staging with the same token, in <hostname>_drivers-install.status:

    202612031015 install: win11 format=1 token=0f3a9c1e5b7d2468 result=installed rc=0

The client writes these lines, so each one is parsed strictly; a line that
does not fit is skipped. Extra key=value fields, as a later client release
may add, are ignored, but a field without "=" or a repeated key makes the
whole line invalid.

An entry is current if no later sync of the same image is recorded in
<hostname>_image.status: such a sync ran without the driver hook, e.g. on an
older LINBO, so the entry no longer describes what is on the client. Syncs of
other images are not taken into account, as they may target another
partition.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from ..common.checks import NameChecker
from ..common.timestamps import linbo_timestamp_to_epoch
from ..devices import Devices
from .boot_logs import _get_image_status_entries
from .drivers import _validated_driver_image, _validated_profile_name
from .hardware_inventory import DEFAULT_SCHOOL, client_file_hostname


__all__ = [
    "LinboDriverStatusManager",
    "parse_driver_install_line",
    "parse_driver_status_line",
]


logger = logging.getLogger(__name__)
name_checker = NameChecker()

DEFAULT_STATUS_DIR = Path("/var/log/linuxmuster/linbo")
MAX_STATUS_BYTES = 64 * 1024
STATUS_FORMAT = "1"
# What a run of linbo_driverpostsync ended with.
RESULTS = frozenset(
    {"staged", "no-match", "no-inf", "failed", "cleanup", "not-windows"}
)
# What will install staged drivers on the next Windows start.
INSTALL_METHODS = frozenset({"task", "runonce", "none"})
# How the installation of staged drivers ended in Windows.
WINDOWS_RESULTS = frozenset({"installed", "no-change", "failed", "not-run"})

_TIMESTAMP = re.compile(r"^\d{12}$")
_COUNT = re.compile(r"^\d{1,9}$")
_TOKEN = re.compile(r"^[0-9a-f]{1,32}$")
# A cmd.exe %ERRORLEVEL%, negative for NTSTATUS-like codes.
_EXIT_CODE = re.compile(r"^-?\d{1,10}$")
# The files of one client in the log directory, after its file hostname.
_STATUS_SUFFIXES = ("_drivers.status", "_drivers-install.status", "_image.status")


def _count(value):
    if value is None or not _COUNT.fullmatch(value):
        raise ValueError(f"not a count: {value!r}")
    return int(value)


def _token(value):
    """Return a staging token, None for "-" (nothing was staged)."""

    if value == "-":
        return None
    if value is None or not _TOKEN.fullmatch(value):
        raise ValueError(f"not a token: {value!r}")
    return value


def _split_line(line, keyword):
    """Return timestamp, image and key=value fields of a status line, or
    None if it is not a <keyword> line in the known format."""

    fields = line.split()
    if (
        len(fields) < 3
        or not _TIMESTAMP.fullmatch(fields[0])
        or fields[1] != f"{keyword}:"
    ):
        return None

    values = {}
    for field in fields[3:]:
        key, separator, value = field.partition("=")
        if not separator or key in values:
            return None
        values[key] = value
    if values.get("format") != STATUS_FORMAT:
        return None
    return fields[0], fields[2], values


def parse_driver_status_line(line: str) -> dict[str, Any] | None:
    """Parse one line of a <hostname>_drivers.status file.

    Return ``None`` for a line that is not a valid status line.
    """

    split = _split_line(line, "drivers")
    if split is None:
        return None
    timestamp, image, values = split

    try:
        image = _validated_driver_image(image)
        result = values.get("result")
        if result not in RESULTS:
            raise ValueError(f"unknown result: {result!r}")
        install = values.get("install", "-")
        if install != "-" and install not in INSTALL_METHODS:
            raise ValueError(f"unknown install method: {install!r}")
        profiles_field = values.get("profiles", "-")
        profiles = (
            []
            if profiles_field == "-"
            else [_validated_profile_name(name) for name in profiles_field.split(",")]
        )
        inf_count = _count(values.get("inf", "0"))
        rc = _count(values.get("rc"))
        # Lines of LINBO before the Windows result have no token.
        token = _token(values.get("token", "-"))
    except ValueError as error:
        logger.debug("Ignoring LINBO driver status line: %s", error)
        return None

    return {
        "image": image,
        "result": result,
        "profiles": profiles,
        "infCount": inf_count,
        "install": None if install == "-" else install,
        "rc": rc,
        "token": token,
        "timestamp": timestamp,
    }


def parse_driver_install_line(line: str) -> dict[str, Any] | None:
    """Parse one line of a <hostname>_drivers-install.status file.

    Return ``None`` for a line that is not a valid install line.
    """

    split = _split_line(line, "install")
    if split is None:
        return None
    timestamp, image, values = split

    try:
        image = _validated_driver_image(image)
        token = _token(values.get("token"))
        if token is None:
            raise ValueError("no token")
        result = values.get("result")
        if result not in WINDOWS_RESULTS:
            raise ValueError(f"unknown result: {result!r}")
        rc = values.get("rc")
        if rc != "-" and (rc is None or not _EXIT_CODE.fullmatch(rc)):
            raise ValueError(f"not an exit code: {rc!r}")
    except ValueError as error:
        logger.debug("Ignoring LINBO driver install line: %s", error)
        return None

    return {
        "image": image,
        "result": result,
        "rc": None if rc == "-" else int(rc),
        "token": token,
        "timestamp": timestamp,
    }


def _client_file_names(school, hostname):
    """Return the lower-case names of a client's driver status, install
    status and image status files."""

    prefix = client_file_hostname(school, hostname).lower()
    return tuple(f"{prefix}{suffix}" for suffix in _STATUS_SUFFIXES)


def _synced_at(timestamp):
    """Return a client timestamp as ISO 8601 UTC, or None."""

    try:
        epoch = linbo_timestamp_to_epoch(timestamp)
    except (OverflowError, ValueError):
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


class LinboDriverStatusManager:
    """List and read the school-scoped LINBO driver status of clients."""

    def __init__(
        self,
        school: str = DEFAULT_SCHOOL,
        status_dir: str | Path = DEFAULT_STATUS_DIR,
    ) -> None:
        if not name_checker.check_group_name(school):
            raise ValueError(f"Invalid school name: {school}")

        self.school = school
        self.status_dir = Path(status_dir)
        self.devices = Devices(school=school)

    def _log_files(self, names=None) -> dict[str, list[Path]]:
        """Index the status files of the log directory by lower-case name.

        rsync-pre-download.sh names them after the client's reverse DNS
        name, not after devices.csv, and DNS is case insensitive: as in
        last_sync() of config.py, every case variant of a name is read.
        That takes one listing of the directory; with ``names``, a set of
        lower-case file names, only those files are checked further.
        """

        index = {}
        try:
            with os.scandir(self.status_dir) as entries:
                for entry in entries:
                    name = entry.name.lower()
                    if names is None:
                        wanted = name.endswith(_STATUS_SUFFIXES)
                    else:
                        wanted = name in names
                    if wanted and entry.is_file():
                        index.setdefault(name, []).append(Path(entry.path))
        except OSError as error:
            logger.warning("Could not list %s: %s", self.status_dir, error)
        return index

    def _read_entries(self, path: Path, parse=parse_driver_status_line) -> list[dict[str, Any]]:
        """Return the valid entries of one status file, one per image."""

        try:
            if path.stat().st_size > MAX_STATUS_BYTES:
                logger.warning("Ignoring oversized LINBO driver status %s", path.name)
                return []
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            logger.warning("Could not read LINBO driver status %s: %s", path.name, error)
            return []

        entries = {}
        for line in text.splitlines():
            entry = parse(line)
            if entry is not None:
                entries[entry["image"]] = entry
        return [entries[image] for image in sorted(entries)]

    def _latest(self, paths: list[Path], parse) -> dict[str, dict[str, Any]]:
        """Return the latest entry per image of all case variants of a file."""

        latest = {}
        for path in sorted(paths):
            for entry in self._read_entries(path, parse):
                known = latest.get(entry["image"])
                if known is None or entry["timestamp"] > known["timestamp"]:
                    latest[entry["image"]] = entry
        return latest

    @staticmethod
    def _last_applied(paths: list[Path]) -> dict[str, str]:
        """Map each image to the client timestamp of its last sync.

        LINBO logs the image file it restored: <image>.qcow2, or
        <image>.qdiff for a differential image.
        """

        applied = {}
        for path in paths:
            for entry in _get_image_status_entries(str(path)):
                image, _, extension = entry["image"].rpartition(".")
                if entry["action"] != "applied" or extension not in ("qcow2", "qdiff"):
                    continue
                if entry["timestamp"] > applied.get(image, ""):
                    applied[image] = entry["timestamp"]
        return applied

    def _read_client(
        self,
        client: Mapping[str, Any],
        log_files: Mapping[str, list[Path]],
    ) -> list[dict[str, Any]]:
        hostname = client.get("hostname")
        if not isinstance(hostname, str) or not name_checker.check_host_name(hostname):
            logger.warning("Ignoring LINBO client without a valid hostname")
            return []

        status, install_status, image_status = _client_file_names(
            self.school, hostname
        )
        latest = self._latest(
            log_files.get(status, []),
            parse_driver_status_line,
        )
        if not latest:
            return []

        entries = [latest[image] for image in sorted(latest)]
        last_applied = self._last_applied(log_files.get(image_status, []))
        installs = self._latest(
            log_files.get(install_status, []),
            parse_driver_install_line,
        )
        return [
            {
                "hostname": hostname,
                "school": self.school,
                "room": client.get("room"),
                "group": client.get("group"),
                **entry,
                "syncedAt": _synced_at(entry["timestamp"]),
                "current": (
                    None if entry["image"] not in last_applied
                    else last_applied[entry["image"]] <= entry["timestamp"]
                ),
                "windows": self._windows(installs.get(entry["image"]), entry),
            }
            for entry in entries
        ]

    @staticmethod
    def _windows(install, entry):
        """Return how the last installation of the image's drivers ended in
        Windows, or None if no client run reported it yet.

        LINBO reads it at the start of the next sync, which then stages the
        drivers again: it usually belongs to the staging before the one
        in the entry, "sameStaging" tells.
        """

        if install is None:
            return None
        return {
            "result": install["result"],
            "rc": install["rc"],
            "token": install["token"],
            "timestamp": install["timestamp"],
            "reportedAt": _synced_at(install["timestamp"]),
            "sameStaging": install["token"] == entry["token"],
        }

    def list(self) -> list[dict[str, Any]]:
        """Return the driver status entries of the school's clients."""

        log_files = self._log_files()
        entries = []
        for client in self.devices.get_clients():
            entries.extend(self._read_client(client, log_files))
        return entries

    def get(self, hostname: str) -> list[dict[str, Any]] | None:
        """Return one configured client's entries, or ``None`` if the client
        is not configured. A client without a status has no entries."""

        if not name_checker.check_host_name(hostname):
            raise ValueError(f"Invalid hostname: {hostname}")

        client = self.devices.get_client(hostname)
        if client is None:
            return None
        # File names are compared in lower case, so the name as given does.
        names = set(_client_file_names(self.school, hostname))
        return self._read_client(client, self._log_files(names))
