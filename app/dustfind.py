"""Dust finder for the editor: small dark places of a negative, scored by the network of tools/dusttrain.py (ONNX, numpy and onnxruntime only).

`find(negative)` gives the places of one frame, turned as the marks are, that the network takes for dust:
[{"x", "y", "r", "score"}], score being the logit (above 0: more likely dust than not). The network was taught
on frames of 3600 dpi; the caller has to refuse others.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

import samples

MODEL = Path(__file__).resolve().parent.parent / "local" / "models" / "dust-finder.onnx"
BATCH = 2048
APART = 4      # a place this near a better one is the same dust
WINDOW = 7     # half the window in which the size of a dark place is counted


def planes(patches: np.ndarray, levels: np.ndarray) -> np.ndarray:
    """The six planes the network takes (as dusttrain.inputs): the dips of the three colours and the level of the film in each."""
    n = len(patches)
    out = np.empty((n, 6, samples.PATCH, samples.PATCH), dtype=np.float32)
    out[:, :3] = patches.astype(np.float32) * (5.0 / samples.SCALE)
    out[:, 3:] = (levels.astype(np.float32) * 2.0)[:, :, None, None]
    return out


def scorer(model_path: Path | str = MODEL):
    """The network as a function: (patches, levels) -> logits, in batches."""
    path = Path(model_path)
    if not path.exists():
        raise FileNotFoundError(f"no dust finder at {path}: teach one with tools/dusttrain.py (it writes dust-finder.onnx)")
    import onnxruntime
    session = onnxruntime.InferenceSession(str(path), providers=["CPUExecutionProvider"])

    def score(patches: np.ndarray, levels: np.ndarray) -> np.ndarray:
        out = [session.run(None, {"patches": planes(patches[a : a + BATCH], levels[a : a + BATCH])})[0] for a in range(0, len(patches), BATCH)]
        return np.concatenate(out).astype(np.float32) if out else np.zeros(0, dtype=np.float32)
    return score


def radius(least: np.ndarray, at: np.ndarray) -> np.ndarray:
    """Half the width of a mark for each place: from how many pixels around it are more than half as dark as it is."""
    out = np.empty(len(at))
    for i, (y, x) in enumerate(at):
        window = least[y - WINDOW : y + WINDOW + 1, x - WINDOW : x + WINDOW + 1]
        count = int((window > 0.5 * least[y, x]).sum())
        out[i] = np.clip(np.sqrt(count / np.pi) + 3, 4, 12)
    return np.round(out, 1)


def find(negative: np.ndarray, model_path: Path | str = MODEL, score=None) -> list:
    """The places of a frame of the negative (h, w, 3) that score above 0, best first. `score`: (patches, levels) -> logits."""
    if score is None:
        score = scorer(model_path)
    dip, level = samples.dips(negative)
    at, least = samples.places(dip)
    if not len(at):
        return []
    patches, levels = samples.cut(dip, level, at)
    logits = np.asarray(score(patches, levels), dtype=np.float32)
    keep = np.flatnonzero(logits > 0)
    keep = keep[np.argsort(-logits[keep], kind="stable")]
    cells, kept = {}, []
    for i in keep:
        y, x = int(at[i, 0]), int(at[i, 1])
        cx, cy = x // APART, y // APART
        if any(abs(kx - x) < APART and abs(ky - y) < APART and np.hypot(kx - x, ky - y) < APART
               for gx in (cx - 1, cx, cx + 1) for gy in (cy - 1, cy, cy + 1) for kx, ky in cells.get((gx, gy), ())):
            continue
        cells.setdefault((cx, cy), []).append((x, y))
        kept.append(i)
    kept = np.array(kept, dtype=int)
    if not len(kept):
        return []
    sizes = radius(least, at[kept])
    return [{"x": int(at[i, 1]), "y": int(at[i, 0]), "r": float(sizes[j]), "score": round(float(logits[i]), 2)} for j, i in enumerate(kept)]
