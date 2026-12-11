"""Every transfer of a vendor scan session after the holder load, as functions of
the measured values.

Written from two USB traces of Plustek's application (captures/2026-12-06 and
2026-12-07): scan set-up, calibration, a 3600 dpi pass, return of the holder,
quit. The start and the holder load before them are optiscan/start.py and
optiscan/load.py. The two traces send the same transfers; they differ only in the
front-end codes and shading tables the driver computed from what it measured.
tests/test_session.py rebuilds both traces from the start, the load and this
module, transfer for transfer.

Nothing here talks to the scanner; optiscan/calibrate.py, scan.py and quit.py
send these transfers. The vendor's SPI flash requests (wValue 0x8b: an
identification read at start, a
counter write after each scan) and the three clear-halt requests on quit are
not reproduced.

A register line is one control transfer, written as in docs/protocol.md:
"001=22 004=42" is reg 0x01 = 0x22, reg 0x04 = 0x42.
"""

from __future__ import annotations

from typing import NamedTuple

from . import init, motor_tables, shading
from .sequence import START, Bulk, Write

LINE_PIXELS = 5184
LINE_BYTES = LINE_PIXELS * 6
SECONDS_PER_LINE = 0.0056  # one line of a pass at 3600 dpi and exposure 1 (a pass of eighth steps; the vendor line period)
SCAN_LINES = 36219          # one pass over the whole holder at 3600 dpi
READ_CHUNK = 16 * LINE_BYTES  # 497664 bytes per read request during the pass
CAL_PIXELS = 512            # width of the short front-end scans
SHADING_LINES = 128

PASS_INCHES = 10            # config AreaPage: 72000 units of 1/7200 inch
PASS_DPIS = (300, 600, 900, 1200, 1800, 3600, 7200)


def pass_lines(dpi: int = 3600) -> int:
    """Lines of a pass at `dpi` along the holder, as the vendor driver counts
    them for LINCNT (CScan::SetScanBuf): the area, the lines the three sensor
    rows lie apart plus one (config LineSpace = -24 at 7200 dpi, twice), and
    config DiscardLine = 54 thousandths of an inch."""
    if dpi not in PASS_DPIS:
        raise ValueError(f"dpi must be one of {PASS_DPIS}")
    return PASS_INCHES * dpi + 2 * 24 * dpi // 7200 + 1 + 54 * dpi // 1000


MOST_LINES = pass_lines(max(PASS_DPIS))  # the longest pass there is


DATA_ADDRESS = 0x10000000
TABLE_FAST = (0x1000C000, 0x10010000)
TABLE_SCAN = (0x10000000, 0x10004000, 0x10008000)


class BulkIn(NamedTuple):
    """Read this many bytes of image data from endpoint 0x81."""

    length: int


class Wait(NamedTuple):
    """Poll the status registers until this happens (see docs/protocol.md)."""

    what: str


class Calibration(NamedTuple):
    """What the driver works out during calibration. Front-end codes are the
    raw register values: gains 6 bit, offsets 9 bit with bit 8 = minus."""

    pre_offsets: tuple[int, int, int]    # after the first two short scans
    gains: tuple[int, int, int]          # after the full-line scan
    offsets: tuple[int, int, int]        # after the second two short scans
    dark_offsets: tuple[int, int, int]   # for the 128 dark lines
    white_offsets: tuple[int, int, int]  # for the 128 white lines and the pass
    dark_table: bytes                    # shading table, wire format, unity gain
    final_table: bytes                   # shading table, wire format


def _w(text: str) -> Write:
    pairs = [(int(r, 16), int(v, 16)) for r, v in (item.split("=") for item in text.split())]
    ext = {r & 0x100 for r, _ in pairs}
    assert len(ext) == 1 and len(pairs) <= init.BATCH_PAIRS, text
    return Write(0x83 | ext.pop(), 0, bytes(b for r, v in pairs for b in (r & 0xFF, v)))


def _afe(first: int, codes) -> list:
    return [Write(*init.write_afe(first + i, code)) for i, code in enumerate(codes)]


