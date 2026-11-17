"""Constants for the OBD-II (ELM327 over Bluetooth) integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "ha_odb"

# Config entry / options keys
CONF_VEHICLE_PROFILE: Final = "vehicle_profile"
CONF_POLL_INTERVAL: Final = "poll_interval"
CONF_SLOW_INTERVAL: Final = "slow_interval"
CONF_NAME: Final = "name"

PROFILE_XPENG: Final = "xpeng_g6"
PROFILE_SAE: Final = "sae"

POLL_INTERVAL_DEFAULT: Final = 30
SLOW_INTERVAL_DEFAULT: Final = 300

# ── BLE ──────────────────────────────────────────────────────────────────
SERVICE_VEEPEAK: Final = "0000fff0-0000-1000-8000-00805f9b34fb"
CHAR_WRITE_VEEPEAK: Final = "0000fff1-0000-1000-8000-00805f9b34fb"
CHAR_NOTIFY_VEEPEAK: Final = "0000fff2-0000-1000-8000-00805f9b34fb"

SERVICE_VGATE: Final = "e7810a71-73ae-499d-8c15-faa9aef0c3f2"
CHAR_VGATE: Final = "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f"

SERVICE_HM10: Final = "0000ffe0-0000-1000-8000-00805f9b34fb"
CHAR_HM10: Final = "0000ffe1-0000-1000-8000-00805f9b34fb"

# Some adapters expose a second, decorative UART service (TI CC254x). It looks
# writable and notifiable, so a naive "any write char + any notify char" search
# picks it and every command then times out silently. Only used last.
SERVICE_TI: Final = "49535343-fe7d-4ae5-8fa9-9fafd205e455"

WRITE_UUID_CANDIDATES: Final = (
    CHAR_WRITE_VEEPEAK,
    CHAR_VGATE,
    CHAR_HM10,
    "49535343-8841-43f4-a8d4-ecbe34729bb3",
)
NOTIFY_UUID_CANDIDATES: Final = (
    CHAR_NOTIFY_VEEPEAK,
    CHAR_VGATE,
    CHAR_HM10,
    "49535343-1e4d-4bd9-ba61-23c647249616",
)

CONNECT_TIMEOUT: Final = 15.0
CONNECT_ATTEMPTS: Final = 2
COMMAND_TIMEOUT: Final = 6.0
SLOW_COMMAND_TIMEOUT: Final = 18.0
PROMPT: Final = ">"
# Time to let the adapter finish emitting after it has already sent '>'.
SETTLE: Final = 0.05

# ── ELM327 ───────────────────────────────────────────────────────────────
# Car Scanner profile 838 sends exactly this before any PID polling. It is the
# only sequence known to work on this car, so keep it verbatim (order matters:
# ATZ wipes everything).
INIT_SEQUENCE: Final = (
    "ATZ",
    "ATE0",
    "ATH1",     # headers on -- we need them to tell 7E8 (VCU) from 784 (BMS)
    "ATSP6",    # ISO 15765-4 CAN, 11 bit, 500 kbps
    "ATS0",     # spaces off
    "ATM0",     # no memory
    "ATAT1",    # adaptive timing
    "ATSH7E0",  # VCU request header, Car Scanner's DefaultHeader
)

# ELM327 noise that is not part of a response payload.
NOISE: Final = (
    "SEARCHING...",
    "SEARCHING",
    "BUS INIT",
    "BUS INIT:",
    "STOPPED",
    "NO DATA",
    "CAN ERROR",
    "BUFFER FULL",
    "DATA ERROR",
    "ERROR",
    "UNABLE TO CONNECT",
    "?",
    "OK",
    "ELM327",
)

# ── Units ────────────────────────────────────────────────────────────────
# ── Pack nameplate ──────────────────────────────────────────────────────
# 150S NCM: 3.70 V nominal per cell -> 555 V pack, 91 kWh gross / 87.5 kWh
# usable. 91 kWh over 555 V is 164 Ah, which is the charge capacity the pack
# should still hold; a measured capacity below that is capacity fade. Set
# PACK_NAMEPLATE_AH to 157.7 if the BMS's SoC range turns out to cover only the
# usable window rather than the gross one.
PACK_GROSS_KWH: Final = 91.0
PACK_USABLE_KWH: Final = 87.5
PACK_NOMINAL_V: Final = 555.0
PACK_NAMEPLATE_AH: Final = PACK_GROSS_KWH * 1000.0 / PACK_NOMINAL_V   # ~164 Ah

# Keys (in the generated PID table) of the BMS capacity signals, so the
# coordinator can derive SOH and a counter-based SoC without duplicating them.
BMS_KEY_SOC: Final = "704:221109:0"
# The VCU carries its own SoC, and the VCU keeps answering when the BMS sleeps
# (verified: BMS 22031E... no — BMS 221109 returns NO DATA at 12.9 V while the
# VCU's 220328 still answers). SoC is the only signal both ECUs expose.
VCU_KEY_SOC: Final = "7E0:22031E:0"
BMS_KEY_CURRENT: Final = "704:221103:0"
BMS_KEY_PACK_V: Final = "704:221101:0"
BMS_KEY_CELL_MAX: Final = "704:221105:0"   # max cell voltage, 1 mV resolution
BMS_KEY_CELL_MIN: Final = "704:221106:0"   # min cell voltage, 1 mV resolution
BMS_KEY_FULL_AH: Final = "704:22110E:0"
BMS_KEY_REMAIN_AH: Final = "704:221113:0"
BMS_KEY_USABLE_KWH: Final = "704:221117:0"

UNIT_MAP: Final = {
    "%": (None, "measurement"),
    "C": ("temperature", "measurement"),
    "V": ("voltage", "measurement"),
    "mV": ("voltage", "measurement"),
    "A": ("current", "measurement"),
    "Ah": (None, "total_increasing"),
    "Nm": (None, "measurement"),
    "bar": ("pressure", "measurement"),
    "rpm": (None, "measurement"),
    "km/h": ("speed", "measurement"),
    "km": ("distance", "total_increasing"),
    "kWh": (None, "measurement"),
}

# Decimals per unit, chosen to match Car Scanner's presentation.
PRECISION: Final = {
    "%": 1,
    "C": 1,
    "V": 2,
    "mV": 0,
    "A": 2,
    "Ah": 1,
    "Nm": 1,
    "bar": 1,
    "rpm": 0,
    "km/h": 1,
    "km": 0,
    "kWh": 1,
}

# Canonical (REQ, RSP) CAN id pairs per ECU, as hex strings without 0x.
ECU_CONTEXT: Final = {
    "7E0": {
        "req": "7E0",
        "rsp": "7E8",
        "flow_control": False,   # VCU answers without help
    },
    "704": {
        "req": "704",
        "rsp": "784",
        # Verbatim from Car Scanner's BCM field: a 32-byte flow-control frame
        # is required for the BMS to stream its long answers.
        "flow_control": True,
        "bcm": ("ATFCSH704", "ATFCSD300000", "ATFCSM1", "ATCRA784"),
        "acm": ("ATFCSM0", "ATAR"),
    },
}

FAST = "fast"
SLOW = "slow"
