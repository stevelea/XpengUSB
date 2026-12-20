#!/bin/bash -eu
#
# xpeng-install-units.sh - install the boot units the XPENG lanes need
# that the upstream installer does not create:
#
#   xpeng-fsck.service    repair a dirty FAT on cam_disk.bin before the gadget binds
#   xpeng-drive-cleanup.service  scheduled deletion of clips past the drive window (daily timer)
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
install -m 755 "$REPO/run/xpeng-fsck.sh" /usr/local/sbin/xpeng-fsck
install -m 755 "$REPO/run/xpeng-drive-cleanup.sh" /usr/local/sbin/xpeng-drive-cleanup
install -m 755 "$REPO/run/xpeng-wifi-home.sh" /usr/local/bin/xpeng-wifi-home
install -m 755 "$REPO/run/xpeng-lan-pin.sh" /usr/local/sbin/xpeng-lan-pin
log "scripts installed in /usr/local/sbin and /usr/local/bin"

cat > /etc/systemd/system/xpeng-fsck.service <<'UNIT'
[Unit]
Description=XPENGUSB: repair a dirty FAT on the drive image before the gadget binds
After=local-fs.target
Before=xpeng-gadget.service xpeng-cam.service
ConditionPathExists=/backingfiles/cam_disk.bin

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/xpeng-fsck
TimeoutStartSec=120

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/xpeng-gadget.service <<'UNIT'
[Unit]
Description=XPENGUSB: present cam_disk.bin to the car's USB-C port
After=local-fs.target xpeng-fsck.service
Wants=xpeng-fsck.service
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

cat > /etc/systemd/system/xpeng-drive-cleanup.service <<'UNIT'
[Unit]
Description=XPENGUSB: delete verified clips older than the drive retention window
After=local-fs.target xpeng-gadget.service xpeng-cam.service
ConditionPathExists=/backingfiles/cam_disk.bin

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/xpeng-drive-cleanup
TimeoutStartSec=1200
Nice=10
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

cat > /etc/systemd/system/xpeng-wifi-home.service <<'UNIT'
[Unit]
Description=XPENGUSB: switch back to the home Wi-Fi when it is visible
After=NetworkManager.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/xpeng-wifi-home
UNIT

cat > /etc/systemd/system/xpeng-wifi-home.timer <<'UNIT'
[Unit]
Description=XPENGUSB: check for the home Wi-Fi every 2 minutes

[Timer]
OnBootSec=90s
OnUnitActiveSec=2min
AccuracySec=20s
Unit=xpeng-wifi-home.service

[Install]
WantedBy=timers.target
UNIT

cat > /etc/systemd/system/xpeng-lan-pin.service <<'UNIT'
[Unit]
Description=XPENGUSB: keep the archive host on the LAN when it is reachable locally
After=NetworkManager.service tailscaled.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/xpeng-lan-pin
UNIT

cat > /etc/systemd/system/xpeng-lan-pin.timer <<'UNIT'
[Unit]
Description=XPENGUSB: check the archive-host LAN pin every 30 seconds

[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=5s
Unit=xpeng-lan-pin.service

[Install]
WantedBy=timers.target
UNIT

# The archiver reads /mnt/cam, so it must start after the mount exists.
mkdir -p /etc/systemd/system/teslausb.service.d
cat > /etc/systemd/system/teslausb.service.d/after-xpeng-cam.conf <<'UNIT'
[Unit]
After=xpeng-cam.service xpeng-tz.service
Wants=xpeng-cam.service xpeng-tz.service
UNIT

systemctl daemon-reload
systemctl enable xpeng-fsck.service xpeng-gadget.service xpeng-cam.service xpeng-tz.service xpeng-wifi-home.timer xpeng-lan-pin.timer >/dev/null 2>&1 || true
if [ -x /usr/local/sbin/xpeng-drive-cleanup ]; then
  /usr/local/sbin/xpeng-drive-cleanup --install-timer || log "WARNING: could not install the drive cleanup timer"
fi
log "units installed and enabled"
log "start them with: systemctl start xpeng-fsck xpeng-gadget xpeng-cam xpeng-tz xpeng-wifi-home.timer xpeng-lan-pin.timer"
