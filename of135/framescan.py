"""A scan frame by frame: one calibration, then for every frame a fast move of
the holder to it, a pass over that frame alone with its own exposure, and the
return of the holder. The frames, their lines and their exposures come from a
prescan (of135/meter.py, `python -m of135 prescan`).

Not the vendor's sequence and not run on the scanner. Its parts:

- the calibration and the shading lines of of135/scan.py, with the gain codes
  aiming at half of full scale (the level scan.Scan takes for exposures above
  2), so that one calibration serves every exposure;
- before a frame whose exposure differs from the one before, the shading
  table again with its level divided by the exposure (the white lines are
  those of the one calibration; the dark lines are taken in it once for every
  exposure of the plan, scan.Scan._dark_lines);
- the move: the forward move of the holder load (of135/load.py) with the fast
  table of a scan, as the quit move has it (of135/quit.py), and the feed
  length CAsic::MoveCarriage gives for the distance: two half steps per line
  of 3600 dpi less the 255 ramp steps at each end. The vendor driver moves the
  holder the same way before a scan that does not begin at the start
  (CScan::StartMove), which no recording shows;
- the pass of of135/scan.py with fewer lines (LINCNT), in quarter steps;
- the return: the chip brings the holder back by itself as after a whole pass
  (reg 0x02 = 30 has AGOHOME). That it does so from the middle of the holder
  is taken from the whole pass, where the way back takes the time of the fast
  table up to the home sensor.

What is not known and how the run deals with it:

- reg 0x101 away from the home sensor: the loader bit is expected clear and
  the feed-finished bit is accepted set or clear; reg 0x100 is read where the
  whole pass reads it and not compared;
- after the return the holder must be at the home sensor with reg 0x101 = f8
  as after a whole pass; anything else ends the run with the motor stopped;
- whether clear film far past the converter's range disturbs the pixels next
  to it.

Two more keys of a pass (of135/backtest.py, `sweeps`; not the vendor's, run
once 2026-12-07): "reverse" runs the pass with MTRREV (reg 0x02 = 34), as run once on the
scanner. "stay" makes the pass without AGOHOME (reg 0x02 = 10, with "reverse"
14): the chip does not bring the holder home after the last line, and instead
of the return the run waits for the motor to stop and reads reg 0x101. "here"
leaves out the fast move: the pass starts where the "stay" pass before it
stopped, in the other direction (003=30 is written first, the end of every
pass having written 003=20). After a "stay" pass the motor is stopped at once and reg 0x101 reads d0;
a pass can start from there (run once with 2,2,2,2).
"""

from __future__ import annotations

import time

from . import motor_tables, session, shading
from .load import _steps
from .scan import _HALF_SCALE, EXPOSURES, FLAT, QUARTER, Scan
from .sequence import BUFEMPTY, FEEDFSH, LAMP, LOADER, MOTORENB, PAUSE_AFTER_STOP, PWRBIT, REG_STATUS, SCANFSH, Aborted

RAMP_STEPS = 255          # at each end of a fast move, not counted in its feed length
FAST_STEPS_PER_SECOND = 4800
MOVE_SPARE_SECONDS = 2.0
STATUS_AT_FRAME = PWRBIT | BUFEMPTY | FEEDFSH | SCANFSH | LAMP  # 0xf4: as after the load's forward move, lamp on
LEAST_FIRST_LINE = RAMP_STEPS + 1
STOP_LIMIT_SECONDS = 3.0  # for the motor to stop after the last data of a pass that stays


def feed_steps(first_line: int) -> int:
    """Feed length of the fast move that brings line `first_line` of a whole
    pass at 3600 dpi under the sensor (CAsic::MoveCarriage: the distance in
    half steps less the two ramps)."""
    if first_line < LEAST_FIRST_LINE:
        raise ValueError(f"a frame's pass cannot begin before line {LEAST_FIRST_LINE}")
    return first_line * 2 - 2 * RAMP_STEPS


