"""The vendor driver's holder load, step for step.

When the holder is pushed in until it stops, the scanner sends one byte, 0x08,
on its interrupt endpoint. The vendor waits 500 ms (config LoaderDelayTime) and
then makes two moves with the home sensor selected (reg 0x32 bit 1 low):

1. forward 6690 steps; the home sensor bit of reg 0x101 drops after 0.70 s
2. back with a step count far larger than needed (71490); the chip stops the
   motor by itself 0.12 s after the sensor bit returns, about 1.1 s in all

Written from the two recordings of a scan (captures/2026-12-06-usbtrace-3600
and 2026-12-07-full-strip-3600); tests/test_load.py replays both. In the second
the vendor switched the lamp on with the load and rewrote the whole register
table for it; `lamp_on` reproduces that, the default is the first recording.

The moves are made in the step of optiscan/moves.py (the vendor's half steps in
the replays, eighth steps in the commands; `--half-step-moves`): reg 0xa0, the
ramp 0xae/0xaf, the feed lengths and the tables change with it, nothing else.

Limits on the moves: the first must end within 3 s with the feed finished and
the sensor bit clear; in the second the sensor bit must be back within 1.25 s
and the motor off within 1.6 s (2.5 s and 3 s after the eject, where the holder
may stand deeper). Past a limit the motor stop is sent, which is
not verified on this scanner.

Run on the scanner once (2026-12-07), with the times of the recordings. It is
for a scanner left by the cold start with a holder (optiscan/start.py;
`after_start_problem` checks that) or, as the vendor driver does after its
eject, by the eject of optiscan/quit.py (`after_eject_problem`; written
2026-12-10, not run on the scanner).
"""

from __future__ import annotations

import time

from . import moves
from .sequence import (
    BREQUEST, BUFEMPTY, FEEDFSH, HOME_SENSOR, LAMP, LOADER, MOTORENB, PAUSE_AFTER_STOP,
    PWRBIT, REG_STATUS, SCANFSH, TABLE_ADDRESSES, Aborted, Sequence,
)
from .tables import BASE_REGS, EXT_REGS

INSERT_SIGNAL = 0x08       # first value of the config's ButtonID
PAUSE_AFTER_SIGNAL = 0.500  # LoaderDelayTime "500"

FORWARD_STEPS = 6690
BACK_STEPS = 71490
FORWARD_SECONDS, BACK_SECONDS = 1.666, 1.12  # in the recordings
FORWARD_LIMIT_SECONDS = 3.0
SENSOR_BACK_LIMIT_SECONDS = 1.25  # the sensor bit returned after 0.99 and 1.01 s
BACK_LIMIT_SECONDS = 1.6
# After the eject the holder may start deeper in than at the slot after the cold start: the eject leaves it half an
# inch out of the home sensor (3090 steps, about 0.8 s of a move) and it is pushed in from there. The vendor's load
# has no limit of its own on the way back (it waits 1.5 s for the motor and goes on, the chip stops the move at the
# home sensor); a load after the eject stopped 2026-12-10 23:04 with the sensor bit not back after 1.25 s. A guess
# from that one stop, not measured: the limits below give the way back 1.25 s more.
AFTER_EJECT_SENSOR_BACK_LIMIT_SECONDS = 2.5
AFTER_EJECT_BACK_LIMIT_SECONDS = 3.0

STATUS_IDLE = PWRBIT | BUFEMPTY | SCANFSH | LOADER  # 0xd8
REG31, REG32, REG100 = 0xF7, 0x9F, 0xF0             # what these read with a holder in

# State the cold start leaves with a holder in: (0x01, 0x02, 0x03, 0x09, 0x31,
# 0x32, 0x100, 0x101), read on the scanner 2026-12-07. The GPIO read is not part
# of it: it is 01 while a byte waits unread on the interrupt endpoint, else 00.
AFTER_START = (0x22, 0x58, 0x00, 0x00, REG31, REG32, REG100, STATUS_IDLE)
AFTER_START_REGS = (0x01, 0x02, 0x03, 0x09, 0x31, 0x32, 0x100, 0x101)

