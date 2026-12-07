"""Join two stored passes of the same stretch of film, one with a short and one
with a long line exposure, into one: the long pass's low noise where the film
is dense, the short pass's values where the long one clipped.

    python3 tools/merge.py local/scans/<time>-backtest [--out DIR]
                           [--short N --long N] [--force]

Needs numpy (the system python3 has it). Nothing here talks to the scanner.

The input is a directory of `of135 backtest` (frame-1.raw, frame-2.raw, ...,
passes.json with the exposure of each pass and which ran backwards). Steps:

1. Short = the pass with the smaller exposure, long = the larger (equal
   exposures are an error without --force). A backward pass is turned round
   along the holder, so both run like a forward pass. The merged pass is on
   the short pass's lines.
2. Shift map: green, across-pixel difference of the centre strip (as
   tools/backtest.py), blocks of 200 lines searched around the global shift;
   the line shift refined to a fraction by a parabola through the correlation
   at the neighbouring lines. Blocks whose correlation is below 0.25 take the
   shift from their good neighbours; median of three over the blocks; linear
   in between. Fewer than three good blocks: fail.
3. The long pass is resampled onto the short one's lines (linear between two
   lines along, the rounded shift across). Lines or pixels without long data
   take the short value.
4. Per channel long = a * short + b fitted on block means (8 x 8 pixels) where
   both passes are inside the range, dropping outliers; the scale between the
   passes is measured, not assumed.
5. Weight of the long pass: 1 below 0.75 of full scale, falling to 0 at 0.90,
   from the largest long value within 2 lines and 2 pixels. Merged =
   w * (long - b) / a + (1 - w) * short, in the short pass's scale, written
   as merged.raw (same format as frame-1.raw) with merged.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest as bt  # noqa: E402

FULL = 65535.0
W_ONE, W_ZERO = 0.85, 0.95  # of the clip level of the long pass (65535 where it does not clip)
GOOD = 0.25          # block correlation that counts as a match
MIN_BLOCKS = 3
NAMES = bt.CHANNELS


class MergeError(Exception):
    pass


def read_passes(src: Path) -> list:
    """[(number, raw lines (n, 5184, 3), exposure, backward)] from the directory."""
    files = sorted(src.glob("frame-*.raw"), key=lambda f: int(f.stem.split("-")[1]))
    plan = src / "passes.json"
    meta = json.loads(plan.read_text())["passes"] if plan.exists() else []
    out = []
    for k, f in enumerate(files):
        m = meta[k] if len(meta) == len(files) else {}
        out.append((int(f.stem.split("-")[1]), bt.load(f), m.get("exposure"), bool(m.get("reverse", k % 2 == 1 and not meta))))
    return out


def pick(passes: list, short: int | None, long: int | None, force: bool) -> tuple:
    by = {p[0]: p for p in passes}
    if len(passes) < 2:
        raise MergeError("need two passes")
    if short is None and long is None:
        if len(passes) != 2:
            raise MergeError("more than two passes: say which with --short N --long N")
        a, b = passes
        short, long = (a[0], b[0]) if (a[2] or 0) <= (b[2] or 0) else (b[0], a[0])
    elif short is None or long is None or short not in by or long not in by or short == long:
        raise MergeError("--short and --long must name two different passes of the directory")
    s, l = by[short], by[long]
    if s[2] is None or l[2] is None:
        raise MergeError("no exposure in passes.json")
    if s[2] == l[2] and not force:
        raise MergeError("equal exposures (%d); --force to go on" % s[2])
    if s[2] > l[2] and not force:
        raise MergeError("pass %d has the longer exposure; swap --short and --long (or --force)" % short)
    return s, l


def turned(p: tuple) -> np.ndarray:
    return p[1][::-1] if p[3] else p[1]


# ---- shift map -------------------------------------------------------------

def block_corr(x: np.ndarray, y: np.ndarray, start: int, dy: int, dx: int, margin: int) -> float:
    """Correlation of a block x (BLOCK lines) against y moved by (dy, dx)."""
    n = x.shape[0]
    if start + dy < 0 or start + dy + n > y.shape[0]:
        return -1.0
    w = x.shape[1]
    v = y[start + dy : start + dy + n, margin + dx : margin + dx + w]
    xx, vv = x - x.mean(), v - v.mean()
    return float((xx * vv).sum() / np.sqrt((xx * xx).sum() * (vv * vv).sum() + 1e-12))


def shift_map(short: np.ndarray, long: np.ndarray) -> list:
    """[(centre line on the short pass, dy (fractional), dx, correlation)] per
    block of the green feature; long[i + dy] ~ short[i]."""
    margin = bt.REACH[1]
    fa, fb = bt.feature(short, 1, margin), bt.feature(long, 1, margin)
    rows = []
    for start in range(0, fa.shape[0] - bt.BLOCK + 1, bt.BLOCK):
        (dy, dx), c = bt.block_shift(fa, fb, start)
        sub = float(dy)
        if c >= GOOD:
            x = fa[start : start + bt.BLOCK, margin : fa.shape[1] - margin]
            cs = [block_corr(x, fb, start, dy + e, dx, margin) for e in (-1, 0, 1)]
            den = cs[0] - 2 * cs[1] + cs[2]
            if cs[0] > -1 and cs[2] > -1 and den < 0:
                sub = dy + float(np.clip(0.5 * (cs[0] - cs[2]) / den, -0.5, 0.5))
        rows.append((start + bt.SKIP_LINES + bt.BLOCK / 2, sub, dx, c))
    return rows


def line_shifts(rows: list, n: int) -> tuple:
    """(dy per line, dx per line, cleaned rows): bad blocks filled from good
    neighbours, median of three, linear between the block centres."""
    good = [k for k, r in enumerate(rows) if r[3] >= GOOD]
    if len(good) < MIN_BLOCKS:
        raise MergeError("only %d of %d blocks match (correlation >= %.2f); passes cannot be aligned"
                         % (len(good), len(rows), GOOD))
    pos = np.array([r[0] for r in rows])
    dy = np.interp(pos, pos[good], [rows[k][1] for k in good])
    dx = np.interp(pos, pos[good], [rows[k][2] for k in good])
    pad = lambda v: np.concatenate([v[:1], v, v[-1:]])
    dy = np.median([pad(dy)[:-2], pad(dy)[1:-1], pad(dy)[2:]], axis=0)
    dx = np.median([pad(dx)[:-2], pad(dx)[1:-1], pad(dx)[2:]], axis=0)
    lines = np.arange(n)
    return np.interp(lines, pos, dy), np.rint(np.interp(lines, pos, dx)).astype(int), good


# ---- resampling ------------------------------------------------------------

def resample(long: np.ndarray, dy: np.ndarray, dx: np.ndarray, n: int) -> tuple:
    """(long on the short pass's grid as float32 (n, pixels, 3), valid mask
    (n, pixels))."""
    h, w = long.shape[0], long.shape[1]
    out = np.zeros((n, w, 3), np.float32)
    valid = np.zeros((n, w), bool)
    cols = np.arange(w)
    for lo in range(0, n, 250):
        hi = min(n, lo + 250)
        p = np.arange(lo, hi) + dy[lo:hi]
        i0 = np.floor(p).astype(int)
        f = (p - i0).astype(np.float32)[:, None, None]
        ok = (i0 >= 0) & (i0 + 1 < h)
        i0c = np.clip(i0, 0, h - 2)
        for k in range(hi - lo):
            if not ok[k]:
                continue
            src = cols + dx[lo + k]
            inside = (src >= 0) & (src < w)
            s = np.clip(src, 0, w - 1)
            row = (1 - f[k]) * long[i0c[k]][s] + f[k] * long[i0c[k] + 1][s]
            out[lo + k] = row
            valid[lo + k] = inside
    return out, valid


# ---- scale fit and merge ---------------------------------------------------

def block_means(short: np.ndarray, longr: np.ndarray, valid: np.ndarray, c: int) -> tuple:
    """(short, long) means over 8 x 8 pixels, only where all 64 have long data."""
    n8, w8 = valid.shape[0] // 8 * 8, valid.shape[1] // 8 * 8
    ok = valid[:n8, :w8].reshape(n8 // 8, 8, w8 // 8, 8).all(axis=(1, 3))
    mean = lambda z: z[:n8, :w8].astype(np.float32).reshape(n8 // 8, 8, w8 // 8, 8).mean(axis=(1, 3))
    return mean(short[:, :, c])[ok].astype(np.float64), mean(longr[:, :, c])[ok].astype(np.float64)


def robust_line(x: np.ndarray, y: np.ndarray) -> tuple:
    keep = np.ones(x.size, bool)
    for _ in range(6):
        a, b = np.polyfit(x[keep], y[keep], 1)
        r = y - (a * x + b)
        sd = 1.4826 * np.median(np.abs(r[keep] - np.median(r[keep])))
        new = np.abs(r) < 3 * sd
        if (new == keep).all():
            break
        keep = new
    return float(a), float(b), float(sd)


def fit_scale(short: np.ndarray, longr: np.ndarray, valid: np.ndarray, c: int) -> tuple:
    """(a, b, spread, clip) for long = a * short + b on 8 x 8 block means,
    and the level at which the long pass clips (65535 if it does not).
    First a line through the darker half of the blocks; the blocks where the
    long pass falls under it by more than 3 % in the brightest 15 % say
    whether and where the long pass clips (their 90th percentile); then the
    fit again on the blocks below 0.8 of the clip level."""
    x, y = block_means(short, longr, valid, c)
    if x.size < 200:
        raise MergeError("too few pixels with data to fit the scale (%s)" % NAMES[c])
    lower = x <= np.median(x)
    a0, b0, _ = robust_line(x[lower], y[lower])
    pred = a0 * x + b0
    top = pred > np.percentile(pred, 85)
    sag = top & (y < 0.97 * pred)
    clip = FULL
    if sag.sum() > 0.5 * top.sum():
        clip = float(np.percentile(y[top], 90))
    use = y < 0.8 * clip
    if use.sum() < 200:
        raise MergeError("too few pixels inside the range to fit the scale (%s)" % NAMES[c])
    a, b, sd = robust_line(x[use], y[use])
    return a, b, sd, clip


def box_max(v: np.ndarray, r: int = 2) -> np.ndarray:
    """Largest value within +-r lines and pixels (v: (n, w))."""
    out = v.copy()
    for k in range(1, r + 1):
        out[k:] = np.maximum(out[k:], v[:-k])
        out[:-k] = np.maximum(out[:-k], v[k:])
    v2 = out.copy()
    for k in range(1, r + 1):
        out[:, k:] = np.maximum(out[:, k:], v2[:, :-k])
        out[:, :-k] = np.maximum(out[:, :-k], v2[:, k:])
    return out


def weight(longr: np.ndarray, valid: np.ndarray, clip: float) -> np.ndarray:
    """(n, w) in 0..1 for one channel: 1 below W_ONE, 0 above W_ZERO of the
    level at which the long pass clips, by the largest long value around; 0
    without long data."""
    m = box_max(np.where(valid, longr, 0))
    w = np.clip((W_ZERO * clip - m) / ((W_ZERO - W_ONE) * clip), 0, 1)
    return np.where(valid, w, 0).astype(np.float32)


def merge(short: np.ndarray, longr: np.ndarray, valid: np.ndarray, fits: list) -> tuple:
    """(merged uint16 (n, w, 3), weights (n, w, 3))."""
    n, w = valid.shape
    merged = np.zeros(short.shape, np.uint16)
    wts = np.zeros(short.shape, np.float32)
    for c in range(3):
        a, b, _, clip = fits[c]
        wt = weight(longr[:, :, c], valid, clip)
        s = short[:, :, c].astype(np.float32)
        m = wt * (longr[:, :, c] - b) / a + (1 - wt) * s
        merged[:, :, c] = np.clip(np.rint(m), 0, 65535)
        wts[:, :, c] = wt
    return merged, wts


# ---- check -----------------------------------------------------------------

def noise(img: np.ndarray, sel: np.ndarray, size: int = 32) -> float:
    """Median over the blocks `sel` (rows, cols) of size x size pixels of the
    std of the pixel-to-pixel difference across, over sqrt(2): grain and noise
    without the slow changes of the picture."""
    sds = []
    for r, c in zip(*np.nonzero(sel)):
        v = img[r * size : (r + 1) * size, c * size : (c + 1) * size].astype(np.float64)
        sds.append(np.diff(v, axis=1).std() / np.sqrt(2))
    return float(np.median(sds)) if sds else float("nan")


def check(short, longr, valid, fits, merged, wts, has_line, size: int = 32) -> dict:
    """Numbers for the printed check; also the content of merged.json's stats."""
    stats = {"share": {}, "residual": {}, "noise": {}}
    n, w = valid.shape
    nb, wb = n // size, w // size
    for c in range(3):
        a, b = fits[c][:2]
        wt = wts[:, :, c][has_line]
        stats["share"][NAMES[c]] = {"long": float((wt >= 1).mean()), "mixed": float(((wt > 0) & (wt < 1)).mean()),
                                    "short": float((wt <= 0).mean())}
        both = valid & (wts[:, :, c] >= 1)
        s = short[:, :, c].astype(np.float32)
        res = (longr[:, :, c] - b) / a - s
        sv, rv = s[both], res[both]
        bands, edges = [], np.percentile(sv, [0, 25, 50, 75, 100]) if sv.size else []
        for lo, hi in zip(edges[:-1], edges[1:]):
            m = (sv >= lo) & (sv <= hi)
            bands.append({"level": [float(lo), float(hi)], "median": float(np.median(rv[m])),
                          "spread": float(1.4826 * np.median(np.abs(rv[m] - np.median(rv[m]))))})
        stats["residual"][NAMES[c]] = bands
        # noise in the darkest tenth of well exposed blocks, where the long pass is used
        sb = s[: nb * size, : wb * size].reshape(nb, size, wb, size)
        lvl = sb.mean(axis=(1, 3))
        full = both[: nb * size, : wb * size].reshape(nb, size, wb, size).all(axis=(1, 3))
        dark = np.percentile(short[:, :, c][has_line], 1)
        cand = full & (lvl > dark + 0.15 * (np.percentile(lvl[full], 90) - dark)) if full.any() else full
        if cand.any():
            sel = cand & (lvl <= np.percentile(lvl[cand], 10))
            stats["noise"][NAMES[c]] = {"blocks": int(sel.sum()), "level": float(lvl[sel].mean()),
                                        "short": noise(s[: nb * size, : wb * size], sel, size),
                                        "merged": noise(merged[: nb * size, : wb * size, c], sel, size)}
    return stats