def _setup(address: int, length: int, out: bool) -> Write:
    return Write(0x82, 1 if out else 0, address.to_bytes(4, "little") + length.to_bytes(4, "little"))


def _table(address: int, table) -> list:
    data = motor_tables.pack(table)
    return [_setup(address, len(data), True), Bulk(data)]


def _read(length: int) -> list:
    return [_setup(DATA_ADDRESS, length, False), BulkIn(length)]


def _end_access(value: int) -> list:
    return [Write(0x8C, 0x10, bytes([value])), Write(0x8C, 0x13, bytes([value]))]


AFTER_MOVE = ("036=fc", "03a=00", "036=fc", "033=0e")

# Register table written when a scan is requested.
SCAN_MODE_TABLE = (
    "002=78 03d=00 03e=00 03f=01 07d=00 07e=36 07f=b0 01c=00 08a=00 08b=00 08c=00 08d=00 08e=00 08f=00 090=00 091=00 092=00 001=22 004=02 005=48 006=f8 007=00 008=00 009=00 00a=48 00b=4c 00c=00 00d=00 011=00 012=04 013=08 014=01",
    "015=80 016=23 017=0c 018=00 019=00 01a=00 01b=00 01d=00 01e=10 01f=00 020=19 021=00 022=05 023=00 024=0f 025=00 026=00 027=00 02b=20 02c=12 02d=c0 030=ee 032=9f 033=0e 034=80 035=fb 036=fc 037=21 038=60 039=02 03a=10 03b=ff",
    "03c=3f 04f=63 052=0f 053=02 054=05 055=08 056=0a 057=0d 05a=62 05b=22 05c=00 05e=1f 05f=07 060=00 061=00 063=20 067=7f 068=7f 069=01 070=00 071=01 072=01 073=02 074=00 075=00 076=00 077=00 078=00 079=00 07a=00 07b=00 07c=00",
    "080=00 081=22 082=00 083=01 084=18 085=00 086=00 087=00 093=00 094=00 095=00 09d=08 0a0=09 0a4=00 0a5=20 0a6=00 0a7=00 0a8=00 0a9=00 0aa=00 0ab=30 0b8=00 0b9=38 0ba=00 0bd=00 0be=00 0bf=00 003=30 031=80 088=00 089=05",
    "114=80 115=80",
)

# Config "Speed1" (SENSORSPEED 1) where it differs from "Speed2", which every
# mode of this model includes and SCAN_MODE_TABLE therefore holds. The vendor
# never sends it. docs/protocol.md, "Sensor settings the vendor does not use".
SPEED1 = {
    "018=00": "018=10",
    "032=9f": "032=1f",
    "052=0f 053=02 054=05 055=08 056=0a 057=0d": "052=0a 053=0d 054=0f 055=02 056=05 057=08",
    "05a=62 05b=22": "05a=2a 05b=6a",
    "070=00 071=01 072=01 073=02": "070=0a 071=0b 072=0b 073=0c",
}
# The whole line at sensor speed 1: twice the pixels (CScan::MaximizeGain:
# AreaPage 10368 x sensor dpi 7200 / (sensor speed x UnitDPI 7200) from pixel
# 35), MAXWD as CAsic::SetMAXWD gives it (pixels / 2 + 10871) and reg 0x2b for
# one line of 62208 bytes (CAsic::SetBUFSEL).
SPEED1_LINE_PIXELS = 2 * LINE_PIXELS
SPEED1_LINE = {
    "086=14 087=63": "086=28 087=a3",
    "029=34 02a=97 02b=04": "029=3e 02a=b7 02b=08",
}


def swapped(lines, swap: dict) -> tuple:
    """Register lines with every key of `swap` replaced once by its value."""
    left = dict(swap)
    out = []
    for line in lines:
        for old in list(left):
            if old in line:
                line = line.replace(old, left.pop(old))
        out.append(line)
    if left:
        raise RuntimeError("register lines have changed: " + ", ".join(left))
    return tuple(out)


