"""The numbers of a strip and the export of a frame (optiscan/picture/develop.py)
on made-up data."""

import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from optiscan import frames

try:
    import numpy as np
except ImportError:  # the project's .venv has no numpy
    np = None
else:
    from PIL import Image

    from optiscan.picture import chain, detail, develop, negative

W = frames.WIDTH
WINDOW = (200, 500, 1000, 1180)  # lines, then pixels of the sensor: 300 x 180 samples


def read_tiff(path):
    """(rows x columns x 3 uint16, as written by optiscan/tiff.py)."""
    raw = Path(path).read_bytes()
    at = struct.unpack_from("<L", raw, 4)[0]
    tags = {}
    for i in range(struct.unpack_from("<H", raw, at)[0]):
        tag, kind, count = struct.unpack_from("<HHL", raw, at + 2 + 12 * i)
        tags[tag] = struct.unpack_from("<H" if kind == 3 and count == 1 else "<L", raw, at + 10 + 12 * i)[0]
    height, width, offset = tags[257], tags[256], tags[273]
    return np.frombuffer(raw, "<u2", height * width * 3, offset).reshape(height, width, 3)


def made_up(smooth: bool):
    """A pass with a negative in WINDOW: a gentle slope across, a little
    texture along, three colours of different base."""
    rng = np.random.default_rng(5)
    data = np.full((900, W, 3), 600, dtype="<u2")
    x0, x1, y0, y1 = WINDOW
    lag = frames.SHIFT
    yy, xx = np.mgrid[0 : y1 - y0, 0 : x1 - x0]
    base = 12000 + 30000 * (0.5 + 0.5 * np.sin(xx / 150.0 + yy / 250.0))
    if not smooth:
        base = base * rng.uniform(0.9, 1.1, base.shape)
    for c, scale in enumerate((1.0, 0.8, 0.6)):
        # the colour c of line i is read lag lines late: put it there
        data[x0 + lag[c] : x1 + lag[c], y0:y1, c] = (base.T * scale).astype("<u2")
    return data


def strip_pictures(data):
    return [negative.binned(negative.window(data, *WINDOW), 3)] * 2


@unittest.skipIf(np is None, "numpy is not installed")
class WidePass(unittest.TestCase):
    """A pass of 10368 pixels a line made by repeating the pixels across
    gives the pictures of the normal pass."""

    def test_window_and_export_are_those_of_the_normal_pass(self):
        data = made_up(smooth=False)
        wide = np.repeat(data, 2, axis=1)
        x0, x1, y0, y1 = WINDOW
        self.assertTrue(np.array_equal(negative.window(wide, x0, x1, 2 * y0, 2 * y1), negative.window(data, *WINDOW)))
        self.assertEqual(negative.window(wide, x0, x1, 2 * y0, 2 * y1, 7200).shape[0], 2 * (y1 - y0))
        gains = np.ones((W, 3), dtype=np.float32)
        self.assertEqual(stripes_streaks(wide), stripes_streaks(data))
        numbers = develop.measure([negative.window(data, *WINDOW)])
        settings = {"rotation": 0}
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.tif", Path(d) / "b.tif"
            develop.export_frame(data, WINDOW, 3600, False, gains, numbers, 1, settings, a)
            develop.export_frame(wide, (x0, x1, 2 * y0, 2 * y1), 3600, False, np.repeat(gains, 2, axis=0), numbers, 1, settings, b)
            self.assertEqual(a.read_bytes(), b.read_bytes())


