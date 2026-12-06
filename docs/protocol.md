# OpticFilm 135 protocol notes

Device: Plustek OpticFilm 135, USB `07b3:1422`, product string "Film Scanner",
bcdDevice `0x0702`, vendor-specific class, one interface with three endpoints.
3600 dpi, motorized film holder, no infrared channel.

Each statement below says where it comes from:

- **[mac]** disassembly of the vendor macOS driver, `ScanApi.framework` 1.0.0.18
  (x86_64, built 2020, C++ symbols present)
- **[cfg]** the vendor config `ScanInfoVID_07B3_PID_1422.plist` in that framework
- **[135i]** protocol notes of `cgillinger/opticfilm135i-linux`, taken from USB
  captures of the Windows driver on the OpticFilm 135i (`07b3:1436`)
- **[hw]** read from the author's own scanner

## Chip

The vendor driver handles `07b3:1422` and `07b3:1436` with the same code and
always instantiates its `CGL126` class (`CGL125` is the base class). **[mac]**
The marking on the chip itself has not been checked.

## Transport

Everything except image data goes over control transfers on endpoint 0. **[mac]**
The ASIC decodes `wValue` and ignores `bRequest`, at least for reads: the macOS
driver sends `bRequest = 0xA0` for every request **[mac]**, the Windows driver
sends `0x04` and `0x0C` **[135i]**, and on this scanner register reads with
`0x04` and with `0xA0` return the same values with a valid `0x55` acknowledge
**[hw]**. Writes have not been tried.

| Operation | Dir | wValue | wIndex | Data | Source |
|---|---|---|---|---|---|
| Register read | IN | `(reg & 0x100) \| 0x8E` | `(reg_lo << 8) \| 0x22` | 2 bytes: value, `0x55` | [mac] [135i] |
| Register write (single) | OUT | `(reg & 0x100) \| 0x83` | 0 | reg_lo, value | [mac] [135i] |
| Register write (batch) | OUT | `0x83` / `0x183` | 0 | (reg, value) pairs, at most 64 bytes | [mac] [135i] |
| Bulk transfer setup | OUT | `0x82` | — | 8-byte descriptor | [mac] [135i] |
| End of read transaction | OUT | `0x8D` | — | 1 byte | [mac] |
| GPIO read | IN | `0x8A` | `0x26FE` | 1 byte | [135i] [hw] |
| Hardware reset | OUT | `0x8B` | 4 | 1 byte | [mac] |

The register read has a second form in the driver (`wValue 0x8A`,
`wIndex (reg << 8) | 0x0A`) that the normal path does not select. **[mac]**

The GPIO read returns `0x00` on this scanner and on one other OpticFilm 135,
`0x01` on the 135i. **[hw] [135i]** The 135i project calls this value "chip id";
SANE's genesys backend names request `0x8A` `GPIO_READ`.

Image and table data use bulk endpoints (`0x81` IN, `0x02` OUT), buttons and
sensor events the interrupt endpoint `0x83`. **[135i]** Not verified here.

## Status registers

Named by the vendor config; none verified by us yet. **[cfg]**

| Config key | Value | Reading |
|---|---|---|
| `LoaderSensorReg` | `0x101,0x08` | holder present: reg 0x101 bit 0x08 |
| `LoaderHomeSensorReg` | `0x32,0x02,0` | holder home sensor: reg 0x32 bit 0x02, active low |
| `LoaderInterruptReg` | `0x32,0x01,1` | reg 0x32 bit 0x01 |
| `StandbyReg` | `0x31,0x80` | reg 0x31 bit 0x80 |
| `RegStop` | `0x3a,0` | — |
| `AfeReadReg` / `AfeWriteReg` | `0x50,0x107,0x108` / `0x51,0x5d,0x5e` | indirect AFE access |

First reading on hardware, 2026-12-06, just after power-on, vendor application
closed, holder state not noted: **[hw]**

| Register | Value |
|---|---|
| 0x001 | 0x00 |
| 0x031 | 0xff |
| 0x032 | 0x82 |
| 0x035 | 0x00 |
| 0x101 | 0x40 |
| GPIO | 0x00 |

Reg 0x01 = 0x00 matches the start-up value reported for another OpticFilm 135;
the 135i project names it "cold, never homed". **[135i]**

## Vendor config

`tools/vendor_config.py` decodes the plist: 116 base register pairs, 8 AFE
pairs, per-speed and per-mode overrides, motor curve, gains. Against the 135i
file only one shared setting differs (`StaggeredLine`, -4 vs 4); the 135i adds
its infrared keys. **[cfg]**

## Vendor debug log

The driver reads `Debug` from the plist section `Add-On` (normally `0`) at start
and uses it as a level. **[mac]** Tried with `Debug = 4` on one 3600 dpi, 48-bit
scan (2026-12-06): **[hw]**

- Level >= 1: the whole register file (0x001-0x120, 288 registers) is written to
  `~/Documents/RegInfo_MASTER_<stage>.txt` at `Zerooffset`, `MaximizeGain` and
  `StartScan2_Page0` (and at `SetScanParam`, not seen in this run). Copies are in
  `captures/2026-12-06-vendor-scan/`; compare them with `tools/regdump.py`.
