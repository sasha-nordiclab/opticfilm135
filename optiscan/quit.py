"""What the vendor driver does when the application quits after a scan, step
for step: lamp off, the sensor block, one holder move of 3090 steps with
BACKSCAN set, standby.

Written from the two recordings of a scan; tests/test_quit.py replays both,
reads and pauses included. The move is the driver's `HolderHomeCarriage`, the
same as the start-up move of optiscan/start.py, with the step count and the table
the driver has after a scan. It follows a whole scan (optiscan/scan.py);
`after_scan_problem` checks that. The eject (no standby) may also follow the
load (`after_load_problem`), as the vendor's eject button. The three
clear-halt requests the vendor sends last are left out.

The move is made in the step of optiscan/moves.py (half steps as recorded, eighth
steps in the commands; `--half-step-moves`).

Run on the scanner once, 2026-12-07: the move took 0.915 s and brought the
holder out to the slot (docs/protocol.md,
"Quit after a scan"). It leaves the chip initialised (reg 0x31 = 77), so
the cold start cannot follow without the scanner being switched off and on.
"""

from __future__ import annotations

import time

from . import moves
from .load import STATUS_IDLE
from .scan import STATUS_BACK, STATUS_BACK_ANY_CUT, STATUS_BACK_AT_ONCE, STATUS_BACK_CUT
from .sequence import (
    FEEDFSH, HOME_SENSOR, LOADER, MOTORENB, PAUSE_AFTER_STOP, REG_STATUS, STANDBY,
    TABLE_ADDRESSES, Aborted, Sequence,
)

STEPS = 3090
MOVE_SECONDS = 0.92       # in the recordings
TIME_LIMIT_SECONDS = 2.0
REG31, REG32 = 0xF7, 0x9D  # what these read after a scan

# State a whole scan leaves, read on the scanner 2026-12-07 and the same in
# both recordings where the vendor read it.
AFTER_SCAN_REGS = (0x01, 0x02, 0x03, 0x09, 0x31, 0x32, 0x33, 0x100, 0x101)
AFTER_SCAN = (0x22, 0x30, 0x20, 0x00, REG31, REG32, 0x0E, 0xF0, STATUS_BACK)


# What a pass ended early may leave once the chip has brought the holder home (seen once on the scanner, 2026-12-09,
# read before the registers that follow a holder return were written): reg 0x33 = 2e for 0e, and the status without
# its "scan finished" bit. Either is taken, alone or together.
AFTER_CUT_SCAN = {0x33: (0x2E,), 0x101: (STATUS_BACK_CUT, STATUS_BACK_AT_ONCE)}


# State the holder load leaves (optiscan/load.py, read on the scanner 2026-12-07 and 2026-12-10 23:17), in the order of
# AFTER_SCAN_REGS: as after a scan but for reg 0x02 (the load's 1c), the lamp register (00) and the status (no
# feed-finished bit). The vendor's eject button makes its move from there too ("Interrupt bytes and the eject").
AFTER_LOAD = (0x22, 0x1C, 0x00, 0x00, REG31, REG32, 0x0E, 0xF0, STATUS_IDLE)


def _released(state: tuple) -> tuple:
    """`state` (the values of AFTER_SCAN_REGS) with reg 0x31 as if the Eject button were let go: a held button clears
    two bits of it (start.BUTTON_BITS), and the editor ejects on that button's byte while it is still held."""
    from .start import BUTTON_BITS
    i = AFTER_SCAN_REGS.index(0x31)
    return (*state[:i], REG31, *state[i + 1:]) if state[i] | BUTTON_BITS == REG31 else state


def after_load_problem(state: tuple) -> str | None:
    """Reason not to eject, or None if `state` (the values of AFTER_SCAN_REGS) is what the holder load leaves. The
    button bits of reg 0x31 are let through."""
    state = _released(state)
    if state[-1] & MOTORENB:
        return "the motor is running (reg 0x101 bit 0)"
    differ = ", ".join(f"{reg:#05x} = {got:02x} (want {want:02x})" for reg, got, want in zip(AFTER_SCAN_REGS, state, AFTER_LOAD) if got != want)
    return "the scanner is not as the holder load leaves it: " + differ if differ else None


