#!/bin/bash -eu
#
# install-xpeng.sh - install the XPENG archiver on a NON-Raspberry-Pi board.
#
# This is the P7 "non-Pi install path": the upstream setup/pi route assumes a
# Pi - dwc2 in config.txt, /boot/firmware, vcgencmd, a shrunken root partition
# with /backingfiles carved out of it. None of that exists on an Orange Pi Zero
# 2W running Armbian, and none of it is needed:
#
#   * the OTG port is already dr_mode = "peripheral" in mainline
#     sun50i-h618-orangepi-zero2w.dts, so there is no dtoverlay equivalent to
#     add - the gadget is configfs + musb, which enable_gadget.sh already uses;
#   * the drive image is a plain sparse file on the (writable) root filesystem,
#     so no partition surgery is required;
#   * the archiver reads the image through a read-only loop mount, which is the
#     same hot-read path proven on the Zero W.
#
# Verified on: Orange Pi Zero 2W (H618, 1 GB), Armbian 26.11 trixie, kernel
# 6.18.63-current-sunxi64, UDC musb-hdrc.4.auto.
#
# Run from the repo root as root:  sudo bash setup/armbian/install-xpeng.sh
# Idempotent: an existing drive image and an existing config are left alone.

if [ "$(id -u)" -ne 0 ]; then
  echo "STOP: run as root" >&2
  exit 1
fi

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
CAM_SIZE_MB="${XPENG_CAM_SIZE_MB:-65536}"        # 64 GiB, same as the Pi's image
IMAGE="${XPENG_GADGET_IMAGE:-/backingfiles/cam_disk.bin}"
LABEL="${XPENG_DRIVE_LABEL:-XPENGUSB}"
CONF=/root/teslausb_setup_variables.conf

function log { echo "install-xpeng: $*"; }
function die { echo "install-xpeng: ERROR: $*" >&2; exit 1; }

log "board: $(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo unknown)"
log "repo:  $REPO"

# --- 1. the hardware must actually be able to present a drive -----------------
# Check the mount point by path: a vendor /etc/fstab usually mounts configfs
# with the source "none", so matching on the source name ("configfs") misses it.
CONFIGFS=/sys/kernel/config
if ! findmnt -n -o TARGET "$CONFIGFS" > /dev/null 2>&1; then
  modprobe configfs 2>/dev/null || true
  mount -t configfs none "$CONFIGFS" 2>/dev/null || true
fi
if ! findmnt -n -o TARGET "$CONFIGFS" > /dev/null 2>&1; then
  die "configfs is not mounted at $CONFIGFS - no USB gadget on this board"
fi
udc=""
for candidate in /sys/class/udc/*; do
  [ -e "$candidate" ] || continue
  udc="${candidate##*/}"
  break
done
[ -n "$udc" ] || die "no UDC in /sys/class/udc - this port cannot be a USB device"
log "UDC: $udc"

# --- 2. packages --------------------------------------------------------------
missing=""
for c in rsync mount.cifs sfdisk mkfs.fat losetup; do
  command -v "$c" > /dev/null 2>&1 || missing="$missing $c"
done
if [ -n "$missing" ]; then
  log "installing packages for:$missing"
  DEBIAN_FRONTEND=noninteractive apt-get update -qq
  # mount.cifs comes from cifs-utils; the rest are already present on Armbian
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq cifs-utils rsync dosfstools util-linux
fi

# --- 3. the drive image -------------------------------------------------------
if [ -e "$IMAGE" ]; then
  log "keeping existing $IMAGE ($(du -h "$IMAGE" | awk '{print $1}'))"
else
  log "creating $IMAGE (${CAM_SIZE_MB} MiB, MBR + FAT32, $LABEL)"
  mkdir -p "$(dirname "$IMAGE")"
  truncate -s "${CAM_SIZE_MB}M" "$IMAGE"
  echo "type=c" | sfdisk -q "$IMAGE" > /dev/null
  loop="$(losetup -fP --show "$IMAGE")"
  mkfs.vfat -F 32 -n "$LABEL" "${loop}p1" > /dev/null
  mnt="$(mktemp -d)"
  mount "${loop}p1" "$mnt"
  mkdir -p "$mnt/XP_DCIM" "$mnt/XP_EMER_DCIM"
  sync
  umount "$mnt"
  rmdir "$mnt"
  losetup -d "$loop"
  log "drive image ready"
fi

