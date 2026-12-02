"""
LINBO driver status: what linbo_driverpostsync reported for each client and
image.

After every sync of an image with driver profiles, a client uploads one line,
and the server keeps the latest line per image in
/var/log/linuxmuster/linbo/<hostname>_drivers.status:

    202612021430 drivers: win11 format=1 result=staged profiles=lenovo-21l4 inf=12 install=task rc=0

The client writes these lines, so each one is parsed strictly; a line that
does not fit is skipped. Fields added by a later client release are ignored.

An entry is current if no later sync of the same image is recorded in
<hostname>_image.status: such a sync ran without the driver hook, e.g. on an
older LINBO, so the entry no longer describes what is on the client. Syncs of
other images are not taken into account, as they may target another
partition.
"""

from __future__ import annotations

import logging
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

_TIMESTAMP = re.compile(r"^\d{12}$")
_COUNT = re.compile(r"^\d{1,9}$")


def _count(value):
    if value is None or not _COUNT.fullmatch(value):
        raise ValueError(f"not a count: {value!r}")
    return int(value)


def parse_driver_status_line(line: str) -> dict[str, Any] | None:
    """Parse one line of a <hostname>_drivers.status file.

    Return ``None`` for a line that is not a valid status line.
    """

    fields = line.split()
    if (
        len(fields) < 3
        or not _TIMESTAMP.fullmatch(fields[0])
        or fields[1] != "drivers:"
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

    try:
        image = _validated_driver_image(fields[2])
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
        "timestamp": fields[0],
    }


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

    def _log_files(self) -> dict[str, list[Path]]:
        """Index the status files of the log directory by lower-case name.

        rsync-pre-download.sh names them after the client's reverse DNS
        name, not after devices.csv, and DNS is case insensitive: as in
        last_sync() of config.py, every case variant of a name is read.
        """

        index = {}
        try:
            paths = list(self.status_dir.iterdir())
        except OSError as error:
            logger.warning("Could not list %s: %s", self.status_dir, error)
            return index
        for path in paths:
            name = path.name.lower()
            if name.endswith(("_drivers.status", "_image.status")) and path.is_file():
                index.setdefault(name, []).append(path)
        return index

    def _read_entries(self, path: Path) -> list[dict[str, Any]]:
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
            entry = parse_driver_status_line(line)
            if entry is not None:
                entries[entry["image"]] = entry
        return [entries[image] for image in sorted(entries)]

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

        file_hostname = client_file_hostname(self.school, hostname).lower()
        latest = {}
        for path in sorted(log_files.get(f"{file_hostname}_drivers.status", [])):
            for entry in self._read_entries(path):
                known = latest.get(entry["image"])
                if known is None or entry["timestamp"] > known["timestamp"]:
                    latest[entry["image"]] = entry
        if not latest:
            return []

        entries = [latest[image] for image in sorted(latest)]
        last_applied = self._last_applied(
            log_files.get(f"{file_hostname}_image.status", [])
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
            }
            for entry in entries
        ]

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
        return self._read_client(client, self._log_files())
