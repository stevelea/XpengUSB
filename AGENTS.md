# XpengUSB

Fork of `stevelea/teslausb` (upstream `marcone/teslausb`), being turned into an
**XPENG** dashcam archiver: a small ARM board presents itself to the car as a USB
drive, archives `XP_DCIM` / `XP_EMER_DCIM` clips to a NAS (or Google Drive via
rclone), optionally over Tailscale, and deletes them only after a verified upload.

**Verified in the car** (2026-11-08 on a Pi Zero W; since 2026-12-04 on the
Cubie A5E): the car records normal and emergency clips to the board, the archive lands on
the NAS and verifies, and the clips are browsable in a dashcam viewer. Frigate live view is
optional and works. The archiver runs as `xpeng-loop.service`; the A5E also carries the
OBD bridge and the Wi-Fi home-switch timer. **Recording gap 2026-12-15 → 12-21:** the
car's recorder switched from LUN 0 to the music LUN (LUN 1) after a board reboot, so the
archive saw nothing; the 756 clips on LUN 1 were rescued into the cam image. A read-only
music LUN experiment (`XPENG_MUSIC_RO=1`) then stopped recording altogether: the recorder
does not fall back to LUN 0 while LUN 1 is present, even read-only. LUN 1 is disabled again
(`music_disk.bin.disabled`; the rescued clips are hidden at `Music/.rescued-XP_DCIM` on it).
**Music now lives in `Music/` on the cam image** (merged 2026-12-21: 30 FLACs / 2.4 GB, two
albums, size-verified), so only LUN 0 is exposed and the head unit plays from the single
dashcam volume. See `doc/A5E.md` — a second LUN is not safe to assume.

**Car board since 2026-12-04: Radxa Cubie A5E** (Allwinner A527, 8× A55, 2 GB, Wi-Fi 6,
vendor Debian 11 kernel 5.15.147-20-aw2501, U-Boot in SPI, root on NVMe) — `doc/A5E.md` is
its hardware record, `setup/armbian/install-xpeng.sh` the install path. It replaced the Pi
Zero W after the **SD card proved unreliable** under constant dashcam writes and cabin heat
(that card also needed a 303-clip rescue first); the Orange Pi Zero 2W (`opixpeng`, Armbian)
is the fallback board. All three paths still work. The A5E is reached over the tailnet —
the Mac cannot ARP Wi-Fi clients on the LAN, so LAN SSH goes via a jump host.

**Branch `main` holds the first implementation:** `run/xpeng-{loop,archive,network-state}.sh`
behind `XPENG_MODE=true`, with `tests/xpeng-test.sh` (50 assertions, runs on macOS/Linux, no
board needed). The Tesla path is untouched when `XPENG_MODE` is off. Start with
[`doc/A5E.md`](doc/A5E.md) for the current board, then
[`doc/XpengPort.md`](doc/XpengPort.md) for the measured car layout, the design and the
hardware verdicts.

## Layout

- `run/archiveloop` — the Tesla supervisor. It `exec`s `run/xpeng-loop.sh` when
  `XPENG_MODE=true`; otherwise unchanged.
- `run/xpeng-loop.sh` — two lanes, two cadences (`XPENG_RUN_ONCE=1` for a single
  pass); deletion is delegated to the scheduled cleanup when `XPENG_DELETE_SCHEDULED=1`.
- `run/xpeng-archive.sh` — one lane: scan → settle window → dedupe index → rsync →
  verify by size. Deletion is delegated to the scheduled cleanup (`XPENG_DELETE_SCHEDULED=1`)
  on boards that have it. Takes a *directory* as source, so it runs on any box.
- `run/xpeng-drive-cleanup.sh` — daily scheduled deletion: quiet check, stop gadget/cam/loop,
  fsck, rw-mount the image, delete index-verified clips past the retention window, unmount,
  restart. Installed with `xpeng-drive-cleanup.service` + `.timer`; time is
  `XPENG_CLEANUP_TIME` (default 04:00, editable on the settings page).