# --- 4. scripts ---------------------------------------------------------------
log "installing scripts"
mkdir -p /root/bin /usr/local/bin /usr/local/sbin /var/lib/xpeng
install -m 755 "$REPO/run/enable_gadget.sh" "$REPO/run/disable_gadget.sh" /root/bin/
install -m 755 "$REPO/setup/pi/envsetup.sh" /root/bin/envsetup.sh
install -m 755 "$REPO/run/waitforidle" /usr/local/bin/waitforidle
install -m 755 "$REPO/run/xpeng-loop.sh" "$REPO/run/xpeng-archive.sh" \
               "$REPO/run/xpeng-network-state.sh" /usr/local/bin/
[ -f "$REPO/run/xpeng-cam-mount.sh" ] && install -m 755 "$REPO/run/xpeng-cam-mount.sh" /usr/local/sbin/xpeng-cam-mount
[ -f "$REPO/run/xpeng-fsck.sh" ] && install -m 755 "$REPO/run/xpeng-fsck.sh" /usr/local/sbin/xpeng-fsck
[ -f "$REPO/run/xpeng-drive-cleanup.sh" ] && install -m 755 "$REPO/run/xpeng-drive-cleanup.sh" /usr/local/sbin/xpeng-drive-cleanup

# --- 5. config ----------------------------------------------------------------
if [ -e "$CONF" ]; then
  log "keeping existing $CONF"
else
  log "writing a default $CONF - edit XPENG_HOME_SSID / XPENG_HOME_HOST"
  umask 077
  cat > "$CONF" <<CONF_FILE
export XPENG_MODE=true
export XPENG_NORMAL_DIR=XP_DCIM
export XPENG_EMERGENCY_DIR=XP_EMER_DCIM
export XPENG_EMERGENCY_SYNC="always"
export XPENG_NORMAL_SYNC="home"
export XPENG_HOME_SSID=""
export XPENG_HOME_HOST=192.0.2.10
export XPENG_ARCHIVE_MOUNT=/mnt/archive
export XPENG_SOURCE_ROOT=/mnt/cam
export XPENG_INDEX_FILE=/var/lib/xpeng/archive-index.txt
export XPENG_VIEWS="front front_and_360"
export XPENG_MIN_AGE="120"
export XPENG_EMERGENCY_INTERVAL="120"
export XPENG_NORMAL_INTERVAL="600"
export XPENG_REQUIRE_IDLE_FOR_DELETE=0
export XPENG_WAITFORIDLE=/usr/local/bin/waitforidle
export XPENG_MTIME_SKEW_MINUTES=0
export XPENG_RETENTION_DAYS="0"
export XPENG_DRIVE_RETENTION_DAYS="14"
export XPENG_DELETE_AFTER_UPLOAD="1"
export XPENG_DELETE_SCHEDULED="1"
# Optional: keep the music LUN read-only so the car recorder cannot switch to it.
# export XPENG_MUSIC_RO=1
export XPENG_CLEANUP_TIME="04:00"
export XPENG_CLEANUP_QUIET_SECONDS="300"
export XPENG_CLEANUP_WAIT_SECONDS="300"
export XPENG_EXTRA_DIRS=""
export XPENG_ARCHIVE_SUBDIR="dashcam/xpengusb"
CONF_FILE
  chmod 600 "$CONF"
fi

# --- 6. units -----------------------------------------------------------------
log "installing units"
if [ -x "$REPO/tools/xpeng-install-units.sh" ]; then
  bash "$REPO/tools/xpeng-install-units.sh"
else
  die "tools/xpeng-install-units.sh is missing from the repo"
fi

cat > /etc/systemd/system/xpeng-loop.service <<'UNIT'
[Unit]
Description=XPENGUSB: two-lane dashcam archiver (emergency / normal)
After=network-online.target xpeng-gadget.service xpeng-cam.service
Wants=network-online.target xpeng-gadget.service xpeng-cam.service

[Service]
Type=simple
ExecStart=/usr/local/bin/xpeng-loop.sh
Restart=always
RestartSec=30
Nice=10

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable xpeng-loop.service > /dev/null 2>&1 || true
log "starting"
systemctl start xpeng-fsck.service xpeng-tz.service xpeng-gadget.service xpeng-cam.service xpeng-loop.service || true

log "done. gadget state: $(cat "/sys/class/udc/$udc/state" 2>/dev/null || echo unknown)"
log "logs: journalctl -u xpeng-loop -f"
