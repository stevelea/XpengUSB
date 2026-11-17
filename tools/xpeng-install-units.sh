#!/bin/bash -eu
#
# xpeng-install-units.sh - install the three boot units the XPENG lanes need
# that the upstream installer does not create:
#
#   xpeng-gadget.service  bind cam_disk.bin to the car's port at boot
#   xpeng-cam.service     a read-only loop mount of the same image at /mnt/cam
#   xpeng-tz.service      push the system timezone into the kernel (sys_tz)
#
# Run ON THE PI as root:  sudo bash tools/xpeng-install-units.sh
#
# Idempotent. Remounts the root filesystem read-write first, because the
# teslausb installer leaves it read-only.

if [ "$(id -u)" -ne 0 ]; then
  echo "STOP: run as root" >&2
  exit 1
fi

function log { echo "xpeng-install-units: $*"; }

if findmnt -no OPTIONS / | grep -q '\bro\b'; then
  log "remounting / read-write"
  mount -o remount,rw / || { log "cannot remount / rw"; exit 1; }
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$HERE")"

install -m 755 "$REPO/run/xpeng-tz-kernel.sh" /usr/local/sbin/xpeng-tz-kernel
install -m 755 "$REPO/run/xpeng-cam-mount.sh" /usr/local/sbin/xpeng-cam-mount
log "scripts installed in /usr/local/sbin"

cat > /etc/systemd/system/xpeng-gadget.service <<'UNIT'
[Unit]
Description=XPENGUSB: present cam_disk.bin to the car's USB-C port
After=local-fs.target
Before=xpeng-cam.service
ConditionPathExists=/backingfiles/cam_disk.bin

[Service]
Type=oneshot
RemainAfterExit=yes
# A half-torn-down gadget makes enable_gadget.sh print "already prepared" and
# exit without setting the LUN medium - which looks like a drive that the car
# cannot see at all. Always start from a clean slate.
ExecStartPre=-/root/bin/disable_gadget.sh
# cmdline.txt loads g_ether at boot (the Tesla management link); it owns the
# UDC and must go before the mass-storage gadget can bind.
ExecStartPre=-/sbin/modprobe -r g_ether
ExecStart=/root/bin/enable_gadget.sh
ExecStop=/root/bin/disable_gadget.sh
TimeoutStartSec=30

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/xpeng-cam.service <<'UNIT'
[Unit]
Description=XPENGUSB: read-only view of the drive image for the archiver
After=xpeng-gadget.service
Requires=xpeng-gadget.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/xpeng-cam-mount mount
ExecStop=/usr/local/sbin/xpeng-cam-mount umount
TimeoutStartSec=60

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/xpeng-tz.service <<'UNIT'
[Unit]
Description=XPENGUSB: set the kernel timezone from the system timezone
After=local-fs.target time-sync.target
Before=teslausb.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/xpeng-tz-kernel

[Install]
WantedBy=multi-user.target
UNIT

# The archiver reads /mnt/cam, so it must start after the mount exists.
mkdir -p /etc/systemd/system/teslausb.service.d
cat > /etc/systemd/system/teslausb.service.d/after-xpeng-cam.conf <<'UNIT'
[Unit]
After=xpeng-cam.service xpeng-tz.service
Wants=xpeng-cam.service xpeng-tz.service
UNIT

systemctl daemon-reload
systemctl enable xpeng-gadget.service xpeng-cam.service xpeng-tz.service >/dev/null 2>&1 || true
log "units installed and enabled"
log "start them with: systemctl start xpeng-gadget xpeng-cam xpeng-tz"