# Registers 0xd0-0xf8, repeated before every scan-type start.
CLOCK_BLOCK = (
    "0d0=0a",
    "0d1=0a",
    "0d2=0a",
    "0e0=00 0e1=48",
    "0e2=0a 0e3=e5",
    "0e4=0a 0e5=e6",
    "0e6=15 0e7=83",
    "0e8=15 0e9=84",
    "0ea=20 0eb=21",
    "0ec=20 0ed=22",
    "0ee=2a 0ef=bf",
    "0f0=2a 0f1=c0",
    "0f2=35 0f3=5d",
    "0f4=35 0f5=5e",
    "0f6=3f 0f7=fb",
    "0f8=05",
)

# 512 pixels, one line: the offset scans.
CAL_SHORT = (
    "003=30 02c=04 02d=b0 080=00 081=23 082=00 083=00 084=23 085=00 086=02 087=23 004=42 001=02 005=40 002=00 0a2=00 0a3=00 03d=00 03e=00 03f=01 0a6=00 0a7=01 0a8=00 0a9=01 01d=00 0a4=00 0a5=01 0ac=00 0ad=01 00d=04 025=00 026=00",
    "027=01 028=00 029=2b 02a=77 02b=01",
)
# 5184 pixels, one line: the gain scan.
CAL_LINE = (
    "001=02 004=42 005=40 03d=00 03e=00 03f=01 0a6=00 0a7=01 0a8=00 0a9=01 02c=04 02d=b0 002=00 0a2=00 0a3=00 01d=00 0a4=00 0a5=01 0ac=00 0ad=01 080=00 081=23 082=00 083=00 084=23 085=00 086=14 087=63 025=00 026=00 027=01 028=00",
    "029=34 02a=97 02b=04",
)
CAL_SHORT_WINDOW = "082=00 083=00 084=23 085=00 086=02 087=23"
# 5184 pixels, 128 lines, lamp off.
CAL_DARK = (
    "001=02 004=42 005=40 03d=00 03e=00 03f=01 0a6=00 0a7=01 0a8=00 0a9=01 002=00 080=00 081=23 082=00 083=00 084=23 085=00 086=14 087=63 02c=04 02d=b0 0a2=00 0a3=01 01d=00 0ac=00 0ad=01 00d=07 0a4=00 0a5=01 025=00 026=00 027=80",
    "028=00 029=34 02a=97 02b=04",
)
# 5184 pixels, 128 lines, shading on.
CAL_WHITE = (
    "001=22 004=42 005=40 03d=00 03e=00 03f=01 0a6=00 0a7=01 0a8=00 0a9=01 080=00 081=23 082=00 083=00 084=23 085=00 086=14 087=63 02c=04 02d=b0 002=00 0a2=00 0a3=00 01d=00 0ac=00 0ad=01 00d=07 01c=00 0a4=00 0a5=05 0aa=00 0ab=05",
    "028=00 029=34 02a=97 02b=13 025=00 026=00 027=80",
)
# The pass: 5184 pixels, 36219 lines, motor on.
PASS = (
    "001=22 004=42 005=40 03d=00 03e=00 03f=01 0a6=00 0a7=00 0a8=00 0a9=00 07d=00 07e=36 07f=b0 080=00 081=23 082=00 083=00 084=23 085=00 086=14 087=63 02c=04 02d=b0 01d=00 01c=00 0a4=00 0a5=03 0aa=00 0ab=03 002=30 08a=00 08b=00",
    "08c=00 08d=00 08e=00 08f=00 090=00 091=00 092=00 0ae=00 0af=ff 0ac=00 0ad=01 00d=07 028=00 029=34 02a=97 02b=10 025=00 026=8d 027=7b",
)
QUIT_MOVE = "002=18 0ae=00 0af=ff 03d=00 03e=0c 03f=12"


def scan_setup() -> list:
    """Scan requested: lamp on, scan-mode registers, front end reset."""
    ops: list = _end_access(0x0D) + [_w("003=30"), _w("003=30"), _w("031=f7")] + _end_access(0x0C)
    ops += [_w(t) for t in SCAN_MODE_TABLE]
    ops += [Write(*init.write_afe(addr, value)) for addr, value in init.AFE_REGS]
    ops += [_w("032=9d")]
    return ops


