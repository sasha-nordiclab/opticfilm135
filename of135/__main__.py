"""Command line: python -m of135 status | init | start | load | calibrate | scan | quit | session | frames

`status` only reads. `init` writes the vendor's start-up register block and the
idle values of reg 0x02/0x03; it starts neither the motor nor a scan. `start` is
the vendor driver's whole cold start (of135/start.py): with a holder at the slot
it runs the transport motor for about 1.7 s, without one nothing moves. `load`
is the vendor's holder load (of135/load.py): it waits for the holder to be
pushed in, then makes two moves of about 1.7 and 1.1 s. `calibrate` is the
vendor's front-end calibration after the load (of135/calibrate.py): lamp on,
five single-line scans with motor power off, lamp off; the lines it read are
saved under local/captures/. `scan` is the vendor's whole scan after the load
(of135/scan.py): that calibration, 128 dark and 128 white lines with motor
power off, then the pass over the whole holder at 3600 dpi (the transport
motor runs for about 200 s) and the return of the holder (about 15 s). The
image data goes to pass.raw (1.1 GB) and the six windows of the holder to
frame-1.tif ... frame-6.tif (of135/frames.py). The pass is made in quarter
steps, which the vendor does not do (quieter motor, same frames; of135/scan.py);
`--half-steps` gives the vendor's pass. After a scan that ended well
`scan` goes on with `quit` (of135/quit.py): one move of about 0.9 s brings the
holder out and the scanner goes to standby; `scan --keep` leaves that out.
`session` is `start`, `load`, `scan` and `quit` in one go. `frames` cuts a
stored pass again and does not touch the scanner.

`init` and `start` write nothing unless the scanner was just powered on; `init`
also needs a holder at the slot. `load` writes nothing unless the scanner is as
`start` leaves it with a holder in, `calibrate` and `scan` unless it is as `load`
leaves it. All but `frames` refuse to run while the vendor application has the
scanner.
"""

from __future__ import annotations

import argparse
import json
import mmap
import subprocess
import sys
import time

import usb.core

from . import init as init_seq
from pathlib import Path

from . import calibrate, frames, load, quit, scan, session, start, steptest
from .sequence import Aborted
from .tables import BASE_REGS, EXT_REGS
from .usbio import ProtocolError, ScannerNotFound, UsbIo, why_not_writable

# Registers the vendor driver itself reads while idle (config keys in
# ScanInfoVID_07B3_PID_1422.plist name the bits).
STATUS_REGS = (0x01, 0x31, 0x32, 0x35, 0x101)
STATUS_BITS = (
    ("initialised (PWRBIT)", 0x80),
    ("buffer empty (BUFEMPTY)", 0x40),
    ("feed finished (FEEDFSH)", 0x20),
    ("scan finished (SCANFSH)", 0x10),
    ("loader sensor (HOMESNR)", 0x08),
    ("lamp on (LAMPSTS)", 0x04),
    ("front end busy (FEBUSY)", 0x02),
    ("motor running (MOTORENB)", 0x01),
)


