"""The picture maths of a colour negative: stored pass to positive.

Needs numpy; not imported by the driver. Used by tools/positive.py, tools/cut.py
and the editor in app/.

What it does, with the same numbers for every frame of the strip up to step 7,
so that the frames keep their colour relative to each other:

1. cuts the windows of the holder as `optiscan frames` does (optiscan/frames.py),
   and takes out the streaks along the holder: sensor pixels that read
   lighter or darker than their neighbours through the whole pass
   (optiscan/picture/stripes.py; `--no-destripe` leaves them in);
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
   together, as on paper. `--exposure` gives the factor by hand;
8. spreads each frame from black to white: the brightness at the 0.5th and
   the 99.5th percentile of the frame become 0 and 1, the same for the three
   colours, so the colour balance of the strip stays. Without it a frame
   that does not hold the lightest and the darkest place of the strip comes
   out flat. `--strip-tone` leaves the step out: the frames then keep their
   brightness relative to each other;
   Steps 3 and 4 are the automatic colour balance: neutral by what the strip
   itself holds. `--cmy C,M,Y` changes it by hand as the filter pack of an
   enlarger does, in CC units (10 = density 0.10; may be negative): the light
   of red, green and blue is multiplied by 10 ^ (C, M, Y / 100) before step
   7, and the brightness kept. More of a filter takes that colour out of the
   picture, as in printing: a picture that is too magenta takes more
   magenta (0,10,0), one too yellow more yellow, one too cyan more cyan;
9. `--saturation` (default 1.15): the distance of a colour from the grey of
   the same brightness times this, in linear light. 1 leaves the colours as
   steps 1 to 8 give them, 0 is grey. Set by eye against a conversion of the
   same frame by Negative Lab Pro, not measured from a target. Then the sRGB
   encoding;
10. `--contrast` (default 1.8): the encoded values of each frame bent around
   its middle brightness: black, the middle and white stay, the slope at the
   middle is the number, so the shadows go down and the lights up. The film
   presses the shadows of the scene together, and without this they lie
   grey above the black point. 1 leaves the step out. Set against the same
   conversion by Negative Lab Pro.

`--frame-levels` takes the numbers of steps 3 to 6 from each frame alone:
every frame then uses its full range, and the frames no longer match.
"""

from __future__ import annotations

import numpy as np

from optiscan import frames

from . import stripes

LOW, HIGH = 0.1, 99.9  # percentiles: densest place and film base
KNOTS = (2, 10, 25, 50, 75, 90, 98)  # percentiles where the balance matches red and blue to green
SATURATION = 1.15      # --saturation by default
CONTRAST = 1.8         # --contrast by default
MARGIN = 40            # pixels left out at the edges of a window when measuring


def inner(p: np.ndarray) -> np.ndarray:
    """Every fourth sample of a picture inside the MARGIN; the whole picture
    when it is too small to have one."""
    if min(p.shape[:2]) > 2 * MARGIN:
        return p[MARGIN:-MARGIN:4, MARGIN:-MARGIN:4]
    return p[::4, ::4]


def window(data: np.ndarray, x0: int, x1: int, y0: int, y1: int, dpi: int = frames.DPI, mirror: bool = False,
           gains: np.ndarray | None = None) -> np.ndarray:
    """The window as a picture (rows = sensor pixels, columns = lines), float32,
    the three colours brought to the same line. A pass at a lower resolution
    along the holder gets square pixels: 3600 / dpi sensor pixels averaged; a
    pass at 7200 has two lines averaged; a wide pass (lines of 10368 pixels,
    7200 per inch across) the same against 7200. `mirror` turns the rows over, for a
    film that lay in the holder the other side up."""
    across, along = frames.picture_steps(dpi, data.shape[1])
    x1 = x0 + (x1 - x0) // along * along
    picture = np.stack(
        [data[x0 + shift : x1 + shift, y0:y1, c].T for c, shift in enumerate(frames.shift(dpi))], axis=-1
    ).astype(np.float32)
    if gains is not None:  # streaks of the sensor, a factor per pixel and colour (optiscan/picture/stripes.py)
        stripes.apply(picture, gains[y0:y1])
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
    sample = np.concatenate([inner(p).reshape(-1, 3) for p in pictures])
    low, high = np.percentile(sample, [LOW, HIGH], axis=0)
    return low, high


