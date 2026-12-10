"""Signal to noise of a frame, from the samples of the pass as the sensor gave
them.

The frame is laid out in blocks of SIZE x SIZE samples. The noise of a block is
the spread of the difference between neighbours across the film, over sqrt 2:
the slow changes of the picture fall out, the grain of the film and the noise
of the scanner stay (one pass cannot tell the two apart; two passes of the
same frame can, see docs/protocol.md, "Scanner noise against film grain").
The signal is the mean level of the block. Blocks with picture detail in them
have a larger spread than grain and noise give, so the figure is taken from
the quieter half of the blocks at each level.

Two figures per colour: over the whole frame (the median block), and in the
dense film (the darkest tenth of the blocks: the bright places of the positive
of a negative, where the sensor gets the least light and noise shows first).
"""

from __future__ import annotations

import numpy as np

NAMES = ("red", "green", "blue")
SIZE = 32
DENSE = 10  # per cent of the blocks, the darkest, that count as dense film
QUIET = 25  # the percentile of the block noise taken as that of plain film at a level


def _blocks(plane: np.ndarray, size: int) -> tuple:
    """(mean level, noise) per block of a plane (lines x pixels)."""
    n, w = plane.shape[0] // size, plane.shape[1] // size
    v = plane[: n * size, : w * size].astype(np.float32).reshape(n, size, w, size).transpose(0, 2, 1, 3)
    level = v.mean(axis=(2, 3))
    noise = np.diff(v, axis=3).std(axis=(2, 3)) / np.sqrt(2.0)
    return level.ravel(), noise.ravel()


def measure(data: np.ndarray, window, size: int = SIZE) -> dict:
    """`data`: the pass, lines x pixels x 3; `window`: (first line, line after the last, first pixel, pixel after
    the last). Returns {"channels": [{"name", "level", "noise", "snr", "dense_level", "dense_noise", "dense_snr"}],
    "blocks", "size"}; an empty list of channels when the window holds no whole block."""
    x0, x1, y0, y1 = (int(v) for v in window)
    part = data[x0:x1, y0:y1]
    out = {"channels": [], "blocks": 0, "size": size}
    if part.shape[0] < size or part.shape[1] < size:
        return out
    for c, name in enumerate(NAMES):
        level, noise = _blocks(part[:, :, c], size)
        out["blocks"] = int(level.size)

        def figure(sel: np.ndarray) -> tuple:
            lv, nz = float(np.median(level[sel])), float(np.percentile(noise[sel], QUIET))
            return lv, nz, (lv / nz if nz > 0 else float("inf"))

        everywhere = np.ones(level.size, dtype=bool)
        dense = level <= np.percentile(level, DENSE)
        lv, nz, snr = figure(everywhere)
        dl, dn, dsnr = figure(dense)
        out["channels"].append({"name": name, "level": round(lv, 1), "noise": round(nz, 1), "snr": round(min(snr, 9999.0), 1),
                                "dense_level": round(dl, 1), "dense_noise": round(dn, 1), "dense_snr": round(min(dsnr, 9999.0), 1)})
    return out
