"""BMS DIDs found by sweeping `0x22 1100-11FF`, absent from Car Scanner's table.

Car Scanner's profile 838 uses 12 of the 33 DIDs the BMS answers in that range.
These are the ones that carry capacity and health, found on 2026-10-24 against a
150S NCM pack at 80.3 % SoC (see docs/BATTERY-HEALTH.md):

    22110E  168      total capacity, Ah          (168 x 150 x 3.70 V ~ 93 kWh)
    221113  134      remaining capacity, Ah      (134/168 = 79.8 % ~ SoC 80.3 %, 1 byte)
    221117  86.9     usable energy, kWh          (advertised 87.5)

The first two are near-certain (their ratio reproduces the SoC). Which of them is
"remaining" and which is "nameplate" is confirmed by a second sample at a
different SoC: a remaining value moves with SoC, a nameplate does not.

Same tuple layout as xpeng_pids.py:
  (name, sbi, dl, mul, div, ofs, unit, min, max, slow, enabled, tag)
"""

from __future__ import annotations

from typing import Final

DISCOVERED_COMMANDS: Final = [
    {
        "hdr": "704",
        "cmd": "22110E",
        "slow": False,
        "pids": [
            ("Pack capacity (BMS reported)", 0, 2, 1, 1, 0, "Ah", 0, 400, False, True, "BMS"),
        ],
    },
    {
        "hdr": "704",
        "cmd": "221113",
        "slow": False,
        "pids": [
            # 1-byte payload: 62111386 -> 0x86 = 134 Ah (a 2-byte read returned
            # only one byte and decoded as unknown).
            ("Pack capacity remaining (BMS)", 0, 1, 1, 1, 0, "Ah", 0, 400, False, True, "BMS"),
        ],
    },
    {
        "hdr": "704",
        "cmd": "221117",
        "slow": False,
        "pids": [
            ("Pack usable energy", 0, 2, 1, 10, 0, "kWh", 0, 200, False, True, "BMS"),
        ],
    },
]