def density(picture: np.ndarray, low: np.ndarray, high: np.ndarray) -> np.ndarray:
    """0 at the film base, 1 at the densest place, per channel."""
    v = np.clip(picture, 1.0, None)
    return np.clip((np.log(high) - np.log(v)) / (np.maximum(np.log(high) - np.log(low), 1e-6)), 0.0, 1.0)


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
    sample = np.concatenate([inner(p).reshape(-1, 3) for p in pictures])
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


LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)  # of the sRGB primaries
ENDS = (0.5, 99.5)  # percentiles of a frame's brightness that become black and white


def filters(cmy) -> np.ndarray:
    """The factors on red, green and blue light for a filter pack of an
    enlarger, cyan, magenta, yellow in CC units (100 = density 1.0). As under
    an enlarger, more of a filter takes that colour out of the print: more
    magenta makes the print greener, more yellow bluer, more cyan redder. The
    brightness is kept."""
    gain = 10.0 ** (np.asarray(cmy, dtype=np.float32) / 100.0)
    return gain / float(gain @ LUMA)


def linear(picture, low, high, scene_range: float, balance, exposure: float, purity: float = 0.2,
           cmy=(0.0, 0.0, 0.0)) -> np.ndarray:
    """Negative samples -> linear light 0..1, the tone of the whole strip."""
    d = purer(bend(density(picture, low, high), balance), purity)
    return np.clip(tone(light(d, scene_range) * filters(cmy), exposure), 0.0, 1.0)


def ends(x: np.ndarray) -> tuple[float, float]:
    """(black, white) of a frame in linear light: the brightness at the ENDS."""
    black, white = np.percentile(inner(x) @ LUMA, ENDS)
    return float(black), float(max(white, black + 1e-6))


def curve(v: np.ndarray, contrast: float, pivot: float) -> np.ndarray:
    """Encoded values 0..1 bent around `pivot`: 0, the pivot and 1 stay, the
    slope at the pivot is `contrast`, the shadows go down and the lights up."""
    below = pivot * (np.clip(v, 0.0, pivot) / pivot) ** contrast
    above = 1.0 - (1.0 - pivot) * ((1.0 - np.clip(v, pivot, 1.0)) / (1.0 - pivot)) ** contrast
    return np.where(v < pivot, below, above)


def middle(v: np.ndarray) -> float:
    """The brightness the contrast curve of a picture turns around: the median
    of its encoded brightness, kept between 0.25 and 0.6."""
    step = 4 if min(v.shape[:2]) > 400 else 1
    return float(np.clip(np.median(v[::step, ::step] @ LUMA), 0.25, 0.6))


def finish(x: np.ndarray, black: float = 0.0, white: float = 1.0, saturation: float = 1.0,
           contrast: float = 1.0, pivot: float | None = None) -> np.ndarray:
    """Linear light -> sRGB-encoded values 0..1: `black` and `white` put on 0
    and 1 (the same for the three colours, so the colour stays), the distance
    of a colour from the grey of the same brightness times `saturation`, then
    the encoded values bent by `contrast` around `pivot`, by default the
    middle brightness of the picture (`middle`). An editor gives the pivot it
    measured once, so that the curve does not move while a setting is turned."""
    x = np.clip((x - black) / (white - black), 0.0, 1.0)
    if saturation != 1.0:
        grey = (x @ LUMA)[..., None]
        x = np.clip(grey + saturation * (x - grey), 0.0, 1.0)
    v = np.where(x <= 0.0031308, x * 12.92, 1.055 * x ** (1 / 2.4) - 0.055)
    if contrast != 1.0:
        v = curve(v, contrast, middle(v) if pivot is None else pivot)
    return v


def positive(picture, low, high, scene_range: float, balance, exposure: float, purity: float = 0.2,
             stretch: bool = False, saturation: float = 1.0, cmy=(0.0, 0.0, 0.0), contrast: float = 1.0) -> np.ndarray:
    """Negative samples -> sRGB-encoded values 0..1. With `stretch` the frame
    is spread from black to white by its own brightness."""
    x = linear(picture, low, high, scene_range, balance, exposure, purity, cmy)
    return finish(x, *(ends(x) if stretch else (0.0, 1.0)), saturation, contrast)
