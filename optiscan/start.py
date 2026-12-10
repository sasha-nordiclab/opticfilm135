"""The vendor driver's cold start, step for step.

What Plustek's application does when it opens a scanner that was just switched
on, in the same order and with the same pauses (four USB traces: captures/
2026-12-06-usbtrace-3600, 2026-12-07-full-strip-3600, 2026-12-07-relaunch/
1-holder and 2026-12-07-no-holder-start; tests/test_start.py replays all four):

1. start-up registers, front end; status read
2. start-up registers again; lamp off, front end again
3. standby bit pulsed, both loader sensors read
4. with a holder at the slot: the start-up move, 6690 motor steps
5. back to idle

Without a holder the vendor makes no move, and neither does this.

The move is made in the step of optiscan/moves.py: the vendor's half steps in the
replays, eighth steps in the commands (`--half-step-moves` gives the vendor's).

Left out: the vendor's SPI flash requests (wValue 0x8b: an identification read
in steps 1, 2 and 5, a read of six blocks in step 2). The pauses they sit in are
kept. The vendor also listens on the interrupt endpoint from a second thread;
that is not part of this sequence.

Every reply is compared with what the scanner answered in the traces. On the
first different reply the sequence stops and writes nothing more, except a motor
stop if the motor bit is set.

Both branches have run on the scanner (2026-12-07): without a holder nothing
moved, with one the move took 1.666 s, and the state afterwards was the one the
vendor leaves. The motor stop sent on an abort has not been needed and is not
verified. Never send it to a scanner that is already initialised (docs/protocol.md, "Safety"); `cold_state_problem` checks that.

A holder left deeper than the load puts it (a pass cut short by the power
button) reads d0 instead of d8 with the home sensor selected. The vendor
driver does not look at that read: the loader sensor is its only condition
for the start-up move (`CScanApi::Register`). So this goes on too, and the
move brings the holder an inch outwards; `beyond_home` in the result says it
happened. That is how `python -m optiscan eject` gets a holder out. Not in a
recording; on the scanner 2026-12-07 the start stopped at this read, before
this was let through.
"""

from __future__ import annotations

import time

from . import moves
from .sequence import (  # noqa: F401  (re-exported: tests and __main__ use them from here)
    BREQUEST, BUFEMPTY, FEEDFSH, HOME_SENSOR, LOADER, LOADER_INTERRUPT, MOTORENB,
    PAUSE_AFTER_STOP, PWRBIT, REG_STATUS, SCANFSH, STANDBY, START, TABLE_ADDRESSES,
    Aborted, BEFORE_ANY_WRITE, Bulk, Sequence, Write, emergency_stop,
)
from .tables import BASE_REGS, EXT_REGS

STATUS_HOLDER = PWRBIT | BUFEMPTY | SCANFSH | LOADER  # 0xd8
STATUS_NO_HOLDER = PWRBIT | BUFEMPTY | SCANFSH        # 0xd0

# What reg 0x31 and 0x32 read back in the traces, with and without a holder.
PINS = {True: (0xF7, 0x9F), False: (0xFF, 0x9B)}

FEED_STEPS = 6690
VENDOR_MOVE_SECONDS = 1.667
TIME_LIMIT_SECONDS = 3.0

# Pauses, seconds. Measured between the transfers around them in the traces.
PAUSE_AFTER_OPEN = 0.100       # USBInterfaceOpen to the first transfer
PAUSE_AFTER_RESET = 0.103      # 100 ms and the flash identification read
PAUSE_AFTER_FRONT_END = 0.053
PAUSE_BETWEEN_PASSES = 0.100
PAUSE_FLASH_READ = 0.013       # the vendor reads six flash blocks here
PAUSE_STANDBY = 0.011

StartAborted = Aborted


