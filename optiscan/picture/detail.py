"""Detail controls made for film, on the finished picture (the output of
chain.render: sRGB-encoded 0..1, H x W x 3). Everything works on the luminance
Y = rgb . LUMA; the change of Y is added equally to the three channels, then
clamped. Radii are given for a pixel pitch of 3600 dpi and scaled by
pitch / 3600, so that the look is tied to the film, not to the scan mode.

  microcontrast  local contrast at a large radius, without halos
  sharpen        crispness of structure that does not feed the grain: the
                 bands of the fine scales, weighted by an edge mask that is
                 small where the gradient is only what the grain makes
  grain          sharpness of the grain itself (negative: softer, edges kept)

Order: microcontrast, sharpen, grain. numpy only (a separable Gaussian)."""

from __future__ import annotations

import numpy as np

LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
LIMITS = {"grain": (-100.0, 100.0), "sharpen": (0.0, 100.0), "microcontrast": (0.0, 100.0)}
KEYS = tuple(LIMITS)

FINE = 0.8          # px: Gaussian that separates the grain band B1
COARSE = 2.5        # px: and the next band B2
EDGE_BLUR = 1.5     # px: blur before the gradient
EDGE_SMOOTH = 2.0   # px: smoothing of the gradient magnitude
EDGE_K = 2.5        # the edge mask is half at a gradient of K times the grain level
SHARPEN_GAIN = 2.0
GRAIN_GAIN = 1.5    # at +100
GRAIN_SOFT = 1.0    # at -100: the whole band B1 (more would invert the grain)
MICRO_RADIUS = 30.0
MICRO_GAIN = 0.8
MICRO_L = 0.12
GRAIN_BINS = 8
GRAIN_CROP = 1024   # px at 3600 dpi: the centred crop the grain level is measured on
GRAIN_DEFAULT = 0.008


def active(settings: dict) -> bool:
    return any(float(settings.get(k, 0.0)) != 0.0 for k in KEYS)


def margin(pitch: float = 3600.0) -> int:
    """Pixels round a region that the filters read (the large blur dominates)."""
    return int(np.ceil(130 * pitch / 3600.0))


def _taps(sigma: float) -> np.ndarray:
    r = max(1, int(np.ceil(3.0 * sigma)))
    x = np.arange(-r, r + 1, dtype=np.float64)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    return (k / k.sum()).astype(np.float32)


def _small(a: np.ndarray, sigma: float, axis: int) -> np.ndarray:
    k = _taps(sigma)
    r = len(k) // 2
    n = a.shape[axis]
    pad = [(0, 0), (0, 0)]
    pad[axis] = (r, r)
    p = np.pad(a, pad, mode="reflect" if n > r else "edge")
    sl = lambda i: (slice(None), slice(i, i + n)) if axis == 1 else (slice(i, i + n), slice(None))
    out = p[sl(r)] * k[r]
    for i in range(r):
        t = p[sl(i)] + p[sl(2 * r - i)]
        t *= k[i]
        out += t
    return out


def _lerp_axis(a: np.ndarray, size: int, axis: int) -> np.ndarray:
    """Linear resize of `a` along an axis to `size` (cell centres kept)."""
    n = a.shape[axis]
    pos = np.clip((np.arange(size) + 0.5) * n / size - 0.5, 0, n - 1)
    i0 = np.floor(pos).astype(int)
    i1 = np.minimum(i0 + 1, n - 1)
    w = (pos - i0).astype(np.float32)
    shape = [1, 1]
    shape[axis] = size
    w = w.reshape(shape)
    return np.take(a, i0, axis=axis) * (1 - w) + np.take(a, i1, axis=axis) * w


