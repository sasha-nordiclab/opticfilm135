"""The scanner side of the film scanner application: no HTTP in here.

A Station owns one Driver (optiscan/driver.py), or a SimulatedDriver, and one
worker thread. The worker runs one job at a time and all USB access happens
on it. The page polls snapshot() and strip_rows(). A job runs exactly the one
driver method its button names: nothing is chained, and nothing is sent to
the scanner unless the person pressed that button. snapshot() and strip_rows()
only return what is stored; they never touch USB.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from optiscan import frames, scan as scan_seq, session  # noqa: E402
from optiscan.driver import Busy, Driver, Refused, ScanOptions, Stopped, VendorAppRunning  # noqa: E402
from optiscan.usbio import ScannerNotFound  # noqa: E402

SCANS = ROOT / "local" / "scans"
STRIP_PIXELS = 43          # every 43rd pixel of the sensor, as app/server.py's strip
LOAD_WAIT_SECONDS = 120.0  # how long Load waits for the holder to be pushed in
LOG_LINES = 50
DPIS = (300, 3600, 7200)
EXPOSURES = (1, 2, 3)
WIDE_DPIS = (3600, 7200)   # a pass at sensor speed 1 (lines of 10368 pixels) is made at these only
WAY_OUT = "Switch the scanner off for ten seconds and on, then press Eject."


def strip_step(dpi: int) -> int:
    """Lines of the pass between two rows of the strip."""
    return max(1, STRIP_PIXELS * dpi // frames.DPI)


STRIP_WIDTH = len(range(0, frames.WIDTH, STRIP_PIXELS))


class StationBusy(Exception):
    pass


class Station:
    def __init__(self, make_driver=None, scans: Path = SCANS, load_seconds: float = LOAD_WAIT_SECONDS):
        """make_driver(report) -> a driver; called on the first Connect, never
        before. The default makes the real Driver, which opens USB only in
        connect()."""
        self._make = make_driver or (lambda report: Driver(report=report))
        self.scans, self.load_seconds = Path(scans), load_seconds
        self._driver = None
        self._lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._worker = None
        self._busy = None
        self._connected, self._stale = False, False
        self._status, self._message, self._error = None, "Not connected. Press Connect to look for the scanner.", None
        self._log = deque(maxlen=LOG_LINES)
        self._pass = None
        self._rows: list = []
        self._pending = bytearray()
        self._lines = 0
        self._line_bytes = session.LINE_BYTES
        self._last_scan = None

    # ---- what the page asks ----
    def snapshot(self) -> dict:
        with self._lock:
            p = None
            if self._pass:
                p = dict(self._pass)
                end = p.pop("end", None)
                p["seconds"] = round((end or time.monotonic()) - p.pop("start"), 1)
                p["rows"] = len(self._rows)
            status = self._status
            model = status["usb"]["model"] if status else None
            return {"connected": self._connected, "model": model, "busy": self._busy, "status": status,
                    "message": self._message, "error": self._error, "log": list(self._log), "pass": p,
                    "last_scan": self._last_scan}

    def strip_rows(self, since: int = 0) -> tuple:
        """(first_row, rows) with rows of shape (n, STRIP_WIDTH, 3), uint16."""
        with self._lock:
            since = min(max(0, since), len(self._rows))
            got = self._rows[since:]
        if not got:
            return since, np.zeros((0, STRIP_WIDTH, 3), dtype="<u2")
        return since, np.stack(got)

    # ---- the buttons: each returns False if a job is running ----
    def connect(self) -> bool:
        return self._submit("connect", self._connect)

    def start(self) -> bool:
        return self._submit("start", lambda: self._call("start", lambda d: d.start(), "Started. Now load the holder."))

    def load(self) -> bool:
        return self._submit("load", lambda: self._call("load", lambda d: d.load(self.load_seconds),
                                                       "Holder loaded. Press Scan."))

    def eject(self) -> bool:
        return self._submit("eject", self._eject)

    def scan(self, options: dict) -> bool:
        with self._lock:
            if self._busy:
                return False
        try:
            dpi, exposure, mirror, speed = self._check(options)
        except ValueError as e:
            with self._lock:
                self._error = {"kind": "refused", "text": f"{e} Nothing was sent to the scanner."}
                self._message = str(e)
            return True
        return self._submit("scan", lambda: self._scan(dpi, exposure, mirror, speed))

    def cancel(self) -> None:
        with self._lock:
            running, driver = self._busy, self._driver
        if driver is not None and running in ("load", "scan"):
            driver.cancel()

    # ---- machinery ----
    @staticmethod
    def _check(options: dict) -> tuple:
        dpi, exposure, mirror = options.get("dpi"), options.get("exposure"), options.get("mirror", False)
        speed = options.get("sensor_speed", 2)
        if dpi not in DPIS:
            raise ValueError(f"The length resolution must be one of {', '.join(map(str, DPIS))} dpi.")
        if exposure not in EXPOSURES:
            raise ValueError(f"The exposure must be one of {', '.join(map(str, EXPOSURES))}.")
        if dpi == 300 and exposure != 1:
            raise ValueError("The 300 dpi preview runs with exposure 1 only.")
        if not isinstance(mirror, bool):
            raise ValueError("Film side must be true or false.")
        if speed not in (1, 2):
            raise ValueError("The sensor width must be 5184 or 10368 pixels.")
        if speed == 1 and dpi not in WIDE_DPIS:
            raise ValueError("The 10368 pixel sensor width goes with 3600 or 7200 dpi only.")
        return dpi, exposure, mirror, speed

    def _submit(self, name: str, fn) -> bool:
        with self._lock:
            if self._busy:
                return False
            self._busy, self._error = name, None
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, daemon=True, name="scanner")
                self._worker.start()
        self._jobs.put(fn)
        return True

    def _work(self) -> None:
        while True:
            fn = self._jobs.get()
            try:
                fn()
            except Exception as e:  # nothing here may kill the worker
                self._fail("usb", f"{type(e).__name__}: {e}")
            finally:
                with self._lock:
                    self._busy = None

    def _say(self, text: str, error: dict | None = None) -> None:
        with self._lock:
            self._message = text
            self._log.append(f"{time.strftime('%H:%M:%S')} {text}")
            if error is not None:
                self._error = error

    def _fail(self, kind: str, text: str) -> None:
        self._say(text, {"kind": kind, "text": text})

    def _report(self, event: dict) -> None:
        step, what = event["step"], event["event"]
        if what == "data":
            with self._lock:
                if self._pass:
                    self._pass["got"] = event["got"] // self._line_bytes
            return
        texts = {("start", "begin"): "Starting the scanner...", ("load", "begin"): "Loading the holder...",
                 ("scan", "begin"): "Scanning...", ("quit", "begin"): "Moving the holder out...",
                 ("load", "waiting"): "Push the holder in until it stops (waiting up to %d s)." % event.get("seconds", 0)}
        if what == "begin" and step == "scan":
            with self._lock:
                if self._pass:
                    self._pass["total"] = event["total"] // self._line_bytes
                    self._pass["of_rows"] = -(-self._pass["total"] // strip_step(self._pass["dpi"]))
        self._say(texts.get((step, what), f"{step}: {what}"))

    def _driver_for_job(self):
        if self._driver is None:
            self._driver = self._make(self._report)
        return self._driver

    def _reread(self, driver) -> None:
        """The read-only status after a job that ended in an orderly way."""
        try:
            status = driver.status()
        except Exception as e:
            self._say(f"Could not read the scanner status: {e}")
            return
        with self._lock:
            self._status = status

    def _problem(self, e: Exception) -> None:
        """Turns what a driver call raised into the error of the snapshot."""
        if isinstance(e, Stopped):
            how = "Cancelled. The motor was stopped." if e.cancelled else f"Stopped: {str(e.reason).rstrip('.')}."
            if e.of_lines:
                how += f" {e.lines} of {e.of_lines} lines of the pass were read."
            self._fail("stopped", f"{how} {WAY_OUT}")
            self._stale = True
        elif isinstance(e, Refused):
            if e.kind == "cancelled":
                self._say("Cancelled before anything was sent.")
                return
            reason = str(e).rstrip(".")
            if e.kind == "no_signal":
                self._fail("refused", f"{reason}. Press Load again and push the holder in until it stops.")
            else:
                self._fail("refused", f"{reason}. Nothing was sent to the scanner.")
        elif isinstance(e, Busy):
            self._fail("busy", "The scanner is busy with another call; wait for it to end.")
        elif isinstance(e, VendorAppRunning):
            self._fail("vendor_app", f"{e} Quit QuickScan Plus completely, then press Connect.")
        elif isinstance(e, ScannerNotFound):
            self._fail("not_found", f"{e}. Check that the scanner is on and the cable is in, then press Connect.")
        else:
            self._fail("usb", f"{type(e).__name__}: {e}. Check the cable and the scanner, then press Connect.")

    def _connect(self) -> None:
        driver = self._driver_for_job()
        if self._stale:  # the scanner was switched off and on since: open it again
            driver.close()
            with self._lock:
                self._connected, self._stale, self._status = False, False, None
        try:
            status = driver.connect()
        except Exception as e:
            with self._lock:
                self._connected = False
            self._problem(e)
            return
        with self._lock:
            self._connected, self._status = True, status
        self._say("Connected to %s." % status["usb"]["model"])

    def _call(self, name: str, fn, done: str):
        driver = self._driver
        if driver is None or not self._connected:
            self._fail("refused", "Not connected. Press Connect first. Nothing was sent to the scanner.")
            return None
        try:
            result = fn(driver)
        except Stopped as e:
            self._problem(e)  # nothing more is read or sent after an aborted sequence
            return None
        except Exception as e:
            self._problem(e)
            self._reread(driver)
            return None
        self._say(done)
        self._reread(driver)
        return result

    def _eject(self) -> None:
        if self._call("eject", lambda d: d.quit(), "Holder out. Switch the scanner off and on before the next start.") is not None:
            self._stale = True

    # ---- the scan ----
    def _scan(self, dpi: int, exposure: int, mirror: bool, speed: int = 2) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out, n = self.scans / stamp, 1
        while out.exists():
            n += 1
            out = self.scans / f"{stamp}-{n}"
        with self._lock:
            k = strip_step(dpi)
            self._line_bytes = session.LINE_BYTES * (3 - speed)  # speed 1: lines of 10368 pixels
            self._rows, self._pending, self._lines = [], bytearray(), 0
            self._pass = {"got": 0, "total": session.pass_lines(dpi), "of_rows": -(-session.pass_lines(dpi) // k),
                          "dpi": dpi, "start": time.monotonic()}
        options = ScanOptions(scan_seq.HALF if dpi < 3600 else scan_seq.DEFAULT_STEPS, scan_seq.FLAT, exposure, dpi,
                              sensor_speed=speed)

        def finish() -> None:
            with self._lock:
                if self._pass:
                    self._pass["end"] = time.monotonic()
                    if not (out / "pass.raw").exists():
                        self._pass = None
            if (out / "pass.raw").exists():
                (out / "scan.json").write_text(json.dumps(
                    {"dpi": dpi, "exposure": exposure, "mirror": mirror, **({"sensor_speed": 1} if speed == 1 else {})}, indent=1))

        result = self._call("scan", lambda d: d.scan(out, options, on_data=lambda data: self._on_data(data, k)),
                            f"Scan done: {out.name}")
        if result is not None and speed == 1:
            self._say("Bringing the rows together...")
            try:
                from optiscan.picture import wide  # numpy; the rest of the station does not need it

                wide.develop(out, report=lambda text: None)
            except Exception as e:
                self._fail("develop", f"Could not bring the rows of the pass together: {type(e).__name__}: {e}. "
                                      f"sensor.raw is in {out.name}; tools/wide.py tries again.")
                result = None
        finish()
        if result is not None:
            with self._lock:
                self._last_scan = str(out)
                self._message = f"Scan done: {result['lines']} lines in {out.name}. Opening it in the editor."

    def _on_data(self, data: bytes, k: int) -> None:
        """Chunks of any size in; whole lines out. Every k-th line becomes a
        row of the strip: every 43rd pixel, the three colours from the same
        line (no colour shift: it is a rough picture)."""
        self._pending += data
        size = self._line_bytes
        whole = len(self._pending) // size
        if not whole:
            return
        block = np.frombuffer(bytes(self._pending[: whole * size]), dtype="<u2").reshape(whole, size // 6, 3)
        del self._pending[: whole * size]
        first = self._lines
        self._lines += whole
        take = range(-first % k, whole, k)  # lines whose global index is a multiple of k
        if size == session.LINE_BYTES:
            rows = [block[i, ::STRIP_PIXELS].copy() for i in take]
        else:  # a wide line: pairs of pixels averaged, so that the row is as wide as the others
            rows = [((block[i, ::2 * STRIP_PIXELS].astype(np.uint32) + block[i, 1 :: 2 * STRIP_PIXELS]) // 2).astype("<u2") for i in take]
        if rows:
            with self._lock:
                self._rows.extend(rows)


# ---- simulation: the same methods, exceptions and events, no scanner ----
class SimulatedDriver:
    """A driver on a stored pass: for demos and tests. `scan` replays
    `pass_raw` through on_data and the events and writes it as the new
    pass.raw, taking about `seconds` for the pass."""

    MODEL = "OpticFilm 135 (simulated)"

    def __init__(self, pass_raw: Path, report=None, seconds: float = 25.0, load_seconds: float = 2.0):
        self.pass_raw, self.seconds, self.load_seconds = Path(pass_raw), seconds, load_seconds
        self._report = report
        self.state = "off"
        self.io = None
        self._lock = threading.Lock()
        self._cancel = threading.Event()

    def _emit(self, step: str, event: str, **more) -> None:
        if self._report:
            self._report({"step": step, "event": event, **more})

    def _enter(self, needs: tuple, why: str) -> None:
        if self.io is None:
            raise Refused("not connected", "state")
        if not self._lock.acquire(blocking=False):
            raise Busy("another call is running")
        self._cancel.clear()
        if self.state not in needs:
            self._lock.release()
            raise Refused(why, "state")

    def connect(self) -> dict:
        self.io = True
        return self.status()

    def close(self) -> None:
        self.io, self.state = None, "off"

    def cancel(self) -> None:
        self._cancel.set()

    def status(self, brequest: int = 0x04) -> dict:
        if self.io is None:
            raise Refused("not connected", "state")
        return {"usb": {"id": "07b3:1422", "bcdDevice": "0x0000", "model": self.MODEL}, "gpio": 0,
                "regs": {"0x101": 0xD0 if self.state in ("off", "ejected") else 0x48}, "decoded": {}, "simulated_state": self.state}

    def start(self) -> dict:
        self._enter(("off",), "the scanner is not freshly switched on (simulation: switch it off and on, then connect again)")
        try:
            self._emit("start", "begin")
            time.sleep(0.5)
            self.state = "started"
            self._emit("start", "done")
            return {}
        finally:
            self._lock.release()

    def load(self, wait_seconds: float) -> dict:
        self._enter(("started",), "the scanner has not just been started, so there is no holder to load")
        try:
            self._emit("load", "waiting", seconds=wait_seconds)
            if self._cancel.wait(min(self.load_seconds, wait_seconds)):
                raise Refused("cancelled before anything was sent", "cancelled")
            if self.load_seconds > wait_seconds:
                raise Refused("no insert signal came", "no_signal")
            self._emit("load", "begin")
            self.state = "loaded"
            self._emit("load", "done")
            return {}
        finally:
            self._lock.release()

    def scan(self, out: Path, options: ScanOptions = ScanOptions(), on_data=None) -> dict:
        if options.sensor_speed != 2:
            raise Refused("the simulation has no sensor speed 1", "state")
        self._enter(("loaded",), "the holder is not loaded: press Load first")
        try:
            out.mkdir(parents=True, exist_ok=True)
            of_lines = self.pass_raw.stat().st_size // session.LINE_BYTES
            total = of_lines * session.LINE_BYTES
            chunk = session.READ_CHUNK
            slices = -(-total // chunk)
            raw, got, cancelled = out / "pass.raw", 0, False
            self._emit("scan", "begin", total=total)
            with open(self.pass_raw, "rb") as src, open(raw, "wb") as dst:
                while got < total:
                    data = src.read(min(chunk, total - got))
                    dst.write(data)
                    got += len(data)
                    if on_data:
                        on_data(data)
                    self._emit("scan", "data", got=got, total=total)
                    if self._cancel.wait(self.seconds / slices):
                        cancelled = True
                        break
            lines = got // session.LINE_BYTES
            if cancelled:
                self.state = "stopped"
                self._emit("scan", "stopped")
                raise Stopped("cancelled", cancelled=True, raw=raw, lines=lines, of_lines=of_lines)
            self.state = "scanned"
            self._emit("scan", "done")
            return {"raw": raw, "lines": lines, "of_lines": of_lines, "after": {}}
        finally:
            self._lock.release()

    def quit(self) -> dict:
        self._enter(("scanned",), "the scanner is not as a whole scan leaves it: scan first")
        try:
            self._emit("quit", "begin")
            time.sleep(0.5)
            self.state = "ejected"
            self._emit("quit", "done")
            return {"after": {}}
        finally:
            self._lock.release()
