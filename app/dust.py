"""Dust and scratches of a frame: marked by hand in the Dust tab of the editor,
repaired, and the repair judged. The marks and the verdicts are the truth a
dust finder and the repair are checked against.

The frames are developed as the editor exports them (the saved settings of the
scan, mirrored and turned the same way) and kept in <scan>/dust-marks/
(frame-N.npy, 16 bit, and frame-N.jpg for the page). Everything marked goes to
<scan>/dust-marks/marks.json after every change:

    {"frames": {"1": {"size": [w, h], "mirror": true, "rotation": 0,
                      "marks": [{"kind": "dust", "r": 6, "points": [[x, y], ...]}],
                      "checked": [[x0, y0, x1, y1], ...],
                      "review": [{"box": [x0, y0, x1, y1], "verdict": "good"}],
                      "repaired": {"marks": 67, "pixels": 12402}}}}

in pixels of the exported frame; a mark is a dot (one point) or a stroke, `r`
is half its width. A checked area is a box in which everything was marked:
whatever a finder finds there outside the marks is not dust. Outside the
boxes an unmarked place says nothing.

Repair needs onnxruntime and the LaMa model (Apache 2.0) at
local/models/lama_fp32.onnx, from huggingface.co/Carve/LaMa-ONNX. Under a
mark only what stands out from the film around it is replaced; the model
fills it from a piece of 512 pixels around, and grain as strong as next to it
is put on top. The result is repaired-N.tif (16 bit, sRGB) and repaired-N.jpg.

A file found-N.png in that folder (any mask of the frame's size, from a
finder) is shown over the frame in yellow.
"""

from __future__ import annotations

import io
import json
import threading
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

import samples
import scanner
from optiscan import tiff
from optiscan.picture import chain, develop, negative

KINDS = {"dust": 255, "scratch": 128}
MODEL = Path(__file__).resolve().parent.parent / "local" / "models" / "lama_fp32.onnx"
SIDE = 512        # the piece the model sees
INNER = 64        # a place this near the side of a piece waits for a piece of its own
STANDS_OUT = 0.04  # of the scale: the least a pixel under a mark differs from the film around to be replaced
SHARE = 0.3       # ... and of the most any pixel under that mark differs


def blur(a: np.ndarray, k: int) -> np.ndarray:
    """The mean over a square of 2k+1 pixels."""
    c = np.cumsum(np.cumsum(np.pad(a, ((k + 1, k), (k + 1, k)), mode="edge"), 0, dtype=np.float64), 1)
    n = 2 * k + 1
    return ((c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]) / (n * n)).astype(np.float32)


def grow(m: np.ndarray, k: int) -> np.ndarray:
    return blur(m.astype(np.float32), k) > 0.5 / (2 * k + 1) ** 2


def soft(a: np.ndarray) -> np.ndarray:
    return np.stack([blur(a[..., c], 1) for c in range(a.shape[2])], -1)


def brushed(m: dict, x0: int, y0: int, w: int, h: int) -> np.ndarray:
    """The pixels under one mark, in a window of the frame."""
    picture = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(picture)
    r, points = m["r"], [(x - x0, y - y0) for x, y in m["points"]]
    if len(points) > 1:
        draw.line(points, fill=255, width=max(1, round(2 * r)))
    for x, y in points:
        draw.ellipse((x - r, y - r, x + r, y + r), fill=255)
    return np.asarray(picture) > 0


def defects(picture: np.ndarray, marks: list) -> np.ndarray:
    """What to replace: under each mark, the pixels that stand out from the film next to the mark."""
    h, w = picture.shape[:2]
    mask = np.zeros((h, w), dtype=bool)
    for m in marks:
        xs, ys = [p[0] for p in m["points"]], [p[1] for p in m["points"]]
        pad = int(m["r"]) + 24
        x0, x1 = max(0, int(min(xs)) - pad), min(w, int(max(xs)) + pad + 1)
        y0, y1 = max(0, int(min(ys)) - pad), min(h, int(max(ys)) + pad + 1)
        if x1 - x0 < 3 or y1 - y0 < 3:
            continue
        brush = brushed(m, x0, y0, x1 - x0, y1 - y0)
        if not brush.any():
            continue
        level = blur(picture[y0:y1, x0:x1].mean(axis=2), 1)
        clear = (~grow(brush, 2)).astype(np.float32)
        weight = blur(clear, 10)
        around = np.where(weight > 0.05, blur(level * clear, 10) / np.maximum(weight, 1e-6), np.median(level[clear > 0]) if clear.any() else np.median(level))
        off = level - around
        inside = off[brush]
        if -inside.min() > inside.max():  # darker than the film around: turn it over
            off, inside = -off, -inside
        core = brush & (off > max(STANDS_OUT, SHARE * float(inside.max())))
        if not core.any():
            core = brush
        mask[y0:y1, x0:x1] |= grow(core, 2) & grow(brush, 2)
    return mask