- `run/xpeng-network-state.sh` — prints `home|wifi|other|none`; `XPENG_FORCE_STATE` for tests.
- `run/xpeng-wifi-home.sh` — switches back to the home SSID (`XPENG_HOME_SSID`, from the
  root-only config) once it is visible. NetworkManager does not preempt an active connection,
  so a board that drove home on the phone hotspot stays there, the network state reads
  `wifi`, and the normal lane skips its NAS sync. Runs from `xpeng-wifi-home.timer` every
  2 min; reads the scan cache, switches above 40% signal, logs only the switch. Installed by
  `tools/xpeng-install-units.sh`.
- `run/xpeng-lan-pin.sh` — with Tailscale `--accept-routes`, table 52 hijacks the whole
  home LAN; this pins the archive host to the local gateway while on the LAN, and removes
  the pin when away. Runs from `xpeng-lan-pin.timer` (30 s), installed by
  `tools/xpeng-install-units.sh`. On arrival home it also lazy-remounts
  `XPENG_ARCHIVE_MOUNT`, replacing a CIFS session the away emergency lane opened
  over the tailnet with a LAN mount. The A5E needs `--accept-routes` on for the
  away-from-home emergency lane to reach the NAS (fixed 2026-12-21).
- `run/{cifs,nfs,rsync,rclone,none}_archive/archive-clips.sh` — one small backend each;
  **reuse, do not rewrite**.
- `run/enable_gadget.sh`, `run/disable_gadget.sh` — USB gadget from `/backingfiles/*.bin`.
- `run/waitforidle` — "is the car writing?" via the gadget's `/proc/<pid>/io`.
- `setup/pi/setup-teslausb` — the installer; honours `REPO`/`BRANCH`, so this fork installs
  as `REPO=stevelea BRANCH=main`. Creates `XP_DCIM`/`XP_EMER_DCIM` when `XPENG_MODE=true`.
- `setup/pi/envsetup.sh` — reads `/root/teslausb_setup_variables.conf`; all `XPENG_*`
  settings live here, defaults inert.
- `teslausb-www/` — Tesla-specific web UI (event folders); leave it off for XPENG.
- `doc/` — upstream docs; `doc/XpengPort.md` is ours, and `doc/P0-gadget-bringup.md`
  is the hardware bring-up checklist.
- `setup/armbian/install-xpeng.sh` — **the non-Pi (P7) install path**: configfs + musb gadget,
  a sparse drive image at `/backingfiles/cam_disk.bin` (64 GiB on a fresh install, 160 GiB on
  the A5E), units, and the loop service. It calls `tools/xpeng-install-units.sh` itself. No
  dwc2, no `config.txt`, no partition surgery — the OTG port is `dr_mode = peripheral` in
  mainline and the image is a file on the root filesystem.
- `tools/xpeng-gadget-test.sh` — run **on the Pi** to make it present a drive
  (`g_mass_storage`, MBR+FAT32 image with `XP_DCIM`/`XP_EMER_DCIM`).
- `tools/xpeng-drive-inventory.sh` — run **on the Pi**: mounts the drive image read-only and
  lists its folders and newest clips. Answers "did the car write anything, and where?".
- `tools/xpeng-music-import.sh` — run **on the board**: imports sftp-staged music
  (`/srv/music-staging`, group-writable for `stevelea`) into the MUSIC volume
  (`/backingfiles/music_disk.bin`) — stops the gadget, rw-mounts the image,
  rsyncs into `Music/`, restarts the gadget. `--dry-run` / `--force` / `--keep-gadget`.
  Installed on the car board as `/usr/local/bin/xpeng-music-import`. It still targets the old
  MUSIC image; the A5E now uses the `Music/` folder on the cam image, so retarget it first.
- `tools/xpeng-settings/` — the board's web UI (stdlib Python, port 8081, Basic auth):
  status, `/clips` lite local viewer (play/download clips from `/mnt/cam`, no transcode),
  settings, Wi-Fi, OBD adapter, `/obd-stats`, `/mqtt` config, `/services` restart/reboot,
  perf. `install.sh` also purges nginx.
- `tools/obd-mqtt/` — standalone OBD-II → MQTT bridge for the same board: the `ha-odb`
  ELM327/ISO-TP code on plain bleak, publishing HA discovery (`xpeng/obd/*`). It rotates
  through `MQTT_HOST`/`MQTT_ALT_HOST` (LAN vs tailnet), reconnects on link loss, and writes
  `/var/lib/xpeng/obd-stats.json` for `/obd-stats`. See its README.
