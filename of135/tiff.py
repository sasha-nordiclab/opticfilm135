"""Uncompressed 16-bit RGB TIFF, written row by row. Standard library only."""

from __future__ import annotations

import struct

_SHORT, _LONG, _RATIONAL = 3, 4, 5


def header(width: int, height: int, dpi: int, dpi_down: int | None = None) -> bytes:
    """Everything before the pixel data: little-endian, one strip. `dpi_down`
    is the resolution down the picture where it differs from the one across."""
    tags = [  # (tag, type, count, value or None for "stored after the directory")
        (256, _LONG, 1, width),
        (257, _LONG, 1, height),
        (258, _SHORT, 3, None),      # bits per sample
        (259, _SHORT, 1, 1),         # no compression
        (262, _SHORT, 1, 2),         # RGB
        (273, _LONG, 1, None),       # strip offset
        (277, _SHORT, 1, 3),         # samples per pixel
        (278, _LONG, 1, height),     # rows per strip
        (279, _LONG, 1, width * height * 6),
        (282, _RATIONAL, 1, None),   # x resolution
        (283, _RATIONAL, 1, None),   # y resolution
        (284, _SHORT, 1, 1),         # samples of a pixel stored together
        (296, _SHORT, 1, 2),         # resolution in inches
    ]
    extra = struct.pack("<3H", 16, 16, 16) + b"\x00\x00" + struct.pack("<4L", dpi, 1, dpi_down or dpi, 1)
    extra_at = 8 + 2 + 12 * len(tags) + 4
    stored = {258: extra_at, 282: extra_at + 8, 283: extra_at + 16, 273: extra_at + len(extra)}
    out = struct.pack("<2sHL", b"II", 42, 8) + struct.pack("<H", len(tags))
    for tag, kind, count, value in tags:
        value = stored[tag] if value is None else value
        packed = struct.pack("<H", value) + b"\x00\x00" if kind == _SHORT and count == 1 else struct.pack("<L", value)
        out += struct.pack("<HHL", tag, kind, count) + packed
    return out + struct.pack("<L", 0) + extra


def write(path, width: int, height: int, rows, dpi: int, dpi_down: int | None = None) -> None:
    """`rows`: `height` byte strings of `width` pixels, each three
    little-endian 16-bit samples (red, green, blue)."""
    with open(path, "wb") as f:
        f.write(header(width, height, dpi, dpi_down))
        n = 0
        for row in rows:
            if len(row) != width * 6:
                raise ValueError(f"row {n} has {len(row)} bytes, not {width * 6}")
            f.write(row)
            n += 1
        if n != height:
            raise ValueError(f"{n} rows written, not {height}")
