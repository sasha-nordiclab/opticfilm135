"""How much of the converter's range a pass used, and whether it clipped.

Needs numpy; not imported by the driver. Nothing here talks to the scanner.

Three ways to read a sample as a share of the converter's full scale, named
by `basis` in the result:

- "film": a pass made with the default levels (scan.FLAT; every pass of the
  app). A sample is the share of open light the film lets through times
  scan.FLAT[1][c]; at exposure N the converter sees
  sample / FLAT[1][c] x N x line_gain(N) / 65536 (optiscan/meter.py, which
  this follows). A pass at sensor speed 1 is taken as the same: its
  software flattening (picture/wide.py) aims at the same levels. ASSUMPTION:
  not checked on a pass of the scanner beyond the numbers being alike.
- "converter": raw converter counts / 65536, with no table in between (the
  live rows of a pass at sensor speed 1).
- "level": the plain sample / 65535, when the exposure is not known or the
  levels are not the default ones (a pass with the vendor's levels, a pass
  without scan.json). No recommendation then.

The result: per channel `peak` (the thinnest place, 99.9th percentile, as the
meter takes the film base), `typical` (median) and `clipped` (the share of
samples at the top of the scale, or where the share of the converter is 1 or
more), and, when given, `floor` (the densest place, 0.1th percentile) and
`zero` (the share of samples at 0: black cut off at the bottom); `recommended`, the longest of the allowed exposures that keeps every
channel's peak at or below meter.HEADROOM, the measured share scaled to the
other exposures with the same formula. A peak that clipped is only a lower
bound, which is why a clipped pass is never recommended its own exposure
again: its peak sits at the top of the scale, above the headroom.
"""

from __future__ import annotations

import numpy as np

from .. import meter, scan

CHANNELS = meter.CHANNELS
HEADROOM = meter.HEADROOM
TOP = 65531          # a sample this high or higher is at the top of the scale (65535 less a few counts)
PEAK, TYPICAL, FLOOR = 99.9, 50.0, 0.1
MARGIN = 40          # pixels left out at each edge of a picture, as negative.levels
SHIFT = 4            # live histogram: sample >> SHIFT, 4096 bins
BINS = 65536 >> SHIFT


def factor(exposure: int) -> float:
    """What a sample of film must be multiplied by (over scan.FLAT[1]) to
    be a share of the converter's range at `exposure`."""
    return exposure * meter.line_gain(exposure) / meter.FULL_SCALE


def share(sample, channel: int, exposure: int | None, basis: str):
    """Sample (or array of them) -> share of the converter's full scale."""
    if basis == "film":
        return sample / scan.FLAT[1][channel] * factor(exposure)
    if basis == "converter":
        return sample / 65536
    return sample / 65535


def _scaled(value: float, channel: int, exposure: int, to: int, basis: str) -> float:
    """The share `value` measured at `exposure`, as it would be at `to`."""
    if basis == "level":
        return value
    return value * factor(to) / factor(exposure)


def _clip_sample(channel: int, exposure: int | None, basis: str) -> float:
    """Lowest sample that counts as clipped."""
    if basis == "film":
        return min(TOP, scan.FLAT[1][channel] / factor(exposure))  # share of the converter 1 or more
    return TOP


def describe(peak, typical, clipped, exposure: int | None, basis: str, allowed=None, floor=None, zero=None) -> dict:
    """The result from per-channel samples: `peak`, `typical` (samples, three
    values each) and `clipped` (shares of samples)."""
    allowed = tuple(allowed or scan.EXPOSURES)
    if exposure is None:
        basis = "level"
    out = {"channels": [], "exposure": exposure, "recommended": None, "basis": basis, "headroom": HEADROOM}
    for c in range(3):
        out["channels"].append({"name": CHANNELS[c], "peak": round(float(share(peak[c], c, exposure, basis)), 4),
                                "typical": round(float(share(typical[c], c, exposure, basis)), 4),
                                "clipped": round(float(clipped[c]), 5)})
        if floor is not None:
            out["channels"][-1]["floor"] = round(float(share(floor[c], c, exposure, basis)), 4)
        if zero is not None:
            out["channels"][-1]["zero"] = round(float(zero[c]), 5)
    worst = max(ch["peak"] for ch in out["channels"])
    out["worst_peak"] = worst
    if basis == "level":
        out["note"] = ("exposure not known: plain sample level / 65535, no recommendation" if exposure is None else
                       "levels not the default ones: plain sample level / 65535, no recommendation")
        return out
    out["line_gain"] = [scan.FLAT[0][0], scan._HALF_SCALE[0]]  # meter.line_gain up to exposure 2 and above it, for the page's own scaling
    # How full the pixel is against how full the converter is, per colour, at each of those two gain levels: above 1
    # the pixel's well ends first (meter.channel_limits), and the share of the converter says too little.
    out["well"] = [[round(meter.OPEN_UNIT[c] * meter.FULL_SCALE / (meter.WELL * g), 4) for c in range(3)] for g in out["line_gain"]]
    out["at"] = {n: round(max(_scaled(ch["peak"], 0, exposure, n, basis) for ch in out["channels"]), 4) for n in allowed}
    fit = [n for n in allowed if out["at"][n] <= HEADROOM]
    out["recommended"] = max(fit) if fit else min(allowed)
    return out


