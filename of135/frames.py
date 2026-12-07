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

from . import scan, session, tiff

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

# A pass at a lower resolution along the holder (scan --dpi) has fewer lines,
# each still WIDTH pixels: everything along the holder is scaled, and a picture
# gets square pixels by averaging 3600 / dpi pixels across. A pass at 7200
# lines per inch has twice the lines; a picture averages two of them.


def dpi_of(samples) -> int:
    """The resolution along the holder of a whole pass, from its line count;
    3600 for anything else."""
    lines = line_count(samples)
    return next((d for d in session.PASS_DPIS if session.pass_lines(d) == lines), DPI)


def shift(dpi: int = DPI) -> tuple:
    return tuple(s * dpi // DPI for s in SHIFT)


def _windows(dpi: int) -> tuple:
    if dpi == DPI:
        return WINDOWS
    late = scan.ramp_lag(dpi) - scan.ramp_lag(DPI) * dpi / DPI
    return tuple(tuple(round(line * dpi / DPI + late) for line in w) for w in WINDOWS)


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


def find_windows(samples, dpi: int = DPI) -> list[tuple[int, int, int, int]]:
    """(first line, line after the last, first pixel, pixel after the last) of
    each window that lies within the data, lines counted after the colour shift."""
    lines = line_count(samples)
    a, b = ACROSS
    lag, reach = shift(dpi), SEARCH_LINES * dpi // DPI
    inset, step = 300 * dpi // DPI, max(1, 64 * dpi // DPI)

    def along(i: int) -> float:  # green of line i, middle of the window
        i = min(max(i + lag[GREEN], 0), lines - 1)
        part = samples[(i * WIDTH + a + 300) * 3 + GREEN : (i * WIDTH + b - 300) * 3 : 96]
        return sum(part) / len(part)

    found = []
    for first, last in _windows(dpi):
        if last + reach + lag[0] >= lines:
            break
        x0, x1 = _edges(along, first, last, reach)
        rows = range(x0 + inset, x1 - inset, step)

        def across(p: int) -> float:
            return sum(samples[((i + lag[GREEN]) * WIDTH + p) * 3 + GREEN] for i in rows) / len(rows)

        found.append((x0, x1, *_edges(across, a, b, SEARCH_PIXELS)))
    return found


def rows(samples, x0: int, x1: int, y0: int, y1: int, dpi: int = DPI, mirror: bool = False):
    """The picture of lines x0..x1 and pixels y0..y1, row by row, the three
    colours brought to the same line. Below 3600 dpi a row is the average of
    3600 / dpi pixels; above it a pixel is the average of dpi / 3600 lines.
    With `mirror` the rows come in the opposite order: the picture of a film
    that lies in the holder the other side up, turned back."""
    step = WIDTH * 3
    across, along = max(1, DPI // dpi), max(1, dpi // DPI)
    n = (x1 - x0) // along * along
    lag = shift(dpi)
    row = array("H", bytes(n // along * 6))
    places = range(y0, y1 - across + 1, across)
    for p in reversed(places) if mirror else places:
        for c in range(3):
            first = ((x0 + lag[c]) * WIDTH + p) * 3 + c
            if across == 1 and along == 1:
                row[c::3] = array("H", samples[first : first + n * step : step].tobytes())
            else:
                parts = [
                    samples[first + q * 3 + a * step : first + q * 3 + n * step : step * along]
                    for q in range(across) for a in range(along)
                ]
                row[c::3] = array("H", [sum(v) // len(parts) for v in zip(*parts)])
        yield row.tobytes()


def save_strip(samples, directory, report=print, dpi: int = DPI):
    """Write strip.tif into `directory`: the whole pass as one picture, nothing
    cut, averaged or mirrored. A row is a pixel of the sensor, a column a line
    of the pass, the three colours brought to the same line. The resolution
    along the picture is `dpi`, down it 3600. tools/cut.py takes the frames
    out of it. Returns the path."""
    lag = shift(dpi)
    n, step = line_count(samples) - max(lag), WIDTH * 3
    row = array("H", bytes(n * 6))

    def strip_rows():
        for p in range(WIDTH):
            for c in range(3):
                first = (lag[c] * WIDTH + p) * 3 + c
                row[c::3] = array("H", samples[first : first + n * step : step].tobytes())
            yield row.tobytes()

    path = directory / "strip.tif"
    tiff.write(path, n, WIDTH, strip_rows(), dpi, DPI)
    report(f"{path}: {n} x {WIDTH}, the whole pass, {dpi} dpi along")
    return path


def save(samples, directory, report=print, dpi: int = DPI, mirror: bool = False) -> list:
    """Write frame-1.tif ... into `directory`; returns the paths. `mirror`
    as in `rows`."""
    paths = []
    for number, (x0, x1, y0, y1) in enumerate(find_windows(samples, dpi), 1):
        path = directory / f"frame-{number}.tif"
        width, height = (x1 - x0) // max(1, dpi // DPI), (y1 - y0) // max(1, DPI // dpi)
        tiff.write(path, width, height, rows(samples, x0, x1, y0, y1, dpi, mirror), min(dpi, DPI))
        report(f"{path}: {width} x {height}, lines {x0}-{x1}, pixels {y0}-{y1}" + (", mirrored" if mirror else ""))
        paths.append(path)
    return paths
