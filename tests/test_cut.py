"""The picture of a whole pass (frames.save_strip) and tools/cut.py, on
made-up data."""

import sys
import tempfile
import unittest
from array import array
from pathlib import Path

from of135 import frames

try:
    import numpy as np
except ImportError:  # the project's .venv has no numpy
    np = None
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import cut

W = frames.WIDTH
LINES = 9000  # reaches past the first window of the holder


def made_up():
    """A pass with film (4000 + line + pixel, the colour added) in the first
    window of the holder and the holder (600) everywhere else."""
    a = np.full((LINES, W, 3), 600, dtype="<u2")
    (x0, x1), (y0, y1) = frames.WINDOWS[0], frames.ACROSS
    for c, lag in enumerate(frames.SHIFT):
        lines = np.arange(x0, x1)[:, None]
        a[x0 + lag : x1 + lag, y0:y1, c] = 4000 + lines + np.arange(y0, y1)[None, :] + c
    return a


@unittest.skipIf(np is None, "numpy is not installed")
class Cut(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.out = Path(cls.dir.name)
        cls.samples = frames.words(made_up().tobytes())
        cls.strip_path = frames.save_strip(cls.samples, cls.out, report=lambda s: None)
        frames.save(cls.samples, cls.out, report=lambda s: None)
        cls.strip, cls.dpi = cut.load(cls.strip_path)

    @classmethod
    def tearDownClass(cls):
        del cls.strip
        cls.dir.cleanup()

    def test_strip_is_the_whole_pass_with_the_colours_on_one_line(self):
        self.assertEqual(self.strip.shape, (W, LINES - max(frames.SHIFT), 3))
        self.assertEqual(self.dpi, 3600)
        (x0, _), (y0, _) = frames.WINDOWS[0], frames.ACROSS
        self.assertEqual(self.strip[y0 + 5, x0 + 9].tolist(), [4000 + x0 + 9 + y0 + 5 + c for c in range(3)])
        self.assertEqual(self.strip[10, 10].tolist(), [600] * 3)

    def test_windows_are_found_as_in_the_pass(self):
        self.assertEqual(cut.find_windows(self.strip, self.dpi), frames.find_windows(self.samples))

    def test_cut_frame_is_the_frame_of_the_driver(self):
        self.assertEqual(cut.main([str(self.strip_path), "--out", str(self.out / "cut")]), 0)
        self.assertEqual((self.out / "cut" / "frame-1.tif").read_bytes(), (self.out / "frame-1.tif").read_bytes())

    def test_mirror_margin_and_turn(self):
        window = cut.find_windows(self.strip, self.dpi)[0]
        plain, _, _ = cut.picture(self.strip, window, self.dpi)
        mirrored, _, _ = cut.picture(self.strip, window, self.dpi, mirror=True)
        self.assertTrue((mirrored == plain[::-1]).all())
        wide, _, _ = cut.picture(self.strip, window, self.dpi, margin=10)
        self.assertEqual(wide.shape, (plain.shape[0] + 20, plain.shape[1] + 20, 3))
        self.assertTrue((wide[10:-10, 10:-10] == plain).all())
        turned, _, _ = cut.picture(self.strip, window, self.dpi, rotate=90)
        self.assertEqual(turned.shape, (plain.shape[1], plain.shape[0], 3))
        self.assertEqual(turned[0, -1].tolist(), plain[0, 0].tolist())  # top left goes to top right

    def test_two_lines_of_7200_make_one_pixel_unless_kept(self):
        strip = np.zeros((40, 20, 3), dtype="<u2")
        strip[:, 0::2], strip[:, 1::2] = 100, 300
        got, across, down = cut.picture(strip, (0, 20, 0, 40), 7200)
        self.assertEqual((got.shape, across, down), ((40, 10, 3), 3600, 3600))
        self.assertTrue((got == 200).all())
        got, across, down = cut.picture(strip, (0, 20, 0, 40), 7200, lines=True)
        self.assertEqual((got.shape, across, down), ((40, 20, 3), 7200, 3600))


class StripWithoutNumpy(unittest.TestCase):
    def test_strip_rows_are_the_pixels(self):
        data = array("H", bytes(30 * W * 6))
        for line in range(30):
            base = (line * W + 7) * 3
            data[base : base + 3] = array("H", [line * 100, line * 100 + 1, line * 100 + 2])
        with tempfile.TemporaryDirectory() as d:
            path = frames.save_strip(frames.words(data.tobytes()), Path(d), report=lambda s: None)
            raw = path.read_bytes()
        n = 30 - 24
        self.assertEqual(len(raw) % (n * 6 * W) < 1000, True)
        pixels = array("H", raw[len(raw) - n * 6 * W :])
        row7 = pixels[7 * n * 3 : 8 * n * 3]
        self.assertEqual(list(row7[:6]), [2400, 1201, 2, 2500, 1301, 102])


if __name__ == "__main__":
    unittest.main()
