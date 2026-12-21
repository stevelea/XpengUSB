# Radxa Cubie A5E (Allwinner A527) — bring-up record

The A5E is the current car board: 2 GB RAM, Wi-Fi 6 + BT 5.4, 2 × GbE, an M.2 M-key
socket for an NVMe SSD, microSD, SPI NOR, and a **USB-C port wired as an OTG device
port**. It replaced the Raspberry Pi Zero W — whose **SD card proved unreliable** under
constant dashcam writes and cabin heat — and the Orange Pi Zero 2W, because the A5E has
far more headroom and an NVMe disk to write to instead of a card. The Pi Zero and Zero 2W
paths still work; treat them as bench/development boards, not long-term car installs.

Hardware as deployed: vendor Debian 11, kernel 5.15.147-20-aw2501, root on
`/dev/nvme0n1p3` (238 G), 160 GiB sparse cam image and 32 GiB music image under
`/backingfiles`, Wi-Fi 6 on 2.4 + 5 GHz (home + phone-hotspot NetworkManager profiles),
Tailscale, and a Veepeak BLE adapter on the OBD port.

This file records what works, what does not, and the traps — everything here was
measured on the hardware. It is written to be reusable on a fresh board.

## The one thing that decides the board: `peripheral` mode must work

The archiver only exists if the board can present itself as a USB drive. On this
board that is the **vendor BSP kernel**, not mainline:

| Kernel | USB device mode |
|---|---|
| Armbian mainline (6.18.x, `musb_hdrc`) | **never enters a peripheral session.** `is_otg=0`, no `a_wait_bcon`, SRP requests refused; the UDC stays `not attached` |
| Radxa vendor BSP (**5.15.147-20-aw2501**) | **works.** `4100000.udc-controller` reaches `configured` / `high-speed` |

So the A5E runs Radxa's Debian 11 (bullseye) vendor image. If you are choosing a
board, treat "does the OTG port enumerate as a device on the kernel I intend to
run?" as the gating question — it is not a config problem and cannot be worked
around from userspace.

## Boot: the vendor image needs the vendor bootloader in SPI

The vendor image uses **extlinux inside ext4** plus the Allwinner BSP boot chain
(`boot0` + `boot_package`), which lives in **SPI NOR**. Armbian's U-Boot does not
boot it, and no amount of `boot.scr`/`extlinux.conf` on the NVMe changes that —
all of the following were tried and all failed: extlinux in the ext4 root, a FAT
extlinux on a second partition, Armbian's own `boot.scr` + `armbianEnv.txt`, and
converting the disk from GPT to MBR.

The working recipe on a board that already has the vendor system running from the
SD card (the vendor image ships the bootloader files in `/usr/lib/u-boot/<board>/`):

```sh
# 1. restore the vendor partition table (their boot0 expects it)
sgdisk --backup=/root/nvme-gpt-backup.bin /dev/nvme0n1     # keep a copy first
sgdisk -g /dev/nvme0n1
sgdisk --load-backup=/root/nvme-gpt-backup.bin /dev/nvme0n1

# 2. build their 8 MB SPI image (offsets are from the vendor's setup.sh)
cd /usr/lib/u-boot/radxa-cubie-a5e
truncate -s 8M /tmp/spi.img
dd conv=notrunc,fsync if=boot0_spinor.bin      of=/tmp/spi.img bs=512
dd conv=notrunc,fsync if=boot_package.fex      of=/tmp/spi.img bs=512 seek=128
dd conv=notrunc,fsync if=sys_partition_nor.bin of=/tmp/spi.img bs=512 seek=2016

# 3. flash it (SPI is /dev/mtd0; 16 MB part, 64 KiB erase)
flash_erase /dev/mtd0 0 0
flashcp /tmp/spi.img /dev/mtd0
```

Read the first 512 bytes back and compare with `boot0_spinor.bin` before rebooting.
After that the vendor image boots from the NVMe with no SD inserted.

**Recovery:** if a board is left unbootable, hold the UBOOT/maskrom button and
flash a known-good U-Boot over FEL (`sunxi-fel`), or boot from the SD card again.

## Installing the archiver on the vendor image

`setup/armbian/install-xpeng.sh` works unchanged on the A5E (it detects the UDC and
creates the sparse drive image). Two vendor-image specifics:

