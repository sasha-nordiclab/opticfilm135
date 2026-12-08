"""pass.raw from the sensor.raw of a pass at sensor speed 1 (optiscan/widescan.py).

Nothing here talks to the scanner. Two things are done, in this order of
thought though in one go:

- what the chip's shading table does in the vendor's scan, with the same
  arithmetic (optiscan/shading.py): every sample less its dark level, times the
  level asked for open light over the open light it gave. The levels come from
  the lines taken without the motor before the pass;
- the two rows of the sensor are brought to the same line. The pixels with an
  even number (0, 2, ...; the vendor's mode reads the odd ones) look at the
  film two lines of 3600 per inch earlier than their neighbours
  (docs/protocol.md, "A pass at sensor speed 1 on the scanner"), so line y of
  pass.raw has them from line y - 2 of sensor.raw (y - 4 at 7200 lines per
  inch). The first lines, which have no such line, take them from line 0.

pass.raw has as many lines as sensor.raw, each of 10368 pixels, and pass.json
beside it says so (optiscan/frames.py reads it).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .. import shading

GAIN_MOST = 0xFFFF / shading.UNITY_GAIN  # the most an entry of the chip's table can hold
ROW_LINES = 2  # lines of 3600 per inch between the two rows of the sensor
CHUNK = 256


def file_name(block: str) -> str:
    """The file optiscan/driver.py keeps a block of calibration lines in."""
    return block.replace(",", "").replace(" ", "-") + ".bin"


def lines_of(data, pixels: int) -> np.ndarray:
    a = np.frombuffer(data, dtype="<u2") if isinstance(data, (bytes, bytearray)) else np.asarray(data)
    return a[: len(a) // (pixels * 3) * pixels * 3].reshape(-1, pixels, 3)


def level(block: np.ndarray) -> np.ndarray:
    """Level of every sample over still lines: the eighth largest and the
    eighth smallest of its values dropped, as the vendor's 16 of 128."""
    trim = len(block) // 8
    return np.sort(block, axis=0)[trim : len(block) - trim].mean(axis=0)


def table(dark_white: np.ndarray, white: np.ndarray, targets) -> np.ndarray:
    """Gain per sample: `targets` (counts per channel) over the open light
    less its dark level; limited as an entry of the chip's table is."""
    light = white - dark_white
    gain = np.asarray(targets, dtype=np.float64) / np.maximum(light, 1.0)
    return np.minimum(np.where(light > 0, gain, GAIN_MOST), GAIN_MOST).astype(np.float32)


def row_distance(dpi: int) -> int:
    return ROW_LINES * dpi // 3600


def corrected(sensor: np.ndarray, y0: int, y1: int, dark: np.ndarray, gain: np.ndarray, distance: int) -> np.ndarray:
    """Lines y0..y1 of pass.raw from the lines of the sensor."""
    block = sensor[y0:y1].astype(np.float32)
    early = np.clip(np.arange(y0, y1) - distance, 0, None)
    block[:, 0::2] = sensor[early, 0::2]
    return np.clip(np.rint((block - dark) * gain), 0, 65535).astype("<u2")


def develop(directory: Path, report=print, sensor: str = "sensor.raw", out: str = "pass.raw",
            exposure: int | None = None) -> Path:
    """Write pass.raw and pass.json into `directory` from its sensor.raw,
    sensor.json and the still lines; returns the path of pass.raw. For a pass
    of a scan frame by frame: its file `sensor`, the file to write, `out`
    (with its .json beside it) and its `exposure`."""
    directory = Path(directory)
    info = json.loads((directory / "sensor.json").read_text())
    if exposure is not None:
        info.update(info["by_exposure"][str(exposure)])
    pixels = info["line_pixels"]

    def still(key: str) -> np.ndarray:
        return level(lines_of((directory / file_name(info[key])).read_bytes(), pixels))

    dark = still("dark").astype(np.float32)
    gain = table(still("dark_white"), still("white"), info["targets"])
    sensor = lines_of(np.memmap(directory / sensor, dtype="<u2", mode="r"), pixels)
    distance = row_distance(info["dpi"])
    path = directory / out
    with open(path, "wb") as f:
        for y0 in range(0, len(sensor), CHUNK):
            f.write(corrected(sensor, y0, min(y0 + CHUNK, len(sensor)), dark, gain, distance).tobytes())
    path.with_suffix(".json").write_text(json.dumps(
        {"line_pixels": pixels, "dpi": info["dpi"], "lines": len(sensor), "row_distance": distance}, indent=1))
    report(f"{path}: {len(sensor)} lines of {pixels} pixels, the rows {distance} lines apart brought together")
    return path
