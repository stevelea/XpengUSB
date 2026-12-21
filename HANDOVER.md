# XPENGUSB — session handover, 2026-12-19

Session focus: (1) is there an Arduino + HAT under ~AU$100 with USB-C OTG, NVMe, GPS,
LTE, Wi-Fi/Bluetooth and Linux; (2) how to make the **Cubie A5E** 40-pin header usable
for HATs when the vendor Linux image leaves it disabled.

No code in this repository changed in this session. The live car board (`a5xpeng`) was
not touched. This file records the findings and the next steps.

## TL;DR

- **No Arduino + HAT under AU$100** covers USB-C OTG + NVMe + GPS + LTE + Wi-Fi/BT +
  Linux. Arduino's cheapest Linux board, the UNO Q 4 GB, is ~AU$108 and has no
  NVMe/LTE/GPS; the VENTUNO Q is US$399.
- **The A5E already covers almost everything** — USB-C OTG, M.2 NVMe, Wi-Fi 6/BT 5.4,
  Linux. Only **LTE + GPS** are missing.
- **The A5E 40-pin header is not dead.** The base DTB only enables UART0 (pins 8/10,
  the serial console) and the PMIC I²C. Every other HAT function is a device-tree
  overlay shipped in `radxa-overlays-dkms`; apply it with `rsetup` (or `dtoverlay=` in
  `/boot/config.txt`). Table and commands below.
- **Still open:** which HAT/function is actually needed, i.e. the exact pins. Nothing
  has been enabled on the board yet.

## 1. Cheap-board findings (prices around 2026-12-19, not exhaustive)

| Board | Approx price | USB-C OTG | NVMe | Wi-Fi/BT | Linux | 40-pin HAT |
|---|---|---|---|---|---|---|
| Arduino UNO Q 4 GB | ~AU$108 (RS) | host/device | no | Wi-Fi 5 / BT 5.1 | Debian | UNO shields, no 40-pin |
| Arduino VENTUNO Q | US$399 | yes, dual-role | M.2 2230 NVMe Gen4 | Wi-Fi 6 / BT 5.3 | Ubuntu (Debian) + Arduino MCU | yes, Pi HAT header |
| Radxa Cubie A7S (4 GB) | ~AU$40–70 (AliExpress/Araca) | **2× USB-C, both OTG** | PCIe 3.0 x1 via FPC (needs adapter) | Wi-Fi 6 / BT 5.4 | Debian, Buildroot, Tina | no (30+15 pin) |
| Okdo ROCK 3 Model C 2 GB | AU$81.50 (Pakronics, backorder) | **no** — USB-C is power only; OTG is USB-A | M.2 2230 NVMe/SATA | Wi-Fi 5/6 / BT 5 | Radxa Debian | 40-pin |
| Radxa Zero 3W (1–2 GB) | ~AU$30–45 | USB-C host + USB-C OTG | no (USB only) | Wi-Fi / BT | yes | 40-pin |
| Orange Pi Zero 3 | ~AU$40–60 | USB-C power + OTG | no | Wi-Fi 5 / BT 5 | yes | 26-pin |

LTE + GPS is the budget killer: a **SIMCom SIM7670G USB dongle with GNSS** is ~US$19–31
(~AU$30–50) on AliExpress; Australian-retail 4G+GNSS HATs are ~AU$76 (Waveshare
SIM7670G HAT at Core Electronics). Buy the global/APAC variant and check **LTE Band 28**
for rural Telstra/Optus. NVMe storage adds ~AU$30–50 for the drive (plus ~AU$10–20 for
an FPC adapter on the A7S, or ~AU$15–25 for a USB enclosure).

**Verdict under AU$100:** only a Radxa Zero 3W (~AU$35) or Orange Pi Zero 3 (~AU$40) plus
a SIM7670G dongle (~AU$35) stays in budget, and NVMe is then USB-attached, not native.
Since the user already owns an A5E, spending on another board is not needed for the
features the A5E already has.

## 2. A5E 40-pin header — root cause and fix

### Why a HAT sees nothing

On the A5E, header pins are plain GPIO by default. The base DTB enables only:

- `uart0` on **PB9/PB10 = pins 8/10** (the Linux serial console / debug console), and
- the PMIC I²C (`r_i2c0`).

