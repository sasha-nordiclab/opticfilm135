"""Command line: python -m of135 status | init

`status` only reads. `init` writes the vendor's start-up register block and the
idle values of reg 0x02/0x03; it starts neither the motor nor a scan. Both
refuse to run while the vendor application has the scanner.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

from . import init as init_seq
from .tables import BASE_REGS, EXT_REGS
from .usbio import ProtocolError, ScannerNotFound, UsbIo

# Registers the vendor driver itself reads while idle (config keys in
# ScanInfoVID_07B3_PID_1422.plist name the bits).
STATUS_REGS = (0x01, 0x31, 0x32, 0x35, 0x101)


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
    r32, r101, r31 = regs["0x032"], regs["0x101"], regs["0x031"]
    return {
        "usb": {
            "id": f"{dev.idVendor:04x}:{dev.idProduct:04x}",
            "bcdDevice": f"0x{dev.bcdDevice:04x}",
        },
        "gpio": io.read_gpio(),
        "regs": regs,
        # Bit meanings as named by the vendor config, not verified by us yet.
        "decoded": {
            "holder_sensor (0x101 & 0x08)": bool(r101 & 0x08),
            "loader_home_sensor (0x32 & 0x02, active low)": not (r32 & 0x02),
            "loader_interrupt (0x32 & 0x01)": bool(r32 & 0x01),
            "standby_bit (0x31 & 0x80)": bool(r31 & 0x80),
        },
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
    args = parser.parse_args(argv)

    if _vendor_app_running():
        print("QuickScan Plus is running; quit it first.", file=sys.stderr)
        return 3
    try:
        io = UsbIo.open()
    except ScannerNotFound as e:
        print(e, file=sys.stderr)
        return 2
    try:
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