def measure(pictures, exposure: int | None, basis: str = "film", allowed=None) -> dict:
    """The result for pictures (arrays of shape (rows, columns, 3), one per
    frame, as negative.window and negative.binned give them): peak and median
    over all of them, an edge of MARGIN left out, every second sample read
    (much as meter._lines reads a preview, without its shift between the colours).
    Clipping is counted on the same samples; a picture that is a mean of
    several samples (the previews of the app are means of 3 x 3) is clipped
    only where all of them were."""
    parts = [p[MARGIN:-MARGIN:2, MARGIN:-MARGIN:2].reshape(-1, 3) for p in pictures if min(p.shape[:2]) > 2 * MARGIN]
    if not parts:
        return describe((0, 0, 0), (0, 0, 0), (0, 0, 0), exposure, basis, allowed)
    s = np.concatenate(parts)
    peak, typical, floor = np.percentile(s, [PEAK, TYPICAL, FLOOR], axis=0)
    shown = basis if exposure is not None else "level"
    clipped = [float((s[:, c] >= _clip_sample(c, exposure, shown)).mean()) for c in range(3)]
    return describe(peak, typical, clipped, exposure, basis, allowed, floor, [float((s[:, c] <= 0).mean()) for c in range(3)])


RAW_MARGIN = 40      # sensor pixels left out at each side of a frame's window
RAW_LINES = 400      # about this many lines of a window are read, every RAW_STEP-th pixel of them, as the meter does
RAW_STEP = 6


def window_samples(data: np.ndarray, window) -> np.ndarray:
    """Samples of the pass itself inside a frame's window (first line, line after the last, first pixel, pixel after
    the last), nothing averaged: (n, 3). The meter (optiscan/meter.py) reads a preview the same way, so the numbers
    of the two agree; a picture made of means (a preview of the app) loses the small thin places of a frame."""
    x0, x1, y0, y1 = (int(v) for v in window)
    inset = int((x1 - x0) * meter.INSET)
    step = max(1, (x1 - x0 - 2 * inset) // RAW_LINES)
    return np.asarray(data[x0 + inset : x1 - inset : step, y0 + RAW_MARGIN : y1 - RAW_MARGIN : RAW_STEP]).reshape(-1, 3)


def measure_samples(s: np.ndarray, exposure: int | None, basis: str = "film", allowed=None) -> dict:
    """The result for samples (n, 3) of the pass, as `measure` gives it for pictures."""
    if not len(s):
        return describe((0, 0, 0), (0, 0, 0), (0, 0, 0), exposure, basis, allowed)
    peak, typical, floor = np.percentile(s, [PEAK, TYPICAL, FLOOR], axis=0)
    shown = basis if exposure is not None else "level"
    clipped = [float((s[:, c] >= _clip_sample(c, exposure, shown)).mean()) for c in range(3)]
    return describe(peak, typical, clipped, exposure, basis, allowed, floor, [float((s[:, c] <= 0).mean()) for c in range(3)])


class Histogram:
    """The same numbers from rows that arrive one block at a time (the live
    strip of a pass): a histogram per colour, `add` the rows, `result` any
    time. Cheap: a bincount per block, 4096 bins, so a percentile is read to
    16 counts."""

    def __init__(self):
        self.counts = np.zeros((3, BINS), dtype=np.int64)
        self.clipped = [0, 0, 0]
        self.zero = [0, 0, 0]
        self.total = 0

    def add(self, rows: np.ndarray, exposure: int | None = None, basis: str = "film") -> None:
        """rows: (n, pixels, 3), uint16. `exposure` and `basis` only decide
        where a sample counts as clipped, so they must be those of `result`."""
        s = rows.reshape(-1, 3)
        for c in range(3):
            self.counts[c] += np.bincount(s[:, c] >> SHIFT, minlength=BINS)
            self.clipped[c] += int((s[:, c] >= _clip_sample(c, exposure, basis if exposure is not None else "level")).sum())
            self.zero[c] += int((s[:, c] == 0).sum())
        self.total += len(s)

    def percentile(self, c: int, q: float) -> float:
        cum = np.cumsum(self.counts[c])
        at = int(np.searchsorted(cum, q / 100 * cum[-1]))
        return float((min(at, BINS - 1) + 0.5) * (1 << SHIFT))

    def result(self, exposure: int | None, basis: str = "film", allowed=None) -> dict | None:
        if not self.total:
            return None
        peak = [self.percentile(c, PEAK) for c in range(3)]
        typical = [self.percentile(c, TYPICAL) for c in range(3)]
        floor = [self.percentile(c, FLOOR) for c in range(3)]
        return describe(peak, typical, [n / self.total for n in self.clipped], exposure, basis, allowed, floor, [n / self.total for n in self.zero])
