#!/bin/bash -eu
#
# xpeng-cam-mount.sh - a READ-ONLY view of the car's drive image.
#
# The car must keep writing while an archive run reads the drive, so the image
# cannot be handed over the way the Tesla path does it (unbind the gadget,
# mount read-write). Both the gadget and this loop device go through the same
# page cache of the same file, so the read-only mount sees what the car writes
# - proven on the Zero W (P0): six clips archived from a read-only loop mount
# while the car still had the drive open.
#
# Usage: xpeng-cam-mount.sh mount|umount

IMAGE="${XPENG_GADGET_IMAGE:-/backingfiles/cam_disk.bin}"
MNT="${CAM_MOUNT:-/mnt/cam}"
RUNDIR=/run

function log { echo "xpeng-cam-mount: $*" >&2; }

case "${1:-}" in
  mount)
    if mountpoint -q "$MNT"; then
      log "$MNT already mounted"
      exit 0
    fi
    [ -e "$IMAGE" ] || { log "no image at $IMAGE"; exit 1; }
    mkdir -p "$MNT"
    loop=$(losetup -f --show -P -r "$IMAGE") || { log "losetup failed"; exit 1; }
    part="${loop}p1"
    [ -b "$part" ] || part="${loop}1"
    if ! mount -o ro "$part" "$MNT"; then
      losetup -d "$loop" 2>/dev/null || true
      log "mount failed on $part"
      exit 1
    fi
    printf '%s\n' "$loop" > "$RUNDIR/xpeng-cam.loop"
    log "mounted $part read-only on $MNT"
    ;;
  umount)
    if mountpoint -q "$MNT"; then
      umount "$MNT" || { log "busy, not unmounting"; exit 1; }
    fi
    if [ -f "$RUNDIR/xpeng-cam.loop" ]; then
      losetup -d "$(cat "$RUNDIR/xpeng-cam.loop")" 2>/dev/null || true
      rm -f "$RUNDIR/xpeng-cam.loop"
    fi
    log "unmounted"
    ;;
  *)
    echo "usage: $0 mount|umount" >&2
    exit 2
    ;;
esac