def _clock() -> list:
    return [_w(t) for t in CLOCK_BLOCK]


def _shot(length: int, mode: str = "001=03", after: str = "001=02") -> list:
    return [_w(mode), START] + _read(length) + [_w(after)]


def calibrate_front_end(cal: Calibration) -> list:
    """Five single-line scans: offsets, gains, offsets again."""
    short = CAL_PIXELS * 6
    ops: list = _clock() + [_w(t) for t in CAL_SHORT] + _afe(2, (0, 0, 0)) + _afe(5, (0x80,) * 3)
    ops += [_w("00d=05"), _w("00d=05"), _w("00d=07")] + _shot(short)
    ops += _afe(5, (0xFF,) * 3) + [_w("00d=07")] * 3 + _shot(short)
    ops += _afe(5, cal.pre_offsets)
    ops += _clock() + [_w(t) for t in CAL_LINE] + _afe(2, (0, 0, 0)) + [_w("00d=07")] * 2 + _shot(LINE_BYTES)
    ops += _afe(2, cal.gains) + [_w(CAL_SHORT_WINDOW)] + _afe(5, (0x80,) * 3) + [_w("00d=07")] * 3 + _shot(short)
    ops += _afe(5, (0xFF,) * 3) + [_w("00d=07")] * 3 + _shot(short)
    ops += _afe(5, cal.offsets)
    return ops


def _upload_shading(wire: bytes) -> list:
    announced = shading.pack(shading.unpack(wire))[1]
    split = len(wire) - 512  # the driver sends the last block on its own
    return [_setup(shading.ADDRESS, announced, True), Bulk(wire[:split]), Bulk(wire[split:])]


def calibrate_shading(cal: Calibration) -> list:
    """128 dark lines, dark table up, 128 white lines, final table up."""
    block = SHADING_LINES * LINE_BYTES
    ops: list = [_w("003=20"), Wait("0.3 s for the lamp to go dark")]
    ops += _clock() + [_w(t) for t in CAL_DARK] + _afe(5, cal.dark_offsets) + _shot(block)
    ops += _upload_shading(cal.dark_table)
    ops += [_w("003=30")] + _afe(5, cal.white_offsets)
    ops += _clock() + [_w(t) for t in CAL_WHITE] + _shot(block, mode="001=23", after="001=22")
    ops += _upload_shading(cal.final_table)
    return ops


def scan_pass() -> list:
    """Motor tables, start, read 36219 lines, lamp off, holder back home."""
    ops: list = [_w("00a=48")] + _clock()
    for address in TABLE_FAST:
        ops += _table(address, motor_tables.FAST_AT_SCAN)
    for address in TABLE_SCAN:
        ops += _table(address, motor_tables.SCAN)
    ops += [_w("003=30")] + [_w(t) for t in PASS] + [_w("001=23"), START]
    left = SCAN_LINES * LINE_BYTES
    while left:
        n = min(left, READ_CHUNK)
        ops += _read(n)
        left -= n
    ops += [Write(0x8D, 0, b"\x00"), _w("003=20"), _w("001=22")]
    ops += [Wait("holder back at the loader sensor, motor stopped (about 12 s)")]
    ops += [_w("002=30")] + [_w(t) for t in AFTER_MOVE]
    return ops


def quit_move() -> list:
    """What the driver does when the application quits: 3090 steps."""
    ops: list = [_w("003=00"), _w("003=00"), _w("031=77")]
    ops += [_w("032=9d"), _w("036=fc"), _w("033=8e"), _w("032=9f"), _w("009=08"), _w(QUIT_MOVE)]
    for address in TABLE_FAST:
        ops += _table(address, motor_tables.FAST_AT_SCAN)
    ops += [START, Wait("motor stopped, feed finished"), _w("009=00"), _w("031=77")]
    return ops


def after_load(cal: Calibration) -> list:
    """From the end of the holder load (optiscan/load.py) to quit, as in the
    traces (the SPI requests left out)."""
    ops: list = scan_setup() + calibrate_front_end(cal) + calibrate_shading(cal) + scan_pass()
    ops += quit_move()
    return ops
