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

from . import chain, colour, detail, negative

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


def render_wide(d: np.ndarray, numbers: dict, frame_number: int, settings: dict) -> np.ndarray:
    """Balanced density -> extended sRGB-encoded values (chain.render_wide); colour.to_srgb or
    colour.to_prophoto burn them when a file is written."""
    f = numbers["frames"][frame_number - 1]
    return chain.render_wide(d, settings, numbers["exposure"], f["black"], f["white"], f["pivot"])


def burn(v: np.ndarray, space: str | None) -> np.ndarray:
    """Extended values -> 0..1 in the space of a file: "prophoto", else sRGB (None too)."""
    return colour.to_prophoto(v) if space == "prophoto" else colour.to_srgb(v)


def tiff_profile(space: str | None) -> bytes | None:
    """The ICC profile for a TIFF space: None for an untagged file (or when Pillow, which the sRGB profile comes from, is missing)."""
    if space == "prophoto":
        return colour.prophoto_profile()
    if space == "srgb":
        try:
            return srgb_profile()
        except ImportError:
            return None
    return None


def pitch_dpi(dpi: int, width: int) -> int:
    """The resolution of a developed frame: what the pass has along and across."""
    return min(dpi, frames.DPI * max(1, width // frames.WIDTH))


def frame_size(window, dpi: int, width: int) -> tuple[int, int]:
    """(rows, columns) of the developed frame before it is mirrored and turned."""
    x0, x1, y0, y1 = window
    across, along = frames.picture_steps(dpi, width)
    return (y1 - y0) // across, (x1 - x0) // along


def orient(a: np.ndarray, mirror: bool, rotation: int) -> np.ndarray:
    """As the export puts the frame: rows turned over for a mirrored pass, then turned by the rotation."""
    if mirror:
        a = a[::-1]
    return np.rot90(a, -rotation // 90)


def pre_box(shape, mirror: bool, rotation: int, box):
    """The region (r0, r1, c0, c1) of the developed frame before `orient` that lands in `box`
    = (x0, x1, y0, y1) of the oriented frame; found on index maps that are never made in memory."""
    rows, cols = shape
    r = orient(np.broadcast_to(np.arange(rows)[:, None], shape), mirror, rotation)
    c = orient(np.broadcast_to(np.arange(cols)[None, :], shape), mirror, rotation)
    x0, x1, y0, y1 = box
    rr, cc = r[y0:y1, x0:x1], c[y0:y1, x0:x1]
    return int(rr.min()), int(rr.max()) + 1, int(cc.min()), int(cc.max()) + 1


def render_region(data: np.ndarray, window, dpi: int, gains, numbers: dict, frame_number: int, settings: dict,
                  region=None, block: int = BLOCK):
    """Blocks (first row, last row, float32 picture) of the developed frame, the
    region (r0, r1, c0, c1) of it or all, without the detail controls; rows as
    the sensor has them, not yet mirrored or turned. Streaks of the sensor are
    taken out from neighbours, MARGIN rows beyond each block."""
    x0, x1, y0, y1 = window
    across, along = frames.picture_steps(dpi, data.shape[1])
    rows, cols = frame_size(window, dpi, data.shape[1])
    r0, r1, c0, c1 = region or (0, rows, 0, cols)
    for first in range(r0, r1, block):
        last = min(r1, first + block)
        lo, hi = max(0, first - MARGIN), min(rows, last + MARGIN)
        picture = negative.window(data, x0 + c0 * along, x0 + c1 * along, y0 + lo * across, y0 + hi * across, dpi, False, gains)
        v = render_wide(density(picture, numbers), numbers, frame_number, settings)
        yield first, last, v[first - lo : first - lo + last - first]


def render_float(data, window, dpi, gains, numbers, frame_number, settings, region=None, grain=None, pitch=None, block=BLOCK) -> np.ndarray:
    """The region (or all) of the developed frame as float32 (extended sRGB-encoded, not yet burned) with the detail controls of
    `settings`, before mirror and rotation. With detail on the whole region is rendered
    first and filtered as one piece: no seams between blocks."""
    r0 = (region or (0, 0, 0, 0))[0]
    parts = [(first, v) for first, last, v in render_region(data, window, dpi, gains, numbers, frame_number, settings, region, block)]
    out = np.concatenate([v for _, v in parts]) if len(parts) > 1 else parts[0][1]
    s = chain.clean(settings)
    if detail.active(s):
        out = detail.apply(out, s, pitch or pitch_dpi(dpi, data.shape[1]), grain, wide=True)
    return out


def developed(data, window, dpi, mirror, gains, numbers, frame_number, settings, grain=None, block=BLOCK, space=None) -> np.ndarray:
    """The whole frame at full size as uint16 (H, W, 3), mirrored and turned, as the export writes it.
    space "prophoto": burned to ProPhoto RGB, else to sRGB, in float, after the detail work."""
    v = render_float(data, window, dpi, gains, numbers, frame_number, settings, None, grain, None, block)
    words = np.round(burn(v, space) * 65535).astype("<u2")
    return np.ascontiguousarray(orient(words, mirror, chain.clean(settings)["rotation"]))


def export_frame(data: np.ndarray, window, dpi: int, mirror: bool, gains: np.ndarray | None, numbers: dict,
                 frame_number: int, settings: dict, path, block: int = BLOCK, grain: dict | None = None,
                 space: str | None = None) -> tuple[int, int]:
    """Writes the frame at full size as a 16-bit TIFF: the window cut as the
    previews are (`negative.window`, streaks taken out, nothing binned),
    developed with the stored numbers and the settings of the frame, turned by
    settings["rotation"]. Done a block of rows at a time. Returns (width, height).
    `space`: None, an untagged TIFF of sRGB values (as it always was); "srgb": the same, tagged with
    the sRGB profile; "prophoto": converted to ProPhoto RGB (float, at the very end) and tagged.
    Without Pillow (the profile of sRGB) "srgb" writes untagged."""
    icc = tiff_profile(space)
    if detail.active(chain.clean(settings)):  # filtered as one piece (see render_float)
        words = developed(data, window, dpi, mirror, gains, numbers, frame_number, settings, grain, block, space)
        height, width = words.shape[:2]
        tiff.write(Path(path), width, height, (np.ascontiguousarray(row).tobytes() for row in words), pitch_dpi(dpi, data.shape[1]), None, icc)
        return width, height
    x0, x1, y0, y1 = window
    across = frames.picture_steps(dpi, data.shape[1])[0]
    rows = (y1 - y0) // across
    out = None
    for first in range(0, rows, block):
        last = min(rows, first + block)
        lo, hi = max(0, first - MARGIN), min(rows, last + MARGIN)
        picture = negative.window(data, x0, x1, y0 + lo * across, y0 + hi * across, dpi, False, gains)
        v = render_wide(density(picture, numbers), numbers, frame_number, settings)
        v = v[first - lo : first - lo + last - first]
        words = np.round(burn(v, space) * 65535).astype("<u2")
        if out is None:
            out = np.empty((rows, words.shape[1], 3), dtype="<u2")
        out[first:last] = words
    if out is None:
        raise ValueError("an empty window")
    if mirror:
        out = out[::-1]
    out = np.rot90(out, -chain.clean(settings)["rotation"] // 90)
    height, width = out.shape[:2]
    tiff.write(Path(path), width, height, (np.ascontiguousarray(row).tobytes() for row in out), min(dpi, frames.DPI * max(1, data.shape[1] // frames.WIDTH)), None, icc)
    return width, height


# ---- JPEG outputs ----
INSTAGRAM = (1080, 1350)   # width of every post, and the tallest (4:5)
SHARPEN_RADIUS, SHARPEN_AMOUNT = 0.6, 0.4  # the light sharpening after the reduction, on luminance


def srgb_profile() -> bytes:
    from PIL import ImageCms
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def to_8bit(words: np.ndarray) -> np.ndarray:
    return np.round(words.astype(np.float32) * (255.0 / 65535.0)).astype(np.uint8)


def save_jpeg(rgb8: np.ndarray, path, quality: int) -> int:
    """A JPEG with 4:4:4 chroma and the sRGB profile; returns the size in bytes."""
    from PIL import Image
    Image.fromarray(rgb8).save(path, "JPEG", quality=quality, subsampling=0, optimize=True, icc_profile=srgb_profile())
    return Path(path).stat().st_size


def instagram_image(words: np.ndarray, border: str = "white") -> np.ndarray:
    """A 16-bit frame (H, W, 3) -> 8-bit for a post: 1080 wide; taller than 4:5, the height is 1350
    and the sides are padded with white or black ("white", "black") or the top and bottom are
    cut ("crop"), 1080 x 1350. The reduction is done in float (Lanczos), a light unsharp on
    luminance follows, and only then the rounding to 8 bits."""
    from PIL import Image
    if border not in ("white", "black", "crop"):
        raise ValueError("border: white, black or crop")
    h, w = words.shape[:2]
    tall = h * INSTAGRAM[0] > INSTAGRAM[1] * w
    size = (round(w * INSTAGRAM[1] / h), INSTAGRAM[1]) if tall and border != "crop" else (INSTAGRAM[0], round(h * INSTAGRAM[0] / w))
    f = words.astype(np.float32) / 65535.0
    small = np.stack([np.asarray(Image.fromarray(np.ascontiguousarray(f[..., c]), "F").resize(size, Image.LANCZOS)) for c in range(3)], axis=-1)
    y = small @ detail.LUMA
    small = np.clip(small + (SHARPEN_AMOUNT * (y - detail.gaussian(y, SHARPEN_RADIUS)))[..., None], 0.0, 1.0)
    out = np.round(small * 255.0).astype(np.uint8)
    if tall and border == "crop":
        top = (out.shape[0] - INSTAGRAM[1]) // 2
        return out[top : top + INSTAGRAM[1]]
    if tall:
        canvas = np.full((INSTAGRAM[1], INSTAGRAM[0], 3), 255 if border == "white" else 0, dtype=np.uint8)
        left = (INSTAGRAM[0] - out.shape[1]) // 2
        canvas[:, left : left + out.shape[1]] = out
        return canvas
    return out
