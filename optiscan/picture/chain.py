"""The picture maths of the editor in numpy (the reference of the fragment
shader in app/static/gl.js), the settings of a frame and the sectors of the
ring. Pure functions; needs numpy only."""

from __future__ import annotations

import numpy as np

LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
RANGE = 2.5
PURITY = 0.2
SATURATION = 1.15
CONTRAST = 1.8
LIMITS = {"brightness": (-60.0, 60.0), "contrast": (1.0, 3.0), "saturation": (0.0, 2.0)}
PATCH_SIZE = (0.05, 1.0)
STEPS = (2.5, 5.0, 10.0, 20.0)

DEFAULTS = {
    "cmy": [0.0, 0.0, 0.0],
    "brightness": 0.0,
    "contrast": CONTRAST,
    "saturation": SATURATION,
    "rotation": 0,
    "patch": [0.5, 0.5, 0.66],
}

# Sectors, counter-clockwise from the right. effect = (cmy, brightness, contrast)
# in units of the step; contrast goes by 0.1 per 5 CC of step.
COLOUR_SECTORS = (
    (0, "redder", (1, 0, 0), 0, 0),
    (60, "yellower", (0, 0, -1), 0, 0),
    (120, "greener", (0, 1, 0), 0, 0),
    (180, "more cyan", (-1, 0, 0), 0, 0),
    (240, "bluer", (0, 0, 1), 0, 0),
    (300, "more magenta", (0, -1, 0), 0, 0),
)
TONE_SECTORS = (
    (0, "more contrast", (0, 0, 0), 0, 1),
    (45, "lighter, more contrast", (0, 0, 0), 1, 1),
    (90, "lighter", (0, 0, 0), 1, 0),
    (135, "lighter, less contrast", (0, 0, 0), 1, -1),
    (180, "less contrast", (0, 0, 0), 0, -1),
    (225, "darker, less contrast", (0, 0, 0), -1, -1),
    (270, "darker", (0, 0, 0), -1, 0),
    (315, "darker, more contrast", (0, 0, 0), -1, 1),
)
SECTORS = {"colour": COLOUR_SECTORS, "tone": TONE_SECTORS}


def normalize_cmy(cmy) -> list[float]:
    """The smallest filter is taken off all three: a pack never holds all three."""
    values = [float(v) for v in cmy]
    low = min(values)
    return [round(v - low, 4) for v in values]


def clean(settings: dict | None) -> dict:
    """Settings with defaults for what is missing, everything in range."""
    s = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    for key, value in (settings or {}).items():
        if key in s:
            s[key] = value
    s["cmy"] = normalize_cmy(s["cmy"][:3] if len(s["cmy"]) >= 3 else DEFAULTS["cmy"])
    for key, (lo, hi) in LIMITS.items():
        s[key] = float(min(hi, max(lo, float(s[key]))))
    s["rotation"] = int(round(float(s["rotation"]) / 90.0)) % 4 * 90
    cx, cy, size = (float(v) for v in (list(s["patch"]) + DEFAULTS["patch"])[:3])
    s["patch"] = [min(1.0, max(0.0, cx)), min(1.0, max(0.0, cy)), min(PATCH_SIZE[1], max(PATCH_SIZE[0], size))]
    return s


def sector_settings(settings: dict, mode: str, k: int, step: float) -> dict:
    """The settings of the frame after a click on sector k of the ring."""
    _, _, cmy, brightness, contrast = SECTORS[mode][k]
    s = clean(settings)
    s["cmy"] = [c + d * step for c, d in zip(s["cmy"], cmy)]
    s["brightness"] += brightness * step
    s["contrast"] += contrast * 0.1 * step / 5.0
    return clean(s)


def pack_text(cmy) -> str:
    return " · ".join(f"{n} {v:g}" for n, v in zip("CMY", cmy))


def sector_label(settings: dict, mode: str, k: int, step: float) -> str:
    s = sector_settings(settings, mode, k, step)
    name = SECTORS[mode][k][1]
    if mode == "colour":
        changed = [f"{n} {v:g}" for n, v in zip("CMY", s["cmy"]) if v]
        return f"{name} · " + (" ".join(changed) or "C 0")
    return f"{name} · {s['brightness']:+g} · ×{s['contrast']:.2f}"


def render(d: np.ndarray, settings: dict, exposure: float, black: float, white: float, pivot: float) -> np.ndarray:
    """Balanced density 0..1 (..., 3) -> sRGB-encoded 0..1, float32. The same
    steps in the same order as the fragment shader."""
    s = clean(settings)
    d = np.asarray(d, dtype=np.float32)
    d = np.clip(d + 3.0 * PURITY * (d - d.mean(axis=-1, keepdims=True)), 0.0, 1.0)
    floor = 10.0**-RANGE
    x = (10.0 ** (RANGE * (d - 1.0)) - floor) / (1.0 - floor)
    g = (10.0 ** (np.asarray(s["cmy"], dtype=np.float32) / 100.0)).astype(np.float32)
    x = x * (g / float(g @ LUMA))
    e = np.float32(exposure * 10.0 ** (s["brightness"] / 100.0))
    x = x * e
    x = x * (1.0 + x / (e * e)) / (1.0 + x)
    x = np.clip(x, 0.0, 1.0)
    x = np.clip((x - black) / (white - black), 0.0, 1.0)
    grey = (x @ LUMA)[..., None]
    x = np.clip(grey + s["saturation"] * (x - grey), 0.0, 1.0)
    v = np.where(x <= 0.0031308, x * 12.92, 1.055 * np.maximum(x, 1e-9) ** (1 / 2.4) - 0.055)
    below = pivot * (np.clip(v, 0.0, pivot) / pivot) ** s["contrast"]
    above = 1.0 - (1.0 - pivot) * ((1.0 - np.clip(v, pivot, 1.0)) / (1.0 - pivot)) ** s["contrast"]
    return np.where(v < pivot, below, above).astype(np.float32)


def to_bytes(v: np.ndarray) -> np.ndarray:
    return np.clip(np.round(v * 255.0), 0, 255).astype(np.uint8)
