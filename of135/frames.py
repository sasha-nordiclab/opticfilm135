"""Cut the six windows of the film holder out of the image data of a pass.

Nothing here talks to the scanner. The data is as the scanner sends it
(docs/protocol.md, "Image data"): lines of 5184 pixels, three little-endian
16-bit samples each, the colour rows 12 lines apart.

A picture is the pass turned the way the vendor application saves it: picture
x = line number, y = pixel number. It holds everything a window of the holder
shows, so a little more than the vendor's picture, which is cropped to the
exposed frame.

The windows are looked for in the data: the bars of the holder read about 620,
film far more. Where an edge is not found (film as dark as the holder) the
place it had in the recording of 2026-12-07 is used; the same edges of the
holder lay within 9 lines of each other in the two recordings.
"""

from __future__ import annotations

import sys
from array import array

from . import session, tiff

DPI = 3600
WIDTH = session.LINE_PIXELS
SHIFT = (24, 12, 0)  # lines by which red, green and blue lag behind
GREEN = 1

# Windows in the recording of 2026-12-07, lines after the colour shift
# (first line, line after the last), and their extent across in pixels.
WINDOWS = (
    (3545, 8661), (8917, 14025), (14293, 19398), (19672, 24764), (25046, 30130), (30408, 35494),
)
ACROSS = (942, 4432)
THRESHOLD = 1500   # between the holder (about 620) and film
SEARCH_LINES = 120  # how far from its place an edge is looked for; the bars are about 260 lines
SEARCH_PIXELS = 60


def words(data):
    """Image bytes (bytes, mmap, ...) -> 16-bit samples."""
    if sys.byteorder != "little":
        raise RuntimeError("the image data is little-endian; this machine is not")
    view = memoryview(data).cast("B")
    return view[: len(view) // (WIDTH * 6) * (WIDTH * 6)].cast("H")


def line_count(samples) -> int:
    return len(samples) // (WIDTH * 3)


def _edges(level, first: int, last: int, reach: int) -> tuple[int, int]:
    """Where `level(i)` rises above THRESHOLD near `first` and falls below it
    near `last`; an edge keeps its given place unless the search starts in the
    dark and meets light."""
    start, end = first, last
    if level(first - reach) < THRESHOLD:
        start = next((i for i in range(first - reach, first + reach) if level(i) >= THRESHOLD), first)
    if level(last + reach) < THRESHOLD:
        end = next((i + 1 for i in range(last + reach, last - reach, -1) if level(i) >= THRESHOLD), last)
    return start, end


def find_windows(samples) -> list[tuple[int, int, int, int]]:
    """(first line, line after the last, first pixel, pixel after the last) of
    each window that lies within the data, lines counted after the colour shift."""
    lines = line_count(samples)
    a, b = ACROSS

    def along(i: int) -> float:  # green of line i, middle of the window
        i = min(max(i + SHIFT[GREEN], 0), lines - 1)
        part = samples[(i * WIDTH + a + 300) * 3 + GREEN : (i * WIDTH + b - 300) * 3 : 96]
        return sum(part) / len(part)

    found = []
    for first, last in WINDOWS:
        if last + SEARCH_LINES + SHIFT[0] >= lines:
            break
        x0, x1 = _edges(along, first, last, SEARCH_LINES)
        rows = range(x0 + 300, x1 - 300, 64)

        def across(p: int) -> float:
            return sum(samples[((i + SHIFT[GREEN]) * WIDTH + p) * 3 + GREEN] for i in rows) / len(rows)

        found.append((x0, x1, *_edges(across, a, b, SEARCH_PIXELS)))
    return found


def rows(samples, x0: int, x1: int, y0: int, y1: int):
    """The picture of lines x0..x1 and pixels y0..y1, row by row, the three
    colours brought to the same line."""
    step = WIDTH * 3
    n = x1 - x0
    row = array("H", bytes(n * 6))
    for p in range(y0, y1):
        for c in range(3):
            first = ((x0 + SHIFT[c]) * WIDTH + p) * 3 + c
            row[c::3] = array("H", samples[first : first + n * step : step].tobytes())
        yield row.tobytes()


def save(samples, directory, report=print) -> list:
    """Write frame-1.tif ... into `directory`; returns the paths."""
    paths = []
    for number, (x0, x1, y0, y1) in enumerate(find_windows(samples), 1):
        path = directory / f"frame-{number}.tif"
        tiff.write(path, x1 - x0, y1 - y0, rows(samples, x0, x1, y0, y1), DPI)
        report(f"{path}: {x1 - x0} x {y1 - y0}, lines {x0}-{x1}, pixels {y0}-{y1}")
        paths.append(path)
    return paths
