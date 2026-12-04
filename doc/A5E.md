# Radxa Cubie A5E (Allwinner A527) — bring-up record

The A5E is the current car board: 2 GB RAM, Wi-Fi 6 + BT 5.4, 2 × GbE, an M.2 M-key
socket for an NVMe SSD, microSD, SPI NOR, and a **USB-C port wired as an OTG device
port**. It replaces the Orange Pi Zero 2W because it has far more headroom and a
writable SSD.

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

Measured on the XPENG: the recorder uses **LUN 0** and ignores LUN 1, while the
head unit mounts LUN 1 and plays from it — both at once. A host sees two separate
disks, so the music volume can be filled from a PC while parked.

If the car's recorder ever objects to the second LUN, remove the file and restart
the gadget — one line, no other change.

## Sizing the drive image

The drive image is sparse, so it only costs what the car writes. At roughly 7.8 GB
of clips per day, a 64 GiB image cycles out after about 8 days, which is shorter
than a two-week retention policy; 160 GiB gives ~20 days. Recreate (not grow) the
image while it is empty — `truncate` + `sfdisk` + `mkfs.vfat -F 32 -n XPENGUSB` +
`XP_DCIM`/`XP_EMER_DCIM` — and everything else keeps working because the archiver
addresses it by mount point, not by size.

## Software notes for this image

- **Python is 3.9.** `asyncio.Event`/`Lock` created in `__init__` bind to no loop
  and blow up inside `asyncio.run()` with *"got Future attached to a different
  loop"*. This hit both `tools/obd-mqtt/agent.py` and the ELM327 driver; both now
  create them inside the coroutine. Keep that pattern for anything new.
- **No `python3-bleak` package** in bullseye: `pip3 install bleak==0.22.3`.
- The settings page runs on **Python 3.9** too; it is stdlib-only, but its Wi-Fi
  page must drive **NetworkManager** (`nmcli`) because the vendor image uses it —
  note nmcli calls the connection type `802-11-wireless`, not `wifi`.
