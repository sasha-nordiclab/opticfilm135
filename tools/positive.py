"""Turn the stored pass of a colour negative into positive pictures.

    python3 tools/positive.py local/scans/<time>/pass.raw [--out DIR]

Needs numpy, and Pillow for the preview (not in the project's .venv; the
system python3 has both). Nothing here talks to the scanner.

What it does, with the same numbers for every frame of the strip, so that the
frames keep their colour and brightness relative to each other:

1. cuts the windows of the holder as `of135 frames` does (of135/frames.py);
2. takes `--black` off (the black level a pass carries; zero for scans made
   with the default levels since the black level was left out of them, about
   1100 / exposure for the ones before, see docs/protocol.md);
3. per channel, finds the film base (the lightest the strip gets, 99.9th
   percentile) and the densest place (0.1th percentile) over all frames, and
   measures every sample as a density between the two: 0 at the base, 1 at
   the densest. Doing this per channel is what takes the orange mask out and
   balances the colours, on the assumption that the darkest and the lightest
   places of the strip are neutral;
4. bends the density of red and blue so that they fall on green: the three
   layers of the film do not have the same contrast, and without this the
   tones keep a colour cast. The density of red and blue at the 2nd, 10th,
   25th, 50th, 75th, 90th and 98th percentile of the strip is put on that of
   green at the same percentile, straight lines in between. This assumes that
   the three colours have the same spread of tones over the strip, so a strip
   of one strong colour loses some of it. `--power` matches the middle only (a
   power each, the earlier way: it leaves a cast in the shadows and in the
   lights); `--no-grey` leaves the step out;
5. takes `--purity` (default 0.2) of each of the other two channels off a
   channel's density and raises the channel to make up for it. Each channel
   of the scanner sees some of the other two dyes of the film, which greys
   the colours; this takes it out. Grey stays as it is. The number is set by
   eye on one film (0.3 was too much), not measured from a target;
6. turns density into light: scene light = 10 ^ (range x (density - 1)), with
   `--range` the brightness range of the scene in powers of ten (default 2.5,
   about eight stops; more gives more contrast);
7. exposes: multiplies the light so that the middle of the strip comes out at
   `--middle` (default 0.18 of white, the grey card) and rolls the highlights
   off so that the densest place is white (x (1 + x / w^2) / (1 + x), w the
   densest place): the shadows keep their contrast, the lights are pressed
   together, as on paper. `--exposure` gives the factor by hand. Then the
   sRGB encoding.

`--frame-levels` takes the numbers of steps 3 to 6 from each frame alone:
every frame then uses its full range, and the frames no longer match.

Output: positive-1.tif ... (16-bit sRGB, 3600 dpi; `--bin 2` averages 2 x 2
pixels, 1800 dpi, half the noise) and positive-preview.jpg, all frames small.
A pass made at a lower resolution (`scan --dpi`) is told by its line count; its
pictures come out at that resolution.
"""

from __future__ import annotations

import argparse
import mmap
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from of135 import frames, session, tiff  # noqa: E402

LOW, HIGH = 0.1, 99.9  # percentiles: densest place and film base
KNOTS = (2, 10, 25, 50, 75, 90, 98)  # percentiles where the balance matches red and blue to green
MARGIN = 40            # pixels left out at the edges of a window when measuring


