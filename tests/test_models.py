"""Two models: which is found, what may be written to it, and the settings
of a mode as resolved from the vendor's files (skipped where those files are
not at hand; they are not part of the repository)."""

import contextlib
import io
import unittest
from pathlib import Path

from optiscan import __main__ as cli
from optiscan import models, session, tables, usbio

FILES = Path(__file__).resolve().parent.parent / "local/vendor-copy/OpticFilm135i-2.8.8.2"
HAVE_FILES = all((FILES / m.config).exists() for m in models.MODELS.values())


class Dev:
    idVendor, bcdDevice = 0x07B3, 0x0100

    def __init__(self, product):
        self.idProduct, self.sent = product, []

    def ctrl_transfer(self, kind, request, value, index, data, timeout=None):
        self.sent.append((kind, value, index, data))
        if kind == 0xC0:
            return [0x00, 0x55][:data]
        return len(data)

    def write(self, endpoint, data, timeout=None):
        self.sent.append(("bulk", data))
        return len(data)

    def set_configuration(self, n):
        self.sent.append(("configuration", n))


class WhichScanner(unittest.TestCase):
    def test_models(self):
        self.assertEqual(models.by_product(0x1422).name, "OpticFilm 135")
        self.assertTrue(models.OF135.writable)
        self.assertFalse(models.OF135I.writable)
        self.assertEqual(usbio.PRODUCT_ID, 0x1422)

    def test_the_135_is_written_to_as_before(self):
        dev = Dev(0x1422)
        usbio.UsbIo(dev).control_out(0x83, 0, bytes([0x03, 0x20]))
        self.assertEqual(dev.sent, [(0x40, 0x83, 0, bytes([0x03, 0x20]))])

    def test_the_135i_is_read_and_never_written(self):
        dev = Dev(0x1436)
        scanner = usbio.UsbIo(dev)
        self.assertEqual(scanner.model, models.OF135I)
        self.assertEqual(scanner.read_reg(0x101), 0x00)
        for write in (lambda: scanner.control_out(0x83, 0, bytes([0x03, 0x20])),
                      lambda: scanner.bulk_out(b"\x00" * 8),
                      scanner.open_like_vendor):
            with self.assertRaises(usbio.MotionRefused):
                write()
        self.assertEqual([op[0] for op in dev.sent], [0xC0])  # the one read

    def run_cli(self, product, *argv):
        dev = Dev(product)
        saved = cli._vendor_app_running, cli.UsbIo
        scanner = usbio.UsbIo(dev)
        scanner.close = lambda: None
        cli._vendor_app_running = lambda: False
        cli.UsbIo = type("Found", (), {"open": staticmethod(lambda: scanner)})
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(list(argv))
        finally:
            cli._vendor_app_running, cli.UsbIo = saved
        return code, out.getvalue(), err.getvalue(), dev

    def test_commands_on_a_135i(self):
        code, out, _, dev = self.run_cli(0x1436, "status")
        self.assertEqual(code, 0)
        self.assertIn("OpticFilm 135i  07b3:1436", out)
        self.assertIn("read only", out)
        self.assertTrue(all(op[0] == 0xC0 for op in dev.sent))
        for command in (["start"], ["load"], ["init"], ["scan"], ["quit"], ["calibrate"], ["session"],
                        ["sweep"], ["frametest"], ["backtest"], ["prescan"], ["steptest", "half"]):
            code, _, err, dev = self.run_cli(0x1436, *command)
            self.assertEqual((code, dev.sent), (5, []), command)
            self.assertIn("only `status` works", err)

    def test_status_names_the_135(self):
        code, out, _, _ = self.run_cli(0x1422, "status")
        self.assertEqual(code, 0)
        self.assertIn("OpticFilm 135  07b3:1422", out)
        self.assertNotIn("read only", out)


@unittest.skipUnless(HAVE_FILES, "the vendor's settings files are not at hand")
class FromTheVendorFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.of135 = models.load(FILES / models.OF135.config)
        cls.of135i = models.load(FILES / models.OF135I.config)

    def test_start_up_tables_of_the_135(self):
        got = models.resolve(self.of135)
        self.assertEqual(sorted((r, v) for r, v in got.regs.items() if r < 0x100), sorted(tables.BASE_REGS))
        self.assertEqual(sorted((r, v) for r, v in got.regs.items() if r >= 0x100), sorted(tables.EXT_REGS))
        self.assertEqual(sorted(got.afe.items()), sorted(tables.AFE_REGS))

    def test_scan_mode_of_the_135_is_what_the_recordings_send(self):
        got = models.resolve(self.of135, "Negative", "Color", "3600").regs
        sent = {int(k, 16): int(v, 16) for line in session.SCAN_MODE_TABLE for k, v in (w.split("=") for w in line.split())}
        self.assertEqual(set(got) - set(sent), set())
        differ = {r: (got.get(r), v) for r, v in sent.items() if got.get(r) != v}
        # the driver itself clears the exposure registers and bit 5 of reg 0x0b
        self.assertEqual(differ, {0x0B: (0x6C, 0x4C), **{r: (None, 0) for r in range(0x8A, 0x93)}})

    def test_what_the_135i_has_different(self):
        ours, theirs = models.resolve(self.of135), models.resolve(self.of135i)
        self.assertEqual({r: v for r, v in theirs.regs.items() if ours.regs.get(r) != v}, models.OF135I_START)
        self.assertEqual(set(theirs.regs), set(ours.regs))
        self.assertEqual(ours.afe, theirs.afe)
        mode = "Negative", "Color", "3600"
        ours, theirs = models.resolve(self.of135, *mode), models.resolve(self.of135i, *mode)
        self.assertEqual({r: v for r, v in theirs.regs.items() if ours.regs.get(r) != v}, models.OF135I_SCAN_MODE)
        self.assertEqual({r: v for r, v in theirs.afe.items() if ours.afe.get(r) != v}, models.OF135I_AFE)
        names = set(ours.named) | set(theirs.named)
        self.assertEqual({n: (ours.named.get(n), theirs.named.get(n)) for n in names
                          if ours.named.get(n) != theirs.named.get(n)}, models.OF135I_NAMED)
        self.assertEqual((self.of135["Motor"]["Curve"], self.of135i["Motor"]["Curve"]), models.OF135I_MOTOR_CURVE)

    def test_7200_across_is_a_mode_of_the_135i(self):
        got = models.resolve(self.of135i, "Negative", "Color", "7200")
        self.assertEqual(got.named["SENSORSPEED"], "1")
        speed1 = {int(k, 16): int(v, 16) for swap in session.SPEED1.values() for k, v in (w.split("=") for w in swap.split())}
        speed1[0x32] = 0x1F
        self.assertEqual({r: got.regs[r] for r in speed1}, speed1)


if __name__ == "__main__":
    unittest.main()