- **configfs is mounted from fstab as `none /sys/kernel/config configfs`.** Anything
  that looks it up by source name (`findmnt configfs`) fails even though it is
  mounted. The installer and `enable_gadget.sh` check the *mount point* instead.
- **`rsync` must come from bullseye-backports** — the bullseye-security package
  referenced by the image 404s: `apt-get install -y -t bullseye-backports rsync`
  (3.2.7). `cifs-utils` installs from main.
- **Set the timezone before mounting the drive image.** On UTC, vfat mtimes read
  11 h in the future and every clip is rejected as "not settled":
  `timedatectl set-timezone Australia/Sydney` (or your zone), then restart the cam
  mount so vfat re-reads the timestamps.

## Two drives on one USB port (dashcam + music)

**Current A5E layout (2026-12-21): one LUN.** Music was merged into the cam image's
`Music/` folder (30 FLACs, 2.4 GB, size-verified) and `music_disk.bin` is `.disabled`.
The two-LUN notes below are retained as the experiment history.

The gadget is one `mass_storage.0` function with **multiple LUNs** — the same
mechanism TeslaUSB uses for Tesla's music volume:

| LUN | Backing file | Purpose |
|---|---|---|
| `lun.0` | `/backingfiles/cam_disk.bin` | dashcam — the archiver reads this one |
| `lun.1` | `/backingfiles/music_disk.bin` | music for the head unit |

Create the music image exactly like the cam image (MBR + FAT32), and
`enable_gadget.sh` picks it up on the next start:

```sh
truncate -s 32G /backingfiles/music_disk.bin
printf 'type=c\n' | sfdisk -q /backingfiles/music_disk.bin
loop=$(losetup -fP --show /backingfiles/music_disk.bin)
mkfs.vfat -F 32 -n MUSIC "${loop}p1" && mount "${loop}p1" /mnt && mkdir -p /mnt/Music && umount /mnt
losetup -d "$loop"
systemctl restart xpeng-gadget
```

Measured on the XPENG (2026-12-04): the recorder used **LUN 0** while the head
unit mounted LUN 1 and played from it — both at once. A host sees two separate
disks, so the music volume can be filled from a PC while parked.

**That split is not stable.** After the board rebooted on 2026-12-15 and the
gadget was restarted, the recorder switched to **LUN 1** and wrote all normal
clips there for two days (756 clips, 29 GB) while LUN 0 stayed idle. The
archiver only reads LUN 0, so those clips were invisible until a fresh mount of
the music image found them. **Do not assume the recorder stays on LUN 0 while a
second LUN is present.** If the dashcam must be on the cam image, expose only
LUN 0: `mv /backingfiles/music_disk.bin{,.disabled}` and restart
`xpeng-gadget` (the gadget script includes each image only if it exists).

To fill it over the network instead (this tool still targets the music LUN; the
A5E now uses the `Music/` folder on the cam image), sftp albums into `/srv/music-staging` on the
board (`~/music-staging` for the `stevelea` user is a symlink to it) and run
`sudo xpeng-music-import` (`tools/xpeng-music-import.sh`). It stops the
gadget, loop-mounts the image read-write, rsyncs the staging tree into `Music/`,
then puts the gadget back — the gadget has to go, because a bound gadget and a
read-write FAT mount are two writers on the same volume. `--dry-run` shows the
plan without writing; `--force` skips its "is the car writing?" wait.

On 2026-12-21 the A5E removed LUN 1 to force the recorder back to LUN 0
(`music_disk.bin` renamed to `music_disk.bin.disabled`), after copying all 756
clips into the cam image (size-verified) so the normal lane archives them. It
then tried bringing music back **read-only**: restore the file, set
`XPENG_MUSIC_RO=1` in the root config, and `enable_gadget.sh` writes `ro=1` to
`lun.1/ro` before opening the backing file. (`ro` after `file` fails with
`EBUSY` and aborts the gadget start, so the order matters.) The rescued clips
were moved off the music image's root `XP_DCIM` into
`Music/.rescued-XP_DCIM` (with `.nomedia`) so the recorder no longer sees a
dashcam folder there. **The read-only LUN did not work:** while the car was
driving at 11:09 that day it wrote nothing to either LUN until LUN 1 was removed
again — the recorder does not fall back from a read-only LUN to LUN 0. LUN 1 is
disabled again and recording resumed on LUN 0 within a minute (first new clips
11:10–11:12). On the same day the music was merged into the cam image's
`Music/` folder: 30 FLACs / 2.4 GB (two albums plus `readme.txt`) copied with
rsync and size-verified, excluding `._*` AppleDouble files and the hidden
`Music/.rescued-*` rescue folders. The A5E now exposes a single LUN; the head
unit plays `Music/` from the cam volume. `music_disk.bin.disabled` keeps the
duplicate FLACs and the hidden rescue backup. `tools/xpeng-music-import.sh`
still targets the old MUSIC image and must be retargeted to the cam image's
`Music/` before it is used again.