- Level >= 1 also makes the driver store its calibration results in the plist
  (`Output - Pos_Gain_Front_3600`, `Output - Pos_Offset_Front_3600`,
  `Output - AnalogAutoGain_3600`, ...).
- Level >= 2: a `GeneScan_Output_Front_<w>_<h>_48Bit_Page 0.raw` file is created
  in `~/Documents`; it stayed empty. Its name gives the scan window: 5184 x 36000.
- Level 4 is meant to write a call trace to
  `~/Library/Application Support/Plustek/Debug_Info.txt`, but the path variable
  the logger checks is never set, so only a two-line header appears. **[mac] [hw]**

So the log gives register snapshots, not the order of writes or the motor
commands between them. It does not replace a USB capture.

What the snapshots show: at scan start the registers equal the vendor base
table plus the `Speed2` overrides wherever the config defines them (0x06, 0x16,
0x18, 0x52-0x57, 0x5a-0x5b, 0x70-0x73, 0x7e-0x7f, masked 0x3a, 0x3c, 0x4f).
46 of 288 registers differ from the base table; the rest of those are values
the driver computes (exposure and line timing around 0x20-0x2e, 0x26-0x27,
0x86-0x87, 0xa5-0xab). 21 registers change between the three stages.

## USB trace of a vendor scan

`tools/usbtrace` records every USB transfer of QuickScan Plus on macOS. One
session was recorded on 2026-12-06: start the app, insert the holder, scan at
3600 dpi 48-bit, quit. 635 s, 9462 transfers, none failed. **[hw]**

- `captures/2026-12-06-usbtrace-3600/usb.log`: all control transfers and the
  lengths of all bulk transfers
- `captures/2026-12-06-usbtrace-3600/bulk-out/`: the 17 tables the driver sent
- `tools/tracelog.py`: prints the log as register writes, reads, polls and moves

The image data itself (1.13 GB) is not in the repository.

What the trace shows, by time:

| Time, s | What happens |
|---|---|
| 0.7 | GPIO read, base register table written (the 116 pairs of the config), AFE registers written through 0x51/0x5d/0x5e |
| 1.05 | First move: two 512-byte tables sent, feed registers 0x3d-0x3f = 6690 steps, start with `0x0f = 01`, reg 0x101 polled until it settles |
| 3-25 | Idle: reg 0x101 and 0x31 read every 5 s |
| 25.2 | One byte on the interrupt endpoint, then two moves: 6690 and 71490 steps |
| 37.9-39 | Scan register set written (base table with `Speed2` values), then six short captures with feed = 1 (calibration) |
| 39.6-40.7 | Two 62976-byte tables and seven 512-byte tables sent, scan started |
| 40.7-245 | Image data only, 1.12 GB at about 5.5 MB/s; no control transfer during the scan |
| 250 | Stop |
| 634.5 | On quit: one move of 3090 steps |

Every motor move in the trace has the same shape: write reg 0x02 and the feed
registers 0x3d-0x3f, send two 512-byte tables over bulk OUT (each announced by a
`0x82` descriptor), write `0x0f = 01`, then poll reg 0x101. What the bits of
0x101 mean during a move is not worked out yet; values seen: d8, d9, d1, f9,
f1, f8, f0, dc, cd, c9, ed, e9.

The transfers match the wire format above, with `bRequest = 0xA0` throughout.

## Holder load

The owner loads film by pushing the holder in until it stops; no button is
pressed. In the trace the scanner then sends one byte, `0x08`, on the interrupt
endpoint (the first value of the config key `ButtonID = 8,32,64,4,68`), and the
vendor application answers with the two load moves (6690 and 71490 steps). The
same byte also arrived once right after the application started. **[hw] [cfg]**
Whether the scanner moves the holder on its own with no application running has
not been checked.

## Our init, first writes (2026-12-07)

`python -m of135 init` sends the vendor's first block (soft reset `0x0e = 00`,
base table, 0x114/0x115, two `0x8c` requests, 0x0b/0x13/0x0b, 0x0a, eight AFE
writes), then `0x03 = 00` and `0x02 = 58`, the values the vendor keeps while
idle. `tests/test_init.py` checks the block against the trace byte for byte.
The vendor's SPI flash requests (`wValue 0x8b`) are not sent. **[hw]**

Result on the scanner, started from a cold state (reg 0x01 = 00, 0x101 = 48):

- all writes accepted with `bRequest = 0xA0`
- of 118 registers read back, 113 return the written value; the other five are
  explained: 0x13 and 0x5e are rewritten later in the same block, 0x31, 0x32
  and 0x37 have hardware-driven bits and read f7, 9f and 35, the same values
  the vendor session shows
- reg 0x101 = d8 and steady for 2 s, the value the vendor driver reads after
  its own init; the holder did not move
- after: 0x01 = 22, 0x02 = 58, 0x03 = 00

## Safety

The scanner reports no holder position; the driver counts motor steps from a
known start. A wrong move can drive the holder against the end of its travel.
**[135i]** This project sends register writes only through a guard
(`of135/usbio.py`, `check_no_motion`) that refuses a motor start (reg 0x0F), a
scan start (reg 0x01 bit 0) and the SPI flash and reset requests. No motor
command has been sent by this code.
