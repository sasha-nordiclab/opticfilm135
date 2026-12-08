"""The editing screen of the film scanner application (prototype).

    python3 app/server.py [<scan dir>] [--mirror] [--port 8135] [--simulate PASS_RAW]

Serves 127.0.0.1 only. Needs numpy and Pillow (the system python3 has them).
Opens pass.raw of the scan, cuts the frames as tools/positive.py does, and
serves them as balanced densities for the WebGL page in app/static. Writes
full-size frames on request (POST /api/export).

The scanner is driven from the page through app/scanner.py. Nothing opens USB
until the person presses Connect (the driver is made then), and every other
button sends exactly what its name says. --simulate PASS_RAW replaces the
scanner with a simulation that replays that stored pass: no USB at all."""

from __future__ import annotations

import argparse
import io
import json
import mmap
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from optiscan import frames  # noqa: E402
from optiscan.picture import chain, develop, negative, stripes  # noqa: E402
import scanner  # noqa: E402  (app/scanner.py)

STATIC = Path(__file__).resolve().parent / "static"
STRIP_PIXELS = 43  # every 43rd pixel of the sensor: 120 wide
CACHE_VERSION = 4  # of the cached previews, strip and meta: 3 = streaks of the sensor taken out, the numbers of the strip kept in the meta; 4 = the width of the lines in the meta
HOLDER = 0.15      # the grey of the holder in the strip, encoded
SCANS = scanner.SCANS  # where the passes live; tests point it elsewhere
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}


def jpeg(rgb: np.ndarray, quality: int = 85) -> bytes:
    out = io.BytesIO()
    Image.fromarray(chain.to_bytes(rgb)).save(out, "JPEG", quality=quality)
    return out.getvalue()