## Sizing the drive image

The drive image is sparse, so it only costs what the car writes. At roughly 7.8 GB
of clips per day, a 64 GiB image cycles out after about 8 days, which is shorter
than a two-week retention policy; 160 GiB gives ~20 days. Recreate (not grow) the
image while it is empty — `truncate` + `sfdisk` + `mkfs.vfat -F 32 -n XPENGUSB` +
`XP_DCIM`/`XP_EMER_DCIM` — and everything else keeps working because the archiver
addresses it by mount point, not by size.

## Planned: GPS / LTE card

Not installed and not tested yet — recorded here so the constraints are not rediscovered.

- The **M.2 M-key slot is taken by the NVMe root disk**, and this board's M.2 slot and
  USB 3.0 A-port are mutually exclusive (one at a time). An M.2 LTE modem would mean
  giving up the SSD, so plan on **USB**: a USB LTE dongle in ECM/RNDIS mode (no vendor
  kernel modules needed) or a USB GPS receiver.
- A serial GPS on the 40-pin UART is possible, but the vendor device tree has to expose
  that UART, and the 40-pin header sits under the case.
- **Power budget**: the car's USB-A port powers the whole board. LTE modems pull ~2 A
  peaks; check the port and the 5 V rail before trusting it, and remember the board
  already sits at 85 °C (see Cooling).
- **Antenna**: the Metal Case 7264 has three SMA holes for Wi-Fi/Bluetooth/cellular
  expansion, but cell expansion needs an additional board — decide the module and its
  antenna routing before cutting anything.
- **Software**: `xpeng-network-state.sh` keys "home" off the Wi-Fi SSID. An LTE link is a
  new interface, so the emergency lane's "any network" policy and the normal lane's
  "home only" gate need revisiting before a modem is part of the path.
- GPS would most cheaply go out through the existing OBD/MQTT bridge as an MQTT topic for
  Home Assistant (position/device_tracker), not a second agent.

## Cooling