def cold_state_problem(gpio: int, reg01: int, reg03: int, reg101: int) -> str | None:
    """Reason not to send the cold start, or None right after power-on.

    Power-on state, read on this scanner: gpio 00, reg 0x01 = 00, reg 0x03 = 8f,
    reg 0x101 = 48 with a holder at the slot and 40 without. gpio 01 with the
    same registers is a byte waiting on the interrupt endpoint (seen 2026-12-07
    after power-on with the holder left loaded); it is let through. The start-up
    registers sent to a scanner in any other state can run the motor on their
    own; the vendor application has the same fault.
    """
    if reg101 & MOTORENB:
        return "the motor is running (reg 0x101 bit 0)"
    state = (reg01, reg03, reg101 & ~LOADER)
    if gpio not in (0x00, 0x01) or state != (0x00, 0x8F, 0x40):
        return (
            "the scanner is not in its power-on state (gpio %02x, reg 0x01 = %02x, "
            "0x03 = %02x, 0x101 = %02x); switch it off and on first"
            % (gpio, reg01, reg03, reg101)
        )
    return None


IDLE_MOTOR_REGS = (
    (0x02, 0x58), (0x3D, 0x00), (0x3E, 0x00), (0x3F, 0x01), (0x7D, 0x00),
    (0x7E, 0x75), (0x7F, 0x30), (0x1C, 0x00), (0x8A, 0x00), (0x8B, 0x00),
    (0x8C, 0x00), (0x8D, 0x00), (0x8E, 0x00), (0x8F, 0x00), (0x90, 0x00),
    (0x91, 0x00), (0x92, 0x00),
)


class ColdStart(Sequence):
    def __init__(self, io, sleep=time.sleep, clock=time.monotonic):
        super().__init__(io, sleep, clock)
        self.holder: bool | None = None
        self.beyond_home = False  # the holder is deeper in than the home sensor
        self.move_seconds: float | None = None

    def steps(self) -> dict:
        self._registers_first_pass()
        self._registers_second_pass()
        self._sensors()
        if self.holder:
            self._startup_move()
        self._to_idle()
        return {"holder": self.holder, "beyond_home": self.beyond_home,
                "move_seconds": self.move_seconds, "status": self.status}

    def _registers_first_pass(self) -> None:
        self.where = BEFORE_ANY_WRITE
        if self.io.read_gpio(BREQUEST) not in (0x00, 0x01):  # 01: an interrupt byte waits
            raise Aborted(BEFORE_ANY_WRITE + ": gpio is not 00 or 01")
        self.expect(0x03, 0x8F)
        self.expect(0x03, 0x8F)
        self.where = "first register pass"
        self.write((0x0E, 0x00))
        self.write(*BASE_REGS, *EXT_REGS)
        self.end_access()
        self.sleep(PAUSE_AFTER_RESET)
        self.write((0x0A, 0x48))
        self.front_end()
        self.sleep(PAUSE_AFTER_FRONT_END)
        status = self.expect(REG_STATUS, STATUS_HOLDER, STATUS_NO_HOLDER)
        self.holder = bool(status & LOADER)
        self.idle_status = status
        self.sleep(PAUSE_BETWEEN_PASSES)

    def _registers_second_pass(self) -> None:
        self.where = "second register pass"
        self.write(*BASE_REGS, *EXT_REGS)
        self.end_access()
        self.sleep(PAUSE_FLASH_READ)
        self.expect(REG_STATUS, self.idle_status)
        self.expect(REG_STATUS, self.idle_status)
        self.write((0x03, 0x00))  # lamp off
        self.front_end()
        self.buffer_state()

    def _sensors(self) -> None:
        self.where = "sensors"
        reg31, reg32 = PINS[self.holder]
        # standby bit low for 10 ms
        self.set_bit(STANDBY, False, reg31)
        self.sleep(PAUSE_STANDBY)
        self.set_bit(STANDBY, True, reg31 & ~STANDBY[1])
        # home sensor: with this bit low, reg 0x101 bit 3 is set with or without a holder
        self.set_bit(HOME_SENSOR, False, reg32)
        # clear only with a holder deeper in than the load leaves it; bit 2 of
        # reg 0x32 follows the sensor (99 for 9d, read on the scanner)
        at_home = (STATUS_HOLDER, STATUS_NO_HOLDER) if self.holder else (STATUS_HOLDER,)
        self.beyond_home = self.expect(REG_STATUS, *at_home) == STATUS_NO_HOLDER
        self.write((0x36, 0xFC))
        self.write((0x33, 0x8E))
        # loader sensor: bit 3 now says whether a holder is at the slot
        self.set_bit(HOME_SENSOR, True, 0x99 if self.beyond_home else 0x9D)
        self.expect(REG_STATUS, self.idle_status)

    def _startup_move(self) -> None:
        self.where = "start-up move"
        table = moves.table(250)
        self.write((0x09, 0x08))
        moves.prepare(self)
        self.write((0x02, 0x18), *moves.ramp(), *moves.feed(FEED_STEPS))
        for address in TABLE_ADDRESSES:
            self.upload(address, table)
        status, self.move_seconds = self.run_motor(TIME_LIMIT_SECONDS)
        if not status & FEEDFSH:
            self.stop()
            raise Aborted("start-up move: the motor stopped before the feed was finished")
        self.sleep(PAUSE_AFTER_STOP)
        self.write((0x09, 0x00))

    def _to_idle(self) -> None:
        self.where = "back to idle"
        reg31, reg32 = PINS[self.holder]
        self.set_bit(LOADER_INTERRUPT, True, reg32)
        self.expect(0x03, 0x00)
        if self.holder:  # after the move: motor registers back to their idle values
            self.write(*IDLE_MOTOR_REGS)
        self.end_access()
        self.buffer_state()
        self.expect(REG_STATUS, self.idle_status)
        self.write((0x03, 0x00))
        self.set_bit(STANDBY, True, reg31)


