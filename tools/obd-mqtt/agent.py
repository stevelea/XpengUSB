#!/usr/bin/env python3
"""XPENG OBD-II -> MQTT bridge for the car-side Raspberry Pi.

The car Pi already rides in the car (it is the dashcam archiver), so it can hold
the BLE link to the Veepeak OBD adapter while the car is away from home and
publish to Home Assistant over the tailnet. That is the gap the HA-side
integration cannot cover: its Bluetooth proxy is at home, the adapter is not.

Ported from custom_components/ha_odb: the PID table, ELM327 transport and UDS
decoding are unchanged; only the connection (plain bleak instead of HA's
Bluetooth stack) and the sink (MQTT discovery instead of HA entities) differ.

Usage:
    agent.py --config /etc/xpeng-obd.conf [--once] [--verbose]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Iterator

import paho.mqtt.client as mqtt

from xpeng_obd.const import SLOW_COMMAND_TIMEOUT
from xpeng_obd.elm import Elm327, ElmDisconnected, ElmError, ElmNotFound
from xpeng_obd.archiver import ArchiverBridge
from xpeng_obd.model import COMMANDS_BY_KEY, PIDS_BY_KEY, OdbCommand, OdbPid

_LOGGER = logging.getLogger("xpeng_obd")

# 221122/221123 carry fixed-size slot arrays: 224 cell slots (150 real) and 35
# module slots. Publishing one entity per slot triples the entity count for
# values the battery card does not need, so they are off by default and the
# aggregates below are published instead.
CELL_COMMAND = "704:221122"
MODULE_COMMAND = "704:221123"
CELL_MIN_V = 1.0
CELL_MAX_V = 5.0
MODULE_MIN_C = -20.0
MODULE_MAX_C = 90.0
MAX_CONSECUTIVE_FAILURES = 4

PACK_USABLE_KWH = 87.5

# Derived keys and the only derived sensors this agent recreates. The capacity
# window sensors need the HA integration's CapacityTracker; they are not here.
DERIVED_ENTITY: dict[str, tuple[str, str | None, str | None, str, int]] = {
    "derived:cell_min": ("Cell voltage min", "V", "voltage", "measurement", 3),
    "derived:cell_max": ("Cell voltage max", "V", "voltage", "measurement", 3),
    "derived:cell_delta": ("Cell voltage delta", "mV", "voltage", "measurement", 0),
    "derived:cell_avg": ("Cell voltage average", "V", "voltage", "measurement", 3),
    "derived:cell_min_number": ("Lowest cell number", None, None, "measurement", 0),
    "derived:cell_max_number": ("Highest cell number", None, None, "measurement", 0),
    "derived:module_min": ("Module temperature min", "C", "temperature", "measurement", 1),
    "derived:module_max": ("Module temperature max", "C", "temperature", "measurement", 1),
    "derived:soc_best": ("State of charge (VCU preferred)", "%", None, "measurement", 1),
    "derived:soh_energy": ("SOH from BMS usable energy", "%", None, "measurement", 1),
    "derived:soc_from_capacity": ("SoC from capacity counters", "%", None, "measurement", 1),
}


# ── configuration ────────────────────────────────────────────────────────
@dataclass
class Config:
    """Runtime settings; defaults are safe for this deployment."""

    adapter: str = "AA:BB:CC:DD:EE:FF"
    mqtt_host: str = "192.0.2.30"
    mqtt_port: int = 1883
    mqtt_user: str = ""
    mqtt_pass: str = ""
    mqtt_client_id: str = "xpeng-obd-pi"
    topic_prefix: str = "xpeng/obd"
    discovery_prefix: str = "homeassistant"
    fast_interval: int = 30
    slow_interval: int = 300
    retry_interval: int = 120
    scan_timeout: int = 20
    include_cell_pids: bool = False
    # The Veepeak takes one BLE link at a time, and at home the ha_odb
    # integration reaches it through the Bluetooth proxy instead. Stepping
    # aside at home keeps the two from fighting over the adapter.
    only_away: bool = True
    home_ssid: str = "home-network"
    # The archiver writes this file at every phase of a run; see
    # run/xpeng-archive.sh. Published on its own topic prefix and HA device.
    # One topic for "the Pi itself is alive". MQTT allows exactly one will per
    # connection, so this must be the will target: a topic that is only ever
    # published "online" at connect and "offline" by the broker when the Pi
    # vanishes. Per-service topics (OBD link, car asleep) are explicit states.
    bridge_topic: str = "xpeng/bridge/available"
    archive_status_file: str = "/var/lib/xpeng/status.json"
    archive_topic_prefix: str = "xpeng/archiver"
    log_level: str = "INFO"

    @classmethod
    def load(cls, path: str) -> "Config":
        """Read KEY=VALUE lines; unknown keys are ignored (shell-file style)."""
        cfg = cls()
        try:
            with open(path, "r", encoding="utf-8") as handle:
                lines = handle.readlines()
        except FileNotFoundError:
            _LOGGER.warning("%s not found - using defaults", path)
            return cfg
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip().upper()
            value = value.strip().strip('"').strip("'")
            field = {
                "OBD_ADAPTER": "adapter",
                "MQTT_HOST": "mqtt_host",
                "MQTT_USER": "mqtt_user",
                "MQTT_PASS": "mqtt_pass",
                "MQTT_CLIENT_ID": "mqtt_client_id",
                "TOPIC_PREFIX": "topic_prefix",
                "BRIDGE_TOPIC": "bridge_topic",
                "ARCHIVE_STATUS_FILE": "archive_status_file",
                "ARCHIVE_TOPIC_PREFIX": "archive_topic_prefix",
                "DISCOVERY_PREFIX": "discovery_prefix",
                "LOG_LEVEL": "log_level",
            }.get(key)
            if field:
                setattr(cfg, field, value)
                continue
            intfield = {
                "MQTT_PORT": "mqtt_port",
                "FAST_INTERVAL": "fast_interval",
                "SLOW_INTERVAL": "slow_interval",
                "RETRY_INTERVAL": "retry_interval",
                "SCAN_TIMEOUT": "scan_timeout",
            }.get(key)
            if intfield:
                setattr(cfg, intfield, int(value))
                continue
            if key == "INCLUDE_CELL_PIDS":
                cfg.include_cell_pids = value.lower() in ("1", "true", "yes", "on")
                continue
            if key == "OBD_ONLY_AWAY":
                cfg.only_away = value.lower() in ("1", "true", "yes", "on")
                continue
            if key == "HOME_SSID":
                cfg.home_ssid = value
        return cfg


# ── entities ─────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Entity:
    """One MQTT sensor."""

    slug: str
    name: str
    unit: str | None
    device_class: str | None
    state_class: str
    precision: int
    key: str = ""
    pid: OdbPid | None = None

    def state_topic(self, prefix: str) -> str:
        """Full state topic for this entity."""
        return f"{prefix}/s/{self.slug}"

    @property
    def legacy_slug(self) -> str:
        """Slug this entity used while topics were keyed by PID (pre-0.2)."""
        return _slug(self.key)


def _slug(key: str) -> str:
    out = []
    for char in key.lower():
        out.append(char if char.isalnum() else "_")
    return "".join(out).strip("_").replace("__", "_")


def _entities(cfg: Config) -> Iterator[Entity]:
    """Every entity this agent publishes, in discovery order."""
    for pid in PIDS_BY_KEY.values():
        if not pid.enabled:
            continue
        if not cfg.include_cell_pids and pid.command_key in (CELL_COMMAND, MODULE_COMMAND):
            continue
        yield Entity(
            slug=_slug(pid.name),
            key=pid.key,
            name=pid.name,
            unit=pid.unit,
            device_class=pid.device_class,
            state_class=pid.state_class,
            precision=pid.precision,
            pid=pid,
        )
    for key, (name, unit, device_class, state_class, precision) in DERIVED_ENTITY.items():
        yield Entity(
            slug=_slug(name),
            key=key,
            name=name,
            unit=unit,
            device_class=device_class,
            state_class=state_class,
            precision=precision,
        )


# ── the bridge ───────────────────────────────────────────────────────────
class Agent:
    """BLE polling loop plus MQTT publishing."""

    def __init__(self, cfg: Config, once: bool = False) -> None:
        self.cfg = cfg
        self.once = once
        self.elm = Elm327(cfg.adapter, scan_timeout=float(cfg.scan_timeout))
        self.mqtt = mqtt.Client(client_id=cfg.mqtt_client_id)
        if cfg.mqtt_user:
            self.mqtt.username_pw_set(cfg.mqtt_user, cfg.mqtt_pass or None)
        self.mqtt.will_set(cfg.bridge_topic, "offline", qos=1, retain=True)
        self.mqtt.on_connect = self._on_connect
        self._mqtt_rc: int | None = None
        self._next_slow = 0.0
        self._stop = asyncio.Event()
        self._last_status: dict[str, Any] = {}
        self._entities = list(_entities(cfg))
        self._archiver = ArchiverBridge(
            publish=self.publish,
            topic=cfg.archive_topic_prefix,
            discovery_prefix=cfg.discovery_prefix,
            path=cfg.archive_status_file,
            available_topic=cfg.bridge_topic,
        )

    def _topic(self, suffix: str) -> str:
        return f"{self.cfg.topic_prefix}/{suffix}"

    @staticmethod
    def current_ssid() -> str:
        """SSID the Pi is on, or '' when it is not on Wi-Fi.

        nmcli first (the board is NetworkManager-managed, profile name == SSID),
        then iwgetid, then empty. A missing tool must not kill the agent.
        """
        for argv, parse in (
            (["nmcli", "-t", "-f", "IN-USE,SSID", "dev", "wifi"], "nmcli"),
            (["iwgetid", "-r"], "plain"),
        ):
            try:
                out = subprocess.run(argv, capture_output=True, text=True, timeout=5)
            except Exception:  # noqa: BLE001
                continue
            if out.returncode != 0:
                continue
            for line in out.stdout.splitlines():
                if parse == "nmcli":
                    active, _, ssid = line.partition(":")
                    if active.strip() == "*" and ssid.strip():
                        return ssid.strip()
                elif line.strip():
                    return line.strip()
        return ""

    # ── MQTT ────────────────────────────────────────────────────────────
    def _on_connect(self, _client: mqtt.Client, _userdata: Any, _flags: Any, rc: int) -> None:
        self._mqtt_rc = rc
        if rc:
            _LOGGER.error(
                "MQTT connection refused: rc=%d %s", rc, mqtt.connack_string(rc)
            )
        else:
            _LOGGER.info("MQTT connected to %s:%d", self.cfg.mqtt_host, self.cfg.mqtt_port)
            self.publish(self.cfg.bridge_topic, "online", qos=1)

    def connect_mqtt(self, wait: float = 10.0) -> None:
        """Connect and wait for the CONNACK: rc=5 (not authorised) is silent otherwise."""
        self.mqtt.connect(self.cfg.mqtt_host, self.cfg.mqtt_port, keepalive=60)
        self.mqtt.loop_start()
        deadline = time.monotonic() + wait
        while self._mqtt_rc is None and time.monotonic() < deadline:
            time.sleep(0.1)
        if self._mqtt_rc is None:
            raise SystemExit(
                f"MQTT broker {self.cfg.mqtt_host}:{self.cfg.mqtt_port} did not answer CONNACK"
            )
        if self._mqtt_rc != 0:
            raise SystemExit(
                f"MQTT refused (rc={self._mqtt_rc} {mqtt.connack_string(self._mqtt_rc)}); "
                "set MQTT_USER/MQTT_PASS in the config"
            )

    def publish(self, topic: str, payload: Any, *, retain: bool = True, qos: int = 0) -> None:
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, separators=(",", ":"))
        info = self.mqtt.publish(topic, str(payload), qos=qos, retain=retain)
        if info.rc:
            _LOGGER.warning("publish to %s failed rc=%d", topic, info.rc)

    def publish_discovery(self) -> None:
        device = {
            "identifiers": ["xpeng_obd_pi"],
            "name": "XPENG OBD (car Pi)",
            "manufacturer": "XPENG",
            "model": "Veepeak OBDCheck BLE / ELM327",
            "sw_version": "obd-mqtt 0.1",
        }
        for entity in self._entities:
            config: dict[str, Any] = {
                "name": entity.name,
                "uniq_id": f"xpeng_obd_{entity.slug}",
                "stat_t": entity.state_topic(self.cfg.topic_prefix),
                "avty_t": self._topic("available"),
                "dev": device,
                "sug_dsp_prc": entity.precision,
                "stat_cla": entity.state_class,
            }
            if entity.unit:
                config["unit_of_meas"] = entity.unit
            if entity.device_class:
                config["dev_cla"] = entity.device_class
            self.publish(
                f"{self.cfg.discovery_prefix}/sensor/xpeng_obd_{entity.slug}/config", config
            )
            if entity.legacy_slug != entity.slug:
                # Topics used to be keyed by PID ("7e0_220313_0"); clear those
                # retained messages or HA keeps the old entities forever.
                self.publish(
                    f"{self.cfg.discovery_prefix}/sensor/xpeng_obd_{entity.legacy_slug}/config",
                    "",
                )
                self.publish(f"{self.cfg.topic_prefix}/s/{entity.legacy_slug}", "")
        # Connectivity entity: the plug icon flips to a red slash when the Pids
        # stop answering (car asleep, adapter gone) - the agent publishes
        # "offline" on that availability topic itself.
        self.publish(
            f"{self.cfg.discovery_prefix}/binary_sensor/xpeng_obd_link/config",
            {
                "name": "OBD link",
                "uniq_id": "xpeng_obd_link",
                "obj_id": "xpeng_obd_link",
                "stat_t": f"{self.cfg.topic_prefix}/available",
                "pl_on": "online",
                "pl_off": "offline",
                "dev_cla": "connectivity",
                "ic": "mdi:bluetooth-connect",
                "dev": device,
            },
        )
        _LOGGER.info("published discovery for %d entities", len(self._entities))

    def online(self) -> None:
        self.publish(self._topic("available"), "online", qos=1)

    def offline(self) -> None:
        self.publish(self._topic("available"), "offline", qos=1)

    # ── polling ─────────────────────────────────────────────────────────
    async def cycle(self) -> dict[str, Any]:
        """One poll cycle; returns the status record it published."""
        if not self.elm.connected:
            await self.elm.async_connect()
            _LOGGER.info("connected to %s via %s", self.cfg.adapter, self.elm.info.name or "?")
            self.online()

        now = time.monotonic()
        run_slow = now >= self._next_slow
        values: dict[str, float] = {}
        ok = failed = consecutive = 0
        started = time.monotonic()

        for command in COMMANDS_BY_KEY.values():
            if command.slow and not run_slow:
                continue
            try:
                payload = await self.elm.async_read(
                    command.header, command.request, timeout=SLOW_COMMAND_TIMEOUT
                )
            except ElmError as exc:
                failed += 1
                consecutive += 1
                if "not connected" in str(exc).lower():
                    break
                if consecutive >= MAX_CONSECUTIVE_FAILURES:
                    _LOGGER.info("%d commands failed in a row; dropping the link", consecutive)
                    break
                continue
            consecutive = 0
            ok += 1
            self._decode(command, payload, values)

        if run_slow:
            self._next_slow = now + self.cfg.slow_interval

        if ok == 0 and failed:
            # Nothing answered: the car is asleep. Tear the link down so the
            # adapter can advertise again, and let the caller back off.
            self.offline()
            await self.elm.async_disconnect()
            raise ElmDisconnected(f"no PID answered ({failed} requests failed)")

        self._derive_simple(values)

        for key, value in values.items():
            entity = self._by_key.get(key)
            if entity is not None:
                self.publish(entity.state_topic(self.cfg.topic_prefix), round(value, entity.precision))

        status = {
            "online": True,
            "ok": ok,
            "failed": failed,
            "slow_cycle": run_slow,
            "seconds": round(time.monotonic() - started, 2),
            "ts": int(time.time()),
        }
        self.publish(self._topic("status"), status)
        self._last_status = status
        _LOGGER.debug("cycle: %d ok, %d failed in %.1fs", ok, failed, status["seconds"])
        return status

    def publish_offline_status(self, reason: str) -> None:
        """Say why there is no data, keeping the last good cycle for reference.

        Without this the retained status kept claiming "online": true next to an
        availability topic that said "offline" - two answers to the same
        question, and the stale one looked healthier.
        """
        payload: dict[str, Any] = {
            "online": False,
            "reason": " ".join(str(reason).split())[:160],
        }
        if self._last_status:
            payload["last_success"] = self._last_status
        self.publish(self._topic("status"), payload)

    _by_key: dict[str, Entity]

    def _index(self) -> None:
        self._by_key = {e.key: e for e in self._entities}

    def _decode(self, command: OdbCommand, payload: bytes, values: dict[str, float]) -> None:
        for pid in command.pids:
            value = pid.decode(payload)
            if value is None:
                continue
            if command.key == CELL_COMMAND and not (CELL_MIN_V <= value <= CELL_MAX_V):
                continue
            if command.key == MODULE_COMMAND and not (MODULE_MIN_C <= value <= MODULE_MAX_C):
                continue
            values[pid.key] = value
        if command.key == CELL_COMMAND:
            cells = [
                (index + 1, byte * 2 / 100)
                for index, byte in enumerate(payload)
                if CELL_MIN_V <= byte * 2 / 100 <= CELL_MAX_V
            ]
            if cells:
                low_at, low = min(cells, key=lambda pair: pair[1])
                high_at, high = max(cells, key=lambda pair: pair[1])
                values["derived:cell_min"] = low
                values["derived:cell_max"] = high
                values["derived:cell_delta"] = (high - low) * 1000
                values["derived:cell_avg"] = sum(v for _, v in cells) / len(cells)
                values["derived:cell_min_number"] = low_at
                values["derived:cell_max_number"] = high_at
        elif command.key == MODULE_COMMAND:
            temps = [b - 40 for b in payload if MODULE_MIN_C <= b - 40 <= MODULE_MAX_C]
            if temps:
                values["derived:module_min"] = min(temps)
                values["derived:module_max"] = max(temps)

    def _derive_simple(self, values: dict[str, float]) -> None:
        from xpeng_obd.const import BMS_KEY_FULL_AH, BMS_KEY_REMAIN_AH, BMS_KEY_SOC
        from xpeng_obd.const import BMS_KEY_USABLE_KWH, VCU_KEY_SOC

        soc = values.get(VCU_KEY_SOC, values.get(BMS_KEY_SOC))
        if soc is not None:
            values["derived:soc_best"] = soc
        usable = values.get(BMS_KEY_USABLE_KWH)
        if usable is not None:
            values["derived:soh_energy"] = usable / PACK_USABLE_KWH * 100.0
        full, remain = values.get(BMS_KEY_FULL_AH), values.get(BMS_KEY_REMAIN_AH)
        if full and remain is not None:
            values["derived:soc_from_capacity"] = remain / full * 100.0

    async def run(self) -> None:
        # Python 3.9: an asyncio.Event created in __init__ binds to the loop that
        # exists at that moment (none - asyncio.run has not made one yet), and
        # awaiting it inside the real loop raises "got Future attached to a
        # different loop". Rebinding here, inside the loop, is a no-op on 3.10+
        # where the loop parameter was removed.
        self._stop = asyncio.Event()
        self._index()
        self.connect_mqtt()
        self.publish_discovery()
        archiver_task = asyncio.create_task(self._archiver.run(self._stop))
        try:
            await self._loop()
        finally:
            archiver_task.cancel()

    async def _loop(self) -> None:
        while not self._stop.is_set():
            if self.cfg.only_away and self.current_ssid() == self.cfg.home_ssid:
                # Home: the HA integration owns the adapter. Release it, say so,
                # and look again in a minute.
                if self.elm.connected:
                    self.offline()
                    await self.elm.async_disconnect()
                self.publish(
                    self._topic("status"),
                    {"online": False, "reason": "at home - HA integration owns the adapter"},
                )
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=60)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                await self.cycle()
            except (ElmNotFound, ElmDisconnected) as exc:
                _LOGGER.info("%s", exc)
                self.offline()
                self.publish_offline_status(str(exc))
                delay = self.cfg.retry_interval
            except ElmError as exc:
                _LOGGER.warning("cycle failed: %s", exc)
                self.publish_offline_status(str(exc))
                delay = self.cfg.retry_interval
            else:
                if self.once:
                    return
                delay = max(1.0, float(self.cfg.fast_interval))
            if self.once:
                return
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/xpeng-obd.conf")
    parser.add_argument("--once", action="store_true", help="run a single cycle and exit")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--list-entities", action="store_true")
    args = parser.parse_args()

    cfg = Config.load(args.config)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if args.list_entities:
        for entity in _entities(cfg):
            print(f"{entity.slug:40s} {entity.name}")
        return 0

    agent = Agent(cfg, once=args.once)
    if cfg.include_cell_pids:
        _LOGGER.info("per-cell PID entities enabled (%d entities)", len(agent._entities))

    async def runner() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, agent.stop)
        await agent.run()

    try:
        asyncio.run(runner())
    finally:
        agent.offline()
        agent.mqtt.loop_stop()
        agent.mqtt.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
