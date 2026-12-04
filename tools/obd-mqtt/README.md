# obd-mqtt — XPENG OBD-II → MQTT bridge for the car Pi

The `ha_odb` integration talks to the Veepeak BLE adapter through a Bluetooth
proxy **at home**. When the car is out, the adapter goes with it and the
integration has nothing to talk to. This agent runs on the board that already
rides in the car (the XpengUSB dashcam Pi) and publishes the same PIDs to Home
Assistant over MQTT — at home over the LAN, away over the tailnet.

Ported from `ha-odb/custom_components/ha_odb`; `xpeng_obd/{elm,model,const,xpeng_pids,discovered}.py`
are that code, unchanged except `elm.Elm327.async_connect`, which uses plain
`bleak` instead of Home Assistant's Bluetooth stack. Regenerating the PID table
still happens in ha-odb (`tools/gen_xpeng_pids.py`); re-copy the result here.

## Verified on the board (2026-11-11, Pi Zero W, car awake)

| What | Result |
|---|---|
| BLE connect from the Pi's own controller | ok (`VEEPEAK`, `ELM327 v2.2`) |
| `ATDPN` / `ATRV` | `6` (ISO 15765-4 CAN 11/500), `14.0 V` |
| VCU read `220313` | `62 03 13 00` |
| BMS read with flow control `221101` | 598.4 V |
| BMS multi-frame `221122` | 534 chars in 0.3 s, cells 3.96–3.98 V |
| full cycle (35 commands) | **9.2 s, 0 failures** |
| cell voltages | `cell_001_voltage` 3.96 V … `cell_150_voltage` 3.98 V, Δ 20 mV |

## Install on the Pi

```sh
sudo tar xzf - -C /opt/xpeng-obd < <(tar czf - xpeng_obd agent.py)
sudo install -m 644 xpeng-obd.conf.example /etc/xpeng-obd.conf   # then edit
sudo install -m 644 xpeng-obd.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now xpeng-obd
```

Requires `python3-bleak` and `python3-paho-mqtt` (`apt install`).

Test one cycle without the service:

```sh
sudo python3 /opt/xpeng-obd/agent.py --config /etc/xpeng-obd.conf --once -v
# 2026-11-11 19:48:41 DEBUG cycle: 35 ok, 0 failed in 9.2s
```

## Always-on in the reference deployment

The Veepeak takes **one** BLE link. The `ha_odb` integration is **disabled**, so the
Pi owns the adapter everywhere: `OBD_ONLY_AWAY=0`. Verified at home 2026-11-11
20:05 — `available=online`, `{"ok":30,"failed":0,"seconds":6.68}`.

`OBD_ONLY_AWAY=1` still exists as a safety net: on the home SSID the agent drops
the link, publishes `available=offline` with
`status={"online":false,"reason":"at home - HA integration owns the adapter"}` and
re-checks every 60 s. Use it if the HA integration is ever re-enabled, otherwise
the two compete and each looks broken while the other holds the link (verified in
that mode at 19:59).

## MQTT contract

* `xpeng/obd/available` — `online` / `offline` (LWT), retained
* `xpeng/obd/status` — JSON `{online,ok,failed,slow_cycle,seconds,ts}`, retained
* `xpeng/obd/s/<slug>` — one retained number per sensor, where the slug is the
  **human-readable name** (`battery_soc`, `odometer`, `cell_001_voltage`), not the PID
  key. Topics keyed by PID (`7e0_220313_0`) are still purged on every start, so an
  upgrade does not leave dead HA entities behind.
* `homeassistant/sensor/xpeng_obd_<slug>/config` — discovery, retained
* `binary_sensor.xpeng_obd_link` — connectivity, from `xpeng/obd/available`, so it
  reads *connected* only while the car is awake and the PIDs answer

### Archiver status

`run/xpeng-archive.sh` writes `/var/lib/xpeng/status.json` at every phase of a run
(`idle` / `scanned` / `copying` / `verified` / `done` / `error`); the agent watches it
and publishes a second HA device, `XPENG archiver (car Pi)`:

* `xpeng/archiver/available` — online/offline, retained
* `xpeng/archiver/status` — the raw JSON, retained
* `xpeng/archiver/{state,last_run,pending,drive_clips,drive_free_mb,index,verified_last,deleted_last,failed_last}`

Nine discovery sensors plus a **connectivity binary sensor**
(`binary_sensor.xpeng_archiver_online`, device class `connectivity`, icon
`mdi:car-connected`) driven by the bridge's own availability topic — offline means the
Pi or the publisher is gone. Every sensor carries an icon (`mdi:harddisk`,
`mdi:database`, `mdi:tray-arrow-up`, …) so an Entities/Glance card shows something
recognisable. Values are re-published when the file changes, and every
5 minutes as a heartbeat. If the archiver never ran there is no file and nothing is
published — which is itself the signal.

One HA device, `XPENG OBD (car Pi)`. **303 entities** with `INCLUDE_CELL_PIDS=1`
(the reference deployment): 30 scalar PIDs, 224 cell slots, 35 module slots, 11
derived. Without it, 44. The BMS answers with a fixed 224-slot payload but the pack
has **150 series cells**, so ~74 cell entities stay `unknown` — same as the HA
integration showed; values are filtered to 1–5 V, so padding never publishes.

## Gotchas

* **BR/EDR must be off.** The adapter is dual-mode; BlueZ tries Classic first and
  fails with `br-connection-profile-unavailable`, or with
  `[org.bluez.Error.NotAvailable] Operation currently not available`. The service
  does `btmgmt power off; btmgmt bredr off; btmgmt power on` in `ExecStartPre`, and
  **it must find `hci0` first** — otherwise `bluetoothd` powers the controller
  afterwards with BR/EDR enabled and the fix is lost. The unit waits up to 20 s for
  `hci0` and is ordered after `bluetooth.service`; check with
  `btmgmt --index 0 info` (want `powered le secure-conn`, no `br/edr`).
* **Python 3.9 and `asyncio` primitives.** On bullseye (the vendor BSP image),
  an `Event`/`Lock` created in `__init__` binds to no loop and dies inside
  `asyncio.run()` with *"got Future attached to a different loop"* — create them
  inside the coroutine instead (`agent.py` and `xpeng_obd/elm.py` both do).
* **The adapter only advertises while the car is awake.** If `ATI` does not
  answer, nothing is wrong with the link — the car is off. The agent publishes
  `offline`, drops the GATT link and retries every `RETRY_INTERVAL`.
* **A cycle is 35 commands in ~9 s**, so `FAST_INTERVAL=30` is comfortable on a
  Zero W. Do not push it below ~20 s while the archiver is copying.
* **MQTT auth**: `rc=5 not authorised` means the broker needs `MQTT_USER`/`MQTT_PASS`
  (HA's Mosquitto add-on). The agent now exits with a clear message instead of
  silently publishing nowhere. The `mqtt` user on this broker also has an ACL that
  permits `xpeng/obd/#` and `homeassistant/sensor/+/config` but not `#`.
* The Pi's Bluetooth and Wi-Fi share one chip. Wide-open archiving over Wi-Fi
  slows the BLE reads but does not break them.