def report(fits, stats, rows, good, missing) -> None:
    for c in range(3):
        a, b, sd, clip = fits[c]
        sh = stats["share"][NAMES[c]]
        print("%-5s a %.4f b %+.1f (fit spread %.1f) clip %s | long %.1f%% mixed %.1f%% short %.1f%%"
              % (NAMES[c], a, b, sd, "%.0f" % clip if clip < FULL else "none", 100 * sh["long"], 100 * sh["mixed"], 100 * sh["short"]))
        print("      residual long-in-short-scale minus short, by quartile of level: " + "; ".join(
            "%.0f-%.0f: %+.1f +-%.1f" % (r["level"][0], r["level"][1], r["median"], r["spread"]) for r in stats["residual"][NAMES[c]]))
        nz = stats["noise"].get(NAMES[c])
        if nz:
            print("      noise (pixel difference / sqrt 2, 32 x 32 blocks, %d darkest tenth at level %.0f): short %.1f, merged %.1f (x%.2f)"
                  % (nz["blocks"], nz["level"], nz["short"], nz["merged"], nz["merged"] / nz["short"]))
    shifts = np.array([r[1] for r in rows if r[3] >= GOOD])
    print("shift: %d of %d blocks match, lines %.1f..%.1f, pixels %d..%d; %d lines without long data"
          % (len(good), len(rows), shifts.min(), shifts.max(), min(r[2] for r in rows if r[3] >= GOOD),
             max(r[2] for r in rows if r[3] >= GOOD), missing))


