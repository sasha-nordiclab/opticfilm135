"""Samples for teaching a dust finder, cut from a frame that was marked by
hand (app/dust.py). Numpy only.

A sample is a square of PATCH pixels (0.23 mm of film at 3600 per inch) around
a small dark place of the negative, as the three colours' densities differ
there from the film around (the level and the colour of the picture taken
out, in steps of 1 / SCALE of a density), with the answer the person gave:
dust, scratch, or not dust. With it go three numbers, how dense the film is
there against the middle of the frame, and for the whole file the scanner,
the resolution, the width of the pass and whether the film is black and
white. No picture, no name of a file, no place in the frame, no date.

Where the answers come from: a place under a mark is dust (or a scratch); a
place inside a checked area and away from every mark is not dust; anything
else is not taken, the person did not say.

A file of samples (npz): `patches` int8 (n, 3, PATCH, PATCH), `labels` uint8
(n: 0 not dust, 1 dust, 2 scratch), `levels` float16 (n, 3), `meta` (JSON).
"""

from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path

import numpy as np

VERSION = 1
PATCH = 32
SCALE = 200          # patches hold density x SCALE, clipped to an int8
AROUND = 15          # the film around a pixel: the mean over a square of 2 x AROUND + 1
DARK = 0.04          # the least dip, in density and in every colour, for a place to be looked at
APART = 3            # places nearer than this are one place
CLEAR = 4            # pixels a "not dust" place keeps from every mark
MOST_NOT_DUST = 3000  # places that are not dust kept from one frame: the darkest half of them, the rest at random
NOT_DUST, DUST, SCRATCH = 0, 1, 2


def blur(a: np.ndarray, k: int) -> np.ndarray:
    """The mean over a square of 2k+1 pixels."""
    c = np.cumsum(np.cumsum(np.pad(a, ((k + 1, k), (k + 1, k)), mode="edge"), 0, dtype=np.float64), 1)
    n = 2 * k + 1
    return ((c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]) / (n * n)).astype(np.float32)


def largest(a: np.ndarray, k: int) -> np.ndarray:
    """The largest value in a square of 2k+1 pixels."""
    out = a.copy()
    for axis in (0, 1):
        pad = np.pad(out, [(k, k) if i == axis else (0, 0) for i in range(2)], constant_values=-np.inf)
        out = np.max(np.stack([np.take(pad, range(s, s + a.shape[axis]), axis=axis) for s in range(2 * k + 1)]), axis=0)
    return out