def _vendor_app_running() -> bool:
    try:
        out = subprocess.run(
            ["ps", "-axo", "comm="], capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return False
    return any("QuickScan Plus" in line for line in out.splitlines())


def collect(io: UsbIo, brequest: int) -> dict:
    dev = io.dev
    regs = {f"0x{r:03x}": io.read_reg(r, brequest) for r in STATUS_REGS}
    r101 = regs["0x101"]
    return {
        "usb": {
            "id": f"{dev.idVendor:04x}:{dev.idProduct:04x}",
            "bcdDevice": f"0x{dev.bcdDevice:04x}",
        },
        "gpio": io.read_gpio(),
        "regs": regs,
        # Status bits of reg 0x101, named as in SANE's genesys backend (GL124).
        "decoded": {name: bool(r101 & bit) for name, bit in STATUS_BITS},
    }


def run_init(io: UsbIo) -> dict:
    """Send the init block, read every written register back, go to idle."""
    before = {r: io.read_reg(r) for r in STATUS_REGS}
    for t in init_seq.init_transfers():
        io.control_out(t.value, t.index, t.data)
    readback = {reg: io.read_reg(reg) for reg, _ in (*BASE_REGS, *EXT_REGS)}
    differ = [
        (reg, want, readback[reg])
        for reg, want in (*BASE_REGS, *EXT_REGS)
        if readback[reg] != want
    ]
    if io.read_reg(0x101) & start.MOTORENB:
        for t in start.emergency_stop(io.read_reg(0x02)):
            io.control_out(*t)
    else:
        for t in init_seq.idle_transfers():
            io.control_out(t.value, t.index, t.data)
    # reg 0x101 must stay put: a changing value would mean something moves
    polls = []
    for _ in range(20):
        polls.append(io.read_reg(0x101))
        time.sleep(0.1)
    after = {r: io.read_reg(r) for r in (*STATUS_REGS, 0x02, 0x03)}
    return {
        "before": before,
        "written": len(BASE_REGS) + len(EXT_REGS),
        "differ": differ,
        "reg101_during_2s": sorted(set(polls)),
        "after": after,
    }


def run_start(io: UsbIo) -> int:
    rq = start.BREQUEST
    state = (io.read_gpio(rq), io.read_reg(0x01, rq), io.read_reg(0x03, rq), io.read_reg(0x101, rq))
    reason = start.cold_state_problem(*state)
    if reason:
        print(f"nothing sent: {reason}", file=sys.stderr)
        return 7
    print("before: gpio=%02x 001=%02x 003=%02x 101=%02x" % state)
    io.open_like_vendor()
    time.sleep(start.PAUSE_AFTER_OPEN)
    run = start.ColdStart(io)
    try:
        r = run.run()
    except start.StartAborted as e:
        print(f"stopped: {e}", file=sys.stderr)
        print("reg 0x101: " + "  ".join(f"{v:02x} ({where})" for where, v in run.status), file=sys.stderr)
        print("switch the scanner off and on before the next try", file=sys.stderr)
        return 5
    if r["holder"]:
        print(
            f"holder at the slot: start-up move took {r['move_seconds']:.3f} s "
            f"(vendor traces: {start.VENDOR_MOVE_SECONDS} s)"
        )
    else:
        print("no holder at the slot: no move, as the vendor driver")
    print("reg 0x101: " + "  ".join(f"{v:02x} ({where})" for where, v in r["status"]))
    hx = lambda d: " ".join(f"{k:03x}={v:02x}" for k, v in d.items())
    print("after:  " + hx({reg: io.read_reg(reg, rq) for reg in (*STATUS_REGS, 0x02, 0x03, 0x09)}))
    # The vendor's listening thread takes the byte the scanner sends at start;
    # left unread it waits in the scanner and `load` would take it for a push.
    waiting = []
    while (byte := io.read_interrupt(300)) is not None and len(waiting) < 8:
        waiting.append(byte)
    print("interrupt endpoint: " + (" ".join(f"{b:02x}" for b in waiting) or "nothing waiting"))
    return 0


def _status_trail(status) -> str:
    return "reg 0x101: " + "  ".join(f"{v:02x} ({where})" for where, v in status)


def run_load(io: UsbIo, wait_seconds: float) -> int:
    rq = start.BREQUEST
    read_state = lambda: tuple(io.read_reg(reg, rq) for reg in load.AFTER_START_REGS)
    reason = load.after_start_problem(read_state())
    if reason:
        print(f"nothing sent: {reason}", file=sys.stderr)
        return 7
    io.join()
    run = None
    print(f"push the holder in until it stops (waiting {wait_seconds:.0f} s for the scanner's signal)")
    try:
        if not load.wait_for_insert(io, wait_seconds):
            print("nothing sent: no insert signal came", file=sys.stderr)
            return 8
        time.sleep(load.PAUSE_AFTER_SIGNAL)
        reason = load.after_start_problem(read_state())
        if reason:
            print(f"nothing sent: {reason}", file=sys.stderr)
            return 7
        run = load.Load(io)
        r = run.run()
    except Aborted as e:
        print(f"stopped: {e}", file=sys.stderr)
        if run:
            print(_status_trail(run.status), file=sys.stderr)
        print("switch the scanner off and on before the next try", file=sys.stderr)
        return 5
    print(
        "forward %.3f s (vendor %.3f), back %.3f s (vendor %.2f), sensor back after %.3f s"
        % (r["forward_seconds"], load.FORWARD_SECONDS, r["back_seconds"], load.BACK_SECONDS,
           r["sensor_back_seconds"])
    )
    print(_status_trail(r["status"]))
    hx = lambda d: " ".join(f"{k:03x}={v:02x}" for k, v in d.items())
    print("after:  " + hx({reg: io.read_reg(reg, rq) for reg in (*load.AFTER_START_REGS, 0x33)}))
    return 0


def run_calibrate(io: UsbIo, out: Path) -> int:
    rq = start.BREQUEST
    state = tuple(io.read_reg(reg, rq) for reg in calibrate.AFTER_LOAD_REGS)
    reg03, status = io.read_reg(0x03, rq), io.read_reg(0x101, rq)
    reason = calibrate.after_load_problem(state, reg03, status)
    if reason:
        print(f"nothing sent: {reason}", file=sys.stderr)
        return 7
    io.join()
    run = calibrate.FrontEnd(io, lamp_on=reg03 == 0x30)
    try:
        r = run.run()
    except Aborted as e:
        print(f"stopped: {e}", file=sys.stderr)
        print(_status_trail(run.status), file=sys.stderr)
        r = None
    out.mkdir(parents=True, exist_ok=True)
    for name, data in run.lines.items():
        (out / (name.replace(",", "").replace(" ", "-") + ".bin")).write_bytes(data)
    hx = lambda d: " ".join(f"{k:03x}={v:02x}" for k, v in d.items())
    print("after:  " + hx({reg: io.read_reg(reg, rq) for reg in (*calibrate.AFTER_LOAD_REGS, 0x03, 0x101)}))
    print(f"{len(run.lines)} lines saved in {out}")
    if r is None:
        print("switch the scanner off and on before the next try", file=sys.stderr)
        return 5
    print("black at unit gain:  %s at offset 0x80, %s at 0xff -> offsets %s" % (*r["black_unit"], r["pre_offsets"]))
    print("white line:          %s -> gain codes %s" % (r["white"], r["gains"]))
    print("black at that gain:  %s at offset 0x80, %s at 0xff -> offsets %s" % (*r["black_gain"], r["offsets"]))
    print(_status_trail(r["status"]))
    return 0


def run_frames(raw: Path, out: Path, offset: int = 0, dpi: int | None = None) -> int:
    """Cut the windows of the holder out of a stored pass. Without `dpi` the
    resolution along the holder is told from the number of lines."""
    size = raw.stat().st_size - offset
    if size < session.LINE_BYTES:
        print(f"{raw}: no image data", file=sys.stderr)
        return 6
    out.mkdir(parents=True, exist_ok=True)
    with open(raw, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        view = memoryview(m)
        samples = frames.words(view[offset : offset + session.SCAN_LINES * session.LINE_BYTES])
        try:
            dpi = dpi or frames.dpi_of(samples)
            print(f"{raw}: {frames.line_count(samples)} lines of {session.pass_lines(dpi)}, {dpi} dpi")
            saved = frames.save(samples, out, dpi=dpi)
        finally:
            samples.release()
            view.release()
    if not saved:
        print("no whole window of the holder in this data", file=sys.stderr)
        return 6
    return 0


def run_scan(io: UsbIo, out: Path, step_select: int = scan.QUARTER, levels=scan.FLAT, exposure: int = scan.EXPOSURE,
             dpi: int = 3600) -> int:
    rq = start.BREQUEST
    state = tuple(io.read_reg(reg, rq) for reg in calibrate.AFTER_LOAD_REGS)
    reg03, status = io.read_reg(0x03, rq), io.read_reg(0x101, rq)
    reason = calibrate.after_load_problem(state, reg03, status)
    if reason:
        print(f"nothing sent: {reason}", file=sys.stderr)
        return 7
    io.join()
    out.mkdir(parents=True, exist_ok=True)
    raw = out / "pass.raw"
    lines = session.pass_lines(dpi)
    total = lines * session.LINE_BYTES
    got = 0
    r = None
    with open(raw, "wb") as f:
        def sink(data: bytes) -> None:
            nonlocal got
            f.write(data)
            before, got = got, got + len(data)
            if got * 20 // total != before * 20 // total:
                print(f"pass: {got * 100 // total} %", flush=True)

        run = scan.Scan(io, sink, lamp_on=reg03 == 0x30, step_select=step_select, levels=levels, exposure=exposure, dpi=dpi)
        try:
            r = run.run()
        except Aborted as e:
            print(f"stopped: {e}", file=sys.stderr)
            print(_status_trail(run.status), file=sys.stderr)
    for name, data in {**run.lines, **run.blocks}.items():
        (out / (name.replace(",", "").replace(" ", "-") + ".bin")).write_bytes(data)
    hx = lambda d: " ".join(f"{k:03x}={v:02x}" for k, v in d.items())
    print("after:  " + hx({reg: io.read_reg(reg, rq) for reg in (*calibrate.AFTER_LOAD_REGS, 0x03, 0x101)}))
    print(f"{raw}: {got // session.LINE_BYTES} lines of {lines}")
    if r is None:
        print("switch the scanner off and on before the next try", file=sys.stderr)
        return 5
    print("gain codes %s, offsets %s for the dark lines and %s for the pass" % (r["gains"], r["dark_offsets"], r["scan_offsets"]))
    print("pass %.1f s, holder back %.1f s after the last data" % (r["pass_seconds"], r["return_seconds"]))
    return run_frames(raw, out, dpi=dpi)


def run_quit(io: UsbIo) -> int:
    rq = start.BREQUEST
    read_state = lambda: tuple(io.read_reg(reg, rq) for reg in quit.AFTER_SCAN_REGS)
    reason = quit.after_scan_problem(read_state())
    if reason:
        print(f"nothing sent: {reason}", file=sys.stderr)
        return 7
    io.join()
    run = quit.Quit(io)
    hx = lambda d: " ".join(f"{k:03x}={v:02x}" for k, v in d.items())
    try:
        r = run.run()
    except Aborted as e:
        print(f"stopped: {e}", file=sys.stderr)
        print(_status_trail(run.status), file=sys.stderr)
        print("after:  " + hx(dict(zip(quit.AFTER_SCAN_REGS, read_state()))), file=sys.stderr)
        return 5
    print("move %.3f s (vendor %.2f)" % (r["move_seconds"], quit.MOVE_SECONDS))
    print(_status_trail(r["status"]))
    print("after:  " + hx(dict(zip(quit.AFTER_SCAN_REGS, read_state()))))
    print("switch the scanner off and on before the next start")
    return 0


def run_steptest(io: UsbIo, step_select: int) -> int:
    """The trial move of of135/steptest.py; not a vendor sequence."""
    rq = start.BREQUEST
    read_state = lambda: tuple(io.read_reg(reg, rq) for reg in calibrate.AFTER_LOAD_REGS)
    reason = steptest.after_load_problem(read_state(), io.read_reg(0x03, rq), io.read_reg(0x101, rq))
    if reason is None and io.read_reg(0xA0, rq) != steptest.REG_A0[steptest.HALF]:
        reason = "reg 0x0a0 is not 09"
    if reason:
        print(f"nothing sent: {reason}", file=sys.stderr)
        return 7
    io.join()
    run = steptest.StepTest(io, step_select)
    hx = lambda d: " ".join(f"{k:03x}={v:02x}" for k, v in d.items())
    after = lambda: hx({**dict(zip(calibrate.AFTER_LOAD_REGS, read_state())), 0xA0: io.read_reg(0xA0, rq), 0x101: io.read_reg(0x101, rq)})
    try:
        r = run.run()
    except Aborted as e:
        print(f"stopped: {e}", file=sys.stderr)
        print(_status_trail(run.status), file=sys.stderr)
        print("after:  " + after(), file=sys.stderr)
        print("switch the scanner off and on before the next try", file=sys.stderr)
        return 5
    print(
        "forward %.3f s (planned %.2f), back %.3f s, sensor back after %.3f s"
        % (r["forward_seconds"], steptest.MOVE_SECONDS, r["back_seconds"], r["sensor_back_seconds"])
    )
    print(_status_trail(r["status"]))
    print("after:  " + after())
    return 0


def run_scan_and_eject(io: UsbIo, out: Path, step_select: int = scan.QUARTER, levels=scan.FLAT,
                       exposure: int = scan.EXPOSURE, dpi: int = 3600) -> int:
    """The scan, then the quit move that brings the holder out. After a scan
    that did not end well nothing more is sent."""
    return run_scan(io, out, step_select, levels, exposure, dpi) or run_quit(io)


def run_session(io: UsbIo, out: Path, wait_seconds: float, steps=None, step_select: int = scan.QUARTER,
                levels=scan.FLAT, exposure: int = scan.EXPOSURE, dpi: int = 3600) -> int:
    """start, load, scan and quit one after the other; the first step that
    does not end well ends the session. Each step checks the scanner's state
    itself before it sends anything."""
    steps = steps or (
        ("start", lambda: run_start(io)),
        ("load", lambda: run_load(io, wait_seconds)),
        ("scan", lambda: run_scan(io, out, step_select, levels, exposure, dpi)),
        ("quit", lambda: run_quit(io)),
    )
    for name, step in steps:
        print(f"--- {name}", flush=True)
        code = step()
        if code:
            print(f"session ended at {name}", file=sys.stderr)
            return code
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="of135")
    sub = parser.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status", help="read scanner state (read-only)")
    st.add_argument("--json", action="store_true")
    st.add_argument(
        "--brequest",
        type=lambda s: int(s, 0),
        default=0x04,
        help="bRequest for register reads (0x04 Windows driver, 0xA0 macOS driver)",
    )
    sub.add_parser("init", help="write the start-up registers (no motion)")
    sub.add_parser("start", help="the vendor's cold start (moves the holder if one is in)")
    ld = sub.add_parser("load", help="the vendor's holder load, after start (two moves)")
    ld.add_argument("--wait", type=float, default=60.0, help="seconds to wait for the holder")
    sub.add_parser("calibrate", help="the vendor's front-end calibration, after load (no motion)")
    sc = sub.add_parser("scan", help="the vendor's whole scan, after load (moves the holder through and back), then the holder comes out")
    sc.add_argument("--out", type=Path, help="directory for pass.raw and the pictures (default local/scans/<time>)")
    sc.add_argument("--half-steps", action="store_true", help="the pass in half steps as the vendor makes it (default: quarter steps, a quieter motor)")
    sc.add_argument("--keep", action="store_true", help="leave the holder inside: do not send the quit move after the scan")
    sc.add_argument("--vendor-levels", action="store_true", help="calibration levels as the vendor has them (default: white lines kept below full scale, so that the scanner evens out the light across the film)")
    sc.add_argument("--exposure", type=int, choices=scan.EXPOSURES, help="exposure of a line in the pass, in units of the vendor's (default 2: less noise in dense film, a pass of 7 minutes; 1 is the vendor's, 3.5 minutes; above 1 for negatives only)")
    sc.add_argument("--dpi", type=int, choices=session.PASS_DPIS, default=3600, help="resolution of the pictures (default 3600). Below it the holder moves faster, in half steps: 300 dpi is a pass of 17 s at exposure 1. Not a setting seen in a recording of the vendor's program")
    sc.add_argument("--open-light", action="store_true", help="for a pass over an empty holder: open light brought to 3/4 of full scale instead of above it (not a vendor setting)")
    se = sub.add_parser("session", help="start, load, scan and quit in one go (scanner just switched on)")
    se.add_argument("--wait", type=float, default=120.0, help="seconds to wait for the holder")
    se.add_argument("--out", type=Path, help="directory for pass.raw and the pictures (default local/scans/<time>)")
    se.add_argument("--half-steps", action="store_true", help="the pass in half steps as the vendor makes it (default: quarter steps, a quieter motor)")
    se.add_argument("--vendor-levels", action="store_true", help="calibration levels as the vendor has them")
    se.add_argument("--exposure", type=int, choices=scan.EXPOSURES, help="exposure of a line in the pass, in units of the vendor's (default 2: less noise in dense film, a pass of 7 minutes; 1 is the vendor's, 3.5 minutes; above 1 for negatives only)")
    se.add_argument("--dpi", type=int, choices=session.PASS_DPIS, default=3600, help="resolution of the pictures (default 3600); below it the holder moves faster, in half steps")
    sub.add_parser("quit", help="the vendor's quit after a scan (one holder move, standby)")
    stp = sub.add_parser("steptest", help="trial, not a vendor move: 6 mm at the speed of the pass and back, after load")
    stp.add_argument("steps", choices=("half", "quarter"))
    fr = sub.add_parser("frames", help="cut the pictures out of a stored pass (no scanner needed)")
    fr.add_argument("raw", type=Path, help="pass.raw of a scan")
    fr.add_argument("--out", type=Path, help="directory for the pictures (default: next to the pass)")
    fr.add_argument("--offset", type=int, default=0, help="where the pass begins in the file, in bytes")
    fr.add_argument("--dpi", type=int, choices=session.PASS_DPIS, help="resolution of the pass along the holder (default: told from the number of lines)")
    args = parser.parse_args(argv)
    if args.cmd in ("scan", "session"):
        other_levels = args.vendor_levels or getattr(args, "open_light", False)
        if other_levels and (args.exposure or 1) > 1:
            parser.error("--exposure above 1 goes with the default levels only")
        if args.exposure is None:
            args.exposure = 1 if other_levels else scan.EXPOSURE

    if args.cmd == "frames":
        return run_frames(args.raw, args.out or args.raw.parent, args.offset, args.dpi)

    if _vendor_app_running():
        print("QuickScan Plus is running; quit it first.", file=sys.stderr)
        return 3
    try:
        io = UsbIo.open()
    except ScannerNotFound as e:
        print(e, file=sys.stderr)
        return 2
    try:
        if args.cmd == "start":
            return run_start(io)
        if args.cmd == "load":
            return run_load(io, args.wait)
        if args.cmd == "calibrate":
            stamp = time.strftime("%Y%m%d-%H%M%S")
            return run_calibrate(io, Path("local/captures") / f"calibrate-{stamp}")
        if args.cmd == "scan":
            out = args.out or Path("local/scans") / time.strftime("%Y%m%d-%H%M%S")
            select = scan.HALF if args.half_steps or args.dpi != 3600 else scan.QUARTER
            levels = scan.OPEN_LIGHT if args.open_light else None if args.vendor_levels else scan.FLAT
            return (run_scan if args.keep else run_scan_and_eject)(io, out, select, levels, args.exposure, args.dpi)
        if args.cmd == "session":
            out = args.out or Path("local/scans") / time.strftime("%Y%m%d-%H%M%S")
            return run_session(io, out, args.wait,
                               step_select=scan.HALF if args.half_steps or args.dpi != 3600 else scan.QUARTER,
                               levels=None if args.vendor_levels else scan.FLAT, exposure=args.exposure, dpi=args.dpi)
        if args.cmd == "quit":
            return run_quit(io)
        if args.cmd == "steptest":
            return run_steptest(io, steptest.QUARTER if args.steps == "quarter" else steptest.HALF)
        if args.cmd == "init":
            reason = why_not_writable(io.read_gpio(), io.read_reg(0x01), io.read_reg(0x101))
            if reason:
                print(f"nothing sent: {reason}", file=sys.stderr)
                return 7
        if args.cmd == "init":
            r = run_init(io)
            hx = lambda d: " ".join(f"{k:03x}={v:02x}" for k, v in d.items())
            print(f"before: {hx(r['before'])}")
            print(f"written and read back: {r['written']} registers, {len(r['differ'])} read back differently")
            for reg, want, got in r["differ"]:
                print(f"  reg {reg:03x}: wrote {want:02x}, reads {got:02x}")
            print("reg 0x101 over 2 s: " + " ".join(f"{v:02x}" for v in r["reg101_during_2s"]))
            print(f"after:  {hx(r['after'])}")
            return 0
        report = collect(io, args.brequest)
    except ProtocolError as e:
        print(f"protocol error: {e}", file=sys.stderr)
        return 4
    except usb.core.USBError as e:
        print(f"usb error: {e}", file=sys.stderr)
        return 4
    finally:
        io.close()

    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(f"scanner {report['usb']['id']}  firmware {report['usb']['bcdDevice']}")
    print(f"gpio  0x{report['gpio']:02x}")
    for name, value in report["regs"].items():
        print(f"reg {name} = 0x{value:02x}")
    for name, value in report["decoded"].items():
        print(f"{name}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
