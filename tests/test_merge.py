"""tools/merge.py on synthetic passes: a long pass that lies on the short one
with a wandering shift, another scale and offset, and clips in the bright part."""

import sys
import unittest
from pathlib import Path

try:
    import numpy as np
except ImportError:  # the project's .venv has no numpy
    np = None

if np is not None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import merge

LINES, WIDTH = 1500, 5184
A, B, CLIP = 1.04, -12.0, 30000.0


def dy_true(j):
    return -40.0 + 5.0 * np.sin(j / 300.0)


@unittest.skipIf(np is None, "numpy is not installed")
class MergeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(7)
        tex = rng.normal(size=(LINES + 200, WIDTH + 8))
        tex = (tex[:, :-2] + 2 * tex[:, 1:-1] + tex[:, 2:]) / 4  # a little smooth across
        level = np.linspace(9000, 42000, LINES + 200)[:, None] + 2500 * tex[:, :WIDTH]
        scene = np.stack([level, level * 0.6, level * 0.4], axis=2)  # film, as the short pass sees it
        cls.short = np.clip(scene[100 : 100 + LINES] + rng.normal(0, 150, (LINES, WIDTH, 3)), 0, 65535).astype(np.uint16)
        # long[j] = scene at line j - dy(j), pixels moved by one (dx = -1), scale A, offset B, clipped at CLIP in red
        j = np.arange(LINES)
        pos = 100 + j - dy_true(j)
        i0 = np.floor(pos).astype(int)
        f = (pos - i0)[:, None, None]
        along = (1 - f) * scene[i0] + f * scene[i0 + 1]
        moved = np.roll(along, -1, axis=1)
        long = A * moved + B + rng.normal(0, 40, moved.shape)
        long[:, :, 0] = np.minimum(long[:, :, 0], CLIP + rng.normal(0, 150, long.shape[:2]))
        cls.long = np.clip(long, 0, 65535).astype(np.uint16)
        rows = merge.shift_map(cls.short, cls.long)
        cls.rows = rows
        cls.dy, cls.dx, cls.good = merge.line_shifts(rows, LINES)
        cls.longr, cls.valid = merge.resample(cls.long, cls.dy, cls.dx, LINES)
        cls.fits = [merge.fit_scale(cls.short, cls.longr, cls.valid, c) for c in range(3)]
        cls.merged, cls.wts = merge.merge(cls.short, cls.longr, cls.valid, cls.fits)

    def test_shift_map_recovered(self):
        for centre, dy, dx, corr in self.rows:
            if corr >= merge.GOOD:
                self.assertAlmostEqual(dy, dy_true(centre + dy_true(centre)), delta=0.4)
                self.assertEqual(round(dx), -1)
        self.assertGreaterEqual(len(self.good), 5)
        mid = np.arange(300, LINES - 300)
        self.assertLess(np.abs(self.dy[mid] - dy_true(mid + dy_true(mid))).max(), 1.0)

    def test_scale_recovered(self):
        for c in (1, 2):
            a, b, sd, clip = self.fits[c]
            self.assertAlmostEqual(a, A, delta=0.01)
            self.assertAlmostEqual(b, B, delta=60)
            self.assertEqual(clip, merge.FULL)
        self.assertAlmostEqual(self.fits[0][0], A, delta=0.015)

    def test_clip_found_in_red_only(self):
        self.assertAlmostEqual(self.fits[0][3], CLIP, delta=1500)

    def test_clipped_from_short_unclipped_from_long(self):
        red = self.wts[:, :, 0]
        has = self.valid.any(axis=1)
        bright = self.short[:, :, 0].astype(float) > 38000  # long (red) is clipped there
        dark = self.short[:, :, 0].astype(float) < 20000
        sel = has[:, None] & bright
        self.assertGreater(sel.sum(), 10000)
        self.assertLess(red[sel].mean(), 0.05)
        self.assertTrue((self.merged[:, :, 0][sel & (red == 0)] == self.short[:, :, 0][sel & (red == 0)]).all())
        sel = has[:, None] & dark
        self.assertGreater(red[sel].mean(), 0.98)
        self.assertEqual(self.wts[:, 10:-10, 1][has].min(), 1.0)
        # in the unclipped part the merged pass follows the long one, so it is cleaner than the short one
        scene_err = lambda img: np.abs(np.diff(img[300:-300, 100:-100, 1].astype(float), axis=1)).std()
        self.assertLess(scene_err(self.merged), scene_err(self.short))

    def test_lines_without_long_data_keep_short(self):
        none = ~self.valid.any(axis=1)
        self.assertGreater(none.sum(), 0)
        self.assertTrue((self.merged[none] == self.short[none]).all())

    def test_too_few_matching_blocks(self):
        rows = [(r[0], r[1], r[2], 0.1) for r in self.rows]
        with self.assertRaises(merge.MergeError):
            merge.line_shifts(rows, LINES)

    def test_pick(self):
        p = [(1, None, 2, False), (2, None, 6, True)]
        self.assertEqual([x[0] for x in merge.pick(p, None, None, False)], [1, 2])
        with self.assertRaises(merge.MergeError):
            merge.pick([(1, None, 2, False), (2, None, 2, True)], None, None, False)


if __name__ == "__main__":
    unittest.main()
