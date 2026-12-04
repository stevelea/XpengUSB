#!/bin/bash
#
# Keep the Bluetooth controller in LE-only mode.
#
# The Veepeak is dual-mode: with BR/EDR enabled, BlueZ tries a Classic
# connection first and aborts with org.bluez.Error.NotAvailable, so the OBD
# bridge cannot reach it. `enable_gadget`-style one-shot fixes in
# xpeng-obd.service's ExecStartPre are not enough: a reboot, or bluetoothd
# powering the controller afterwards, turns BR/EDR back on and the link breaks
# silently. This runs from a timer and re-asserts the setting only when it has
# drifted.
set -u

INDEX="${1:-0}"

# Only the "current settings" line matters: "supported settings" also lists
# br/edr on every controller, so a plain substring match always fires.
current_settings() {
    btmgmt --index "$INDEX" info 2>/dev/null | sed -n 's/.*current settings: //p'
}

current=$(current_settings)
case "$current" in
  *br/edr*) ;;
  *) exit 0 ;;   # already LE-only (or no controller)
esac

echo "xpeng-bt-leonly: BR/EDR is enabled, restoring LE-only"
btmgmt --index "$INDEX" power off  >/dev/null 2>&1 || true
btmgmt --index "$INDEX" bredr off  >/dev/null 2>&1 || true
sleep 1
btmgmt --index "$INDEX" power on   >/dev/null 2>&1 || true

case "$(current_settings)" in
  *br/edr*) echo "xpeng-bt-leonly: BR/EDR is still enabled" ; exit 1 ;;
  *) echo "xpeng-bt-leonly: LE-only restored" ;;
esac
