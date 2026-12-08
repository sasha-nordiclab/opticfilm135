"""The whole pass at sensor speed 1 (of135/widescan.py) against the model of
the scanner of test_speedtest.py. Not run on the scanner: this shows what the
sequence sends and in which order, not that the scanner agrees. The pass is
cut to LINES lines (the real one is 36219 lines of 62208 bytes)."""

import unittest

from of135 import scan, session, shading, widescan
from of135.speedtest import SPEED2_BACK
from test_speedtest import SPEED1, SPEED2, Speed1Model

LINES = 40
STILL_BYTES = 64 * 62208


class Short(widescan.WideScan):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.pass_lines = LINES


class WideModel(Speed1Model):
    """Also keeps the registers at the start of every scan without the motor."""

    def __init__(self):
        super().__init__()
        self.still_regs = []

    def start(self):
        before = len(self.still)
        regs = dict(self.regs)
        super().start()
        if len(self.still) > before:
            self.still_regs.append(regs)


def run_wide(exposure, dpi=3600, step_select=scan.QUARTER):
    model, got = WideModel(), {}

    def sink(data):
        got["bytes"] = got.get("bytes", 0) + len(data)

    run = Short(model, sink, sleep=model.sleep, clock=model.clock, levels=scan.FLAT, exposure=exposure,
                dpi=dpi, step_select=step_select)
    result = run.run()
    return model, run, result, got


def writes(model, reg, since=0, until=None):
    return [e[2] for e in model.log[since:until] if e[:2] == ("w", reg)]


