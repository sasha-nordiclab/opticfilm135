"""The whole scan must do, transfer for transfer, what the vendor driver did in
the two recordings, from the scan request to the holder being back."""

import struct
import unittest
from pathlib import Path

from of135 import load, scan, sequence, session, shading, start
from test_afe import TRACES
from test_calibrate import RECORDINGS, image_data
from test_session import flatten
from trace_io import TraceIo, interrupts

CAPTURES = Path(__file__).parent.parent / "captures"
DARK, WHITE = (500, 600, 610), (60000, 61000, 62000)


def block(level) -> bytes:
    return struct.pack("<HHH", *level) * session.LINE_PIXELS * session.SHADING_LINES


def run(name: str):
    log, lamp_on = RECORDINGS[name]
    path = CAPTURES / log
    io = TraceIo(path)
    start.cold_start(io, sleep=io.sleep, clock=io.clock)
    io.seek(interrupts(path)[1])
    io.sleep(load.PAUSE_AFTER_SIGNAL)
    load.load(io, sleep=io.sleep, clock=io.clock, lamp_on=lamp_on)
    request = next(i for i in range(io.pos, len(io.items)) if io.items[i][1:4] == ("IN", 0x8E, 0))
    io.seek(io.items[request - 3][0])
    before = len(io.sent)
    io.image_data = image_data(TRACES[name]) + [block(DARK), block(WHITE)]
    got = [0]

    def sink(data):
        got[0] += len(data)

    result = scan.scan(io, sink, sleep=io.sleep, clock=io.clock, lamp_on=lamp_on)
    return io, result, io.sent[before:], got[0]


class MatchesRecordings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = {name: run(name) for name in TRACES}

    def test_transfers(self):
        for name, t in TRACES.items():
            with self.subTest(name):
                io, result, sent, got = self.runs[name]
                self.assertEqual(result["dark_offsets"], t["dark"])
                self.assertEqual(result["scan_offsets"], t["scan"])
                self.assertEqual(got, 36219 * 31104)
                reg = lambda v: v if v >= 0 else 0x100 | -v
                dark = shading.dark_entries(list(DARK) * session.LINE_PIXELS)
                final = shading.final_entries(list(DARK) * session.LINE_PIXELS, list(WHITE) * session.LINE_PIXELS)
                cal = session.Calibration(
                    tuple(map(reg, t["coarse"])), tuple(t["gains"]), tuple(map(reg, t["zero"])),
                    tuple(t["dark"]), tuple(t["scan"]), shading.pack(dark)[0], shading.pack(final)[0],
                )
                ops = session.scan_setup() + session.calibrate_front_end(cal)
                ops += session.calibrate_shading(cal) + session.scan_pass()
                want = [op for op in flatten(ops) if op[0] != "BULKIN"]
                self.assertEqual(len(sent), len(want))
                self.assertEqual(sent, want)

    def test_times(self):
        for name in TRACES:
            with self.subTest(name):
                io, result, _, _ = self.runs[name]
                self.assertAlmostEqual(result["pass_seconds"], 203, delta=3)
                self.assertAlmostEqual(result["return_seconds"], 15.4, delta=0.2)
                self.assertEqual(result["status"][-1][1], 0xF8)

    def test_pauses_are_the_vendors(self):
        # in the first recording the application was busy after the pass and
        # the driver's polls came late; the second shows the driver's own pauses
        io = self.runs["2026-12-07 full strip"][0]
        ours = [(gap, pause) for gap, pause in io.pauses if pause][-7:]
        self.assertEqual([round(p, 3) for _, p in ours], [0.3, 0.012, 0.012, 0.1, 0.014, 0.013, 0.52])
        for gap, pause in ours:
            self.assertAlmostEqual(pause, gap, delta=0.006)

    def test_motor_runs_only_in_the_pass(self):
        io, result, sent, _ = self.runs["2026-12-07 full strip"]
        starts = [i for i, op in enumerate(sent) if op == ("OUT", *sequence.START)]
        self.assertEqual(len(starts), 8)
        reg02 = None
        at_start = []
        for i, op in enumerate(sent):
            if op[0] == "OUT" and op[1] == 0x83:
                pairs = dict(zip(op[3][0::2], op[3][1::2]))
                reg02 = pairs.get(0x02, reg02)
            if i in starts:
                at_start.append(reg02)
        self.assertEqual(at_start, [0x00] * 7 + [0x30])


if __name__ == "__main__":
    unittest.main()
