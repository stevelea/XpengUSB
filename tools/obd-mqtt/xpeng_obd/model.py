"""PID model built from the generated Car Scanner table."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

from .const import PRECISION, UNIT_MAP
from .discovered import DISCOVERED_COMMANDS
from .xpeng_pids import COMMANDS


@dataclass(frozen=True)
class OdbPid:
    """One readable value: a slice of a UDS response."""

    key: str
    command_key: str
    name: str
    tag: str
    sbi: int
    dl: int
    mul: float
    div: float
    ofs: float
    unit: str | None
    minimum: float
    maximum: float
    slow: bool
    enabled: bool

    @property
    def device_class(self) -> str | None:
        """Home Assistant sensor device class."""
        return UNIT_MAP.get(self.unit or "", (None, None))[0]

    @property
    def state_class(self) -> str:
        """Home Assistant state class."""
        return UNIT_MAP.get(self.unit or "", (None, "measurement"))[1] or "measurement"

    @property
    def precision(self) -> int:
        """Suggested display precision."""
        return PRECISION.get(self.unit or "", 1)

    def decode(self, payload: bytes) -> float | None:
        """Extract and scale this PID's value from a response payload."""
        chunk = payload[self.sbi : self.sbi + self.dl]
        if len(chunk) != self.dl:
            return None
        raw = int.from_bytes(chunk, "big")
        return raw * self.mul / self.div + self.ofs


@dataclass(frozen=True)
class OdbCommand:
    """One request: header, UDS request, and everything it feeds."""

    key: str
    header: str
    request: str
    slow: bool
    pids: tuple[OdbPid, ...] = field(default_factory=tuple)


def _build() -> tuple[dict[str, OdbCommand], dict[str, OdbPid]]:
    commands: dict[str, OdbCommand] = {}
    pids: dict[str, OdbPid] = {}
    seen: dict[str, int] = {}

    for block in list(COMMANDS) + list(DISCOVERED_COMMANDS):
        cmd = OdbCommand(
            key=f"{block['hdr']}:{block['cmd']}",
            header=block["hdr"],
            request=block["cmd"],
            slow=block["slow"],
        )
        members: list[OdbPid] = []
        for (name, sbi, dl, mul, div, ofs, unit, mn, mx, slow, enabled, tag) in block["pids"]:
            base = f"{block['hdr']}:{block['cmd']}:{sbi}"
            seen[base] = seen.get(base, 0) + 1
            key = base if seen[base] == 1 else f"{base}#{seen[base]}"
            pid = OdbPid(
                key=key,
                command_key=cmd.key,
                name=name,
                tag=tag,
                sbi=sbi,
                dl=dl,
                mul=mul,
                div=div,
                ofs=ofs,
                unit=unit,
                minimum=mn,
                maximum=mx,
                slow=slow or cmd.slow,
                enabled=enabled,
            )
            members.append(pid)
            pids[key] = pid
        commands[cmd.key] = OdbCommand(
            key=cmd.key, header=cmd.header, request=cmd.request,
            slow=cmd.slow, pids=tuple(members),
        )
    return commands, pids


_built = _build()
COMMANDS_BY_KEY: dict[str, OdbCommand] = _built[0]
PIDS_BY_KEY: dict[str, OdbPid] = _built[1]

# Groups whose payloads are large enough (ISO-TP multi-frame) to derive
# aggregate values from, because the individual cells are rarely enabled.
CELL_COMMAND: Final = "704:221122"
MODULE_COMMAND: Final = "704:221123"


@dataclass(frozen=True)
class DerivedSensor:
    """A value computed from a group rather than read directly."""

    key: str
    name: str
    unit: str
    precision: int
    device_class: str | None = None
    state_class: str = "measurement"


DERIVED: Final = (
    DerivedSensor("derived:cell_min", "Cell voltage min", "V", 3, "voltage"),
    DerivedSensor("derived:cell_max", "Cell voltage max", "V", 3, "voltage"),
    DerivedSensor("derived:cell_delta", "Cell voltage delta", "mV", 0, "voltage"),
    DerivedSensor("derived:cell_avg", "Cell voltage average", "V", 3, "voltage"),
    DerivedSensor("derived:cell_min_number", "Lowest cell number", None, 0),
    # Capacity measurement (see capacity.py): charge counted between SoC
    # breakpoints. The energy figure is what that window actually delivered, not
    # an SOH input — kWh per SoC point is not constant.
    DerivedSensor("derived:soc_best", "State of charge (VCU preferred)", "%", 1),
    DerivedSensor("derived:soh_energy", "SOH from BMS usable energy", "%", 1),
    DerivedSensor("derived:soc_from_capacity", "SoC from capacity counters", "%", 1),
    DerivedSensor("derived:measured_capacity", "Measured pack capacity", "Ah", 1),
    DerivedSensor("derived:soh_capacity", "SOH from measured capacity", "%", 1),
    DerivedSensor("derived:window_energy", "Capacity window energy", "kWh", 1),
    DerivedSensor("derived:capacity_window", "Capacity test window", "%", 1),
    DerivedSensor("derived:cell_max_number", "Highest cell number", None, 0),
    DerivedSensor("derived:module_min", "Module temperature min", "C", 1, "temperature"),
    DerivedSensor("derived:module_max", "Module temperature max", "C", 1, "temperature"),
)
DERIVED_BY_KEY: Final = {d.key: d for d in DERIVED}
