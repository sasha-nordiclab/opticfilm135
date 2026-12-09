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
from optiscan.picture import defects, fill  # noqa: E402  (numpy, like the rest of the station)

SCANS = ROOT / "local" / "scans"
CALIBRATION_FILE = "scanner-calibration.json"  # in SCANS: what the last calibration found; a new one replaces it
CALIBRATION_DIR = "calibration"  # in SCANS: the passes of the calibration (no pass.raw directly in it, so no scan list shows them)
STRIP_PIXELS = 43          # every 43rd pixel of the sensor, as app/server.py's strip
LOAD_WAIT_SECONDS = 120.0  # how long Load waits for the holder to be pushed in
LOG_LINES = 50
DPIS = (300, 1200, 1800, 3600, 7200)  # below 3600: the fast passes of scan --dpi, in half steps, exposure 1
EXPOSURES = (1, 2, 3)
WIDE_DPIS = (3600, 7200)   # a pass at sensor speed 1 (lines of 10368 pixels) is made at these only
WAY_OUT = "Off 10 s, on, then Eject."


def strip_step(dpi: int) -> int:
    """Lines of the pass between two rows of the strip."""
    return max(1, STRIP_PIXELS * dpi // frames.DPI)


STRIP_WIDTH = len(range(0, frames.WIDTH, STRIP_PIXELS))
# Strip columns that lie within the film across the holder (frames.ACROSS, an edge of fill.MARGIN pixels left out).
FILM_COLUMNS = np.array([j for j in range(STRIP_WIDTH)
                         if frames.ACROSS[0] + 120 <= j * STRIP_PIXELS <= frames.ACROSS[1] - 120])


def film_rows(dpi: int, first_row: int, count: int, k: int) -> np.ndarray:
    """Which of `count` rows of the strip, from row number `first_row` (a row is every k-th line), lie inside a
    window of the holder as it sits in the recordings (frames._windows; the real edges are found later), a
    meter.INSET share of each end left out. The colour shift is ignored: a rough number."""
    line = (first_row + np.arange(count)) * k
    inside = np.zeros(count, dtype=bool)
    for a, b in frames._windows(dpi):
        inset = int((b - a) * 0.04)
        inside |= (line >= a + inset) & (line < b - inset)
    return inside


# The buttons on the scanner, by the byte each sends on the interrupt endpoint (docs/protocol.md, "Interrupt bytes
# and the eject"; pressed one by one on the scanner 2026-12-09). What a press does is the page's business: Eject
# ejects, the three others do what the person set for them there.
BUTTONS = {0x44: "eject", 0x20: "positive", 0x40: "negative", 0x04: "custom"}
LISTEN_SECONDS = 0.2  # between two looks at the buttons while nothing else runs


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
        self._status, self._message, self._error = None, "", None
        self._holder = None  # True: loaded, False: out, None: not known
        self._button = {"serial": 0, "byte": None, "name": None}  # the last press of a button on the scanner
        self._heard = False  # the bytes from before the listening began have been dropped
        self._log = deque(maxlen=LOG_LINES)
        self._pass = None
        self._rows: list = []
        self._pending = bytearray()
        self._lines = 0
        self._line_bytes = session.LINE_BYTES
        self._last_scan = None
        self._hist = fill.Histogram()
        self._hist_basis, self._hist_exposure = "film", None

    # ---- what the page asks ----
    def snapshot(self) -> dict:
        with self._lock:
            p = None
            if self._pass:
                p = dict(self._pass)
                end = p.pop("end", None)
                p["seconds"] = round((end or time.monotonic()) - p.pop("start"), 1)
                p["rows"] = len(self._rows)
                # How full the converter is so far: the thinnest place and the median of the rows that lay inside the
                # windows of the holder (basis "film"); the raw converter share for a pass at sensor speed 1, whose
                # rows are not flattened by the chip. See optiscan/picture/fill.py; "whole strip, live".
                p["fill"] = self._hist.result(p.get("exposure"), self._hist_basis, EXPOSURES)
            status = self._status
            model = status["usb"]["model"] if status else None
            return {"connected": self._connected, "model": model, "busy": self._busy, "status": status,
                    "message": self._message, "error": self._error, "log": list(self._log), "pass": p,
                    "last_scan": self._last_scan, "holder": self._holder, "button": dict(self._button)}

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

    def prepare(self) -> bool:
        """The one button of the page: connect, then whatever the state of the
        scanner allows next, in a row: the cold start and the wait for the
        holder to be pushed in. Each step is the driver's own call with its own
        check; from a state none of them starts from, nothing is sent."""
        return self._submit("prepare", self._prepare)

    def start(self) -> bool:
        return self._submit("start", lambda: self._call("start", lambda d: d.start(), "Started."))

    def load(self) -> bool:
        return self._submit("load", lambda: self._call("load", lambda d: d.load(self.load_seconds), "Ready."))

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
                self._error = {"kind": "refused", "text": str(e)}
                self._message = str(e)
            return True
        return self._submit("scan", lambda: self._scan(dpi, exposure, mirror, speed))

    def calibrate(self) -> bool:
        """One pass over an empty holder, then the bad columns of the sensor from its dark and white lines."""
        return self._submit("calibrate", self._calibrate)

    def calibration_path(self) -> Path:
        return self.scans / CALIBRATION_FILE

    def store_calibration(self, folder: Path, source: str) -> dict:
        """Measures the dark-lines.bin and white-lines.bin of `folder` and stores the result as the calibration of the scanner
        (the file in the scans folder is replaced). ValueError when the folder has no such lines of the 5184-pixel width."""
        try:
            dark, white = (folder / "dark-lines.bin").read_bytes(), (folder / "white-lines.bin").read_bytes()
        except OSError as e:
            raise ValueError(f"no dark and white lines in {folder.name}: {e.strerror or e}") from e
        if len(dark) % session.LINE_BYTES or len(white) % session.LINE_BYTES or len(dark) < 2 * session.LINE_BYTES:
            raise ValueError(f"the dark and white lines of {folder.name} are not lines of {session.LINE_PIXELS} pixels")
        result = defects.measure(dark, white)
        with self._lock:
            identity = dict(self._status["usb"]) if self._status else {}
        return defects.save(self.calibration_path(), result, identity, source)

    def cancel(self) -> None:
        with self._lock:
            running, driver = self._busy, self._driver
        if driver is not None and running in ("load", "prepare", "scan", "calibrate"):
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
        if dpi < 3600 and exposure != 1:
            raise ValueError("A pass below 3600 dpi runs with exposure 1 only.")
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
            try:
                fn = self._jobs.get(timeout=LISTEN_SECONDS)
            except queue.Empty:
                self._listen()
                continue
            self._heard = False  # a button pressed during a job is dropped, as the vendor's driver drops it
            try:
                fn()
            except Exception as e:  # nothing here may kill the worker
                self._fail("usb", f"{type(e).__name__}: {e}")
            finally:
                with self._lock:
                    self._busy = None

    def _listen(self) -> None:
        """One look at the buttons of the scanner, in the worker thread between jobs: a read of the interrupt endpoint,
        nothing written. Only with the holder loaded (before that the byte 08 of a holder pushed in belongs to the
        load). The first look after a job, or after the holder went in, drops what waited from before. A press goes
        into the snapshot; the page then does what its own button does."""
        with self._lock:
            on = self._connected and not self._stale and self._holder is True and self._busy is None
            driver = self._driver
        if not on or not hasattr(driver, "button"):
            self._heard = False
            return
        try:
            if not self._heard:
                for _ in range(8):
                    if driver.button(50) is None:
                        break
                self._heard = True
                return
            byte = driver.button(int(LISTEN_SECONDS * 1000))
        except Exception as e:
            self._heard = False
            self._problem(e)
            return
        if byte is None:
            return
        name = BUTTONS.get(byte)
        with self._lock:
            self._button = {"serial": self._button["serial"] + 1, "byte": byte, "name": name}
        self._say(f"Button: {name.capitalize()}." if name else f"Byte {byte:02x} from the scanner.")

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
        texts = {("start", "begin"): "Starting...", ("load", "begin"): "Loading...",
                 ("scan", "begin"): "Scanning...", ("quit", "begin"): "Ejecting...",
                 ("load", "waiting"): "Push the holder in (%d s)." % event.get("seconds", 0)}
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
            self._say(f"Status not read: {e}")
            return
        with self._lock:
            self._status = status

    def _problem(self, e: Exception) -> None:
        """Turns what a driver call raised into the error of the snapshot."""
        if isinstance(e, Stopped) and e.cancelled and getattr(e, "home", False):
            # the holder is back at the home sensor, as after a whole pass: the quit move brings it out
            try:
                self._driver.quit()
            except Exception as again:
                self._fail("stopped", f"Cancelled; holder not out: {str(again).rstrip('.')}. {WAY_OUT}")
            else:
                self._say("Cancelled. Holder out. Off and on before the next start.")
                self._holder = False
            self._stale = True
            return
        if isinstance(e, Stopped):
            how = "Cancelled." if e.cancelled else f"Stopped: {str(e.reason).rstrip('.')}."
            if e.of_lines:
                how += f" {e.lines} of {e.of_lines} lines."
            self._fail("stopped", f"{how} {WAY_OUT}")
            self._stale, self._holder = True, None
        elif isinstance(e, Refused):
            if e.kind == "cancelled":
                self._say("Cancelled.")
                return
            reason = str(e).rstrip(".")
            if e.kind == "no_signal":
                self._fail("refused", "No holder pushed in. Press Connect again.")
            else:
                self._fail("refused", f"{reason}.")
        elif isinstance(e, Busy):
            self._fail("busy", "Busy.")
        elif isinstance(e, VendorAppRunning):
            self._fail("vendor_app", "Quit QuickScan Plus.")
        elif isinstance(e, ScannerNotFound):
            self._fail("not_found", "Scanner not found.")
        else:
            self._fail("usb", f"USB error: {e}.")
            self._stale = True  # the handle may be dead (the scanner switched off and on): the next Connect opens it anew

    def _connect(self) -> None:
        driver = self._driver_for_job()
        if self._stale:  # the scanner was switched off and on since: open it again
            try:
                driver.close()
            except Exception:  # a handle of a device that is gone
                driver.io = None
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
        self._say("Connected.")

    def _prepare(self) -> None:
        self._connect()
        with self._lock:
            driver, connected = self._driver, self._connected
        if not connected:
            return
        try:
            stage = driver.stage()["stage"]
        except Exception as e:
            self._problem(e)
            return
        if stage == "cold_no_holder":
            self._holder = False
            self._fail("refused", "No holder in the slot.")
        elif stage in ("cold", "started"):
            if stage == "cold" and self._call("start", lambda d: d.start(), "Started.") is None:
                return
            if self._call("load", lambda d: d.load(self.load_seconds), "Ready.") is not None:
                self._holder = True
        elif stage in ("loaded", "after_pass"):
            self._holder = True
            self._say("Ready.")
        else:
            self._fail("refused", "Not a state to start from. Off 10 s, on, then Connect.")

    def _call(self, name: str, fn, done: str):
        driver = self._driver
        if driver is None or not self._connected:
            self._fail("refused", "Not connected.")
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
        if self._call("eject", lambda d: d.quit(), "Holder out. Off and on before the next start.") is not None:
            self._stale, self._holder = True, False

    # ---- the scan ----
    def _calibrate(self) -> None:
        """The quick pass of the calibration: 300 dpi, exposure 1, half steps, open-light levels (as scan --open-light), over an
        empty holder, written under SCANS/calibration/. The result is not opened in the editor and the holder stays inside."""
        self._scan(300, 1, False, 2, calibration=True)

    def _scan(self, dpi: int, exposure: int, mirror: bool, speed: int = 2, calibration: bool = False) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = self.scans / CALIBRATION_DIR if calibration else self.scans
        out, n = base / stamp, 1
        while out.exists():
            n += 1
            out = base / f"{stamp}-{n}"
        with self._lock:
            k = strip_step(dpi)
            self._line_bytes = session.LINE_BYTES * (3 - speed)  # speed 1: lines of 10368 pixels
            self._rows, self._pending, self._lines = [], bytearray(), 0
            self._pass = {"got": 0, "total": session.pass_lines(dpi), "of_rows": -(-session.pass_lines(dpi) // k),
                          "dpi": dpi, "exposure": exposure, "start": time.monotonic()}
            self._hist, self._hist_basis = fill.Histogram(), "converter" if speed == 1 else "film"
            self._hist_exposure = exposure
        after_pass = False
        try:  # after a whole pass the holder is still inside: the next pass starts from there (scan --after-pass)
            after_pass = self._driver is not None and self._connected and self._driver.stage()["stage"] == "after_pass"
        except Exception:
            pass  # the scan's own check says what is wrong
        options = ScanOptions(scan_seq.HALF if dpi < 3600 else scan_seq.DEFAULT_STEPS, scan_seq.OPEN_LIGHT if calibration else scan_seq.FLAT,
                              exposure, dpi,
                              after_pass=after_pass, sensor_speed=speed)

        def finish() -> None:
            with self._lock:
                if self._pass:
                    self._pass["end"] = time.monotonic()
                    if calibration or not (out / "pass.raw").exists():  # the pass of a calibration is not shown on
                        self._pass = None
            if (out / "pass.raw").exists() and not calibration:
                (out / "scan.json").write_text(json.dumps(
                    {"dpi": dpi, "exposure": exposure, "mirror": mirror, **({"sensor_speed": 1} if speed == 1 else {})}, indent=1))

        result = self._call("calibrate" if calibration else "scan", lambda d: d.scan(out, options, on_data=lambda data: self._on_data(data, k)),
                            f"Calibration pass done: {out.name}" if calibration else f"Scan done: {out.name}")
        if result is not None and speed == 1:
            self._say("Developing...")
            try:
                from optiscan.picture import wide  # numpy; the rest of the station does not need it

                wide.develop(out, report=lambda text: None)
            except Exception as e:
                self._fail("develop", f"Rows not joined: {type(e).__name__}: {e}. "
                                      f"sensor.raw is in {out.name}; tools/wide.py tries again.")
                result = None
        finish()
        if result is not None and calibration:
            try:
                doc = self.store_calibration(out, f"{CALIBRATION_DIR}/{out.name}")
            except Exception as e:
                self._fail("develop", f"Calibration not measured: {type(e).__name__}: {e}.")
                return
            noise = "/".join(f"{doc['summary'][c]['dark_noise']:.0f}" for c in defects.CHANNELS)
            self._say(f"Calibrated: {len(doc['columns'])} columns out, noise R/G/B {noise}.")
        elif result is not None:
            with self._lock:
                self._last_scan = str(out)
                self._message = "Scan done."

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
                first_row = len(self._rows)
                self._rows.extend(rows)
                keep = film_rows(self._pass["dpi"] if self._pass else 3600, first_row, len(rows), k)
                if keep.any():
                    self._hist.add(np.stack(rows)[keep][:, FILM_COLUMNS], self._hist_exposure, self._hist_basis)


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

    def button(self, timeout_ms: int = 200):
        """A press waiting in self.presses (a list of bytes the test or the simulation fills), or None."""
        presses = getattr(self, "presses", None)
        return presses.pop(0) if presses else None

    def status(self, brequest: int = 0x04) -> dict:
        if self.io is None:
            raise Refused("not connected", "state")
        return {"usb": {"id": "07b3:1422", "bcdDevice": "0x0000", "model": self.MODEL}, "gpio": 0,
                "regs": {"0x101": 0xD0 if self.state in ("off", "ejected") else 0x48}, "decoded": {}, "simulated_state": self.state}

    def stage(self) -> dict:
        if self.io is None:
            raise Refused("not connected", "state")
        names = {"off": "cold", "started": "started", "loaded": "loaded", "scanned": "after_pass"}
        return {"stage": names.get(self.state, "other"), "why": {}}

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
        self._enter(("loaded", "scanned"), "the holder is not loaded: press Connect first")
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
            self._calibration_lines(out)
            lines = got // session.LINE_BYTES
            if cancelled:
                self.state = "scanned"  # the holder came back to the home sensor, as the driver's cancel leaves it
                self._emit("scan", "stopped")
                raise Stopped("cancelled", cancelled=True, raw=raw, lines=lines, of_lines=of_lines, home=True)
            self.state = "scanned"
            self._emit("scan", "done")
            return {"raw": raw, "lines": lines, "of_lines": of_lines, "after": {}}
        finally:
            self._lock.release()

    HOT_COLUMN = (1234, 1)  # the simulated sensor has one hot pixel: column 1234, green

    @classmethod
    def _calibration_lines(cls, out: Path) -> None:
        """dark-lines.bin and white-lines.bin as the driver writes them (128 lines each): made-up numbers of a sensor with a
        slope of light across, the first 32 pixels unlit and one hot column."""
        rng = np.random.default_rng(7)
        dark = rng.normal(600, 40, (128, session.LINE_PIXELS, 3))
        dark[:, cls.HOT_COLUMN[0], cls.HOT_COLUMN[1]] += 250
        white = np.linspace(40000, 48000, session.LINE_PIXELS)[None, :, None] + rng.normal(0, 420, (128, session.LINE_PIXELS, 3))
        white[:, :32] = 20
        for name, a in (("dark", dark), ("white", white)):
            (out / f"{name}-lines.bin").write_bytes(a.clip(0, 65535).astype("<u2").tobytes())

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
