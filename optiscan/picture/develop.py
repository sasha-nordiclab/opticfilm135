"""The numbers of a strip, measured once and kept, and the frames developed
with them.

Needs numpy; not imported by the driver. The editor in app/ measures the
strip on its small previews (`measure`), keeps the numbers next to them, and
develops the same numbers into the full-size frame (`export_frame`), so that
what was seen is what is written, only larger."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from optiscan import frames, tiff

from . import chain, negative

BLOCK = 256   # rows of the picture written at a time
MARGIN = 48   # rows more on each side of a block: a streak of the sensor drawn from its neighbours looks across them


def measure(pictures) -> dict:
    """The numbers of a strip from its pictures (one per frame, in order, as
    `negative.window` gives them): the densest place and the film base per
    channel, the balance of the channels, the exposure, and per frame the black
    and the white of its brightness and the pivot of its contrast. Lists and
    floats only, so that the dict goes through json."""
    pics = list(pictures)
    low, high = negative.levels(pics)
    balance, exposure = negative.look(pics, low, high, chain.RANGE, 0.18, True, None, True)
    per_frame = []
    for p in pics:
        x = negative.linear(p, low, high, chain.RANGE, balance, exposure, chain.PURITY)
        black, white = negative.ends(x)
        pivot = negative.middle(negative.finish(x, black, white, chain.SATURATION, 1.0))
        per_frame.append({"black": black, "white": white, "pivot": pivot})
    return {"low": low.tolist(), "high": high.tolist(), "balance": np.asarray(balance).tolist(),
            "exposure": float(exposure), "frames": per_frame}


def density(picture: np.ndarray, numbers: dict) -> np.ndarray:
    """Negative samples -> the balanced density 0..1 (float32) of the strip."""
    low, high = np.asarray(numbers["low"]), np.asarray(numbers["high"])
    return negative.bend(negative.density(picture, low, high), np.asarray(numbers["balance"])).astype(np.float32)


def render(d: np.ndarray, numbers: dict, frame_number: int, settings: dict) -> np.ndarray:
    """Balanced density -> sRGB-encoded 0..1 with the settings of a frame."""
    f = numbers["frames"][frame_number - 1]
    return chain.render(d, settings, numbers["exposure"], f["black"], f["white"], f["pivot"])


def export_frame(data: np.ndarray, window, dpi: int, mirror: bool, gains: np.ndarray | None, numbers: dict,
                 frame_number: int, settings: dict, path, block: int = BLOCK) -> tuple[int, int]:
    """Writes the frame at full size as a 16-bit TIFF: the window cut as the
    previews are (`negative.window`, streaks taken out, nothing binned),
    developed with the stored numbers and the settings of the frame, turned by
    settings["rotation"]. Done a block of rows at a time. Returns (width, height)."""
    x0, x1, y0, y1 = window
    across = frames.picture_steps(dpi, data.shape[1])[0]
    rows = (y1 - y0) // across
    out = None
    for first in range(0, rows, block):
        last = min(rows, first + block)
        lo, hi = max(0, first - MARGIN), min(rows, last + MARGIN)
        picture = negative.window(data, x0, x1, y0 + lo * across, y0 + hi * across, dpi, False, gains)
        v = render(density(picture, numbers), numbers, frame_number, settings)
        words = np.round(v * 65535).astype("<u2")[first - lo : first - lo + last - first]
        if out is None:
            out = np.empty((rows, words.shape[1], 3), dtype="<u2")
        out[first:last] = words
    if out is None:
        raise ValueError("an empty window")
    if mirror:
        out = out[::-1]
    out = np.rot90(out, -chain.clean(settings)["rotation"] // 90)
    height, width = out.shape[:2]
    tiff.write(Path(path), width, height, (np.ascontiguousarray(row).tobytes() for row in out), min(dpi, frames.DPI * max(1, data.shape[1] // frames.WIDTH)))
    return width, height