class Marks:
    def __init__(self, scan):
        """`scan`: a scan the editor has open and loaded (server.Scan)."""
        self.scan = scan
        self.dir = scan.dir
        self.out = self.dir / "dust-marks"
        self.file = self.out / "marks.json"
        self.lock, self.making = threading.Lock(), threading.Lock()
        self.job = {"frame": 0, "running": False, "done": 0, "total": 0, "error": None}
        self.model = None
        self.count = len(scan.windows)
        try:
            self.data = json.loads(self.file.read_text())
        except OSError:
            self.data = {"frames": {}}
        except ValueError:  # a damaged file: keep it aside, not overwritten by the next save
            try:
                self.file.replace(self.file.with_name("marks.json.bak"))
            except OSError:
                pass
            self.data = {"frames": {}}

    # ---- the frame ----
    def words(self, n: int) -> np.ndarray:
        """The frame as the export has it, 16 bit; developed once."""
        path = self.out / f"frame-{n}.npy"
        with self.making:
            self.out.mkdir(exist_ok=True)
            if path.exists():
                return np.load(path)
            s = self.scan.look(self.scan.settings(n))
            words = self.scan.with_pass(lambda samples, data: develop.developed(
                data, self.scan.windows[n - 1], self.scan.dpi, self.scan.mirror, self.scan.gains, self.scan.numbers, n, s, None))
            np.save(path, words)
            with self.lock:
                entry = self.data["frames"].setdefault(str(n), {"marks": []})
                entry.update(size=[words.shape[1], words.shape[0]], mirror=self.scan.mirror, rotation=chain.clean(s)["rotation"])
                self.save()
            return words

    def frame(self, n: int) -> bytes:
        path = self.out / f"frame-{n}.jpg"
        if not path.exists():
            words = self.words(n)
            with self.making:
                if not path.exists():
                    Image.fromarray(develop.to_8bit(words)).save(path, quality=93, subsampling=0)
        return path.read_bytes()

    # ---- what was marked ----
    def save(self) -> None:
        self.out.mkdir(exist_ok=True)
        scanner.write_atomic(self.file, json.dumps(self.data, indent=1))

    def entry(self, n: int) -> dict:
        return self.data["frames"].get(str(n), {})

    def kept(self, n: int) -> dict:
        e = self.entry(n)
        return {"marks": e.get("marks", []), "checked": e.get("checked", []), "review": e.get("review", []),
                "repaired": e.get("repaired") if (self.out / f"repaired-{n}.jpg").exists() else None}

    def put(self, n: int, body: dict) -> None:
        def box(b):
            x0, y0, x1, y1 = (float(v) for v in b)
            return [round(min(x0, x1)), round(min(y0, y1)), round(max(x0, x1)), round(max(y0, y1))]

        marks = [{"kind": m["kind"], "r": round(float(m.get("r", 4)), 1),
                  "points": [[round(float(x), 1), round(float(y), 1)] for x, y in m["points"]]}
                 for m in body["marks"] if m.get("kind") in KINDS and m.get("points")]
        checked = [b for b in map(box, body.get("checked", [])) if b[2] - b[0] >= 8 and b[3] - b[1] >= 8]
        review = [{"box": box(v["box"]), "verdict": v["verdict"]} for v in body.get("review", []) if v.get("verdict") in ("good", "bad")]
        with self.lock:
            entry = self.data["frames"].setdefault(str(n), {})
            entry["marks"] = marks
            if "checked" in body:
                entry["checked"] = checked
            if "review" in body:
                entry["review"] = review
            self.save()

    def mask(self, n: int) -> Image.Image | None:
        entry = self.entry(n)
        if "size" not in entry:
            return None
        w, h = entry["size"]
        picture = np.zeros((h, w), dtype=np.uint8)
        for m in sorted(entry.get("marks", []), key=lambda m: KINDS[m["kind"]]):  # dust over scratches
            picture[brushed(m, 0, 0, w, h)] = KINDS[m["kind"]]
        return Image.fromarray(picture)

    def found(self, n: int) -> bytes | None:
        """A finder's mask of the frame as a see-through yellow PNG, when there is one."""
        path = self.out / f"found-{n}.png"
        if not path.exists():
            return None
        a = np.asarray(Image.open(path).convert("L")) > 0
        rgba = np.zeros(a.shape + (4,), dtype=np.uint8)
        rgba[a] = (255, 220, 0, 150)
        out = io.BytesIO()
        Image.fromarray(rgba).save(out, "PNG")
        return out.getvalue()

    # ---- samples for teaching a finder (app/samples.py) ----
    @property
    def samples_dir(self) -> Path:
        return self.dir.parent / "dust-samples"  # next to the scans, for all of them

    def collect(self, n: int) -> int:
        """Keeps the samples of a frame: what was marked, and what was left unmarked in the checked areas."""
        entry = self.entry(n)
        marks, checked = entry.get("marks", []), entry.get("checked", [])
        path = self.samples_dir / samples.name_of(self.samples_dir, self.dir.name, n)
        if not marks and not checked:
            path.unlink(missing_ok=True)
            return 0
        self.words(n)  # the size and the turn of the frame are kept by it
        x0, x1, y0, y1 = self.scan.windows[n - 1]
        picture = self.scan.with_pass(lambda _, data: negative.window(data, x0, x1, y0, y1, self.scan.dpi, False, self.scan.gains))
        picture = np.ascontiguousarray(develop.orient(picture, self.scan.mirror, self.entry(n).get("rotation", 0)))
        kinds = np.asarray(self.mask(n))
        kinds = np.where(kinds == KINDS["dust"], samples.DUST, np.where(kinds == KINDS["scratch"], samples.SCRATCH, 0)).astype(np.uint8)
        if kinds.shape != picture.shape[:2]:
            raise ValueError(f"the marks are of a frame of {kinds.shape}, the negative is {picture.shape[:2]}")
        found = samples.collect(picture, kinds, marks, checked, seed=n)
        samples.write(path, found, samples.meta("OpticFilm 135", self.scan.dpi, self.scan.width, self.scan.bw))
        return int(len(found["labels"]))

    def collect_all(self) -> None:
        for n in range(1, self.count + 1):
            if self.entry(n).get("marks") or self.entry(n).get("checked"):
                self.collect(n)

    # ---- the repair ----
    def start_repair(self, n: int) -> bool:
        with self.lock:
            if self.job["running"]:
                return False
            self.job = {"frame": n, "running": True, "done": 0, "total": 0, "error": None}
        threading.Thread(target=self._repair, args=(n,), daemon=True).start()
        return True

    def _repair(self, n: int) -> None:
        try:
            self.repair(n)
        except Exception as e:  # shown by the page
            import traceback
            traceback.print_exc()
            self.job["error"] = f"{type(e).__name__}: {e}"
        self.job["running"] = False

    def repair(self, n: int) -> None:
        if self.model is None:
            if not MODEL.exists():
                raise FileNotFoundError(f"no model at {MODEL} (lama_fp32.onnx of huggingface.co/Carve/LaMa-ONNX)")
            import onnxruntime
            self.model = onnxruntime.InferenceSession(str(MODEL), providers=["CPUExecutionProvider"])
        marks = list(self.entry(n).get("marks", []))
        out = self.words(n).astype(np.float32) / 65535
        h, w = out.shape[:2]
        mask = defects(out, marks)
        left = mask.copy()
        self.job["total"] = int(mask.sum())
        rng = np.random.default_rng(n)
        while True:
            rows = np.flatnonzero(left.any(axis=1))
            if not len(rows):
                break
            y = int(rows[0])
            x = int(np.flatnonzero(left[y])[0])
            y0, x0 = min(max(y - 96, 0), max(h - SIDE, 0)), min(max(x - SIDE // 2, 0), max(w - SIDE, 0))
            here = (slice(y0, y0 + SIDE), slice(x0, x0 + SIDE))
            tile, hidden = out[here], mask[here]
            if tile.shape[:2] != (SIDE, SIDE):
                raise ValueError("a frame smaller than the piece the model takes")
            inner = np.zeros((SIDE, SIDE), dtype=bool)  # room around what is filled, except at the side of the frame
            inner[(INNER if y0 else 0):(SIDE - INNER if y0 + SIDE < h else SIDE), (INNER if x0 else 0):(SIDE - INNER if x0 + SIDE < w else SIDE)] = True
            now = left[here] & inner
            now[y - y0, x - x0] = True  # so that every piece gets something done
            filled = self.model.run(None, {"image": tile.transpose(2, 0, 1)[None], "mask": hidden[None, None].astype(np.float32)})[0][0].transpose(1, 2, 0) / 255
            fill = np.where(now[..., None], filled, tile)
            # grain: as uneven as the film next to the place, less what the model gave
            ring = grow(hidden, 10) & ~grow(hidden, 2)
            share = np.maximum(blur(ring.astype(np.float32), 12), 1e-3)
            fine, got = tile - soft(tile), fill - soft(fill)
            want = np.stack([blur(np.where(ring, fine[..., c] ** 2, 0), 12) / share for c in range(3)], -1)
            have = np.stack([blur(np.where(now, got[..., c] ** 2, 0), 12) / np.maximum(blur(now.astype(np.float32), 12), 1e-3) for c in range(3)], -1)
            noise = rng.normal(size=tile.shape).astype(np.float32)
            noise -= soft(noise)
            noise /= noise.std()
            out[here] = np.where(now[..., None], fill + noise * np.sqrt(np.maximum(want - have, 0)), tile)
            left[here] &= ~now
            self.job["done"] = self.job["total"] - int(left.sum())
        words = np.round(np.clip(out, 0, 1) * 65535).astype("<u2")
        tiff.write(self.out / f"repaired-{n}.tif", w, h, (np.ascontiguousarray(row).tobytes() for row in words),
                   develop.pitch_dpi(self.scan.dpi, self.scan.width), None, develop.tiff_profile("srgb"))
        Image.fromarray(develop.to_8bit(words)).save(self.out / f"repaired-{n}.jpg", quality=93, subsampling=0)
        with self.lock:
            entry = self.data["frames"].setdefault(str(n), {})
            entry["repaired"] = {"marks": len(marks), "pixels": int(mask.sum())}
            entry["review"] = [v for v in entry.get("review", []) if v["verdict"] == "good"]  # what was bad is to be looked at again
            self.save()
        self.collect(n)


_open: tuple | None = None  # (the editor's scan, its Marks)
_open_lock = threading.Lock()


def marks_of(scan) -> Marks:
    global _open
    with _open_lock:
        if _open is None or _open[0] is not scan:
            _open = (scan, Marks(scan))
        return _open[1]


def route(h, method: str, parts: list, scan) -> None:
    """/api/dust/...: `h` is the editor's request handler, `scan` its open scan."""
    if scan is None or not scan.ready:
        return h.json({"error": "no scan is open yet"}, 409)
    m = marks_of(scan)

    def number(text: str):
        n = int(text) if text.isdigit() else 0
        return n if 1 <= n <= m.count else None

    if method == "GET" and parts == ["info"]:
        frames = m.data["frames"]
        return h.json({"name": m.dir.name, "frames": m.count, "labels": list(scan.labels) or list(range(1, m.count + 1)),
                       "marked": {n: len(f.get("marks", [])) for n, f in frames.items()},
                       "checked": {n: len(f.get("checked", [])) for n, f in frames.items()},
                       "repaired": [n for n in range(1, m.count + 1) if (m.out / f"repaired-{n}.jpg").exists()]})
    if method == "GET" and parts == ["repair"]:
        return h.json(m.job)
    if method == "GET" and parts == ["samples"]:
        return h.json(samples.counts(m.samples_dir))
    if method == "POST" and parts == ["samples", "export"]:
        m.collect_all()
        return h.json(samples.export(m.samples_dir, m.dir.parent / "dust-samples-export.npz"))
    if len(parts) != 2:
        return h.json({"error": "not found"}, 404)
    what, n = parts[0], number(parts[1].split(".")[0])
    if n is None:
        return h.json({"error": "no such frame"}, 404)
    if method == "GET" and what == "frame":
        return h.send(m.frame(n), "image/jpeg")
    if method == "GET" and what == "repaired":
        path = m.out / f"repaired-{n}.jpg"
        return h.send(path.read_bytes(), "image/jpeg") if path.exists() else h.json({"error": "not repaired yet"}, 404)
    if method == "GET" and what == "found":
        body = m.found(n)
        return h.send(body, "image/png") if body else h.json({"error": "nothing found yet"}, 404)
    if method == "GET" and what == "mask":
        picture = m.mask(n)
        if picture is None:
            return h.json({"error": "the frame was not opened yet"}, 404)
        out = io.BytesIO()
        picture.save(out, "PNG")
        return h.send(out.getvalue(), "image/png")
    if method == "GET" and what == "marks":
        return h.json(m.kept(n))
    if method == "PUT" and what == "marks":
        m.put(n, h.body())
        return h.json({"kept": len(m.entry(n).get("marks", []))})
    if method == "POST" and what == "repair":
        if not m.entry(n).get("marks"):
            return h.json({"error": "nothing is marked in this frame"}, 400)
        if not m.start_repair(n):
            return h.json({"error": "a repair is running"}, 409)
        return h.json({"started": n})
    h.json({"error": "not found"}, 404)
