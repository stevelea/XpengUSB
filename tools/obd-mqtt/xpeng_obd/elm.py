"""ELM327 transport over Bluetooth LE.

Ported from custom_components/ha_odb (Home Assistant integration) to run
standalone on the car-side Raspberry Pi: the same GATT discovery, init sequence,
ISO-TP reassembly and UDS validation, but connected through the Pi's own
controller with plain bleak instead of Home Assistant's Bluetooth stack.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from .const import (
    COMMAND_TIMEOUT,
    SERVICE_HM10,
    SERVICE_TI,
    SERVICE_VEEPEAK,
    SERVICE_VGATE,
    CONNECT_ATTEMPTS,
    CONNECT_TIMEOUT,
    ECU_CONTEXT,
    INIT_SEQUENCE,
    NOISE,
    NOTIFY_UUID_CANDIDATES,
    PROMPT,
    SETTLE,
    SLOW_COMMAND_TIMEOUT,
    WRITE_UUID_CANDIDATES,
)

_LOGGER = logging.getLogger(__package__)

_HEX = set("0123456789ABCDEF")


class ElmError(Exception):
    """Base class for ELM327 transport errors."""


class ElmNotFound(ElmError):
    """The adapter is not reachable through any scanner or proxy."""


class ElmDisconnected(ElmError):
    """The BLE link dropped."""


class ElmProtocolError(ElmError):
    """The adapter answered, but not with anything usable."""


@dataclass
class ElmInfo:
    """Everything learned about the adapter during connect()."""

    address: str
    name: str = ""
    device_model: str = ""
    source: str = ""
    write_uuid: str = ""
    notify_uuid: str = ""
    write_with_response: bool = False
    gatt: list[dict[str, Any]] = field(default_factory=list)


def _hexify(line: str) -> str | None:
    """Return upper-case hex digits only, or None if the line is not hex."""
    s = "".join(line.split()).upper()
    if not s or len(s) % 2 or not set(s) <= _HEX:
        return None
    return s


def _strip_noise(text: str) -> list[str]:
    """Split an ELM327 response into candidate hex frames."""
    out: list[str] = []
    for raw_line in text.replace("\r", "\n").split("\n"):
        s = "".join(raw_line.split()).upper()
        if not s or s == PROMPT:
            continue
        if any(s.startswith(n) for n in NOISE):
            continue
        out.append(s)
    return out


def parse_uds_response(text: str, rsp_id: str) -> bytes:
    """Reassemble an ISO-TP response from ELM327 output with headers on.

    ELM327 (ATH1) prints one CAN frame per line, each prefixed with the 3-byte
    CAN id, e.g. ``784 10 3A 62 11 22 ...`` -> ``784103A6211...`` after ATS0.
    Continuation frames carry a 0x2X sequence byte.
    """
    frames: list[bytes] = []
    for line in _strip_noise(text):
        # ELM327 with ATH1 prefixes each CAN frame with the 3-byte id, which
        # makes the raw line an odd number of nibbles -- strip it first, then
        # validate. (Validating first rejects every real header-on response.)
        if line.startswith(rsp_id):
            line = line[3:]
        digits = _hexify(line)
        if digits is None:
            continue
        frames.append(bytes.fromhex(digits))

    if not frames:
        raise ElmProtocolError(f"no ISO-TP frame in {text!r}")

    first = frames[0]
    pci = first[0]
    kind = pci >> 4

    if kind == 0:  # single frame
        return first[1 : 1 + pci]
    if kind == 1:  # first frame of a multi-frame message
        total = ((pci & 0x0F) << 8) | first[1]
        data = bytearray(first[2:])
        for nxt in frames[1:]:
            if (nxt[0] >> 4) == 2:
                data.extend(nxt[1:])
        return bytes(data[:total])

    # No PCI: assume the payload was printed raw (some clones with ATCAF0).
    return b"".join(frames)


def decode_uds(payload: bytes, request: str) -> bytes:
    """Validate a UDS 0x22 echo and return the data after it."""
    if not payload:
        raise ElmProtocolError("empty UDS payload")
    if payload[0] == 0x7F:
        nrc = payload[2] if len(payload) > 2 else 0
        raise ElmProtocolError(f"negative response NRC 0x{nrc:02X} ({_nrc_text(nrc)})")
    if payload[0] != 0x62:
        raise ElmProtocolError(f"unexpected service 0x{payload[0]:02X}")
    did = payload[1:3].hex().upper()
    want = request[2:6].upper()
    if did != want:
        raise ElmProtocolError(f"DID mismatch: got {did}, wanted {want}")
    return payload[3:]


def _nrc_text(nrc: int) -> str:
    return {
        0x10: "general reject",
        0x11: "service not supported",
        0x12: "sub-function not supported",
        0x13: "wrong length / invalid format",
        0x22: "conditions not correct (car asleep?)",
        0x31: "request out of range",
        0x33: "security access denied",
        0x78: "response pending",
    }.get(nrc, "unknown")


class Elm327:
    """A single ELM327 adapter connection."""

    def __init__(self, address: str, scan_timeout: float = 20.0) -> None:
        """Initialise the transport for one adapter address."""
        self._device: Any = None
        self.scan_timeout = scan_timeout
        self._address = address.upper()
        self._client: Any = None
        self._write_uuid: str | None = None
        self._notify_uuid: str | None = None
        self._write_response = False
        self._rx = bytearray()
        self._event = asyncio.Event()
        self._lock = asyncio.Lock()
        self._context: str | None = None
        self.info = ElmInfo(address=self._address)

    # ── lifecycle ────────────────────────────────────────────────────────
    @property
    def connected(self) -> bool:
        """Return True while the GATT link is up."""
        return bool(self._client is not None and self._client.is_connected)

    @property
    def address(self) -> str:
        """Adapter address."""
        return self._address

    async def async_connect(self) -> ElmInfo:
        """Find the adapter and open a BLE GATT connection, then initialise ELM327.

        This is the only method that differs from the Home Assistant original:
        there is no bluetooth_proxy here, so the Pi's own controller is used
        directly through bleak.
        """
        # Python 3.9: Event/Lock created in __init__ bind to the loop that exists at
        # construction time (none - asyncio.run makes it later), and awaiting them
        # inside the real loop raises "got Future attached to a different loop".
        # Rebinding here, inside the loop, is a no-op on 3.10+.
        self._event = asyncio.Event()
        self._lock = asyncio.Lock()

        from bleak import BleakClient, BleakScanner  # noqa: PLC0415 - optional at import

        device = self._device
        if device is None:
            device = await BleakScanner.find_device_by_address(
                self._address, timeout=self.scan_timeout
            )
        if device is None:
            raise ElmNotFound(
                f"{self._address} is not advertising to this controller. Either the "
                "adapter is asleep (car off) or BR/EDR is still enabled: BlueZ tries "
                "Classic first and fails with br-connection-profile-unavailable. "
                "Fix with: btmgmt power off; btmgmt bredr off; btmgmt power on"
            )
        self._device = device
        self.info.name = device.name or ""
        self.info.source = "local hci"

        label = device.name or self._address
        last: Exception | None = None
        for attempt in range(CONNECT_ATTEMPTS):
            try:
                client = BleakClient(
                    device,
                    timeout=CONNECT_TIMEOUT,
                    disconnected_callback=self._on_disconnect,
                )
                await client.connect()
                self._client = client
                break
            except Exception as exc:  # noqa: BLE001 - wrap everything bleak raises
                last = exc
                self._client = None
                await asyncio.sleep(1.0 + attempt)
        else:
            raise ElmDisconnected(f"GATT connect to {label} failed: {last}") from last

        self.info.gatt = _dump_gatt(self._client)
        await self._resolve_chars()
        self.info.write_uuid = self._write_uuid or ""
        self.info.notify_uuid = self._notify_uuid or ""
        _LOGGER.debug(
            "%s: connected (write %s notify %s)",
            self._address, self._write_uuid, self._notify_uuid,
        )

        await self._async_init()
        return self.info

    async def async_disconnect(self) -> None:
        """Tear the link down."""
        self._context = None
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001 - best effort
                pass

    def _candidate_pairs(self) -> list[tuple[str, str]]:
        """Ordered (notify_uuid, write_uuid) pairs worth trying.

        UUID *names* cannot be trusted: this Veepeak exposes FFF2 as the write
        character and FFF1 as the notify one, the reverse of the usual
        convention, and it also carries a TI CC254x UART service whose
        characteristics look perfectly writable but go nowhere. So resolve by
        properties, service by service, known UART services first.
        """

        def props(ch: Any) -> set[str]:
            return {p.lower() for p in (ch.properties or [])}

        def pick(service: Any, want: str) -> Any:
            for ch in service.characteristics:
                p = props(ch)
                if want == "notify" and ({"notify", "indicate"} & p):
                    return ch
                if want == "write" and any("write" in x for x in p):
                    return ch
            return None

        services = list(self._client.services)
        pairs: list[tuple[str, str]] = []
        for svc_uuid in (SERVICE_VEEPEAK, SERVICE_VGATE, SERVICE_HM10, SERVICE_TI):
            svc = next((s for s in services if s.uuid.lower() == svc_uuid), None)
            if svc is None:
                continue
            notify, write = pick(svc, "notify"), pick(svc, "write")
            if notify is not None and write is not None:
                pairs.append((notify.uuid, write.uuid))

        # Anything else that has both, in case of an unknown UART service.
        for svc in services:
            notify, write = pick(svc, "notify"), pick(svc, "write")
            if notify is not None and write is not None:
                pair = (notify.uuid, write.uuid)
                if pair not in pairs:
                    pairs.append(pair)
        return pairs

    async def _resolve_chars(self) -> None:
        """Bind the working characteristic pair, verified with a real ATI.

        Trying candidates in order and keeping the first one that actually
        answers is the only reliable rule: a wrong pair fails by silence, not by
        an error, so a wrong guess looks like a dead adapter.
        """
        pairs = self._candidate_pairs()
        if not pairs:
            raise ElmProtocolError(
                f"no writable/notifiable characteristic pair on {self._address}; "
                f"GATT was {self.info.gatt}"
            )

        for index, (notify_uuid, write_uuid) in enumerate(pairs):
            try:
                await self._client.start_notify(notify_uuid, self._on_notify)
            except Exception as exc:  # noqa: BLE001 - bleak error types vary
                _LOGGER.debug("%s: notify %s unavailable: %s", self._address, notify_uuid, exc)
                continue
            self._notify_uuid, self._write_uuid = notify_uuid, write_uuid
            # Two attempts and a generous timeout: through a proxy the first
            # command after connecting often lands while the adapter is still
            # waking up, and a 3 s miss used to reject the only viable pair.
            reply = ""
            for attempt in range(2):
                try:
                    reply = await self.async_command("ATI", timeout=6.0)
                except ElmError:
                    reply = ""
                if "ELM" in reply.upper():
                    break
                await asyncio.sleep(0.3 * (attempt + 1))
            if "ELM" not in reply.upper() and index == len(pairs) - 1:
                # Last candidate: keep it rather than refuse to talk at all.
                # A sleeping car or a slow wake-up must not look like a wrong
                # characteristic, and the init sequence will retry anyway.
                _LOGGER.warning(
                    "%s: pair write %s / notify %s did not answer ATI (%r); "
                    "keeping it as the only option",
                    self._address, write_uuid, notify_uuid, reply[:40],
                )
                return
            if "ELM" in reply.upper():
                _LOGGER.debug(
                    "%s: using write %s notify %s", self._address, write_uuid, notify_uuid
                )
                return
            _LOGGER.debug(
                "%s: pair write %s / notify %s did not answer ATI (%r)",
                self._address, write_uuid, notify_uuid, reply[:40],
            )
            try:
                await self._client.stop_notify(notify_uuid)
            except Exception:  # noqa: BLE001
                pass
            self._notify_uuid = self._write_uuid = None

        raise ElmProtocolError(
            f"no characteristic pair on {self._address} answered ATI; "
            f"candidates tried: {pairs}"
        )

    def _on_disconnect(self, _client: Any) -> None:
        _LOGGER.warning("%s: BLE link dropped", self._address)
        self._context = None
        self._event.set()

    def _on_notify(self, _sender: Any, data: bytearray) -> None:
        self._rx.extend(data)
        self._event.set()

    # ── raw command I/O ─────────────────────────────────────────────────
    async def async_command(self, command: str, timeout: float = COMMAND_TIMEOUT) -> str:
        """Send one ASCII command and collect the response up to the '>' prompt."""
        if not self.connected:
            raise ElmDisconnected("not connected")

        async with self._lock:
            self._rx.clear()
            self._event.clear()
            await self._async_write((command + "\r").encode("ascii"))

            deadline = asyncio.get_running_loop().time() + timeout
            while PROMPT.encode() not in self._rx:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                self._event.clear()
                try:
                    await asyncio.wait_for(self._event.wait(), timeout=min(remaining, 0.3))
                except asyncio.TimeoutError:
                    continue

            if PROMPT.encode() in self._rx:
                await asyncio.sleep(SETTLE)
            elif not self._rx:
                raise ElmProtocolError(f"no response to {command!r} within {timeout}s")

            return bytes(self._rx).decode("ascii", "replace")

    async def _async_write(self, payload: bytes) -> None:
        try:
            await self._client.write_gatt_char(
                self._write_uuid, payload, response=self._write_response
            )
        except Exception as exc:  # noqa: BLE001 - adapters disagree about write mode
            if self._write_response:
                # Second failure: report as a link problem, never let a raw
                # bleak/GATT exception escape into the coordinator.
                raise ElmDisconnected(f"GATT write failed: {exc}") from exc
            self._write_response = True
            self.info.write_with_response = True
            _LOGGER.debug("%s: retrying with write-with-response", self._address)
            try:
                await self._client.write_gatt_char(
                    self._write_uuid, payload, response=True
                )
            except Exception as exc2:  # noqa: BLE001
                raise ElmDisconnected(f"GATT write failed: {exc2}") from exc2

    async def _async_init(self) -> None:
        """Replay Car Scanner's init sequence."""
        for command in INIT_SEQUENCE:
            timeout = 6.0 if command == "ATZ" else COMMAND_TIMEOUT
            try:
                await self.async_command(command, timeout=timeout)
            except ElmError as exc:
                _LOGGER.debug("%s: init %s failed: %s", self._address, command, exc)
        self._context = "7E0"

    # ── ECU context ─────────────────────────────────────────────────────
    async def async_set_context(self, header: str) -> None:
        """Point the adapter at one ECU, including flow control when needed."""
        if self._context == header:
            return
        cfg = ECU_CONTEXT[header]
        await self.async_command(f"ATSH{cfg['req']}")
        if cfg.get("flow_control"):
            for command in cfg.get("bcm", ()):
                await self.async_command(command)
        else:
            for command in ("ATFCSM0", "ATAR"):
                await self.async_command(command)
        self._context = header

    async def async_read(
        self, header: str, request: str, timeout: float | None = None
    ) -> bytes:
        """Send a UDS request to one ECU and return the payload after the DID."""
        cfg = ECU_CONTEXT[header]
        await self.async_set_context(header)
        raw = await self.async_command(
            request, timeout=timeout or SLOW_COMMAND_TIMEOUT
        )
        payload = parse_uds_response(raw, cfg["rsp"])
        data = decode_uds(payload, request)
        _LOGGER.debug("%s %s -> %s", header, request, data.hex())
        return data

    # ── diagnostics ─────────────────────────────────────────────────────
    async def async_identify(self) -> dict[str, Any]:
        """Read adapter identity / protocol / voltage for diagnostics."""
        out: dict[str, Any] = {}
        for label, command in (
            ("adapter", "ATI"),
            ("protocol", "ATDPN"),
            ("voltage", "ATRV"),
        ):
            try:
                raw = await self.async_command(command)
                out[label] = " ".join(
                    raw.replace("\r", " ").replace(PROMPT, " ").split()
                )
            except ElmError as exc:
                out[label] = f"error: {exc}"
        return out


def _dump_gatt(client: Any) -> list[dict[str, Any]]:
    """Serialise the GATT database for diagnostics."""
    out: list[dict[str, Any]] = []
    try:
        services = list(client.services)
    except Exception:  # noqa: BLE001
        return out
    for svc in services:
        out.append(
            {
                "uuid": svc.uuid,
                "chars": [
                    {
                        "uuid": c.uuid,
                        "properties": list(c.properties or []),
                    }
                    for c in svc.characteristics
                ],
            }
        )
    return out