def gaussian(a: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur of a 2-D float32 array (taps to 3 sigma, mirrored edges).
    Above sigma 6 the work is done on a reduced copy (box mean, then linear
    enlargement): the result is as smooth as the blur itself."""
    a = np.asarray(a, dtype=np.float32)
    if sigma <= 0:
        return a
    f = int(sigma // 2.5) if sigma > 6 else 1
    if f <= 1:
        return _small(_small(a, sigma, 1), sigma, 0)
    h, w = a.shape
    ph, pw = -h % f, -w % f
    p = np.pad(a, ((0, ph), (0, pw)), mode="edge") if ph or pw else a
    s = p.reshape(p.shape[0] // f, f, p.shape[1] // f, f).mean(axis=(1, 3))
    s = _small(_small(s, sigma / f, 1), sigma / f, 0)
    return _lerp_axis(_lerp_axis(s, p.shape[0], 0), p.shape[1], 1)[:h, :w]


def _structure(y: np.ndarray, scale: float) -> np.ndarray:
    """e: the smoothed gradient magnitude of the slightly blurred picture
    (per pixel at 3600 dpi): structure, not single grains."""
    gy, gx = np.gradient(gaussian(y, EDGE_BLUR * scale))
    return gaussian(np.hypot(gx, gy), EDGE_SMOOTH * scale) * scale


def measure_grain(rgb: np.ndarray, pitch: float = 3600.0) -> dict:
    """The grain level (robust std of the band B1) in flat places as a function
    of tone, in 8 luminance bins over a centred crop: {"tones", "levels"}.
    A constant when nothing can be measured."""
    scale = pitch / 3600.0
    side = int(GRAIN_CROP * scale)
    h, w = rgb.shape[:2]
    y0, x0 = max(0, (h - side) // 2), max(0, (w - side) // 2)
    crop = rgb[y0 : y0 + side, x0 : x0 + side]
    centres = (np.arange(GRAIN_BINS) + 0.5) / GRAIN_BINS
    try:
        y = (crop @ LUMA).astype(np.float32)
        b1 = y - gaussian(y, FINE * scale)
        e = _structure(y, scale)
        tone = gaussian(y, COARSE * scale)
        trim = int(3 * COARSE * scale) + 2  # edges of the crop are not trusted
        inner = (slice(trim, -trim), slice(trim, -trim)) if min(y.shape) > 4 * trim else (slice(None), slice(None))
        b1, e, tone = b1[inner], e[inner], tone[inner]
        flat = e <= np.percentile(e, 30)
        levels = np.full(GRAIN_BINS, np.nan)
        for k in range(GRAIN_BINS):
            sel = flat & (tone >= k / GRAIN_BINS) & (tone < (k + 1) / GRAIN_BINS + (1e-6 if k == GRAIN_BINS - 1 else 0))
            if sel.sum() >= 400:
                v = b1[sel]
                levels[k] = 1.4826 * np.median(np.abs(v - np.median(v)))
        ok = np.isfinite(levels) & (levels > 0)
        if not ok.any():
            raise ValueError("no flat place")
        levels = np.interp(centres, centres[ok], levels[ok])
    except (ValueError, FloatingPointError):
        levels = np.full(GRAIN_BINS, GRAIN_DEFAULT)
    return {"tones": centres.tolist(), "levels": [float(v) for v in levels]}


def _grain_map(y: np.ndarray, grain: dict, scale: float) -> np.ndarray:
    tone = gaussian(y, COARSE * scale)
    return np.interp(tone, grain["tones"], grain["levels"]).astype(np.float32)


def _mask(y: np.ndarray, grain: dict, scale: float) -> np.ndarray:
    e = _structure(y, scale)
    s = _grain_map(y, grain, scale)
    e2 = e * e
    return e2 / (e2 + (EDGE_K * s) ** 2 + 1e-12)


def microcontrast(y: np.ndarray, amount: float, scale: float) -> np.ndarray:
    d = y - gaussian(y, MICRO_RADIUS * scale)
    protect = np.clip(4.0 * y * (1.0 - y), 0.0, 1.0)
    return y + (amount / 100.0) * MICRO_GAIN * MICRO_L * np.tanh(d / MICRO_L) * protect


def sharpen(y: np.ndarray, amount: float, scale: float, grain: dict) -> np.ndarray:
    g1, g2 = gaussian(y, FINE * scale), gaussian(y, COARSE * scale)
    return y + (amount / 100.0) * SHARPEN_GAIN * _mask(y, grain, scale) * ((y - g1) + (g1 - g2))


def grain_sharpness(y: np.ndarray, amount: float, scale: float, grain: dict) -> np.ndarray:
    b1 = y - gaussian(y, FINE * scale)
    if amount >= 0:
        return y + (amount / 100.0) * GRAIN_GAIN * b1
    return y + (amount / 100.0) * GRAIN_SOFT * b1 * (1.0 - _mask(y, grain, scale))


def apply(rgb: np.ndarray, settings: dict, pitch: float = 3600.0, grain: dict | None = None, wide: bool = False) -> np.ndarray:
    """The picture with the detail settings ("grain", "sharpen",
    "microcontrast"; missing = 0). `grain` is the level table of
    measure_grain; None: measured on this picture. `wide`: the picture is the extended-range one of
    chain.render_wide (channels beyond 0..1 are kept, nothing is clamped at the end; the formulas that
    need Y in 0..1 clamp it themselves); otherwise the result is clamped to 0..1."""
    mc, sh, gr = (float(settings.get(k, 0.0)) for k in ("microcontrast", "sharpen", "grain"))
    if not (mc or sh or gr):
        return rgb
    scale = pitch / 3600.0
    rgb = np.asarray(rgb, dtype=np.float32)
    y0 = (rgb @ LUMA).astype(np.float32)
    y = y0
    if grain is None and (sh or gr < 0):
        grain = measure_grain(rgb, pitch)
    if mc:
        y = microcontrast(y, mc, scale)
    if sh:
        y = sharpen(y, sh, scale, grain)
    if gr:
        y = grain_sharpness(y, gr, scale, grain)
    out = rgb + (y - y0)[..., None]
    return out.astype(np.float32) if wide else np.clip(out, 0.0, 1.0).astype(np.float32)