class FramePasses(Scan):
    exposures = EXPOSURES
    pause_seconds = 0.0  # wait with the motor stopped before a "here" pass; nothing is written

    def __init__(self, io, sink, passes, sleep=time.sleep, clock=time.monotonic, lamp_on: bool = False,
                 after_pass: bool = False):
        """`passes`: one dict per pass with "first_line" and "lines" (of a
        whole pass at 3600 dpi) and "exposure". `sink(number, data)` takes the
        image data of pass `number` (from 0) as it arrives."""
        super().__init__(io, None, sleep, clock, lamp_on, QUARTER, FLAT, 1, 3600, after_pass)
        self.line_gain = _HALF_SCALE
        self.passes = list(passes)
        end = session.pass_lines(3600)
        for p in self.passes:
            if not p.get("here", False):
                feed_steps(p["first_line"])
            if p["lines"] < 1 or p["first_line"] + p["lines"] > end:
                raise ValueError("a frame's pass must lie within the whole pass of %d lines" % end)
            if p["exposure"] not in self.exposures:
                raise ValueError(f"exposure must be one of {self.exposures}")
        previous = None
        for n, p in enumerate(self.passes):
            here, stay = p.get("here", False), p.get("stay", False)
            if here and (previous is None or not previous.get("stay", False)):
                raise ValueError("pass %d starts where the pass before stopped, which must be a 'stay' pass" % n)
            if previous is not None and previous.get("stay", False) and not here:
                raise ValueError("pass %d follows a 'stay' pass and must be a 'here' pass" % n)
            if here and p.get("reverse", False) == previous.get("reverse", False):
                raise ValueError("pass %d must run the other way than the pass before it" % n)
            previous = p
        if previous is not None and previous.get("stay", False):
            raise ValueError("the last pass must not 'stay': the holder must end at the home sensor")
        self.dark_exposures = {p["exposure"] for p in self.passes} - {1}
        self.frame_sink = sink
        self.away = False

    def expect(self, reg: int, *known: int) -> int:
        if self.away:
            if reg == 0x100:
                return self.read(reg)
            if reg == REG_STATUS:
                known = tuple(k & ~LOADER for k in known)
                known += tuple(k | FEEDFSH for k in known)
        return super().expect(reg, *known)

    def steps(self) -> dict:
        self._setup()
        result = self._front_end()
        result.update(self._shading(result["offsets"], result["dac_diff"]))
        loaded, done = 1, []
        for number, p in enumerate(self.passes):
            if p["exposure"] != loaded:
                self.where = "shading table for exposure %d" % p["exposure"]
                level = tuple(g // p["exposure"] for g in FLAT[1])
                self._upload_shading(shading.final_entries(result["dark_by_exposure"][p["exposure"]], result["white_lines"], level))
                loaded = p["exposure"]
            if p.get("here", False):
                self.where = "pass %d, from where the pass before stopped" % number
                paused = self.pause_seconds
                if paused > 0:
                    self.sleep(paused)
                self.text("003=30")
                self.away = True
                moved = 0.0
            else:
                moved = self._move(p["first_line"])
            self.exposure, self.pass_lines = p["exposure"], p["lines"]
            self.sink = lambda data, number=number: self.frame_sink(number, data)
            # only of135/backtest.py's passes carry these keys; reg 0x02: 30, 34, 10, 14
            self.pass_reg02 = 0x30 + (0x04 if p.get("reverse") else 0) - (0x20 if p.get("stay") else 0)
            try:
                r = self._pass()
            finally:
                self.away = False
                self.pass_reg02 = 0x30
            r.update(self._stopped() if p.get("stay") else self._return())
            if p.get("here", False) and paused > 0:
                r["pause_seconds"] = paused
            done.append({"move_seconds": moved, **r})
        return {**result, "passes": done, "lines": self.lines, "blocks": self.blocks, "status": self.status}

    def _move(self, first_line: int) -> float:
        self.where = "move to line %d" % first_line
        self.text("003=30")
        self.expect(REG_STATUS, self.lit, self.lit | FEEDFSH)
        steps = feed_steps(first_line)
        self.write((0x02, 0x18), (0xAE, 0x00), (0xAF, 0xFF), *_steps(steps))
        table = motor_tables.pack(motor_tables.FAST_AT_SCAN)
        for address in session.TABLE_FAST:
            self.upload(address, table)
        limit = (steps + 2 * RAMP_STEPS) / FAST_STEPS_PER_SECOND + MOVE_SPARE_SECONDS
        status, seconds = self.run_motor(limit)
        if status != STATUS_AT_FRAME:
            self.stop()
            raise Aborted("%s: reg 0x101 is %02x after the move, expected %02x" % (self.where, status, STATUS_AT_FRAME))
        self.sleep(PAUSE_AFTER_STOP)
        self.away = True
        self.expect(REG_STATUS, self.lit)
        return seconds

    def _stopped(self) -> dict:
        """After a pass without AGOHOME: wait for the motor to stop, read reg
        0x101, write nothing."""
        self.where = "motor stopping after a pass that stays"
        t0 = self.data_end
        while self.read(0x100) & 0x03:
            if self.clock() - t0 > STOP_LIMIT_SECONDS:
                self.stop()
                raise Aborted("the motor has not stopped %.0f s after the last data" % STOP_LIMIT_SECONDS)
        seconds = self.clock() - t0
        status = self.read(REG_STATUS)
        if status & MOTORENB:
            raise Aborted("after a pass that stays: reg 0x101 is %02x, the motor bit is set" % status)
        if status & LOADER:
            raise Aborted("after a pass that stays: reg 0x101 is %02x, the loader bit is set (holder at the home sensor?)" % status)
        return {"stop_seconds": seconds, "status_after": status}

    def _return(self) -> dict:
        try:
            return super()._return()
        except Aborted as e:
            if not self.read(REG_STATUS) & LOADER:
                raise Aborted(f"{e}; the holder is not at the home sensor") from None
            raise


def scan_frames(io, sink, passes, sleep=time.sleep, clock=time.monotonic, lamp_on: bool = False,
                after_pass: bool = False) -> dict:
    return FramePasses(io, sink, passes, sleep, clock, lamp_on, after_pass).run()