def dips(negative: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(dip, level) of a frame of the negative (h, w, 3, as the sensor read it): how much denser each pixel is than
    the film around it, per colour, and the density of that film against the middle of the frame."""
    light = np.maximum(negative.astype(np.float32), 1.0)
    around = np.stack([blur(blur(light[..., c], 1), AROUND) for c in range(3)], -1)
    dip = -np.log10(light / around)
    level = -np.log10(around)
    return dip, level - np.median(level[::8, ::8].reshape(-1, 3), axis=0)


def places(dip: np.ndarray) -> np.ndarray:
    """Rows and columns (n, 2) of the small dark places: where the dip of the colour that dips least peaks."""
    least = np.stack([blur(dip[..., c], 1) for c in range(3)], -1).min(axis=2)
    half = PATCH // 2
    peak = (least > DARK) & (least >= largest(least, APART))
    peak[:half], peak[-half:], peak[:, :half], peak[:, -half:] = False, False, False, False
    return np.argwhere(peak), least


def cut(dip: np.ndarray, level: np.ndarray, at: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    half = PATCH // 2
    patches = np.zeros((len(at), 3, PATCH, PATCH), dtype=np.int8)
    for i, (r, c) in enumerate(at):
        patches[i] = np.clip(np.round(dip[r - half : r + half, c - half : c + half].transpose(2, 0, 1) * SCALE), -127, 127)
    levels = level[at[:, 0], at[:, 1]].astype(np.float16) if len(at) else np.zeros((0, 3), dtype=np.float16)
    return patches, levels


def collect(negative: np.ndarray, kinds: np.ndarray, marks: list, checked: list, seed: int = 0, auto: np.ndarray | None = None) -> dict:
    """The samples of one frame. `negative`: the frame of the negative turned as the marks are; `kinds`: what is
    under the marks (h, w: 0 nothing, 1 dust, 2 scratch); `marks`: the marks (for a sample at the darkest pixel
    of each, found or not); `checked`: the boxes in which everything was marked; `auto`: a mask of what a finder's
    proposals taken as marks cover: no sample, but no "not dust" sample next to them either."""
    h, w = kinds.shape
    half = PATCH // 2
    dip, level = dips(negative)
    at, least = places(dip)
    under = kinds[at[:, 0], at[:, 1]] if len(at) else np.zeros(0, dtype=np.uint8)
    marked, answers = [at[under > 0]], [under[under > 0]]
    for m in marks:  # a mark with nothing found under it still says where dust is
        xs, ys = [p[0] for p in m["points"]], [p[1] for p in m["points"]]
        r = int(m["r"]) + 1
        x0, x1 = max(half, int(min(xs)) - r), min(w - half, int(max(xs)) + r + 1)
        y0, y1 = max(half, int(min(ys)) - r), min(h - half, int(max(ys)) + r + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        here = np.where(kinds[y0:y1, x0:x1] > 0, least[y0:y1, x0:x1], -np.inf)
        if not np.isfinite(here.max()):
            continue
        r_, c_ = np.unravel_index(int(here.argmax()), here.shape)
        marked.append(np.array([[y0 + r_, x0 + c_]]))
        answers.append(np.array([kinds[y0 + r_, x0 + c_]], dtype=np.uint8))
    marked, answers = np.concatenate(marked), np.concatenate(answers)
    if len(marked):  # one sample of a place
        _, first = np.unique(marked // APART, axis=0, return_index=True)
        marked, answers = marked[np.sort(first)], answers[np.sort(first)]

    inside = np.zeros((h, w), dtype=bool)
    for x0, y0, x1, y1 in checked:
        inside[max(0, int(y0)) : int(y1), max(0, int(x0)) : int(x1)] = True
    near = blur(((kinds > 0) | auto if auto is not None else kinds > 0).astype(np.float32), CLEAR) > 0.5 / (2 * CLEAR + 1) ** 2
    free = at[(under == 0) & inside[at[:, 0], at[:, 1]] & ~near[at[:, 0], at[:, 1]]] if len(at) else at
    if len(free) > MOST_NOT_DUST:
        order = np.argsort(-least[free[:, 0], free[:, 1]])
        rest = np.random.default_rng(seed).permutation(order[MOST_NOT_DUST // 2 :])[: MOST_NOT_DUST - MOST_NOT_DUST // 2]
        free = free[np.concatenate([order[: MOST_NOT_DUST // 2], rest])]

    everywhere = np.concatenate([marked, free]) if len(marked) or len(free) else np.zeros((0, 2), dtype=int)
    patches, levels = cut(dip, level, everywhere)
    labels = np.concatenate([answers.astype(np.uint8), np.zeros(len(free), dtype=np.uint8)])
    return {"patches": patches, "labels": labels, "levels": levels}


def meta(scanner: str, dpi: int, width: int, bw: bool) -> dict:
    return {"version": VERSION, "patch": PATCH, "scale": SCALE, "scanner": scanner, "dpi": int(dpi), "width": int(width), "bw": bool(bw)}


def write(path: Path, samples: dict, about: dict) -> None:
    np.savez_compressed(path, patches=samples["patches"], labels=samples["labels"], levels=samples["levels"], meta=json.dumps(about))


def read(path: Path) -> tuple[dict, dict]:
    with np.load(path) as z:
        return {k: z[k] for k in ("patches", "labels", "levels")}, json.loads(str(z["meta"]))


def name_of(folder: Path, scan: str, frame: int) -> str:
    """The name of the file a frame's samples are kept in: it says nothing of the scan (a hash with a salt that
    stays on this machine), and is the same every time, so that marking the frame again replaces its samples."""
    folder.mkdir(parents=True, exist_ok=True)
    salt = folder / "salt"
    if not salt.exists():
        salt.write_text(secrets.token_hex(16))
    return hashlib.sha256(f"{salt.read_text()}|{scan}|{frame}".encode()).hexdigest()[:20] + ".npz"


def counts(folder: Path) -> dict:
    out = {"files": 0, "dust": 0, "scratch": 0, "not_dust": 0}
    for path in sorted(folder.glob("*.npz")) if folder.is_dir() else []:
        with np.load(path) as z:
            labels = z["labels"]
        out["files"] += 1
        out["dust"] += int((labels == DUST).sum())
        out["scratch"] += int((labels == SCRATCH).sum())
        out["not_dust"] += int((labels == NOT_DUST).sum())
    return out


def gather(paths) -> tuple[dict, list]:
    """Sample files put together: the samples, a `group` (which file each came from) and the files' meta."""
    parts, abouts, groups = [], [], []
    for i, path in enumerate(paths):
        s, about = read(Path(path))
        if about.get("version") != VERSION or about.get("patch") != PATCH or about.get("scale") != SCALE:
            raise ValueError(f"{path}: samples of another kind ({about})")
        if "group" in s:
            pass
        parts.append(s)
        abouts.append(about)
        groups.append(np.full(len(s["labels"]), i, dtype=np.int32))
    if not parts:
        return {"patches": np.zeros((0, 3, PATCH, PATCH), np.int8), "labels": np.zeros(0, np.uint8), "levels": np.zeros((0, 3), np.float16), "group": np.zeros(0, np.int32)}, []
    out = {k: np.concatenate([p[k] for p in parts]) for k in ("patches", "labels", "levels")}
    out["group"] = np.concatenate(groups)
    return out, abouts


def export(folder: Path, path: Path) -> dict:
    """Every kept sample in one file, to send by hand. Frames are told apart by a number only."""
    files = sorted(p for p in folder.glob("*.npz"))
    samples, abouts = gather(files)
    np.savez_compressed(path, patches=samples["patches"], labels=samples["labels"], levels=samples["levels"], group=samples["group"],
                        meta=json.dumps({**(abouts[0] if abouts else meta("", 0, 0, False)), "frames": abouts}))
    return {"path": str(path), "frames": len(files), "samples": int(len(samples["labels"]))}