def main(argv) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("dir", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--short", type=int)
    ap.add_argument("--long", type=int)
    ap.add_argument("--force", action="store_true", help="go on with equal or swapped exposures")
    args = ap.parse_args(argv)
    try:
        s, l = pick(read_passes(args.dir), args.short, args.long, args.force)
        short, long = turned(s), turned(l)
        rows = shift_map(short, long)
        dy, dx, good = line_shifts(rows, short.shape[0])
        longr, valid = resample(long, dy, dx, short.shape[0])
        fits = [fit_scale(short, longr, valid, c) for c in range(3)]
        merged, wts = merge(short, longr, valid, fits)
    except MergeError as e:
        print("merge: " + str(e))
        return 1
    has_line = valid.any(axis=1)
    stats = check(short, longr, valid, fits, merged, wts, has_line)
    out = args.out or args.dir
    out.mkdir(parents=True, exist_ok=True)
    merged.astype("<u2").tofile(out / "merged.raw")
    missing = int((~has_line).sum())
    (out / "merged.json").write_text(json.dumps({
        "short": {"pass": s[0], "exposure": s[2], "backward": s[3]},
        "long": {"pass": l[0], "exposure": l[2], "backward": l[3]},
        "lines": int(short.shape[0]),
        "fit": {NAMES[c]: {"a": fits[c][0], "b": fits[c][1], "spread": fits[c][2], "long_clip": fits[c][3]} for c in range(3)},
        "blocks": [{"line": r[0], "lines": r[1], "pixels": r[2], "correlation": r[3], "used": r[3] >= GOOD} for r in rows],
        "lines_without_long": missing,
        "stats": stats}, indent=1))
    print("short pass %d (exposure %s), long pass %d (exposure %s) -> %s" % (s[0], s[2], l[0], l[2], out / "merged.raw"))
    report(fits, stats, rows, good, missing)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