The A5E has **no fan connector** — the 19 interface positions Radxa documents are the
Wi-Fi module, antenna, USB-A, HDMI, SPI flash, UBOOT button, LED, PoE header, both GbE
ports, MIPI DSI/CSI, microSD, M.2, RAM, the SoC, eMMC, the 40-pin header and USB-C. There
is no fan node in the device tree and no tach/PWM fan controller; Radxa's own thermal
accessory is the passive [Metal Case 7264](https://docs.radxa.com/en/accessories/heatsink-case/metal-case-7264)
(heatsink case, "zero fan noise").

Active cooling is still possible two ways: a **5V USB fan in the spare USB 3.0 Type-A
host port**, or a **2-pin 5V fan wired to the 40-pin header** (pin 2 or 4 = 5V, pin 6 =
GND), which is what the 30x30x10 5V/0.08A fan sold with some bundles is for. That header
does expose PWM (`pwmchip0`), so speed control needs an external MOSFET/transistor — the
fan on 5V/GND runs whenever the board is powered, which here means all the time, since
the car's port keeps the board alive.

Measured 2026-12-06: SoC junction 69-95 C over 24 h (avg 82), PMIC 82, and the cpufreq
cooling device clamped to 408 MHz for 92% of uptime. The heat is mostly environmental
(83 C at 0.14 load overnight), so a heatsink and airflow beat any software change.

## Wi-Fi: switching back to home

NetworkManager's `autoconnect-priority` only chooses between profiles when the device is
(re)connecting — it does **not** preempt a live connection. A board that drove home on the
phone's hotspot therefore stays there with the home AP sitting at -40 dBm:
`xpeng-network-state.sh` reports `wifi`, and the normal lane (policy `home`) skips its NAS
sync.

`run/xpeng-wifi-home.sh` plus `xpeng-wifi-home.timer` (every 2 min) close that gap: when an
SSID from `XPENG_HOME_SSID` is in NetworkManager's scan cache at >= 40% it runs
`nmcli connection up <that profile>`. Already home: one `nmcli` call and exit. Away: silent.
Only an actual switch (or a failure) is logged. It reads the cache rather than forcing a
scan because the radio is shared with the BLE OBD link. The repository carries no SSID; the
operator sets `XPENG_HOME_SSID` (comma-separated list allowed) in
`/root/teslausb_setup_variables.conf`, the same root-only file the other scripts read.

Verified 2026-12-07: the timer ran 465 times overnight with no failures and made two real
switches on arrival home (~5 s each); the normal lane then ran with `network=home` and
archived 117 clips.

Knobs: `XPENG_HOME_SSID` (required), `XPENG_HOME_PROFILE` (defaults to the SSID),
`XPENG_HOME_MIN_SIGNAL` (40), `XPENG_CONF`.

**Tailscale follows the switch by itself.** The moment `wlan0` came up on the home network,
`tailscaled` logged `monitor: gateway and self IP changed`, replaced its endpoints (new
local address, then a fresh STUN address) and stayed `online` — the tailnet identity and
address do not change with the SSID. SSH over the tailnet survived both switches. The only
visible hiccup was the control-plane log uploader retrying once (`upload succeeded after
1 failures and 47s`), which is not the tunnel.

### Away from home: the NAS route (fixed 2026-12-21)

The NAS is not on the tailnet; `ha-1` advertises the home LAN as a subnet route.
The A5E was set up with `--accept-routes` off (the lesson from the Pi),
so while away the emergency lane (`XPENG_EMERGENCY_SYNC=always`) could never
mount `/mnt/archive` — every 120 s it logged *archive /mnt/archive is not
mounted and cannot be mounted*, and emergency clips had nowhere to go.

Fixed on the A5E with `tailscale set --accept-routes=true` plus the
`xpeng-lan-pin.timer`: while on the home subnet the timer pins
`XPENG_HOME_HOST` to the local gateway in table 52, and while away it removes
the pin so the `ha-1` subnet route takes over. The timer is now installed by
`tools/xpeng-install-units.sh`; `xpeng-lan-pin.sh` falls back to
`XPENG_HOME_HOST` for the host and auto-detects the local gateway, so no extra
config is required. Verified away on 2026-12-21: the home-subnet route was in
table 52 via `tailscale0`, `/mnt/archive` mounted over the tailnet, and the
emergency lane completed its cycle. The normal lane still skips on `network=wifi` (policy
`home`), so normal clips wait for home Wi-Fi rather than uploading over the
phone hotspot.

**The CIFS mount can go stale when the car leaves home mid-upload.** On
2026-12-21 the normal upload died at 12:52 (`Host is down (112)`) when the car
drove off; the mount stayed in `/proc/mounts` while `mountpoint` could no
longer stat it, so retries failed with EBUSY until a manual `umount` +
`mount /mnt/archive` at 14:47. `xpeng-archive.sh` now lazily detaches a stale
`/proc/mounts` entry before remounting, so the next lane pass recovers on its
own. The `xpeng-lan-pin` timer also lazy-remounts `/mnt/archive` when the
board arrives home, replacing a mount the away emergency lane opened over the
tailnet with a LAN mount (a tailnet CIFS session lingered into the normal lane
and later dropped at 21:16).

## Software notes for this image

- **Python is 3.9.** `asyncio.Event`/`Lock` created in `__init__` bind to no loop
  and blow up inside `asyncio.run()` with *"got Future attached to a different
  loop"*. This hit both `tools/obd-mqtt/agent.py` and the ELM327 driver; both now
  create them inside the coroutine. Keep that pattern for anything new.
- **No `python3-bleak` package** in bullseye: `pip3 install bleak==0.22.3`.
- The settings page runs on **Python 3.9** too; it is stdlib-only, but its Wi-Fi
  page must drive **NetworkManager** (`nmcli`) because the vendor image uses it —
  note nmcli calls the connection type `802-11-wireless`, not `wifi`.