class Scan:
    def __init__(self, directory: Path, mirror: bool):
        self.dir, self.mirror = directory, mirror
        self.cache = directory / "app-cache"
        self.lock = threading.Lock()
        self.ready, self.error, self.stage, self.done, self.total = False, None, "starting", 0, 0
        self.export_lock = threading.Lock()
        self.density, self.levels, self.stats, self.windows, self.edits = {}, {}, {}, [], {}
        self.numbers, self.gains = {}, None
        self.strip_jpg, self.strip_size = b"", (0, 0)
        self.dpi, self.exposure = 3600, 1.0
        self.width = frames.pass_width(directory / "pass.raw")  # pixels in a line: 10368 for a pass at sensor speed 1
        edit = directory / "edit.json"
        if edit.exists():
            self.edits = json.loads(edit.read_text()).get("frames", {})

    # ---- loading (background thread) ----
    def tag(self) -> str:
        return "m" if self.mirror else "p"

    def load(self):
        try:
            self._load()
        except Exception as e:  # shown by the page
            import traceback
            traceback.print_exc()
            self.error = f"{type(e).__name__}: {e}"

    def _load(self):
        self.cache.mkdir(exist_ok=True)
        meta, previews = self._cached()
        if meta:
            self._adopt(meta)
        if not meta or not self.strip_jpg:
            meta, previews = self.with_pass(lambda samples, data: self._build(meta, previews, samples, data))
        for n in sorted(previews):
            self.density[n] = develop.density(previews[n], self.numbers)
        self.strip_size = Image.open(io.BytesIO(self.strip_jpg)).size
        self.done, self.ready, self.stage = self.total, True, "ready"

    def _cached(self):
        """(meta, previews) from the cache; (None, {}) when there is none, it
        is of an older version or a file is missing: everything is then made
        again and written over the old files."""
        meta_path = self.cache / f"meta-{self.tag()}.json"
        if not meta_path.exists():
            return None, {}
        meta = json.loads(meta_path.read_text())
        if meta.get("cache") != CACHE_VERSION or "numbers" not in meta or meta.get("width") != self.width:
            return None, {}
        try:
            previews = {n: np.load(self.cache / f"preview-{n}-{self.tag()}.npy") for n in range(1, len(meta["windows"]) + 1)}
            self.gains = np.load(self.cache / "gains.npy")
        except OSError:
            return None, {}
        try:
            self.strip_jpg = (self.cache / f"strip-{self.tag()}.jpg").read_bytes()
        except OSError:
            pass
        return meta, previews

    def _adopt(self, meta: dict):
        self.dpi, self.windows, self.numbers = meta["dpi"], [tuple(w) for w in meta["windows"]], meta["numbers"]
        self.exposure = self.numbers["exposure"]
        self.stats = {n: (f["black"], f["white"], f["pivot"]) for n, f in enumerate(self.numbers["frames"], 1)}
        self.total = len(self.windows) + 1

    def _build(self, meta, previews, samples, data):
        """With the pass open: what the cache lacks."""
        if not meta:
            self.stage = "finding the frames"
            dpi = frames.dpi_of(samples, self.width)
            windows = frames.find_windows(samples, dpi, self.width)
            self.dpi, self.windows, self.total = dpi, [tuple(w) for w in windows], len(windows) + 1
            self.stage = "streaks of the sensor"
            self.gains = stripes.gains(data, dpi)
            np.save(self.cache / "gains.npy", self.gains)
            previews = {}
            for n, w in enumerate(self.windows, 1):
                self.stage = f"preview of frame {n}"
                previews[n] = negative.binned(negative.window(data, *w, dpi, self.mirror, self.gains), 3)
                np.save(self.cache / f"preview-{n}-{self.tag()}.npy", previews[n])
                self.done = n
            self.stage = "statistics"
            meta = {"cache": CACHE_VERSION, "dpi": dpi, "width": self.width, "windows": [list(w) for w in windows], "lines": int(data.shape[0]),
                    "numbers": develop.measure([previews[n] for n in sorted(previews)])}
            self._adopt(meta)
        if not self.strip_jpg:
            self.stage = "the strip"
            self.strip_jpg = self._strip(data)
            (self.cache / f"strip-{self.tag()}.jpg").write_bytes(self.strip_jpg)
        (self.cache / f"meta-{self.tag()}.json").write_text(json.dumps(meta))
        return meta, previews

    def with_pass(self, work):
        """work(samples, data) with pass.raw mapped; the mapping is closed after."""
        with open(self.dir / "pass.raw", "rb") as fh:
            mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
            view = memoryview(mm)
            samples = frames.words(view, self.width)
            try:
                return work(samples, np.frombuffer(samples, dtype="<u2").reshape(-1, self.width, 3))
            finally:
                samples.release()
                view.release()
                try:
                    mm.close()
                except BufferError:  # an error is still holding the arrays; the mapping goes with them
                    pass

    def strip_pixels(self) -> int:
        """Pixels of the sensor between two columns of the strip."""
        return STRIP_PIXELS * self.width // frames.WIDTH

    def _strip(self, data) -> bytes:
        """The whole pass, rough: every k-th line and pixel, the colours on one
        line; the frames as positives, everything else (the holder, the open
        light before it) one dark grey."""
        kl = max(1, STRIP_PIXELS * self.dpi // frames.DPI)
        lag = frames.shift(self.dpi)
        kp = self.strip_pixels()
        rows = np.arange(0, data.shape[0] - max(lag), kl)
        picture = np.stack([data[rows + lag[c], ::kp, c] for c in range(3)], axis=-1).astype(np.float32)
        picture *= np.where(np.isnan(self.gains), 1.0, self.gains)[::kp][None]  # streaks; dead pixels are not drawn from neighbours here
        film = np.zeros(picture.shape[:2], dtype=bool)
        for x0, x1, y0, y1 in self.windows:
            film[-(-x0 // kl) : -(-x1 // kl), -(-y0 // kp) : -(-y1 // kp)] = True
        if self.mirror:
            picture, film = picture[:, ::-1], film[:, ::-1]
        black, white, pivot = np.mean(list(self.stats.values()), axis=0)
        rgb = chain.render(develop.density(picture, self.numbers), chain.clean(None), self.exposure, black, white, pivot)
        rgb[~film] = HOLDER
        return jpeg(rgb, 88)

    # ---- queries ----
    def strip_window(self, w):
        x0, x1, y0, y1 = w
        kl = max(1, STRIP_PIXELS * self.dpi // frames.DPI)
        kp = self.strip_pixels()
        width = len(range(0, self.width, kp))
        left, right = y0 / kp, y1 / kp
        if self.mirror:
            left, right = width - right, width - left
        return {"x": left, "y": x0 / kl, "w": right - left, "h": (x1 - x0) / kl}

    def info(self) -> dict:
        out = {"name": self.dir.name, "mirror": self.mirror, "ready": self.ready, "error": self.error,
               "progress": {"stage": self.stage, "done": self.done, "total": self.total}}
        if self.ready:
            out.update(
                strip={"exposure": self.exposure, "range": chain.RANGE, "purity": chain.PURITY,
                       "width": self.strip_size[0], "height": self.strip_size[1]},
                defaults={"saturation": chain.SATURATION, "contrast": chain.CONTRAST},
                sectors={m: [{"angle": a, "name": n, "cmy": list(c), "brightness": b, "contrast": k}
                             for a, n, c, b, k in table] for m, table in chain.SECTORS.items()},
                frames=[{"number": n, "width": self.density[n].shape[1], "height": self.density[n].shape[0],
                         "black": self.stats[n][0], "white": self.stats[n][1], "pivot": self.stats[n][2],
                         "window": self.strip_window(self.windows[n - 1])} for n in sorted(self.density)])
        return out

    def level(self, n: int, level: int) -> np.ndarray:
        with self.lock:
            key = (n, level)
            if key not in self.levels:
                self.levels[key] = negative.binned(self.density[n], 2**level).astype(np.float32)
            return self.levels[key]

    def settings(self, n: int) -> dict:
        return chain.clean(self.edits.get(str(n)))

    def put_settings(self, n: int, settings: dict) -> dict:
        s = chain.clean(settings)
        with self.lock:
            self.edits[str(n)] = s
            tmp = self.dir / "edit.json.tmp"
            tmp.write_text(json.dumps({"frames": self.edits}, indent=1))
            tmp.replace(self.dir / "edit.json")
        return s

    def render(self, n: int, d: np.ndarray, settings: dict | None = None) -> np.ndarray:
        black, white, pivot = self.stats[n]
        return chain.render(d, self.settings(n) if settings is None else chain.clean(settings), self.exposure, black, white, pivot)

    def export(self, numbers: list[int]) -> list[str] | None:
        """Writes the frames at full size, with the numbers of the strip and the
        saved settings, into <scan dir>/export/. One export at a time: None
        when another is running."""
        if not self.export_lock.acquire(blocking=False):
            return None
        try:
            folder = self.dir / "export"
            folder.mkdir(exist_ok=True)

            def work(samples, data):
                files = []
                for n in numbers:
                    path = folder / f"frame-{n}.tif"
                    develop.export_frame(data, self.windows[n - 1], self.dpi, self.mirror, self.gains, self.numbers, n, self.settings(n), path)
                    files.append(str(path.relative_to(self.dir)))
                return files

            return self.with_pass(work)
        finally:
            self.export_lock.release()

    def thumb(self, n: int) -> bytes:
        d = self.density[n]
        k = max(1, round(d.shape[1] / 240))
        rgb = self.render(n, negative.binned(d, k))
        return jpeg(np.rot90(rgb, -self.settings(n)["rotation"] // 90), 85)


def scan_list() -> list:
    """The directories under SCANS that hold a pass.raw, newest first."""
    out = []
    for d in sorted(SCANS.glob("*"), reverse=True) if SCANS.is_dir() else []:
        raw = d / "pass.raw"
        if not raw.is_file():
            continue
        entry = {"name": d.name, "lines": raw.stat().st_size // (frames.pass_width(raw) * 6), "mirror": None}
        try:
            entry["mirror"] = bool(json.loads((d / "scan.json").read_text()).get("mirror"))
        except (OSError, ValueError):
            pass
        out.append(entry)
    return out


class Handler(BaseHTTPRequestHandler):
    scan: Scan | None = None
    station: scanner.Station
    mirror = False  # the default for an opened scan that has no scan.json

    def log_message(self, *args):
        pass

    def send(self, body: bytes, kind: str, status: int = 200, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        for k, v in (headers or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def json(self, obj, status: int = 200):
        self.send(json.dumps(obj).encode(), "application/json", status)

    def route(self, method: str):
        url = urlparse(self.path)
        parts = url.path.strip("/").split("/")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        scan = self.scan
        if parts[0] != "api":
            name = "index.html" if url.path == "/" else url.path.lstrip("/")
            path = (STATIC / name).resolve()
            if STATIC not in path.parents or not path.is_file():
                return self.json({"error": "not found"}, 404)
            return self.send(path.read_bytes(), TYPES.get(path.suffix, "application/octet-stream"))
        if parts[1:2] == ["scanner"]:
            return self.scanner_route(method, parts[2:], query)
        if parts[1:] == ["scans"] and method == "GET":
            return self.json(scan_list())
        if parts[1:] == ["open"] and method == "POST":
            return self.open(json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}"))
        if scan is None:
            return self.json({"error": "no scan"}, 503)
        if parts[1:] == ["scan"] and method == "GET":
            return self.json(scan.info())
        if not scan.ready:
            return self.json({"error": "not ready"}, 503)
        if parts[1:] == ["strip.jpg"]:
            return self.send(scan.strip_jpg, "image/jpeg")
        if len(parts) == 4 and parts[1] == "frame" and parts[2].isdigit() and int(parts[2]) in scan.density:
            n, what = int(parts[2]), parts[3]
            if what == "density":
                d = scan.level(n, min(3, max(0, int(query.get("level", 0)))))
                body = np.round(d * 65535).astype("<u2").tobytes()
                return self.send(body, "application/octet-stream", headers={"X-Width": d.shape[1], "X-Height": d.shape[0]})
            if what == "thumb.jpg":
                return self.send(scan.thumb(n), "image/jpeg")
            if what == "settings":
                if method == "PUT":
                    body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                    return self.json(scan.put_settings(n, json.loads(body)))
                return self.json(scan.settings(n))
            if what == "pixel":
                d = scan.level(n, int(query.get("level", 0)))
                # x, y in texel units of that level, a texel's centre at +0.5: bilinear, as the GPU samples
                x, y = float(query["x"]), float(query["y"])
                settings = json.loads(query["settings"]) if "settings" in query else None  # instead of the saved ones
                if not (0 <= y <= d.shape[0] and 0 <= x <= d.shape[1]):
                    return self.json({"error": "outside"}, 400)
                x, y = x - 0.5, y - 0.5
                x0, y0 = int(np.floor(x)), int(np.floor(y))
                fx, fy = x - x0, y - y0
                at = lambda yy, xx: d[min(max(yy, 0), d.shape[0] - 1), min(max(xx, 0), d.shape[1] - 1)]
                top = at(y0, x0) * (1 - fx) + at(y0, x0 + 1) * fx
                bottom = at(y0 + 1, x0) * (1 - fx) + at(y0 + 1, x0 + 1) * fx
                rgb = chain.to_bytes(scan.render(n, top * (1 - fy) + bottom * fy, settings)).tolist()
                return self.json({"x": x + 0.5, "y": y + 0.5, "rgb": rgb})
        if parts[1:] == ["export"] and method == "POST":
            length = int(self.headers.get("Content-Length", 0))
            wanted = (json.loads(self.rfile.read(length)) if length else {}).get("frames") or sorted(scan.density)
            wanted = [int(n) for n in wanted]
            if any(n not in scan.density for n in wanted):
                return self.json({"error": "no such frame"}, 400)
            started = time.time()
            files = scan.export(wanted)
            if files is None:
                return self.json({"error": "an export is running"}, 409)
            return self.json({"files": files, "seconds": round(time.time() - started, 1)})
        return self.json({"error": "not found"}, 404)

    def scanner_route(self, method: str, parts: list, query: dict):
        station = self.station
        if method == "GET" and parts == []:
            return self.json(station.snapshot())  # what is stored; never touches USB
        if method == "GET" and parts == ["strip"]:
            first, rows = station.strip_rows(int(query.get("since", 0)))
            body = rows.astype("<u2").tobytes()
            return self.send(body, "application/octet-stream", headers={"X-First": first, "X-Rows": len(rows), "X-Width": scanner.STRIP_WIDTH})
        if method == "POST" and len(parts) == 1:
            if parts[0] == "cancel":
                station.cancel()
                return self.json(station.snapshot(), 202)
            jobs = {"connect": station.connect, "start": station.start, "load": station.load, "eject": station.eject}
            if parts[0] == "scan":
                length = int(self.headers.get("Content-Length", 0))
                options = json.loads(self.rfile.read(length)) if length else {}
                accepted = station.scan(options)
            elif parts[0] in jobs:
                accepted = jobs[parts[0]]()
            else:
                return self.json({"error": "not found"}, 404)
            return self.json(station.snapshot(), 202 if accepted else 409)
        return self.json({"error": "not found"}, 404)

    def open(self, body: dict):
        """Makes the named scan the one the editor serves."""
        name = str(body.get("name", ""))
        if not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
            return self.json({"error": "bad name"}, 400)
        d = SCANS / name
        if not (d / "pass.raw").is_file():
            return self.json({"error": "no pass.raw in that scan"}, 404)
        mirror = body.get("mirror")
        if mirror is None:
            try:
                mirror = bool(json.loads((d / "scan.json").read_text()).get("mirror"))
            except (OSError, ValueError):
                mirror = Handler.mirror
        scan = Scan(d.resolve(), bool(mirror))
        Handler.scan = scan
        threading.Thread(target=scan.load, daemon=True).start()
        return self.json({"name": name, "mirror": bool(mirror)})

    def do_GET(self):
        self.guarded("GET")

    def do_POST(self):
        self.guarded("POST")

    def do_PUT(self):
        self.guarded("PUT")

    def guarded(self, method):
        try:
            self.route(method)
        except (KeyError, ValueError, json.JSONDecodeError) as e:
            self.json({"error": str(e)}, 400)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("scan", type=Path, nargs="?", help="scan directory with pass.raw (none: the page offers a list)")
    parser.add_argument("--mirror", action="store_true", help="the film lay the other side up (for a scan without scan.json)")
    parser.add_argument("--port", type=int, default=8135)
    parser.add_argument("--simulate", type=Path, metavar="PASS_RAW", help="no scanner: replay this stored pass instead")
    args = parser.parse_args(argv)
    from optiscan import moves
    moves.select = moves.DEFAULT  # fast holder moves in eighth steps, as the commands make them
    Handler.mirror = args.mirror
    if args.simulate:
        if not args.simulate.is_file():
            print(f"no such file: {args.simulate}", file=sys.stderr)
            return 2
        make = lambda report: scanner.SimulatedDriver(args.simulate, report=report)
        Handler.station = scanner.Station(make, SCANS)
    else:
        Handler.station = scanner.Station(scans=SCANS)
    if args.scan:
        scan = Scan(args.scan.resolve(), args.mirror)
        if not (scan.dir / "pass.raw").exists() and not (scan.cache / f"meta-{scan.tag()}.json").exists():
            print(f"no pass.raw in {scan.dir}", file=sys.stderr)
            return 2
        Handler.scan = scan
        threading.Thread(target=scan.load, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"http://127.0.0.1:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