def after_scan_problem(state: tuple) -> str | None:
    """Reason not to start, or None if `state` (the values of AFTER_SCAN_REGS)
    is what a whole scan leaves, or a pass ended early. The button bits of reg 0x31 are let through: the standby
    quit refuses a held button itself (Driver.quit), the eject reads it as it is."""
    state = _released(state)
    if state[-1] & MOTORENB:
        return "the motor is running (reg 0x101 bit 0)"
    differ = ", ".join(
        f"{reg:#05x} = {got:02x} (want {want:02x})"
        for reg, got, want in zip(AFTER_SCAN_REGS, state, AFTER_SCAN)
        if got != want and got not in AFTER_CUT_SCAN.get(reg, ())
    )
    return "the scanner is not as a whole scan leaves it: " + differ if differ else None


class Quit(Sequence):
    """`standby` False: the eject (see `eject`): the same writes and move, the standby bit of reg 0x31 left alone."""

    def __init__(self, io, sleep=time.sleep, clock=time.monotonic, standby: bool = True, after_load: bool = False):
        super().__init__(io, sleep, clock)
        self.move_seconds: float | None = None
        self.standby = standby
        self.after_load = after_load  # from the state the holder load leaves (after_load_problem), not a scan's

    def steps(self) -> dict:
        back = (STATUS_IDLE,) if self.after_load else STATUS_BACK_ANY_CUT  # the others after a pass ended early
        self.where = "lamp off"
        self.write((0x03, 0x00))
        self.write((0x03, 0x00))
        if self.standby:
            self.set_bit(STANDBY, False, REG31)
        else:  # read as the standby write reads it, nothing written; the Eject button may still be held
            from .start import BUTTON_BITS
            self.expect(0x31, *sorted({REG31 & ~bits for bits in (0, BUTTON_BITS & 0x40, BUTTON_BITS & 0x04, BUTTON_BITS)}))
        self.where = "sensors"
        self.expect(REG_STATUS, *back)
        self.set_bit(HOME_SENSOR, False, REG32)
        self.expect(REG_STATUS, *back)
        self.write((0x36, 0xFC))
        self.write((0x33, 0x8E))
        self.set_bit(HOME_SENSOR, True, REG32)
        self.expect(REG_STATUS, *back)
        self._move()
        if self.standby:
            self.set_bit(STANDBY, False, REG31 & ~STANDBY[1])
        return {"move_seconds": self.move_seconds, "status": self.status}

    def _move(self) -> None:
        self.where = "quit move"
        table = moves.table(400)
        self.write((0x09, 0x08))
        moves.prepare(self)
        self.write((0x02, 0x18), *moves.ramp(), *moves.feed(STEPS))
        for address in TABLE_ADDRESSES:
            self.upload(address, table)

        def watch(status: int, seconds: float) -> str | None:
            if not status & LOADER:
                return "the loader sensor bit dropped; in the recordings it stays set"
            return None

        status, self.move_seconds = self.run_motor(TIME_LIMIT_SECONDS, watch)
        if not status & FEEDFSH:
            self.stop()
            raise Aborted("quit move: the motor stopped before the feed was finished")
        self.sleep(PAUSE_AFTER_STOP)
        self.write((0x09, 0x00))


def quit(io, sleep=time.sleep, clock=time.monotonic) -> dict:
    return Quit(io, sleep, clock).run()


def eject(io, sleep=time.sleep, clock=time.monotonic, after_load: bool = False) -> dict:
    """The quit without the standby: what the vendor driver's eject does inside a session (docs/protocol.md,
    "Interrupt bytes and the eject": the same half inch out with BACKSCAN, no standby, nothing initialised again;
    the driver goes on waiting for the next holder and loads it the same way). The chip stays out of standby
    (reg 0x31 = f7), so optiscan/load.py can load the next holder without the scanner being switched off and on
    (`load.after_eject_problem`). Written 2026-12-10; not run on the scanner."""
    return Quit(io, sleep, clock, standby=False, after_load=after_load).run()