# State the eject leaves (optiscan/quit.py, `eject`), with the holder pushed in again: as after the cold start but for
# reg 0x02 (18, the value of the eject's move; the load writes its own) and the feed-finished bit of the status (the
# move's). With the holder out the loader bit of the status is clear. From the quit read on the scanner 2026-12-07
# (0x01 = 22, 0x02 = 18, 0x32 = 9f, 0x101 = f8; 0x31 = 77 there, the standby the eject leaves out), not read after an
# eject itself.
AFTER_EJECT = (0x22, 0x18, 0x00, 0x00, REG31, REG32, REG100, STATUS_IDLE | FEEDFSH)


def _steps(n: int) -> tuple:
    return ((0x3D, n >> 16), (0x3E, (n >> 8) & 0xFF), (0x3F, n & 0xFF))


def after_start_problem(state: tuple) -> str | None:
    """Reason not to send the load, or None if `state` (the values of
    AFTER_START_REGS) is what the cold start leaves with a holder in."""
    if state[-1] & MOTORENB:
        return "the motor is running (reg 0x101 bit 0)"
    if tuple(state) != AFTER_START:
        names = [f"{reg:#05x}" for reg in AFTER_START_REGS]
        differ = ", ".join(
            f"{name} = {got:02x} (want {want:02x})"
            for name, got, want in zip(names, state, AFTER_START)
            if got != want
        )
        return "the scanner is not as the cold start with a holder leaves it: " + differ
    return None


def after_eject_problem(state: tuple, holder: bool | None = True) -> str | None:
    """Reason not to load, or None if `state` (the values of AFTER_START_REGS) is what the eject leaves: with the
    holder at the slot (`holder` True), out (False) or either (None). The button bits of reg 0x31 are let through,
    as after the cold start."""
    from .start import BUTTON_BITS
    want = list(AFTER_EJECT)
    got = list(state)
    i = AFTER_START_REGS.index(0x31)
    if got[i] | BUTTON_BITS == want[i]:
        got[i] = want[i]
    k = AFTER_START_REGS.index(0x101)
    if holder is None or holder is False:
        allowed = (want[k], want[k] & ~LOADER) if holder is None else (want[k] & ~LOADER,)
        if got[k] in allowed:
            got[k] = want[k]
    differ = ", ".join(f"{reg:#05x} = {g:02x} (want {w:02x})" for reg, g, w in zip(AFTER_START_REGS, got, want) if g != w)
    return "the scanner is not as the eject leaves it: " + differ if differ else None


def wait_for_insert(io, seconds: float, clock=time.monotonic, drop_others: bool = False) -> bool:
    """Wait for the insert signal on the interrupt endpoint. `io.read_interrupt`
    returns one byte, or None when nothing came in its timeout. Another byte
    stops the wait, as no recording has one; with `drop_others` (after the
    eject, where the person may press a button of the scanner) it is let pass."""
    end = clock() + seconds
    while clock() < end:
        got = io.read_interrupt(500)
        if got is None:
            continue
        if got != INSERT_SIGNAL:
            if drop_others:
                continue
            raise Aborted(f"interrupt endpoint sent {got:02x}, the recordings have 08")
        return True
    return False


