"""Publish the dashcam archiver's status file to MQTT.

`run/xpeng-archive.sh` writes /var/lib/xpeng/status.json at every phase of a run
(scanned, copying, verified, done, error). This module watches that file and
pushes it to the same broker the OBD bridge uses, so Home Assistant can show
"what the archiver is doing" without shelling into the Pi.

The file is the single source of truth: if the archiver never ran, there is no
file and nothing is published beyond availability.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

_LOGGER = logging.getLogger("xpeng_obd.archiver")

DEVICE: dict[str, Any] = {
    "identifiers": ["xpeng_archiver_pi"],
    "name": "XPENG archiver (car Pi)",
    "manufacturer": "XPENG",
    "model": "XPENGUSB archiver",
    "sw_version": "obd-mqtt 0.2",
}

# suffix, display name, unit, device class, state class, precision, icon
SENSORS: tuple[tuple[str, str, str | None, str | None, str | None, int, str], ...] = (
    ("state", "Archiver state", None, None, None, 0, "mdi:harddisk"),
    ("last_run", "Last archive run", None, "timestamp", None, 0, "mdi:clock-outline"),
    ("pending", "Clips waiting", None, None, "measurement", 0, "mdi:tray-arrow-up"),
    ("drive_clips", "Clips on the car drive", None, None, "measurement", 0, "mdi:sd"),
    ("drive_free_mb", "Drive free space", "MB", None, "measurement", 0, "mdi:sd"),
    ("index", "Clips in archive index", None, None, "measurement", 0, "mdi:database"),
    ("verified_last", "Clips archived last run", None, None, "measurement", 0, "mdi:check-circle-outline"),
    ("deleted_last", "Clips deleted last run", None, None, "measurement", 0, "mdi:delete-outline"),
    ("failed_last", "Clips failed last run", None, None, "measurement", 0, "mdi:alert-circle-outline"),
)

# A connectivity entity, so a dashboard can show "connected / not connected"
# with the plug icon HA uses for that device class. It rides the bridge's own
# availability topic: offline means the Pi (or this publisher) is gone.
BINARY_SENSOR: dict[str, Any] = {
    "name": "Archiver online",
    "uniq_id": "xpeng_archiver_online",
    "obj_id": "xpeng_archiver_online",
    "stat_t": "xpeng/bridge/available",
    "pl_on": "online",
    "pl_off": "offline",
    "dev_cla": "connectivity",
    "ic": "mdi:car-connected",
    "dev": DEVICE,
}

# status.json key -> sensor suffix
FIELD: dict[str, str] = {
    "state": "state",
    "ts": "last_run",
    "pending": "pending",
    "drive_clips": "drive_clips",
    "drive_free_mb": "drive_free_mb",
    "index": "index",
    "verified": "verified_last",
    "deleted": "deleted_last",
    "failed": "failed_last",
}


class ArchiverBridge:
    """Watch the archiver status file and mirror it to MQTT."""

    def __init__(
        self,
        *,
        publish: Any,
        topic: str,
        discovery_prefix: str,
        path: str = "/var/lib/xpeng/status.json",
        available_topic: str = "xpeng/bridge/available",
        heartbeat: int = 300,
        poll: int = 20,
    ) -> None:
        self._publish = publish
        self._topic = topic
        self._discovery_prefix = discovery_prefix
        self._path = path
        self._available_topic = available_topic
        self._heartbeat = heartbeat
        self._poll = poll
        self._last_mtime: float | None = None
        self._last_sent = 0.0

    def publish_discovery(self) -> None:
        self._publish(
            f"{self._discovery_prefix}/binary_sensor/xpeng_archiver_online/config",
            BINARY_SENSOR,
        )
        for suffix, name, unit, device_class, state_class, precision, icon in SENSORS:
            config: dict[str, Any] = {
                "name": name,
                "uniq_id": f"xpeng_archiver_{suffix}",
                "stat_t": f"{self._topic}/{suffix}",
                "avty_t": self._available_topic,
                "dev": DEVICE,
            }
            if unit:
                config["unit_of_meas"] = unit
            if device_class:
                config["dev_cla"] = device_class
            if state_class:
                config["stat_cla"] = state_class
            if precision:
                config["sug_dsp_prc"] = precision
            config["ic"] = icon
            self._publish(
                f"{self._discovery_prefix}/sensor/xpeng_archiver_{suffix}/config", config
            )
        _LOGGER.info(
            "published discovery for %d archiver entities + 1 connectivity sensor",
            len(SENSORS),
        )

    def _read(self) -> dict[str, Any] | None:
        try:
            with open(self._path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            _LOGGER.warning("cannot read %s: %s", self._path, exc)
            return None

    def publish_once(self, data: dict[str, Any]) -> None:
        for key, suffix in FIELD.items():
            value = data.get(key)
            if value is None:
                continue
            if suffix == "last_run":
                try:
                    value = datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()
                except (TypeError, ValueError, OSError):
                    continue
            self._publish(f"{self._topic}/{suffix}", value)
        self._publish(f"{self._topic}/status", data)

    async def run(self, stop: asyncio.Event) -> None:
        self.publish_discovery()
        while not stop.is_set():
            data = self._read()
            if data is not None:
                try:
                    mtime = os.stat(self._path).st_mtime
                except OSError:
                    mtime = None
                changed = mtime != self._last_mtime
                stale = time.monotonic() - self._last_sent > self._heartbeat
                if changed or stale:
                    self.publish_once(data)
                    self._last_mtime = mtime
                    self._last_sent = time.monotonic()
                    _LOGGER.debug("archiver status: %s", data.get("state"))
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._poll)
            except asyncio.TimeoutError:
                pass
