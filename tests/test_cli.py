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
            ("run_scan", ("io", Path("out"), 2, scan.FLAT)), ("run_quit", ("io",)),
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
        self.assertEqual(self.run_with(0), (0, [("scan", ("io", Path("out"), 2, scan.FLAT)), ("quit", ("io",))]))

    def test_nothing_follows_a_scan_that_failed(self):
        self.assertEqual(self.run_with(5), (5, [("scan", ("io", Path("out"), 2, scan.FLAT))]))


if __name__ == "__main__":
    unittest.main()