@unittest.skipIf(np is None, "numpy is not installed")
class ExportWithRangesAndCurves(unittest.TestCase):
    def test_a_curve_and_a_range_change_the_export_in_their_direction(self):
        data = made_up(smooth=True)
        numbers = develop.measure([negative.window(data, *WINDOW)])
        gains = np.ones((W, 3), dtype=np.float32)
        lift = {"rotation": 0, "curves": {"master": [[0, 0], [0.5, 0.7], [1, 1]]},
                "ranges": {"shadows": {"cmy": [0, 0, 0], "brightness": 30}}}
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "plain.tif", Path(d) / "lift.tif"
            develop.export_frame(data, WINDOW, 3600, False, gains, numbers, 1, {"rotation": 0}, a)
            develop.export_frame(data, WINDOW, 3600, False, gains, numbers, 1, lift, b)
            plain, lifted = read_tiff(a).astype(np.int32), read_tiff(b).astype(np.int32)
        self.assertEqual(plain.shape, lifted.shape)
        self.assertGreater(float((lifted - plain).mean()), 1000.0)   # lighter overall
        self.assertGreater(float((lifted >= plain).mean()), 0.9)     # and hardly anywhere darker (the chroma squeeze can move a channel of a very saturated pixel)


@unittest.skipIf(np is None, "numpy is not installed")
class ExportWithDetail(unittest.TestCase):
    def setUp(self):
        self.data = made_up(smooth=False)
        self.numbers = develop.measure([negative.window(self.data, *WINDOW)])
        self.gains = np.ones((W, 3), dtype=np.float32)
        self.settings = {"rotation": 90, "sharpen": 40, "grain": -20, "microcontrast": 30}

    def test_blocks_leave_no_seams(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.tif", Path(d) / "b.tif"
            develop.export_frame(self.data, WINDOW, 3600, False, self.gains, self.numbers, 1, self.settings, a, block=32)
            develop.export_frame(self.data, WINDOW, 3600, False, self.gains, self.numbers, 1, self.settings, b, block=10000)
            self.assertEqual(a.read_bytes(), b.read_bytes())
            plain = Path(d) / "p.tif"
            develop.export_frame(self.data, WINDOW, 3600, False, self.gains, self.numbers, 1, {"rotation": 90}, plain)
            self.assertNotEqual(a.read_bytes(), plain.read_bytes())  # the detail work is in the TIFF

    def test_a_region_equals_the_same_place_of_the_whole(self):
        s = chain.clean({"sharpen": 40, "grain": 30})
        rows, cols = develop.frame_size(WINDOW, 3600, W)
        whole = develop.render_float(self.data, WINDOW, 3600, self.gains, self.numbers, 1, s)
        grain = detail.measure_grain(whole)
        whole = develop.render_float(self.data, WINDOW, 3600, self.gains, self.numbers, 1, s, None, grain)
        a, b, c, d = 40, 120, 60, 200
        m = detail.margin()
        region = (max(0, a - m), min(rows, b + m), max(0, c - m), min(cols, d + m))
        part = develop.render_float(self.data, WINDOW, 3600, self.gains, self.numbers, 1, s, region, grain)
        part = part[a - region[0] : b - region[0], c - region[2] : d - region[2]]
        self.assertLess(float(np.abs(part - whole[a:b, c:d]).max()), 3 / 65535 + 1e-4)

    def test_pre_box_follows_mirror_and_rotation(self):
        shape = (40, 70)
        for mirror in (False, True):
            for rotation in (0, 90, 180, 270):
                img = np.arange(40 * 70, dtype=np.int32).reshape(shape)
                final = develop.orient(img, mirror, rotation)
                box = (5, 30, 3, 20)  # x0, x1, y0, y1 of the final picture
                r0, r1, c0, c1 = develop.pre_box(shape, mirror, rotation, box)
                again = develop.orient(img[r0:r1, c0:c1], mirror, rotation)
                self.assertTrue(np.array_equal(again, final[3:20, 5:30]), (mirror, rotation))

    def test_jpeg_and_instagram_files(self):
        s = chain.clean(self.settings)
        words = develop.developed(self.data, WINDOW, 3600, False, self.gains, self.numbers, 1, s)
        with tempfile.TemporaryDirectory() as d:
            full = Path(d) / "full.jpg"
            develop.save_jpeg(develop.to_8bit(words), full, 95)
            insta = Path(d) / "insta.jpg"
            develop.save_jpeg(develop.instagram_image(words, "white"), insta, 92)
            with Image.open(full) as f, Image.open(insta) as i:
                self.assertEqual(f.size, (words.shape[1], words.shape[0]))
                self.assertIn("icc_profile", f.info)
                self.assertEqual(i.size, (1080, 1350))  # the frame is turned: a portrait, padded


def stripes_streaks(data):
    from optiscan.picture import stripes
    return stripes.streaks(data) is None


@unittest.skipIf(np is None, "numpy is not installed")
class Develop(unittest.TestCase):
    def setUp(self):
        self.data = made_up(smooth=True)
        self.numbers = develop.measure([negative.window(self.data, *WINDOW)])
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def export(self, settings=None, **kw):
        path = Path(self.tmp.name) / "frame.tif"
        size = develop.export_frame(self.data, WINDOW, 3600, False, None, self.numbers, 1, chain.clean(settings), path, **kw)
        return read_tiff(path), size

    def test_numbers_go_through_json(self):
        pics = [negative.window(self.data, *WINDOW)] * 2
        numbers = develop.measure(pics)
        again = json.loads(json.dumps(numbers))
        self.assertEqual(numbers, again)
        self.assertEqual(len(again["frames"]), 2)
        self.assertEqual(set(again["frames"][0]), {"black", "white", "pivot"})
        d = develop.density(pics[0], numbers)
        self.assertTrue(np.array_equal(d, develop.density(pics[0], again)))

    def test_export_is_the_render_of_the_density(self):
        settings = {"cmy": [0, 10, 0], "brightness": 12, "contrast": 2.2, "saturation": 0.9}
        got, size = self.export(settings, block=64)  # several blocks, so that the seams show
        picture = negative.window(self.data, *WINDOW)
        want = develop.burn(develop.render_wide(develop.density(picture, self.numbers), self.numbers, 1, chain.clean(settings)), None)
        self.assertEqual(size, (300, 180))
        self.assertEqual(got.shape, want.shape)
        # the file holds the render rounded to 16 bits
        self.assertLessEqual(float(np.abs(got / 65535.0 - want).max()), 1.0 / 65535)

    def test_export_matches_the_preview(self):
        # The editor shows the strip binned 3 x 3. On a smooth frame the render
        # is nearly straight over three samples, so the mean of the full-size
        # render is the render of the mean up to the curvature of the tone
        # curves: 0.01 of full scale is well above that here and well below
        # a visible difference.
        got, _ = self.export()
        preview = develop.burn(develop.render_wide(develop.density(negative.binned(negative.window(self.data, *WINDOW), 3), self.numbers),
                                 self.numbers, 1, chain.clean(None)), None)
        h, w = preview.shape[:2]
        mean = (got[: h * 3, : w * 3] / 65535.0).reshape(h, 3, w, 3, 3).mean(axis=(1, 3))
        self.assertLess(float(np.abs(mean - preview).max()), 0.01)

    def test_rotation_turns_the_picture(self):
        plain, _ = self.export()
        for rotation, shape in ((90, (300, 180)), (180, (180, 300)), (270, (300, 180))):
            got, (width, height) = self.export({"rotation": rotation})
            self.assertEqual(got.shape[:2], shape)
            self.assertEqual((height, width), shape)
            self.assertTrue(np.array_equal(got, np.rot90(plain, -rotation // 90)))

    def test_mirror_turns_the_rows_over(self):
        path = Path(self.tmp.name) / "m.tif"
        develop.export_frame(self.data, WINDOW, 3600, True, None, self.numbers, 1, chain.clean(None), path, block=50)
        plain, _ = self.export()
        self.assertTrue(np.array_equal(read_tiff(path), plain[::-1]))


@unittest.skipIf(np is None, "numpy is not installed")
class Touched(unittest.TestCase):
    """What the editor's dust repair stands on: points that follow the turn of a frame, the burn of sRGB words into
    another space, and the whole frame handed over just before it is written."""

    def setUp(self):
        self.data = made_up(smooth=False)
        self.numbers = develop.measure([negative.window(self.data, *WINDOW)])
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        profile = develop.srgb_profile()  # made anew it carries the second it was made in: one for the files that are compared
        p = mock.patch.object(develop, "srgb_profile", mock.Mock(return_value=profile))
        p.start()
        self.addCleanup(p.stop)

    def test_points_follow_orient_both_ways(self):
        shape = (5, 7)
        rows = np.broadcast_to(np.arange(5)[:, None], shape)
        cols = np.broadcast_to(np.arange(7)[None, :], shape)
        for mirror in (False, True):
            for rotation in (0, 90, 180, 270):
                r, c = develop.orient(rows, mirror, rotation), develop.orient(cols, mirror, rotation)
                for y in range(r.shape[0]):
                    for x in range(r.shape[1]):  # the centre of pixel (x, y) of the turned frame
                        at = develop.unoriented(shape, mirror, rotation, x + 0.5, y + 0.5)
                        self.assertEqual((at[0] - 0.5, at[1] - 0.5), (r[y, x], c[y, x]), (mirror, rotation, x, y))
                        self.assertEqual(develop.oriented(shape, mirror, rotation, *at), (x + 0.5, y + 0.5))

    def test_reburned_is_the_other_burn_of_the_same_frame(self):
        s = chain.clean({"brightness": 5, "saturation": 1.4})
        srgb = develop.developed(self.data, WINDOW, 3600, True, None, self.numbers, 1, s)
        pro = develop.developed(self.data, WINDOW, 3600, True, None, self.numbers, 1, s, space="prophoto")
        self.assertIs(develop.reburned(srgb, None), srgb)
        self.assertIs(develop.reburned(srgb, "srgb"), srgb)
        got = develop.reburned(srgb, "prophoto")
        self.assertEqual((got.dtype, got.shape), (pro.dtype, pro.shape))
        off = np.abs(got.astype(np.int32) - pro.astype(np.int32))
        self.assertLessEqual(float(np.median(off)), 2)
        self.assertLess(int(off.max()), 600)  # the few pixels beyond the limits of colour.expand
        self.assertLess(float((off > 66).mean()), 0.01)
        self.assertGreater(int(np.abs(srgb.astype(np.int32) - pro.astype(np.int32)).max()), 2000)  # the two burns do differ

    def test_touch_gets_the_frame_as_it_is_written(self):
        for settings in ({"rotation": 90}, {"rotation": 90, "sharpen": 40}):  # written in blocks, and filtered as one piece
            s = chain.clean(settings)
            seen = []

            def touch(words):
                seen.append((words.shape, words.dtype.str, words[3, 5].copy()))
                words[np.array([3, 4]), np.array([5, 6])] = np.array([[1, 2, 3], [4, 5, 6]], dtype="<u2")

            plain, touched, again = (Path(self.tmp.name) / name for name in ("plain.tif", "touched.tif", "again.tif"))
            develop.export_frame(self.data, WINDOW, 3600, True, None, self.numbers, 1, s, plain, space="srgb")
            develop.export_frame(self.data, WINDOW, 3600, True, None, self.numbers, 1, s, touched, space="srgb", touch=touch)
            develop.export_frame(self.data, WINDOW, 3600, True, None, self.numbers, 1, s, again, space="srgb", touch=None)
            was, now = read_tiff(plain), read_tiff(touched)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][:2], (was.shape, "<u2"))  # mirrored and turned already
            self.assertTrue(np.array_equal(seen[0][2], was[3, 5]))
            self.assertEqual((now[3, 5].tolist(), now[4, 6].tolist()), ([1, 2, 3], [4, 5, 6]))
            now = now.copy()
            now[3, 5], now[4, 6] = was[3, 5], was[4, 6]
            self.assertTrue(np.array_equal(now, was))  # nothing else moved
            self.assertEqual(again.read_bytes(), plain.read_bytes())
            self.assertTrue(np.array_equal(was, develop.developed(self.data, WINDOW, 3600, True, None, self.numbers, 1, s)))

    def test_code_is_a_short_text_that_stays(self):
        self.assertEqual(develop.code(), develop.code())
        self.assertEqual(len(develop.code()), 12)


if __name__ == "__main__":
    unittest.main()
