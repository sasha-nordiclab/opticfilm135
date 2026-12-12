"""Dust and scratches of a frame: marked by hand in the Dust tab of the editor,
repaired, and the repair judged. The marks and the verdicts are the truth a
dust finder and the repair are checked against. The export of the editor puts
the same repair into the files it writes.

The frames are developed as the editor exports them now (the saved settings of
the scan with their detail work, mirrored and turned the same way) and kept in
<scan>/dust-marks/: frame-N.npy (16 bit), frame-N.jpg for the page, and
frame-N.json with the key of what the frame was developed from
(server.Scan.frame_key); with another key the frame is developed again.
Everything marked goes to <scan>/dust-marks/marks.json after every change:

    {"frames": {"1": {"size": [w, h], "mirror": true, "rotation": 0, "window": [x0, x1, y0, y1],
                      "marks": [{"kind": "dust", "r": 6, "points": [[x, y], ...]}],  # a taken proposal also "auto": true, "score": s
                      "checked": [[x0, y0, x1, y1], ...],
                      "review": [{"box": [x0, y0, x1, y1], "verdict": "good"}],
                      "repaired": {"marks": 67, "pixels": 12402, "frame": "<key>"}}},
     "aside": [{"frame": 1, ...}]}

in pixels of the exported frame; a mark is a dot (one point) or a stroke, `r`
is half its width. A checked area is a box in which everything was marked:
whatever a finder finds there outside the marks is not dust. Outside the
boxes an unmarked place says nothing.

The marks belong to the frame as it was when they were made: its size, the
side of the film, its turn and its window in the pass. Turned or seen from the
other side since, they are carried over exactly (`Marks.fit`). Cut anew, they
no longer fit (`Misfit`): the page starts the frame over and the old record
goes to "aside". A record whose window carries another number now (a frame
was taken out or put in on the Cut table) follows its window (`Marks.rehome`).

Repair needs onnxruntime and the LaMa model (Apache 2.0) at
local/models/lama_fp32.onnx, from huggingface.co/Carve/LaMa-ONNX. Under a
mark only what stands out from the film around it is replaced; the model
fills it from a piece of 512 pixels around, and grain as strong as next to it
is put on top (`repair_picture`). What it replaced is kept as a patch,
patch-N.npz: the rows, the columns and the 16-bit sRGB values of the replaced
pixels, under a key of the frame, the marks and REPAIR. The page's Repair and
the export take the same patch: made once, it is laid into every file of the
frame (for a ProPhoto file through develop.reburned). The page also writes
repaired-N.tif (16 bit, sRGB) and repaired-N.jpg.

Find dust (app/dustfind.py, a small network taught on what people marked) writes the
places it takes for dust to found-N.json: {"found": [{"x", "y", "r", "score"}], "model": {...},
"of": {the size, side, turn and window of the frame}}.
The page shows them as rings; the ones taken become marks of the same kind as
the hand marks, with "auto": true and the "score". Samples for teaching leave
those out: they say nothing about what a person judged.

A file found-N.png in that folder (any mask of the frame's size, from a
finder) is shown over the frame in yellow.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

import dustfind
import samples
import scanner
from optiscan import tiff
from optiscan.picture import develop, negative

KINDS = {"dust": 255, "scratch": 128}
MODEL = Path(__file__).resolve().parent.parent / "local" / "models" / "lama_fp32.onnx"
SIDE = 512        # the piece the model sees
INNER = 64        # a place this near the side of a piece waits for a piece of its own
STANDS_OUT = 0.04  # of the scale: the least a pixel under a mark differs from the film around to be replaced
SHARE = 0.3       # ... and of the most any pixel under that mark differs
REPAIR = 1        # the version of the repair: another number, and the kept patches are made again
GEOMETRY = ("size", "mirror", "rotation", "window")  # of a frame, in its record: what the places of its marks hang on


class NotRepaired(Exception):
    """The repair of a frame cannot be made: the export writes the frame without it and says why."""


class Misfit(NotRepaired):
    """The marks were made on another cut of the frame."""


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


# ---- the repair: one for the Dust page and for the export ----
_lama = None  # the session of the model, one for the process
_lama_lock = threading.Lock()


def lama():
    """The LaMa model as a fill: (piece, hidden) -> the piece filled, 0..1. The model is loaded at the first call,
    once for the process. NotRepaired when the model or onnxruntime is not there."""
    global _lama
    with _lama_lock:
        if _lama is None:
            if not MODEL.exists():
                raise NotRepaired(f"no model at {MODEL} (lama_fp32.onnx of huggingface.co/Carve/LaMa-ONNX)")
            try:
                import onnxruntime
            except ImportError:
                raise NotRepaired("onnxruntime is not installed") from None
            try:
                _lama = onnxruntime.InferenceSession(str(MODEL), providers=["CPUExecutionProvider"])
            except Exception as e:
                raise NotRepaired(f"the model at {MODEL} cannot be loaded: {e}") from None
        session = _lama

    def fill(tile: np.ndarray, hidden: np.ndarray) -> np.ndarray:
        return session.run(None, {"image": tile.transpose(2, 0, 1)[None], "mask": hidden[None, None].astype(np.float32)})[0][0].transpose(1, 2, 0) / 255

    return fill


def repair_picture(picture: np.ndarray, marks: list, fill, seed: int = 0, progress=None) -> np.ndarray:
    """Replaces in place, in a float32 sRGB picture 0..1 (H, W, 3), what stands out under the marks; returns the
    mask of what was replaced. `fill(piece, hidden)` gives a piece of SIDE pixels a side with its hidden pixels
    filled (`lama()`, or a stand-in); grain as uneven as the film next to the place is put on top, drawn from `seed`.
    The replaced pixels may lie a little outside 0..1. `progress(done, total)`, in pixels, is called after every
    piece; when it raises, the work ends there: nothing was written anywhere but into `picture`.
    NotRepaired for a frame smaller than a piece."""
    side, room = SIDE, INNER
    h, w = picture.shape[:2]
    if h < side or w < side:
        raise NotRepaired(f"the frame is {w} x {h} pixels, smaller than the piece of {side} the model takes")
    mask = defects(picture, marks)
    left = mask.copy()
    total = int(mask.sum())
    rng = np.random.default_rng(seed)
    while True:
        rows = np.flatnonzero(left.any(axis=1))
        if not len(rows):
            break
        y = int(rows[0])
        x = int(np.flatnonzero(left[y])[0])
        y0, x0 = min(max(y - 96, 0), max(h - side, 0)), min(max(x - side // 2, 0), max(w - side, 0))
        here = (slice(y0, y0 + side), slice(x0, x0 + side))
        tile, hidden = picture[here], mask[here]
        inner = np.zeros((side, side), dtype=bool)  # room around what is filled, except at the side of the frame
        inner[(room if y0 else 0):(side - room if y0 + side < h else side), (room if x0 else 0):(side - room if x0 + side < w else side)] = True
        now = left[here] & inner
        now[y - y0, x - x0] = True  # so that every piece gets something done
        got = np.where(now[..., None], fill(tile, hidden), tile)
        # grain: as uneven as the film next to the place, less what the model gave
        ring = grow(hidden, 10) & ~grow(hidden, 2)
        share = np.maximum(blur(ring.astype(np.float32), 12), 1e-3)
        fine, gave = tile - soft(tile), got - soft(got)
        want = np.stack([blur(np.where(ring, fine[..., c] ** 2, 0), 12) / share for c in range(3)], -1)
        have = np.stack([blur(np.where(now, gave[..., c] ** 2, 0), 12) / np.maximum(blur(now.astype(np.float32), 12), 1e-3) for c in range(3)], -1)
        noise = rng.normal(size=tile.shape).astype(np.float32)
        noise -= soft(noise)
        noise /= noise.std()
        picture[here] = np.where(now[..., None], got + noise * np.sqrt(np.maximum(want - have, 0)), tile)
        left[here] &= ~now
        if progress:
            progress(total - int(left.sum()), total)
    return mask


def marked_in(entry: dict) -> bool:
    """Whether a record holds anything a person did."""
    return bool(entry.get("marks") or entry.get("checked") or entry.get("review"))


class Marks:
    def __init__(self, scan):
        """`scan`: a scan the editor has open and loaded (server.Scan)."""
        self.scan = scan
        self.dir = scan.dir
        self.out = self.dir / "dust-marks"
        self.file = self.out / "marks.json"
        # held in this order when more than one is: mending, making, lock
        self.lock, self.making, self.mending = threading.Lock(), threading.RLock(), threading.Lock()
        self.job = {"what": "repair", "frame": 0, "running": False, "done": 0, "total": 0, "error": None}
        self.fill = None  # the fill of the repair; None: the LaMa model (lama())
        self.count = len(scan.windows)
        try:
            self.data = json.loads(self.file.read_text())
            if not (isinstance(self.data, dict) and isinstance(self.data.get("frames", {}), dict)
                    and all(isinstance(e, dict) for e in self.data.get("frames", {}).values())
                    and isinstance(self.data.get("aside", []), list) and all(isinstance(e, dict) for e in self.data.get("aside", []))):
                raise ValueError("not a record of marks")
        except OSError:
            self.data = {"frames": {}}
        except ValueError:  # a damaged file, or one that is not a record of marks: keep it aside, not overwritten by the next save
            try:
                self.file.replace(self.file.with_name("marks.json.bak"))
            except OSError:
                pass
            self.data = {"frames": {}}
        self.rehome()

    def rehome(self) -> None:
        """Marks follow their frame. After a frame was taken out or put in on the Cut table the frames that were
        not touched carry other numbers: a record whose window is that of another frame now goes to that frame. A
        record in its way that fits no frame goes to "aside", and a frame whose record does not fit it takes back
        the record of its window from there."""
        try:
            place = {tuple(int(v) for v in w): str(n) for n, w in enumerate(self.scan.windows, 1)}
        except (TypeError, ValueError):
            return
        frames = self.data.setdefault("frames", {})
        aside = self.data.get("aside") or []
        home = lambda e: place.get(tuple(e["window"])) if isinstance(e.get("window"), list) else None  # noqa: E731
        out = {n: e for n, e in frames.items() if home(e) == n}
        rest = [(n, e) for n, e in frames.items() if n not in out]
        changed = False
        for n, e in list(rest):  # windows that carry another number now
            if home(e) is not None and home(e) not in out:
                out[home(e)] = e
                rest.remove((n, e))
                changed = True
        for n, e in rest:  # a record without a window, or of a window that is no more: it stays where there is room
            if n not in out:
                out[n] = e
                continue
            changed = True
            if marked_in(e):
                aside.append({"frame": int(n), **e})
        for i in range(len(aside) - 1, -1, -1):  # the last put aside first
            n = home(aside[i])
            there = out.get(n, {})
            if n is None or home(there) == n or (marked_in(there) and "window" not in there):
                continue
            if marked_in(there):
                aside.append({"frame": int(n), **there})
            out[n] = {k: v for k, v in aside.pop(i).items() if k != "frame"}
            changed = True
        if changed:
            self.data["frames"] = out
            self.data.pop("aside", None)
            if aside:
                self.data["aside"] = aside
            self.save()

    # ---- the frame ----
    def settings(self, n: int) -> dict:
        """The settings frame n is developed with now."""
        return self.scan.look(self.scan.settings(n))

    def label(self, n: int):
        """The number on the film of frame n: what the page shows."""
        labels = getattr(self.scan, "labels", [])
        return labels[n - 1] if n <= len(labels) else n

    def geometry(self, n: int, s: dict | None = None) -> dict:
        """The frame as it is developed now: its size, the side of the film, its turn and its window in the pass."""
        rotation = int((self.settings(n) if s is None else s)["rotation"])
        return {"size": list(self.scan.final_size(n, rotation)), "mirror": bool(self.scan.mirror), "rotation": rotation,
                "window": [int(v) for v in self.scan.windows[n - 1]]}

    def kept_key(self, n: int) -> str | None:
        """The key frame-N.npy was developed under (server.Scan.frame_key), from frame-N.json beside it."""
        try:
            return json.loads((self.out / f"frame-{n}.json").read_text())["key"]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def words(self, n: int, s: dict | None = None) -> np.ndarray:
        """The frame as the export has it now, 16 bit, sRGB: kept in frame-N.npy, and developed again when the
        settings, the cut, the pass or the code are not what it was developed from."""
        s = self.settings(n) if s is None else s
        key = self.scan.frame_key(n, s)
        path, about = self.out / f"frame-{n}.npy", self.out / f"frame-{n}.json"
        with self.making:
            self.out.mkdir(exist_ok=True)
            words = None
            if self.kept_key(n) == key:
                try:
                    words = np.load(path)
                except Exception:  # empty, cut short or not a frame at all: developed again
                    words = None
            if words is None:
                grain = self.scan.grain_level(n, s) if self.scan.needs_grain(s) else None
                words = self.scan.with_pass(lambda samples, data: develop.developed(
                    data, self.scan.windows[n - 1], self.scan.dpi, self.scan.mirror, self.scan.gains, self.scan.numbers, n, s, grain))
                about.unlink(missing_ok=True)  # a crash from here on leaves a frame without a key: developed again
                tmp = path.with_name(path.name + ".tmp")
                with open(tmp, "wb") as f:
                    np.save(f, words)
                tmp.replace(path)
                (self.out / f"frame-{n}.jpg").unlink(missing_ok=True)
                scanner.write_atomic(about, json.dumps({"key": key}))
        try:
            self.fit(n, s)
        except Misfit:  # the picture is shown all the same; the page says that the marks are of another cut
            pass
        return words

    def frame(self, n: int) -> bytes:
        """The frame for the page, a JPEG: of the frame as it is developed now, never one kept from other settings."""
        s = self.settings(n)
        path = self.out / f"frame-{n}.jpg"
        with self.making:
            if self.kept_key(n) != self.scan.frame_key(n, s) or not path.exists():
                words = self.words(n, s)
                tmp = path.with_name(path.name + ".tmp")
                Image.fromarray(develop.to_8bit(words)).save(tmp, "JPEG", quality=93, subsampling=0)
                tmp.replace(path)
            return path.read_bytes()

    # ---- what was marked ----
    def save(self) -> None:
        self.out.mkdir(exist_ok=True)
        scanner.write_atomic(self.file, json.dumps(self.data, indent=1))

    def entry(self, n: int) -> dict:
        return self.data["frames"].get(str(n), {})

    def marked(self, n: int) -> bool:
        """Whether anything is marked in frame n for a repair. Reads no file."""
        return bool(self.entry(n).get("marks"))

    def fit(self, n: int, s: dict | None = None) -> None:
        """Brings the record of frame n to the frame as it is developed now. Turned or seen from the other side of
        the film since the marks were made: the points and the boxes are carried over, exactly. Cut anew: Misfit, and
        nothing is changed. A record from before the window was kept is taken for the cut of now when the size of
        its frame is the size of now. A record with nothing marked in it just takes the frame of now."""
        now = self.geometry(n, s)
        with self.lock:
            entry = self.data["frames"].get(str(n))
            if entry is None or {k: entry.get(k) for k in GEOMETRY} == now:
                return
            if "size" not in entry or not marked_in(entry):
                entry.update(now)
                return self.save()
            mirror, rotation = entry.get("mirror", now["mirror"]), entry.get("rotation", now["rotation"])
            if (list(self.scan.final_size(n, rotation)) != list(entry["size"]) if entry.get("window") is None
                    else list(entry["window"]) != now["window"]):
                k = len(entry.get("marks", []))
                raise Misfit(f"frame {self.label(n)} was cut anew after its dust was marked: the {k} mark{'' if k == 1 else 's'} no longer fit it")
            if (mirror, rotation) != (now["mirror"], now["rotation"]):
                shape = develop.frame_size(self.scan.windows[n - 1], self.scan.dpi, self.scan.width)

                def point(x, y):
                    return develop.oriented(shape, now["mirror"], now["rotation"], *develop.unoriented(shape, mirror, rotation, x, y))

                def box(b):
                    (xa, ya), (xb, yb) = point(b[0], b[1]), point(b[2], b[3])
                    return [round(min(xa, xb)), round(min(ya, yb)), round(max(xa, xb)), round(max(ya, yb))]

                for m in entry.get("marks", []):
                    m["points"] = [[round(v, 1) for v in point(x, y)] for x, y in m["points"]]
                if "checked" in entry:
                    entry["checked"] = [box(b) for b in entry["checked"]]
                for v in entry.get("review", []):
                    v["box"] = box(v["box"])
            entry.update(now)
            self.save()

    def fresh(self, n: int, s: dict | None = None) -> None:
        """Before new marks are kept for frame n: a record made on another cut of the frame goes to "aside" in
        marks.json, and the frame starts with an empty one."""
        try:
            self.fit(n, s)
        except Misfit:
            now = self.geometry(n, s)
            with self.lock:
                old = self.data["frames"].pop(str(n), None)
                if old is not None:
                    self.data.setdefault("aside", []).append({"frame": n, **old})
                self.data["frames"][str(n)] = {**now, "marks": []}
                self.save()

    def is_repaired(self, n: int, s: dict | None = None) -> bool:
        """Whether repaired-N.jpg is the repair of the frame as it is developed now."""
        key = (self.entry(n).get("repaired") or {}).get("frame")
        return bool(key) and (self.out / f"repaired-{n}.jpg").exists() and key == self.scan.frame_key(n, self.settings(n) if s is None else s)

    def kept(self, n: int) -> dict:
        s = self.settings(n)
        try:
            self.fit(n, s)
        except Misfit as e:  # the marks are of another cut: the page starts over, the record stays until something new is kept
            return {"marks": [], "checked": [], "review": [], "repaired": None, "misfit": str(e)}
        e = self.entry(n)
        return {"marks": e.get("marks", []), "checked": e.get("checked", []), "review": e.get("review", []),
                "repaired": e.get("repaired") if self.is_repaired(n, s) else None}

    def put(self, n: int, body: dict) -> None:
        def box(b):
            x0, y0, x1, y1 = (float(v) for v in b)
            return [round(min(x0, x1)), round(min(y0, y1)), round(max(x0, x1)), round(max(y0, y1))]

        def one(m):
            out = {"kind": m["kind"], "r": round(float(m.get("r", 4)), 1),
                   "points": [[round(float(x), 1), round(float(y), 1)] for x, y in m["points"]]}
            if m.get("auto"):
                out["auto"] = True
                if "score" in m:
                    out["score"] = round(float(m["score"]), 2)
            return out

        marks = [one(m) for m in body["marks"] if m.get("kind") in KINDS and m.get("points")]
        checked = [b for b in map(box, body.get("checked", [])) if b[2] - b[0] >= 8 and b[3] - b[1] >= 8]
        review = [{"box": box(v["box"]), "verdict": v["verdict"]} for v in body.get("review", []) if v.get("verdict") in ("good", "bad")]
        self.fresh(n)  # the page marks the frame as it is developed now
        now = self.geometry(n)
        with self.lock:
            entry = self.data["frames"].setdefault(str(n), {})
            if "size" not in entry:  # a new record says at once which frame its marks are of
                entry.update(now)
            entry["marks"] = marks
            if "checked" in body:
                entry["checked"] = checked
            if "review" in body:
                entry["review"] = review
            self.save()

    def mask(self, n: int, auto: bool | None = None) -> Image.Image | None:
        """The marks as a picture (255 dust, 128 scratch) of the frame as it is developed now; `auto`: only the
        proposals taken (True) or only the hand marks (False). None when there is no record, or its marks are of
        another cut."""
        try:
            self.fit(n)
        except Misfit:
            return None
        entry = self.entry(n)
        if "size" not in entry:
            return None
        w, h = entry["size"]
        picture = np.zeros((h, w), dtype=np.uint8)
        take = [m for m in entry.get("marks", []) if auto is None or bool(m.get("auto")) == auto]
        for m in sorted(take, key=lambda m: KINDS[m["kind"]]):  # dust over scratches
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

    # ---- the negative of a frame, turned as the frame is now ----
    def negative(self, n: int) -> np.ndarray:
        x0, x1, y0, y1 = self.scan.windows[n - 1]
        picture = self.scan.with_pass(lambda _, data: negative.window(data, x0, x1, y0, y1, self.scan.dpi, False, self.scan.gains))
        return np.ascontiguousarray(develop.orient(picture, self.scan.mirror, self.geometry(n)["rotation"]))

    # ---- samples for teaching a finder (app/samples.py) ----
    @property
    def samples_dir(self) -> Path:
        return self.dir.parent / "dust-samples"  # next to the scans, for all of them

    def collect(self, n: int) -> int:
        """Keeps the samples of a frame: what was marked, and what was left unmarked in the checked areas.
        Misfit when the marks are of another cut of the frame."""
        self.fit(n)
        entry = self.entry(n)
        marks, checked = entry.get("marks", []), entry.get("checked", [])
        path = self.samples_dir / samples.name_of(self.samples_dir, self.dir.name, n)
        if not any(not m.get("auto") for m in marks) and not checked:
            path.unlink(missing_ok=True)
            return 0
        picture = self.negative(n)
        kinds = np.asarray(self.mask(n, auto=False))
        autos = np.asarray(self.mask(n, auto=True)) > 0
        kinds = np.where(kinds == KINDS["dust"], samples.DUST, np.where(kinds == KINDS["scratch"], samples.SCRATCH, 0)).astype(np.uint8)
        if kinds.shape != picture.shape[:2]:
            raise ValueError(f"the marks are of a frame of {kinds.shape}, the negative is {picture.shape[:2]}")
        found = samples.collect(picture, kinds, [m for m in marks if not m.get("auto")], checked, seed=n, auto=autos)
        samples.write(path, found, samples.meta("OpticFilm 135", self.scan.dpi, self.scan.width, self.scan.bw))
        return int(len(found["labels"]))

    def collect_all(self) -> None:
        for n in range(1, self.count + 1):
            if self.entry(n).get("marks") or self.entry(n).get("checked"):
                try:
                    self.collect(n)
                except Misfit:  # marks of another cut say nothing about this frame
                    pass

    # ---- the jobs: one at a time, the page polls `job` ----
    def start(self, what: str, n: int) -> bool:
        with self.lock:
            if self.job["running"]:
                return False
            self.job = {"what": what, "frame": n, "running": True, "done": 0, "total": 0, "error": None}
        threading.Thread(target=self._run, args=(what, n), daemon=True).start()
        return True

    def start_repair(self, n: int) -> bool:
        return self.start("repair", n)

    def _run(self, what: str, n: int) -> None:
        try:
            self.repair(n) if what == "repair" else self.find(n)
        except Exception as e:  # shown by the page
            import traceback
            traceback.print_exc()
            self.job["error"] = f"{type(e).__name__}: {e}"
        self.job["running"] = False

    # ---- the dust finder ----
    def found_file(self, n: int) -> Path:
        return self.out / f"found-{n}.json"

    def found_places(self, n: int) -> dict | None:
        """What the finder found in the frame as it is now; None when nothing was found yet, or it was found in the
        frame turned or cut another way."""
        try:
            body = json.loads(self.found_file(n).read_text())
        except (OSError, ValueError):
            return None
        return body if isinstance(body, dict) and body.get("of") == self.geometry(n) else None

    def find(self, n: int, score=None) -> list:
        """Looks for dust in the frame, keeps the places in found-N.json and returns them."""
        if int(self.scan.dpi) != 3600:
            raise ValueError(f"the finder was taught on scans of 3600 dpi, this one is {self.scan.dpi} dpi")
        path = dustfind.MODEL
        if score is None and not path.exists():
            raise FileNotFoundError(f"no dust finder at {path}: teach one with tools/dusttrain.py (it writes dust-finder.onnx)")
        of = self.geometry(n)
        found = dustfind.find(self.negative(n), path, score)
        about = {"size": path.stat().st_size, "mtime": int(path.stat().st_mtime)} if path.exists() else {}
        self.out.mkdir(exist_ok=True)
        scanner.write_atomic(self.found_file(n), json.dumps({"found": found, "model": about, "of": of}))
        return found

    # ---- the repair ----
    def patch_key(self, n: int, s: dict) -> tuple[list, str]:
        """The marks of frame n and the key a patch of them is kept under (patch-N.npz)."""
        with self.lock:
            marks = [{"r": m["r"], "points": [list(p) for p in m["points"]]} for m in self.entry(n).get("marks", [])]
        key = hashlib.sha1(json.dumps([REPAIR, self.scan.frame_key(n, s), [[m["r"], m["points"]] for m in marks]]).encode()).hexdigest()
        return marks, key

    def kept_patch(self, n: int, s: dict) -> dict | None:
        """The patch kept for frame n as it is now ({"rows", "cols", "words"} as `patch` gives), or None when there is
        none, it is of other marks or settings, or the marks are of another cut. Makes nothing, takes no lock."""
        try:
            self.fit(n, s)
            marks, key = self.patch_key(n, s)
            if not marks:
                return None
            with np.load(self.out / f"patch-{n}.npz") as kept:
                if str(kept["key"]) == key:
                    return {"rows": kept["rows"], "cols": kept["cols"], "words": kept["words"]}
        except Exception:
            pass
        return None

    def patch(self, n: int, s: dict, frame, progress=None) -> dict | None:
        """What the repair replaces in frame n developed with the settings `s`: {"rows", "cols": the places,
        "words": their 16-bit sRGB values, "marks": how many marks, "made": whether it was made just now}; None when
        nothing is marked. Kept in patch-N.npz under a key of the frame, the marks and REPAIR: asked for again, it is
        read back, and neither the model nor `frame` is touched. `frame()` gives the frame developed with `s`, 16 bit,
        sRGB, mirrored and turned; it is called only when the repair has to be made. `progress(done, total)` as in
        repair_picture. Misfit when the marks are of another cut; NotRepaired when the repair cannot be made."""
        with self.mending:
            self.fit(n, s)
            marks, key = self.patch_key(n, s)
            if not marks:
                return None
            path = self.out / f"patch-{n}.npz"
            try:
                with np.load(path) as kept:
                    if str(kept["key"]) == key:
                        return {"rows": kept["rows"], "cols": kept["cols"], "words": kept["words"], "marks": len(marks), "made": False}
            except Exception:  # missing, cut short or damaged: made again
                pass
            fill = self.fill or lama()
            picture = frame().astype(np.float32)
            picture /= 65535
            mask = repair_picture(picture, marks, fill, n, progress)
            rows, cols = np.nonzero(mask)
            words = np.round(np.clip(picture[rows, cols], 0, 1) * 65535).astype("<u2")
            del picture
            self.out.mkdir(exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            with open(tmp, "wb") as f:  # an open file: np.savez would put ".npz" after another name
                np.savez(f, key=np.array(key), rows=rows.astype(np.int32), cols=cols.astype(np.int32), words=words)
            tmp.replace(path)
            return {"rows": rows, "cols": cols, "words": words, "marks": len(marks), "made": True}

    def mend(self, n: int, s: dict, words: np.ndarray, space: str | None, frame, progress=None) -> bool:
        """Puts the repair of frame n into `words`, in place: the frame developed with `s` as it is about to be
        written, 16 bit, mirrored and turned, burned into `space` ("prophoto", else sRGB). False when nothing is
        marked. `frame` and `progress` as in `patch`, which also says what is raised."""
        p = self.patch(n, s, frame, progress)
        if p is None:
            return False
        words[p["rows"], p["cols"]] = develop.reburned(p["words"], space)
        return True

    def repair(self, n: int) -> None:
        """The Repair of the page: the frame as it is developed now with its patch laid in, as repaired-N.tif and
        repaired-N.jpg, and the samples of the frame."""
        s = self.settings(n)
        words = self.words(n, s)

        def progress(done, total):
            self.job["done"], self.job["total"] = done, total

        p = self.patch(n, s, lambda: words, progress)
        if p is None:
            raise ValueError("nothing is marked in this frame")
        words[p["rows"], p["cols"]] = p["words"]
        h, w = words.shape[:2]
        tiff.write(self.out / f"repaired-{n}.tif", w, h, (np.ascontiguousarray(row).tobytes() for row in words),
                   develop.pitch_dpi(self.scan.dpi, self.scan.width), None, develop.tiff_profile("srgb"))
        Image.fromarray(develop.to_8bit(words)).save(self.out / f"repaired-{n}.jpg", quality=93, subsampling=0)
        with self.lock:
            entry = self.data["frames"].setdefault(str(n), {})
            entry["repaired"] = {"marks": p["marks"], "pixels": int(len(p["rows"])), "frame": self.scan.frame_key(n, s)}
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
                       "repaired": [n for n in range(1, m.count + 1) if m.is_repaired(n)]})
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
    if method == "GET" and what == "found" and parts[1].endswith(".json"):
        body = m.found_places(n)
        return h.json(body) if body else h.json({"error": "nothing found yet"}, 404)
    if method == "POST" and what == "find":
        if not m.start("find", n):
            return h.json({"error": "a repair or a search is running"}, 409)
        return h.json({"started": n})
    if method == "GET" and what == "found":
        body = m.found(n)
        return h.send(body, "image/png") if body else h.json({"error": "nothing found yet"}, 404)
    if method == "GET" and what == "mask":
        picture = m.mask(n)
        if picture is None:
            return h.json({"error": "nothing is marked in this frame as it is cut now"}, 404)
        out = io.BytesIO()
        picture.save(out, "PNG")
        return h.send(out.getvalue(), "image/png")
    if method == "GET" and what == "marks":
        return h.json(m.kept(n))
    if method == "PUT" and what == "marks":
        m.put(n, h.body())  # marks of another cut of the frame go aside first (Marks.fresh)
        return h.json({"kept": len(m.entry(n).get("marks", []))})
    if method == "POST" and what == "repair":
        try:
            m.fit(n)
        except Misfit as e:
            return h.json({"error": str(e)}, 409)
        if not m.entry(n).get("marks"):
            return h.json({"error": "nothing is marked in this frame"}, 400)
        if not m.start("repair", n):
            return h.json({"error": "a repair or a search is running"}, 409)
        return h.json({"started": n})
    h.json({"error": "not found"}, 404)