- **No full archive viewer is included.** The board's `/clips` page is only the lite
  local viewer; the reference deployment points an existing XPENG dashcam viewer
  (indexing `XP_DCIM` / `XP_EMER_DCIM`) at the NAS archive; the archiver's default
  `XPENG_ARCHIVE_SUBDIR` targets that tree. See `doc/XpengPort.md` §7.9.

## Commands

- Tests: `bash tests/xpeng-test.sh` — the XPENG lane suite. **Runs here (macOS/Linux).**
- Lint/CI parity: `bash check.sh` (shellcheck). The new files are in `check.sh` and must
  stay clean.
- Upstream tests `sudo bash tests/create-backingfiles{-partition,}-test.sh` need root and
  loop/block devices — they do not run on the Mac.
- Nothing else here executes on macOS: the scripts target Debian/Armbian/Raspberry Pi OS.
- Editing on this SMB mount: the `edit`/`write` tools fail (rename across the share).
  Use `python3 -` / heredoc / `sed -i`, then `read`.

## Working rules

- Smallest correct change; match the existing bash style (`function name ()`, `local -r`).
- Do not re-add anything snapshot/reflink-related for XPENG — the design drops it.
- The verify-then-delete rule already proven in `XpengDVRCopy/deploy/copyusb.sh` is the
  one to reuse; do not invent a second dedupe scheme.
- New files on this SMB mount cannot be created with the `write` tool: create with
  `cat > file <<'EOF'` (or `: > file`) first, then `read`, then edit.
- **The Zero 2W's power port is 5 V only** (no data lines, no PHY) — it cannot be made OTG. The
  OTG port is the only UDC and *does* power the board, but **only with a USB-A→USB-C cable**:
  both CC pins are tied to GND, so a C-to-C supply never brings up 5 V. The car's port is USB-A.
- The archive mount gate refuses a path that is not a mount point. `XPENG_ARCHIVE_REQUIRE_MOUNT`
  defaults to **1**; set 0 only for fixtures that use a plain directory.
- **Never rewrite a deployed script in place while it is running.** `bash` reads a
  script incrementally by byte offset, so `tee`-ing a longer `/usr/local/bin/xpeng-archive.sh`
  over a live lane desynchronises the parser: the run dies hours later with
  `syntax error near unexpected token` on a random line (cost: one 5-hour copy).
  Deploy to `/usr/local/bin/x.script.new` then `mv -f` — an atomic replace leaves
  the running process reading the old inode.

## Gotchas

- `/backingfiles` must be XFS (`reflink`) for upstream snapshots; XPENG does not need it
  but `create-backingfiles*.sh` still expects it.
- `USE_EXFAT=true` is required for a `CAM_SIZE` above 32 G.
- **A read-only vfat mount of the drive image goes stale.** The car writes through the
  gadget; the mounted view keeps the directory as it was at mount time. Measured on the
  Zero 2W: the lane scanned 14 files while the image held 52, and every pass concluded
  "nothing new". `xpeng-archive.sh` now re-mounts via `xpeng-cam-mount` at the start of
  each pass (`refresh_source_view`); the log line is `refreshed the read-only view of …`.
- **A CIFS archive mount can go stale when the car drives away mid-upload.** The mount
  stays in `/proc/mounts` while `mountpoint(1)` can no longer stat it, so `mount(8)`
  returns `EBUSY` and every lane retry fails. Observed 2026-12-21: the upload died with
  `Host is down (112)` at 12:52 when the car left home; a manual `umount` + `mount
  /mnt/archive` at 14:47 restored it. `run/xpeng-archive.sh` now lazily detaches a stale
  `/proc/mounts` entry before remounting. The lan-pin timer also replaces an
  archive mount that was opened over the tailnet while away when the board
  arrives home.
- **`status.json` is the normal lane's view only.** The emergency lane runs every 120 s
  and used to overwrite it with `drive_clips 0`; per-lane files are now written
  (`status-<lane>.json`) and only the normal lane updates `status.json`, which the card
  and the settings page read.