def window(data: np.ndarray, x0: int, x1: int, y0: int, y1: int, dpi: int = frames.DPI, mirror: bool = False) -> np.ndarray:
    """The window as a picture (rows = sensor pixels, columns = lines), float32,
    the three colours brought to the same line. A pass at a lower resolution
    along the holder gets square pixels: 3600 / dpi sensor pixels averaged; a
    pass at 7200 has two lines averaged. `mirror` turns the rows over, for a
    film that lay in the holder the other side up."""
    across, along = max(1, frames.DPI // dpi), max(1, dpi // frames.DPI)
    x1 = x0 + (x1 - x0) // along * along
    picture = np.stack(
        [data[x0 + shift : x1 + shift, y0:y1, c].T for c, shift in enumerate(frames.shift(dpi))], axis=-1
    ).astype(np.float32)
    rows = len(picture) // across * across
    picture = picture[:rows].reshape(rows // across, across, (x1 - x0) // along, along, 3).mean(axis=(1, 3))
    return picture[::-1] if mirror else picture


def binned(picture: np.ndarray, n: int) -> np.ndarray:
    if n == 1:
        return picture
    h, w = picture.shape[0] // n * n, picture.shape[1] // n * n
    return picture[:h, :w].reshape(h // n, n, w // n, n, 3).mean(axis=(1, 3))


def levels(pictures) -> tuple[np.ndarray, np.ndarray]:
    """(densest, base) per channel over the given pictures."""
    sample = np.concatenate([p[MARGIN:-MARGIN:4, MARGIN:-MARGIN:4].reshape(-1, 3) for p in pictures])
    low, high = np.percentile(sample, [LOW, HIGH], axis=0)
    return low, high


def density(picture: np.ndarray, low: np.ndarray, high: np.ndarray) -> np.ndarray:
    """0 at the film base, 1 at the densest place, per channel."""
    v = np.clip(picture, 1.0, None)
    return np.clip((np.log(high) - np.log(v)) / (np.log(high) - np.log(low)), 0.0, 1.0)


def light(d: np.ndarray, scene_range: float) -> np.ndarray:
    """Density 0..1 -> linear light 0..1."""
    floor = 10.0 ** -scene_range
    return (10.0 ** (scene_range * (d - 1.0)) - floor) / (1.0 - floor)


def tone(x: np.ndarray, exposure: float) -> np.ndarray:
    """Linear light 0..1 -> 0..1: `exposure` times brighter, highlights rolled
    off so that 1 stays 1."""
    x = x * exposure
    return x * (1.0 + x / exposure**2) / (1.0 + x)


def look(pictures, low, high, scene_range: float, middle: float, grey: bool, exposure: float | None, curves: bool = True):
    """(balance, exposure factor) for the given pictures. The balance is the
    power per channel that brings the medians of the densities together, or
    with `curves` the densities of the three channels at the KNOTS, one row
    per knot with 0 and 1 added at the ends."""
    sample = np.concatenate([p[MARGIN:-MARGIN:4, MARGIN:-MARGIN:4].reshape(-1, 3) for p in pictures])
    d = density(sample, low, high)
    medians = np.median(d, axis=0)
    if grey and curves:
        balance = np.concatenate([np.zeros((1, 3)), np.percentile(d, KNOTS, axis=0), np.ones((1, 3))])
    else:
        balance = np.log(medians[1]) / np.log(medians) if grey else np.ones(3)
    if exposure is None:
        mid = float(light(medians[1] if grey else medians.mean(), scene_range))
        lo, hi = 1.0, 1000.0  # tone(mid, e) grows with e
        for _ in range(60):
            exposure = (lo * hi) ** 0.5
            lo, hi = (exposure, hi) if tone(mid, exposure) < middle else (lo, exposure)
        if mid >= middle:
            exposure = 1.0
    return balance, exposure


def bend(d: np.ndarray, balance: np.ndarray) -> np.ndarray:
    """Densities with the balance of `look` applied."""
    if balance.ndim == 1:
        return d ** balance
    out = d.copy()
    for c in (0, 2):
        xs, keep = np.unique(balance[:, c], return_index=True)  # np.interp wants them rising
        out[..., c] = np.interp(d[..., c], xs, balance[keep, 1])
    return out


def purer(d: np.ndarray, purity: float) -> np.ndarray:
    """Balanced densities with `purity` of each of the other two channels
    taken off a channel and the channel raised to make up for it: the matrix
    with 1 + 2 x purity on the diagonal and -purity elsewhere. Grey stays as
    it is, colours move away from it."""
    if not purity:
        return d
    return np.clip(d + 3.0 * purity * (d - d.mean(axis=-1, keepdims=True)), 0.0, 1.0)


def positive(picture, low, high, scene_range: float, balance, exposure: float, purity: float = 0.2) -> np.ndarray:
    """Negative samples -> sRGB-encoded values 0..1."""
    d = purer(bend(density(picture, low, high), balance), purity)
    out = np.clip(tone(light(d, scene_range), exposure), 0.0, 1.0)
    return np.where(out <= 0.0031308, out * 12.92, 1.055 * out ** (1 / 2.4) - 0.055)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("raw", type=Path, help="pass.raw of a scan")
    parser.add_argument("--out", type=Path, help="directory for the pictures (default: next to the pass)")
    parser.add_argument("--black", default="0,0,0", help="black level to take off, red,green,blue")
    parser.add_argument("--range", type=float, default=2.5, dest="scene_range", help="brightness range of the scene, powers of ten")
    parser.add_argument("--middle", type=float, default=0.18, help="where the middle of the strip is put, 0..1 of white, linear")
    parser.add_argument("--exposure", type=float, help="brightness by hand instead of --middle: factor on the light, 1 or more")
    parser.add_argument("--no-grey", action="store_true", help="do not bring red and blue to green")
    parser.add_argument("--power", action="store_true", help="bring red and blue to green in the middle only, with a power each")
    parser.add_argument("--purity", type=float, default=0.2, help="how much of the other two channels to take off each channel's density (0: none)")
    parser.add_argument("--bin", type=int, default=1, choices=(1, 2, 4), help="average n x n pixels")
    parser.add_argument("--mirror", action="store_true", help="mirror the pictures across the film, for a film that lay the other side up")
    parser.add_argument("--frame-levels", action="store_true", help="levels, balance and brightness from each frame alone")
    parser.add_argument("--no-tiff", action="store_true", help="the preview only")
    args = parser.parse_args(argv)
    out = args.out or args.raw.parent
    out.mkdir(parents=True, exist_ok=True)
    black = np.array([float(x) for x in args.black.split(",")], dtype=np.float32)

    with open(args.raw, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        view = memoryview(m)
        samples = frames.words(view)
        try:
            dpi = frames.dpi_of(samples)
            windows = frames.find_windows(samples, dpi)
            data = np.frombuffer(samples, dtype="<u2").reshape(-1, frames.WIDTH, 3)
            pictures = [binned(window(data, *w, dpi, args.mirror) - black, args.bin) for w in windows]
            del data
        finally:
            samples.release()
            view.release()
    if not pictures:
        print("no whole window of the holder in this data", file=sys.stderr)
        return 6

    def numbers(some):
        low, high = levels(some)
        return (low, high, *look(some, low, high, args.scene_range, args.middle, not args.no_grey, args.exposure, not args.power))

    low, high, balance, exposure = numbers(pictures)
    print("film base (red, green, blue): %s, densest: %s" % (high.round().astype(int).tolist(), low.round().astype(int).tolist()))
    if balance.ndim == 2:
        print("balance curves, density red / green / blue at the knots:")
        for knot, row in zip(KNOTS, balance[1:-1]):
            print("  %2d%%  %.3f  %.3f  %.3f" % (knot, *row))
        print("exposure factor %.2f" % exposure)
    else:
        print("balance powers %s, exposure factor %.2f" % (balance.round(3).tolist(), exposure))
    small = []
    for number, picture in enumerate(pictures, 1):
        if args.frame_levels:
            low, high, balance, exposure = numbers([picture])
        encoded = positive(picture, low, high, args.scene_range, balance, exposure, args.purity)
        height, width = encoded.shape[:2]
        if not args.no_tiff:
            path = out / f"positive-{number}.tif"
            words = np.round(encoded * 65535).astype("<u2")
            tiff.write(path, width, height, (row.tobytes() for row in words), min(dpi, frames.DPI) // args.bin)
            print(f"{path}: {width} x {height}")
        step = max(1, round(width / 1200))
        small.append(binned(encoded, step))
    try:
        from PIL import Image
    except ImportError:
        print("no Pillow: no preview written", file=sys.stderr)
        return 0
    width = min(s.shape[1] for s in small)
    height = min(s.shape[0] for s in small)
    sheet = np.concatenate([s[:height, :width] for s in small], axis=0)
    preview = out / "positive-preview.jpg"
    Image.fromarray(np.round(sheet * 255).astype(np.uint8)).save(preview, quality=90)
    print(preview)
    return 0


if __name__ == "__main__":
    sys.exit(main())
