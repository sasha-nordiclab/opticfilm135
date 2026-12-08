"""A whole pass at sensor speed 1: 10368 pixels a line, 7200 per inch across,
for the vendor's 5184. Not a vendor sequence and not run on the scanner as a
whole; its parts have been, one by one:

- the set-up and the front-end calibration with the config's registers of
  sensor speed 1 (`calibrate --sensor-speed 1`, 2026-12-07);
- a pass at speed 1 read without the shading table, 1600 lines at the vendor's
  line period, and the registers of speed 2 written back afterwards
  (of135/speedtest.py, 2026-12-08);
- lines without the motor at a longer line period, lamp off and lamp on
  (Scan._still_lines: of135/sweep.py and the dark lines of a longer exposure,
  2026-12-07, all at speed 2).

What no run has had yet: the lines without the motor at speed 1 (64 lines of
62208 bytes; the same 3981312 bytes in one read as the vendor's 128 lines), a
pass at speed 1 longer than 1600 lines or at a longer line period, and `quit`
right after the registers of speed 2 are written back.

The chip's shading table has 5184 entries, and where it would keep one of
twice the length is not known. So nothing is uploaded and every scan is read
with scan mode 03 (no shading): 64 dark lines at the vendor's line period, 64
more at the line period of the pass if that is longer, 64 lines of open light,
then the pass. of135/picture/wide.py does afterwards what the chip's table
does in the vendor's scan, with the same arithmetic, and brings the two rows
of the sensor to the same line.

The offsets stay those of the dark lines (black at LINEDARK), as in a scan
with our levels (Scan.pixel_dark 0). The vendor's levels cut the white lines
off at full scale, so this pass takes only levels that do not (scan.FLAT,
scan.OPEN_LIGHT).

The run ends with the registers of sensor speed 2, as every vendor session.
"""

from __future__ import annotations

import time

from . import afe, session
from .calibrate import PAUSE_SETTLE, STATUS_IDLE
from .scan import FLAT, LINEDARK, LPERIOD, PAUSE_LAMP_DARK, QUARTER, Scan
from .sequence import REG_STATUS
from .speedtest import REG32_SPEED1, REG32_SPEED2, SPEED2_BACK, WIDE

LINE_PIXELS = session.SPEED1_LINE_PIXELS
LINE_BYTES = LINE_PIXELS * 6
STILL_LINES = session.SHADING_LINES // 2  # as many bytes as the vendor's 128 lines of 5184 pixels
STILL = session.swapped(session.CAL_DARK, {**session.SPEED1_LINE, "027=80": "027=%02x" % STILL_LINES})
DPIS = (3600, 7200)  # along the holder; the two rows are a whole number of lines apart only at these
DARK, WHITE = "dark lines", "white lines"


def dark_name(exposure: int) -> str:
    return DARK if exposure == 1 else "%s, exposure %d" % (DARK, exposure)


class WideScan(Scan):
    pass_mode = 0x03
    pass_swap = WIDE
    pass_line_bytes = LINE_BYTES
    still_registers = STILL
    still_bytes = STILL_LINES * LINE_BYTES

    def __init__(self, io, sink, sleep=time.sleep, clock=time.monotonic, lamp_on: bool = False,
                 step_select: int = QUARTER, levels=FLAT, exposure: int = 1, dpi: int = 3600, after_pass: bool = False):
        """As scan.Scan; `sink` gets lines of 62208 bytes, as the sensor gives
        them. `levels` may not be None (the vendor's)."""
        if levels is None:
            raise ValueError("a pass at sensor speed 1 needs levels that keep the white lines below full scale")
        if dpi not in DPIS:
            raise ValueError(f"a pass at sensor speed 1 is made at {DPIS} lines per inch")
        super().__init__(io, sink, sleep, clock, lamp_on, step_select, levels, exposure, dpi, after_pass)
        self.sensor_speed = 1

    def steps(self) -> dict:
        self._setup()
        result = self._front_end()
        offsets = [afe.adjust_offset(o, LINEDARK, d) for o, d in zip(result["offsets"], result["dac_diff"])]
        result.update(self._references(offsets))
        result.update(self._pass())
        result.update(self._return())
        self._to_speed2()
        return {**result, "lines": self.lines, "blocks": self.blocks, "status": self.status}

    def _references(self, offsets) -> dict:
        """The dark lines and the lines of open light, the holder at the home
        sensor and motor power off. Leaves the lamp on and the offsets set."""
        self.where = "lamp off"
        self.text("003=20")
        self.sleep(PAUSE_LAMP_DARK)
        seconds = {}
        for n in sorted({1, self.exposure}):
            _, seconds[n] = self._still_lines(dark_name(n), LPERIOD * n, offsets, STATUS_IDLE)
        self.where = "lamp on"
        self.text("003=30")
        self.expect(REG_STATUS, self.lit)
        self.sleep(PAUSE_SETTLE)
        self.expect(REG_STATUS, self.lit)
        _, seconds["white"] = self._still_lines(WHITE, LPERIOD, offsets, self.lit)
        return {"dark_offsets": offsets, "scan_offsets": offsets, "still_seconds": seconds}

    def _to_speed2(self) -> None:
        self.where = "registers of sensor speed 2"
        self.text(*SPEED2_BACK)
        self.write((0x32, self.expect(0x32, REG32_SPEED1) | REG32_SPEED2))
        self.sensor_speed = 2


def info(run: WideScan) -> dict:
    """What of135/picture/wide.py needs to know of a pass."""
    return {
        "line_pixels": LINE_PIXELS, "dpi": run.dpi, "exposure": run.exposure, "still_lines": STILL_LINES,
        "targets": list(run.pixel_gain),  # counts open light at the vendor's line period is brought to, per channel
        "dark": dark_name(run.exposure), "dark_white": DARK, "white": WHITE,
    }