- **Power loss leaves the FAT dirty**, and a dirty volume is silently ignored by the car
  (zero clips, no error). `xpeng-fsck.service` runs `fsck.fat -a` before the gadget binds
  on every boot. Truncated 0-byte clips are normal after a cut and are skipped by the
  settle/empty test.
- `tailscaled` state must be moved into `/mutable` or the node re-auths every boot
  (the root filesystem is read-only) — same treatment as `/var/lib/NetworkManager`.
- **The A5E vendor kernel has no `/proc/<pid>/io`** (`CONFIG_TASK_IO_ACCOUNTING` off, so
  not even `/proc/1/io` exists). `run/waitforidle` therefore never leaves its
  UNDETERMINED state there and returns "busy" after 90 s; do not set
  `XPENG_REQUIRE_IDLE_FOR_DELETE=1` there. The scheduled cleanup uses the cam image's
  mtime (`/backingfiles/cam_disk.bin`) as its "is the car writing?" signal instead,
  as does `tools/xpeng-music-import.sh`.
- **A gadget stop/start is not free**: the car re-enumerated by itself after one (verified
  2026-12-06, recorder resumed within seconds), but the drive is away for the whole copy
  plus the fsync — ~50 s for 928 MB — not "a few seconds".
- **The car's recorder can move to the other LUN after a gadget restart.** On 2026-12-15
  it abandoned LUN 0 for the music LUN (LUN 1) and wrote there for days; the archiver only
  reads LUN 0. A read-only LUN 1 was tried on 2026-12-21 (`XPENG_MUSIC_RO=1`): while the car
  drove, nothing was written to either LUN — the recorder did not fall back to LUN 0. LUN 1
  is disabled again; expose one LUN unless a coexistence scheme is proven in the car. See
  `doc/A5E.md`.
- **`lun.N/ro` must be set before `lun.N/file`.** Writing `ro` after the backing file is
  open returns `EBUSY` (`echo: write error: Device or resource busy`) and aborts the gadget
  start. `run/enable_gadget.sh` sets `ro` first.
- **The drive cleanup's quiet gate only watches `cam_disk.bin`.** If the music LUN is ever
  re-enabled, it must also cover `music_disk.bin`, or the 04:00 run can stop the gadget
  while the car is writing to LUN 1.
- **Drive deletion is a scheduled job, not an inline lane step** (since 2026-12-19). `run/xpeng-archive.sh` only reads the read-only `/mnt/cam`; `rm` there always failed. `xpeng-drive-cleanup.timer` (daily at `XPENG_CLEANUP_TIME`, default 04:00, editable on the settings page) runs `run/xpeng-drive-cleanup.sh`: waits for the cam image to be quiet (`XPENG_CLEANUP_QUIET_SECONDS`), stops `xpeng-loop`/`xpeng-cam`/`xpeng-gadget`, runs fsck, mounts the image read-write, deletes only index-listed clips older than `XPENG_DRIVE_RETENTION_DAYS`, unmounts, restarts the three services. `XPENG_DELETE_SCHEDULED=1` tells the lanes to skip their old inline deletion; the A5E default config sets it. `xpeng-fsck.service` repairs the dirty FAT before the gadget binds.
- **Root's D-Bus connections can be exhausted by a leaking client.** The limit is 256 per
  user (compiled into dbus-daemon; commented out in `/usr/share/dbus-1/system.conf`).
  When it is hit, `nmcli` and other root bus clients fail with `LimitsExceeded`, while
  `systemctl` keeps working — it uses systemd's private socket. The OBD bridge leaked one
  connection per failed BLE connect (270 after ~5 h, found 2026-12-06);
  `tools/obd-mqtt` now patches dbus-fast's `disconnect`, releases failed connects, and
  exits above 96 sockets. Diagnose with
  `ls -l /proc/$(pgrep -f agent.py)/fd | grep -c socket` (healthy ≈ 10).

<!-- dsh-context-pointer -->
## Workspace context — read before exploring

Cross-machine context for this workspace: `/Volumes/projects/Work/.harness/context/Volumes-projects-XpengUSB.md`
(purpose, layout, commands, current state, open threads, gotchas). Read it first;
it is maintained by the `dsh-context` skill. Update its **Current state** and
**Open threads** before you finish a session that changed anything, and bump the
`generated:` date. Stale context is worse than none.
