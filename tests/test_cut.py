"""The picture of a whole pass (frames.save_strip) and tools/cut.py, on
made-up data."""

import sys
import tempfile
import unittest
from array import array
from pathlib import Path

from optiscan import frames

try:
    import numpy as np
except ImportError:  # the project's .venv has no numpy
    np = None
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import cut
    from optiscan.picture import stripes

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


@unittest.skipIf(np is None, "numpy is not installed")
class WideCut(unittest.TestCase):
    """A pass of 10368 pixels a line made by repeating every pixel across: its
    strip, windows and frames are those of the normal pass, twice as tall."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.out = Path(cls.dir.name)
        data = made_up()
        cls.normal = frames.words(data.tobytes())
        cls.samples = frames.words(np.repeat(data, 2, axis=1).tobytes(), 2 * W)
        cls.path = frames.save_strip(cls.samples, cls.out, report=lambda s: None, width=2 * W)
        cls.strip, cls.dpi = cut.load(cls.path)

    @classmethod
    def tearDownClass(cls):
        del cls.strip
        cls.dir.cleanup()

    def test_strip_has_a_row_for_each_pixel_and_says_7200_down(self):
        self.assertEqual(self.strip.shape, (2 * W, LINES - max(frames.SHIFT), 3))
        head = self.path.read_bytes()[:200]
        self.assertIn((7200).to_bytes(4, "little"), head)

    def test_windows_are_twice_as_wide_in_pixels_and_cut_equal(self):
        (x0, x1, y0, y1), = frames.find_windows(self.normal)
        self.assertEqual(cut.find_windows(self.strip, self.dpi), [(x0, x1, 2 * y0, 2 * y1)])
        self.assertEqual(frames.find_windows(self.samples, width=2 * W), [(x0, x1, 2 * y0, 2 * y1)])
        got, across, down = cut.picture(self.strip, (x0, x1, 2 * y0, 2 * y1), self.dpi)
        want = list(frames.rows(self.normal, x0, x1, y0, y1))
        self.assertEqual(got.tobytes(), b"".join(want))
        self.assertEqual((across, down), (3600, 3600))
        got, across, down = cut.picture(self.strip, (x0, x1, 2 * y0, 2 * y1), self.dpi, lines=True)
        self.assertEqual((got.shape[0], across, down), (2 * (y1 - y0), 3600, 7200))

    def test_frames_save_equals_the_normal_frames(self):
        normal, wide = self.out / "normal", self.out / "wide"
        normal.mkdir(), wide.mkdir()
        frames.save(self.normal, normal, report=lambda s: None)
        frames.save(self.samples, wide, report=lambda s: None, width=2 * W)
        self.assertEqual((wide / "frame-1.tif").read_bytes(), (normal / "frame-1.tif").read_bytes())

    def test_stripes_look_at_the_wide_pixels(self):
        data = np.repeat(made_up(), 2, axis=1)
        self.assertIsNone(stripes.streaks(data))  # too little film: and no error from the wider line


@unittest.skipIf(np is None, "numpy is not installed")
class Stripes(unittest.TestCase):
    def film(self):
        rng = np.random.default_rng(1)
        a = rng.normal(8000, 80, (stripes.BLOCK * 30, W, 3))
        a[:, 2000] *= 1.02                                   # a pixel of the sensor 2 % light, all the way
        a[: stripes.BLOCK * 5, 3000] *= 1.30                 # a line of the picture, in a few blocks only
        return a.astype("<u2")

    def test_a_streak_of_the_sensor_is_found_and_a_line_of_the_picture_is_not(self):
        s = stripes.streaks(self.film())
        self.assertTrue(np.allclose(s[2000], np.log(1.02), atol=0.003))
        self.assertTrue((np.abs(s[3000]) < 0.003).all())
        self.assertTrue((np.abs(np.delete(s, 2000, axis=0)) < 0.004).all())

    def test_gains_take_it_out_and_stay_one_without_film(self):
        g = stripes.gains(self.film())
        self.assertTrue(np.allclose(g[2000], 1 / 1.02, atol=0.003))
        self.assertTrue((stripes.gains(np.full((stripes.BLOCK * 30, W, 3), 600, dtype="<u2")) == 1.0).all())
        self.assertTrue((stripes.gains(self.film()[: stripes.BLOCK * 3]) == 1.0).all())   # too few blocks

    def test_a_dead_colour_of_a_pixel_is_drawn_from_its_neighbours(self):
        a = self.film()
        a[:, 2500, 1] = 3                                    # green of a pixel dead, red and blue alive
        g = stripes.gains(a)
        self.assertTrue(np.isnan(g[2500, 1]) and not np.isnan(g[2500, 0]) and not np.isnan(g[2500, 2]))
        picture = a[:400, 2490:2510].transpose(1, 0, 2).astype(np.float32)
        stripes.apply(picture, g[2490:2510])
        self.assertTrue(abs(picture[10, :, 1].mean() - 8000) < 40)
        self.assertTrue(np.allclose(picture[10, :, 1], (picture[9, :, 1] + picture[11, :, 1]) / 2))
        self.assertTrue(abs(picture[10, :, 0].mean() - 8000) < 40)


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
