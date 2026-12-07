"""The session command runs its steps in order and ends at the first that fails."""

import contextlib
import io
import unittest
from pathlib import Path

from of135 import __main__ as cli
from of135 import scan


def session(codes: dict) -> tuple[int, list]:
    ran = []

    def step(name):
        def run():
            ran.append(name)
            return codes.get(name, 0)
        return name, run

    steps = [step(name) for name in ("start", "load", "scan", "quit")]
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        code = cli.run_session(None, Path("unused"), 1.0, steps)
    return code, ran


class Session(unittest.TestCase):
    def test_all_steps_in_order(self):
        self.assertEqual(session({}), (0, ["start", "load", "scan", "quit"]))

    def test_ends_at_the_first_failure(self):
        self.assertEqual(session({"load": 8}), (8, ["start", "load"]))
        self.assertEqual(session({"scan": 5}), (5, ["start", "load", "scan"]))

    def test_real_steps_are_the_four_commands(self):
        calls = []
        names = ("run_start", "run_load", "run_scan", "run_quit")
        saved = {name: getattr(cli, name) for name in names}
        try:
            for name in names:
                setattr(cli, name, lambda *a, name=name: calls.append((name, a)) or 0)
            with contextlib.redirect_stdout(io.StringIO()):
                code = cli.run_session("io", Path("out"), 7.0)
        finally:
            for name, f in saved.items():
                setattr(cli, name, f)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [
            ("run_start", ("io",)), ("run_load", ("io", 7.0)),
            ("run_scan", ("io", Path("out"), 2, scan.FLAT, 2, 3600)), ("run_quit", ("io",)),
        ])


class ScanAndEject(unittest.TestCase):
    def run_with(self, scan_code: int) -> tuple[int, list]:
        calls = []
        saved = cli.run_scan, cli.run_quit
        cli.run_scan = lambda *a: calls.append(("scan", a)) or scan_code
        cli.run_quit = lambda *a: calls.append(("quit", a)) or 0
        try:
            code = cli.run_scan_and_eject("io", Path("out"))
        finally:
            cli.run_scan, cli.run_quit = saved
        return code, calls

    def test_quit_follows_a_good_scan(self):
        self.assertEqual(self.run_with(0), (0, [("scan", ("io", Path("out"), 2, scan.FLAT, 2, 3600)), ("quit", ("io",))]))

    def test_nothing_follows_a_scan_that_failed(self):
        self.assertEqual(self.run_with(5), (5, [("scan", ("io", Path("out"), 2, scan.FLAT, 2, 3600))]))


class Flags(unittest.TestCase):
    """What the scan command asks for, without a scanner."""

    def asked(self, *argv):
        class Io:
            open = classmethod(lambda cls: cls())
            close = lambda self: None

        calls = []
        names = ("_vendor_app_running", "UsbIo", "run_scan", "run_scan_and_eject", "run_session")
        saved = {name: getattr(cli, name) for name in names}
        cli._vendor_app_running, cli.UsbIo = (lambda: False), Io
        cli.run_scan = lambda io, out, *a: calls.append(("scan", *a)) or 0
        cli.run_scan_and_eject = lambda io, out, *a: calls.append(("scan and eject", *a)) or 0
        cli.run_session = lambda io, out, wait, **k: calls.append(("session", k["step_select"], k["levels"], k["exposure"], k["dpi"])) or 0
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                cli.main(list(argv))
        finally:
            for name, f in saved.items():
                setattr(cli, name, f)
        return calls

    def test_defaults(self):
        self.assertEqual(self.asked("scan"), [("scan and eject", scan.QUARTER, scan.FLAT, 2, 3600)])
        self.assertEqual(self.asked("session"), [("session", scan.QUARTER, scan.FLAT, 2, 3600)])

    def test_the_vendors_pass(self):
        self.assertEqual(self.asked("scan", "--half-steps", "--vendor-levels", "--keep"), [("scan", scan.HALF, None, 1, 3600)])
        self.assertEqual(self.asked("scan", "--exposure", "1"), [("scan and eject", scan.QUARTER, scan.FLAT, 1, 3600)])

    def test_a_lower_resolution_is_made_in_half_steps(self):
        self.assertEqual(self.asked("scan", "--dpi", "300", "--exposure", "1"),
                         [("scan and eject", scan.HALF, scan.FLAT, 1, 300)])
        self.assertEqual(self.asked("session", "--dpi", "600"), [("session", scan.HALF, scan.FLAT, 2, 600)])
        with self.assertRaises(SystemExit):
            self.asked("scan", "--dpi", "500")

    def test_open_light_keeps_the_vendors_exposure(self):
        self.assertEqual(self.asked("scan", "--open-light"), [("scan and eject", scan.QUARTER, scan.OPEN_LIGHT, 1, 3600)])

    def test_longer_exposure_needs_the_default_levels(self):
        with self.assertRaises(SystemExit):
            self.asked("scan", "--vendor-levels", "--exposure", "2")


class SecondScan(unittest.TestCase):
    """A scan from the state a pass leaves is asked for by name only."""

    def asked(self, *argv):
        class Io:
            open = classmethod(lambda cls: cls())
            close = lambda self: None

        calls = []
        names = ("_vendor_app_running", "UsbIo", "run_scan", "run_quit", "run_meter")
        saved = {name: getattr(cli, name) for name in names}
        cli._vendor_app_running, cli.UsbIo = (lambda: False), Io
        cli.run_scan = lambda io, out, *a, **k: calls.append(("scan", *a, k)) or 0
        cli.run_quit = lambda io: calls.append(("quit",)) or 0
        cli.run_meter = lambda raw, out=None: calls.append(("meter", raw.name, out is not None)) or 0
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                cli.main(list(argv))
        finally:
            for name, f in saved.items():
                setattr(cli, name, f)
        return calls

    def test_scan_after_a_pass(self):
        self.assertEqual(self.asked("scan", "--after-pass", "--exposure", "3"),
                         [("scan", scan.QUARTER, scan.FLAT, 3, 3600, {"after_pass": True}), ("quit",)])
        self.assertEqual(self.asked("scan", "--keep"), [("scan", scan.QUARTER, scan.FLAT, 2, 3600, {})])

    def test_prescan_is_a_quick_pass_that_keeps_the_holder_and_measures(self):
        quick = ("scan", scan.HALF, scan.FLAT, 1, 300)
        self.assertEqual(self.asked("prescan"), [(*quick, {"after_pass": False}), ("meter", "pass.raw", True)])
        self.assertEqual(self.asked("prescan", "--after-pass")[0], (*quick, {"after_pass": True}))


if __name__ == "__main__":
    unittest.main()