class Load(Sequence):
    def __init__(self, io, sleep=time.sleep, clock=time.monotonic, lamp_on: bool = False, after_eject: bool = False):
        super().__init__(io, sleep, clock)
        self.lamp_on = lamp_on
        # after the eject (after_eject_problem) the status has the feed-finished bit of the eject's move; the moves of
        # the load write their own registers, so nothing else differs
        self.idle_at_start = (STATUS_IDLE, STATUS_IDLE | FEEDFSH) if after_eject else (STATUS_IDLE,)
        if after_eject:
            self.sensor_back_limit, self.back_limit = AFTER_EJECT_SENSOR_BACK_LIMIT_SECONDS, AFTER_EJECT_BACK_LIMIT_SECONDS
        self.forward_seconds: float | None = None
        self.back_seconds: float | None = None
        self.sensor_back_seconds: float | None = None

    def steps(self) -> dict:
        self.expect(REG_STATUS, *self.idle_at_start)
        self.set_bit(HOME_SENSOR, False, REG32)
        self.where = "load"
        self.expect(0x100, REG100)
        self.expect(REG_STATUS, *self.idle_at_start)
        self._forward()
        self._back()
        self._lights()
        return {
            "forward_seconds": self.forward_seconds,
            "back_seconds": self.back_seconds,
            "sensor_back_seconds": self.sensor_back_seconds,
            "status": self.status,
        }

    def _registers(self) -> None:
        moves.prepare(self)
        feed = ((0x02, 0x18), *moves.ramp(), *moves.feed(FORWARD_STEPS))
        if not self.lamp_on:
            self.write(*feed)
            return
        # the whole table as the driver holds it by now: lamp on, the feed
        # values in place, reg 0x32 left out, 0xae/0xaf at the end
        changed = {0x03: 0x30, 0xA0: moves.reg_a0(), **dict(feed)}
        table = [(reg, changed.get(reg, value)) for reg, value in BASE_REGS if reg != 0x32]
        self.write(*table, *moves.ramp(), *EXT_REGS)

    def _upload_tables(self) -> None:
        table = moves.table(250)
        for address in TABLE_ADDRESSES:
            self.upload(address, table)

    def _forward(self) -> None:
        self.where = "load, forward"
        lamp = LAMP if self.lamp_on else 0
        self._registers()
        self._upload_tables()
        status, self.forward_seconds = self.run_motor(FORWARD_LIMIT_SECONDS)
        left_sensor = PWRBIT | BUFEMPTY | FEEDFSH | SCANFSH | lamp  # 0xf0: feed finished, sensor bit clear
        if status != left_sensor:
            self.stop()
            raise Aborted(
                "load, forward: reg 0x101 is %02x after the move, the vendor traces have %02x"
                % (status, left_sensor)
            )
        self.sleep(PAUSE_AFTER_STOP)
        self.expect(REG_STATUS, left_sensor)

    sensor_back_limit, back_limit = SENSOR_BACK_LIMIT_SECONDS, BACK_LIMIT_SECONDS  # the trial of optiscan/movetest.py has its own

    def _back(self) -> None:
        self.where = "load, back to the home sensor"
        lamp = LAMP if self.lamp_on else 0
        moves.prepare(self)
        self.write(
            (0x02, 0x1C), *moves.feed(BACK_STEPS), (0x7D, 0x00), (0x7E, 0x75), (0x7F, 0x30),
            (0x1C, 0x00), (0x8A, 0x00), (0x8B, 0x00), (0x8C, 0x00), (0x8D, 0x00), (0x8E, 0x00),
            (0x8F, 0x00), (0x90, 0x00), (0x91, 0x00), (0x92, 0x00), *moves.ramp(),
        )
        self._upload_tables()

        def watch(status: int, seconds: float) -> str | None:
            if status & LOADER:
                if self.sensor_back_seconds is None:
                    self.sensor_back_seconds = seconds
            elif seconds > self.sensor_back_limit:
                return "the home sensor bit is not back after %.2f s (the move in took %.2f s)" % (self.sensor_back_limit, self.forward_seconds or 0)
            return None

        status, self.back_seconds = self.run_motor(self.back_limit, watch)
        self.idle_status = STATUS_IDLE | lamp
        if status != self.idle_status:
            self.stop()
            raise Aborted(
                "load, back: reg 0x101 is %02x after the move, the vendor traces have %02x"
                % (status, self.idle_status)
            )
        self.sleep(PAUSE_AFTER_STOP)

    def _lights(self) -> None:
        self.where = "after the load"
        for pair in ((0x36, 0xFC), (0x3A, 0x00), (0x36, 0xFC), (0x33, 0x0E)):
            self.write(pair)
        self.expect(REG_STATUS, self.idle_status)
        self.expect(0x31, REG31)
        self.expect(0x31, REG31)
        self.expect(0x100, REG100)
        self.expect(REG_STATUS, self.idle_status)


def load(io, sleep=time.sleep, clock=time.monotonic, lamp_on: bool = False, after_eject: bool = False) -> dict:
    return Load(io, sleep, clock, lamp_on, after_eject).run()