class Exposure1(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model, cls.wide, cls.result, cls.got = run_wide(1)

    def test_set_up_has_the_registers_of_speed_1(self):
        first = self.model.log.index(("start", 0x03))
        for reg, value in SPEED1.items():
            self.assertIn(value, writes(self.model, int(reg, 16), 0, first), reg)

    def test_every_start_is_mode_03_and_nothing_is_uploaded(self):
        starts = [e[1] for e in self.model.log if e[0] == "start"]
        self.assertTrue(starts)
        self.assertEqual(set(starts), {0x03})
        self.assertEqual((self.model.tables, self.model.shading), (0, []))
        self.assertEqual([s["shading"] for s in self.model.still], [False] * len(self.model.still))

    def test_the_still_scans(self):
        stills = self.model.still
        self.assertEqual([(s["lines"], s["width"], s["lperiod"], s["lamp"]) for s in stills[-2:]],
                         [(64, 10368, 14000, 0x20), (64, 10368, 14000, 0x30)])
        dark, white = self.model.still_regs[-2:]
        for regs in (dark, white):
            self.assertEqual(regs[0x02], 0x00)  # motor power off
            self.assertEqual((regs[0x86], regs[0x87], regs[0x29], regs[0x2A]), (0x28, 0xA3, 0x3E, 0xB7))
        self.assertEqual(sorted(self.result["blocks"]), ["dark lines", "white lines"])
        for name, data in self.result["blocks"].items():
            self.assertEqual(len(data), STILL_BYTES, name)
        self.assertEqual(self.wide.still_bytes, STILL_BYTES)
        self.assertEqual(sorted(self.result["still_seconds"], key=str), [1, "white"])
        self.assertEqual(len(self.result["dark_offsets"]), 3)

    def test_the_pass(self):
        p = self.model.at_pass[-1]
        self.assertEqual((p["mode"], p["width"], p["bytes"]), (0x03, 10368, LINES * 62208))
        self.assertEqual(self.got["bytes"], LINES * 62208)
        self.assertEqual(self.model.passes[-1]["lines"], LINES)
        regs = p["regs"]
        self.assertEqual((regs[0x86], regs[0x87], regs[0x29], regs[0x2A]), (0x28, 0xA3, 0x3E, 0xB7))
        table = scan.scan_table(scan.QUARTER, 1, 3600)
        self.assertEqual(regs[0x2B], scan.buffer_select(table, 14000, 62208))
        self.assertEqual(self.model.passes[-1]["lperiod"], 14000)
        self.assertEqual(self.model.three(0x25), LINES)
        for reg, value in SPEED1.items():
            self.assertEqual(regs[int(reg, 16)], value, reg)

    def test_the_registers_of_speed_2_are_back(self):
        m = self.model
        self.assertEqual(m.regs[0x32], 0x9D)
        self.assertEqual(writes(m, 0x32)[-1], 0x9D)
        for reg, value in SPEED2.items():
            self.assertEqual(m.regs[int(reg, 16)], value, reg)
        self.assertEqual(len(SPEED2_BACK), len(session.SPEED1) - 1)
        self.assertEqual(self.wide.sensor_speed, 2)

    def test_the_result_and_info(self):
        self.assertEqual(self.result["lines"], self.wide.lines)
        self.assertIn("still_seconds", self.result)
        self.assertIn("dark_offsets", self.result)
        info = widescan.info(self.wide)
        self.assertEqual((info["line_pixels"], info["dpi"], info["exposure"], info["still_lines"]), (10368, 3600, 1, 64))
        self.assertEqual((info["dark"], info["dark_white"], info["white"]), ("dark lines", "dark lines", "white lines"))
        self.assertEqual(len(info["targets"]), 3)


class Exposure2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model, cls.wide, cls.result, cls.got = run_wide(2)

    def test_a_second_dark_block_at_the_line_period_of_the_pass(self):
        m = self.model
        stills = m.still[-3:]
        self.assertEqual([(s["lines"], s["lperiod"], s["lamp"]) for s in stills],
                         [(64, 14000, 0x20), (64, 28000, 0x20), (64, 14000, 0x30)])
        self.assertEqual(sorted(self.result["blocks"]), ["dark lines", "dark lines, exposure 2", "white lines"])
        for regs in m.still_regs[-3:]:
            self.assertEqual((regs[0x02], regs[0x86], regs[0x87], regs[0x29], regs[0x2A]), (0, 0x28, 0xA3, 0x3E, 0xB7))
        # 14000 is written again after the long block, before the white lines
        self.assertEqual(sorted(self.result["still_seconds"], key=str), [1, 2, "white"])
        # 14000 is put back after the long block: the white lines start with it
        lperiod = lambda regs: int.from_bytes(bytes(regs[r] for r in (0x7D, 0x7E, 0x7F)), "big")
        self.assertEqual([lperiod(r) for r in m.still_regs[-3:]], [14000, 28000, 14000])
        self.assertEqual(lperiod(m.regs), 28000)  # the pass's own, written after the white lines

    def test_the_pass(self):
        m = self.model
        self.assertEqual(m.passes[-1]["lperiod"], 28000)
        self.assertEqual(m.at_pass[-1]["bytes"], LINES * 62208)
        table = scan.scan_table(scan.QUARTER, 2, 3600)
        self.assertEqual(m.at_pass[-1]["regs"][0x2B], scan.buffer_select(table, 28000, 62208))
        self.assertEqual(m.regs[0x32], 0x9D)
        self.assertEqual(widescan.info(self.wide)["dark"], "dark lines, exposure 2")


class Dpi7200(unittest.TestCase):
    def test_quarter_steps_and_the_line_count(self):
        model, run, result, got = run_wide(1, dpi=7200)
        self.assertEqual(run.dpi, 7200)
        self.assertEqual(got["bytes"], LINES * 62208)
        self.assertEqual(model.at_pass[-1]["mode"], 0x03)
        self.assertEqual(widescan.info(run)["dpi"], 7200)


class Refusals(unittest.TestCase):
    def test_levels_none(self):
        with self.assertRaises(ValueError):
            widescan.WideScan(None, None, levels=None)

    def test_dpi(self):
        for dpi in (300, 1200, 1800):
            with self.subTest(dpi), self.assertRaises(ValueError):
                widescan.WideScan(None, None, levels=scan.FLAT, dpi=dpi)

    def test_dpi_7200_is_accepted(self):
        w = widescan.WideScan(None, None, levels=scan.FLAT, dpi=7200, step_select=scan.QUARTER)
        self.assertEqual((w.dpi, w.sensor_speed), (7200, 1))


if __name__ == "__main__":
    unittest.main()