All the other alternate functions (I²C, SPI, UART, PWM) are disabled and have to be
turned on with a **device-tree overlay**. Without one there is no `/dev/i2c-*`,
`/dev/spidev*` or extra `/dev/ttyS*`. Plain GPIO should still work via `libgpiod` /
`python-periphery`.

### Fix on the stock Radxa OS image (the vendor build)

```bash
sudo apt update
sudo apt install -y rsetup radxa-overlays-dkms
sudo rsetup
# Overlays -> Manage overlays -> tick the function(s) the HAT needs -> save -> reboot
```

Verify:

```bash
ls /dev/i2c-* /dev/spidev* /dev/ttyS* 2>/dev/null
sudo gpiodetect && sudo gpioinfo | head -40
cat /proc/device-tree/model        # should say "Radxa Cubie A5E"
dmesg | grep -i -E "pinctrl|sunxi"
```

### Available A5E overlays

From [`radxa-pkg/radxa-overlays`](https://github.com/radxa-pkg/radxa-overlays),
`arch/arm64/boot/dts/allwinner/overlays/sun55iw3p1-*.dtso`:

| rsetup title | Function | Pins |
|---|---|---|
| Enable TWI1 | I²C1 | SDA 3, SCL 5 (PB4/PB5) |
| Enable TWI2 | I²C2 | SDA 27, SCL 28 (PI15/PI16) |
| Enable TWI4 | I²C4 | SDA 21, SCL 19 (PB13/PB14) |
| Enable TWI5 | I²C5 | SDA 11, SCL 29 (PI8/PI9) |
| Enable spidev on SPI1 | SPI1 | CLK 36, MOSI 40, MISO 38, CS0 12 |
| Enable spidev on SPI2 | SPI2 | CLK 7, MOSI 29, MISO 31, CS0 33 |
| Enable UART3 | UART3 | 16, 31 (PI11/PI12) |
| Enable UART4 | UART4 | 26, 32 (PI0/PI1) |
| Enable UART5 | UART5 | 12, 36 (PI2/PI3) |
| Enable UART6 | UART6 | 33, 7 (PI6/PI7) |
| Enable UART7 | UART7 | 19, 21 (PB13/PB14) |
| Enable PWM0-7 | PWM | 33 (PI6) |
| Set USBC0 to Host/Peripheral mode | USB-C role | — |

rsetup enforces each overlay's `exclusive` pins list, so two overlays claiming the same
pin cannot both be selected. Pick one function per pin group.

### Manual route (vendor image, or your own build)

The overlays are the `radxa-overlays-dkms` package. Compile/boot partition method for
Radxa Allwinner images (FAT boot partition):

```bash
# put <name>.dtbo on the boot partition, then add its basename (no .dtbo) to config.txt
# e.g. /boot/config.txt:
dtoverlay=sun55iw3p1-uart3
```

Do not mix these vendor overlays with a mainline/Armbian kernel: they reference vendor
labels (`&uart3_pins_a`, `&twi1_pins_a`, …) that mainline
`sun55i-a527-cubie-a5e.dts` does not define (upstream currently only defines pinctrl
groups for uart0/uart1, spi0, i2s2, spdif and r_i2c). On Armbian use its own mechanism:
`/boot/armbianEnv.txt` (`user_overlays=...`) with a mainline-compatible overlay.

Custom overlay template (vendor style, e.g. UART3), compiled with the vendor base DTB:

```dts
/dts-v1/;
/plugin/;
/ {
    metadata {
        title = "Enable UART3";
        compatible = "radxa,cubie-a5e";
        exclusive = "PI11", "PI12", "uart3";
    };
};
&uart3 {
    pinctrl-names = "default", "sleep";
    pinctrl-0 = <&uart3_pins_a>;
    pinctrl-1 = <&uart3_pins_b>;
    status = "okay";
};
```

```bash
dtc -@ -I dts -O dtb -o sun55iw3p1-uart3.dtbo sun55iw3p1-uart3.dtso
sudo cp sun55iw3p1-uart3.dtbo /boot/
echo 'dtoverlay=sun55iw3p1-uart3' | sudo tee -a /boot/config.txt
```

### Gotchas

- **Pins 8/10 are UART0 = the Linux console.** Pi-style UART HATs expect UART on 8/10;
  the vendor overlay list deliberately has no UART0 overlay. Freeing them means
  removing `console=ttyS0,115200` from the boot args and disabling the `uart0` node in
  an overlay — keep network/SSH access first. Alternatively use UART3–7 and rewire.
- **Not a true Pi pinout.** Mechanically Pi-2-compatible, but the muxing differs: the
  vendor SPI overlays use 12/36/38/40 or 7/29/31/33, not the Pi-style 19/21/23/24. The
  A5E pin table shows PB11–PB14 (19/21/23/24) have SPI1 functions, so a Pi SPI0 HAT needs
  a custom overlay mapping SPI1 there (or rewiring) — confirm against the HAT's schematic.
  I²C1 on 3/5 matches the Pi.
- If even plain GPIO is missing (no `gpiochip` for PB/PI), the board may be booting a
  non-A5E DTB — check `/proc/device-tree/model` and `dmesg`.
- If an overlay bricks boot, remove/comment the `dtoverlay=` line in `/boot/config.txt`
  (or via rsetup from another boot) — rsetup docs also suggest a serial console recovery.
- The A5E on the car board runs the **vendor Debian 11 kernel 5.15.147-20-aw2501**
  (per `AGENTS.md`); vendor overlays match that kernel, not mainline.

## 3. Adding LTE/GPS to the A5E — constraints worth knowing

- The A5E already has USB-C OTG, M.2 NVMe, Wi-Fi 6/BT 5.4 and Linux. Only cellular and
  GNSS need adding; the cheapest path is a HAT on the 40-pin header (UART/I²C/SPI) or a
  USB dongle.
- **USB ports are tight on the car board:** per the A5E hardware notes (see
  `/Volumes/projects/Work/handover/a5e/HANDOVER.md` §3), the **USB 3.0 Type-A host and
  the M.2 NVMe slot are mutually exclusive** — with the NVMe fitted the A-port is
  unavailable. The only other port is the **USB 2.0 Type-C**, which is the 5 V power
  input and the car gadget port (DT `dr_mode = "peripheral"`). A USB LTE/GPS dongle
  therefore needs the USB-C host role (which would cost the gadget) or a HAT on the
  40-pin header. A HAT driven over UART/I²C/SPI is the viable route; mind the pin and
  console conflicts above.
- The vendor kernel reportedly lacks USB Wi-Fi drivers and `btusb`; before buying a
  USB modem check that its drivers (e.g. `qmi_wwan`, `option`, `cdc_ether`) exist in
  5.15.147-20-aw2501. A HAT using UART (AT commands) avoids that question.
- Do not test any of this on the live car board while it is recording; use the fallback
  `opixpeng` or a spare SD/NVMe, and keep the working gadget intact.

## 4. Open threads / next steps

1. **Answer needed from the user:** which HAT/function (and which pins) is supposed to
   work on the A5E? Once known: pick the matching `sun55iw3p1-*` overlay, enable via
   `rsetup`, reboot, verify `/dev/...` and GPIO, then record the choice.
2. If aiming at LTE+GPS on the A5E: pick a HAT (e.g. SIMCom SIM7670G — global variant,
   Band 28) and confirm its interface (UART vs USB) and driver availability on the
   vendor 5.15 kernel; check power draw and pin conflicts with the overlays above.
3. If the 40-pin/overlay work becomes permanent, add a short section to `doc/A5E.md`
   (hardware record) and the workspace context pack.
4. Prices in §1 were observed on 2026-12-19 and move (AliExpress shipping/GST not
   included); re-check before buying.

## 5. References

- A5E pinout / GPIO docs and rsetup instructions:
  <https://docs.radxa.com/en/cubie/a5e/hardware-use/pin-gpio>
- A5E docs: <https://docs.radxa.com/en/cubie/a5e>
- Overlay sources (A5E, `sun55iw3p1-*`):
  <https://github.com/radxa-pkg/radxa-overlays>
- Existing A5E project handover (car-board state, access, hardware notes):
  `/Volumes/projects/Work/handover/a5e/HANDOVER.md`
- Project hardware record: `doc/A5E.md`; project map: `AGENTS.md`.