def cold_start(io, sleep=time.sleep, clock=time.monotonic) -> dict:
    return ColdStart(io, sleep, clock).run()


# ---- the start-up move again, from the state the cold start leaves ----
# Reg 0x31 read b3 for f7 after a start while the Eject button was being pressed (2026-12-10 12:24, the app's reads
# between presses; byte 44 is that button on the interrupt endpoint): bits 6 and 2 low while it is held. A reading,
# not from the vendor's driver.
BUTTON_BITS = 0x44
OUT_MOVES_MOST = 12  # an inch each; a holder is about ten inches long


def held(reg31: int) -> bool:
    """Whether reg 0x31 says the Eject button is held now (see BUTTON_BITS)."""
    return not reg31 & BUTTON_BITS


def after_start_problem(state: tuple) -> str | None:
    """load.after_start_problem with the button bits of reg 0x31 let through: reason not to make the move, or None
    if `state` (the values of load.AFTER_START_REGS) is what the cold start with a holder leaves."""
    from . import load
    i = load.AFTER_START_REGS.index(0x31)
    if state[i] | BUTTON_BITS == load.AFTER_START[i]:
        state = (*state[:i], load.AFTER_START[i], *state[i + 1:])
    return load.after_start_problem(state)


class OutMove(ColdStart):
    """The start-up move again (FEED_STEPS outwards, BACKSCAN, the same table), then the motor registers back to
    what the cold start leaves, so that it can be made again. For a holder that the cold start brought an inch out
    of a place deeper than the home sensor (a pass that stopped on its way), instead of switching the scanner off
    and on for every inch. Not the vendor's: its driver makes this move once per power-on. `held` in the result:
    reg 0x31 after the move says the Eject button is held; `holder`: the loader sensor still sees the holder."""

    def steps(self) -> dict:
        from . import load
        self.where = BEFORE_ANY_WRITE
        reason = after_start_problem(tuple(self.read(reg) for reg in load.AFTER_START_REGS))
        if reason:
            raise Aborted(f"{BEFORE_ANY_WRITE}: {reason}")
        self.holder, self.idle_status = True, load.STATUS_IDLE
        self._startup_move()
        self.where = "back to idle"
        self.write(*IDLE_MOTOR_REGS)
        self.end_access()
        self.buffer_state()
        status = self.read(REG_STATUS)
        if status & MOTORENB:
            self.stop()
            raise Aborted(f"{self.where}: reg 0x101 is {status:02x}, the motor bit is set")
        return {"holder": bool(status & LOADER), "held": held(self.read(0x31)), "move_seconds": self.move_seconds,
                "status": status}


def out_move(io, sleep=time.sleep, clock=time.monotonic) -> dict:
    return OutMove(io, sleep, clock).run()
