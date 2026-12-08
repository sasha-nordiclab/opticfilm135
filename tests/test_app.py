"""The picture maths and the ring of the editor (optiscan/picture/chain.py) on made-up data."""

import unittest

try:
    import numpy as np
except ImportError:  # the project's .venv has no numpy
    np = None
else:
    from optiscan.picture import chain
    from optiscan.picture import negative as positive


@unittest.skipIf(np is None, "numpy is not installed")
class Pack(unittest.TestCase):
    def test_smallest_filter_is_taken_off(self):
        self.assertEqual(chain.normalize_cmy([10, 5, 15]), [5, 0, 10])
        self.assertEqual(chain.normalize_cmy([-10, 0, 5]), [0, 10, 15])
        self.assertEqual(chain.normalize_cmy([3, 3, 3]), [0, 0, 0])

    def test_clean_puts_everything_in_range(self):
        s = chain.clean({"cmy": [20, 20, 30], "brightness": 99, "contrast": 0.2, "saturation": 5, "rotation": 450, "patch": [2, -1, 9]})
        self.assertEqual(s["cmy"], [0, 0, 10])
        self.assertEqual((s["brightness"], s["contrast"], s["saturation"], s["rotation"]), (60, 1.0, 2.0, 90))
        self.assertEqual(s["patch"], [1.0, 0.0, 1.0])
        self.assertEqual(chain.clean(None), chain.clean({}))


@unittest.skipIf(np is None, "numpy is not installed")
class Ring(unittest.TestCase):
    def test_colour_sectors(self):
        table = chain.COLOUR_SECTORS
        self.assertEqual([a for a, *_ in table], [0, 60, 120, 180, 240, 300])
        s = chain.clean({"cmy": [0, 5, 15]})
        got = {name: chain.sector_settings(s, "colour", k, 10)["cmy"] for k, (_, name, *_) in enumerate(table)}
        self.assertEqual(got["redder"], [5, 0, 10])  # [10, 5, 15], the smallest off
        self.assertEqual(got["more cyan"], [0, 15, 25])  # [-10, 5, 15]
        self.assertEqual(got["yellower"], [0, 5, 5])
        self.assertEqual(got["greener"], [0, 15, 15])
        self.assertEqual(got["bluer"], [0, 5, 25])
        self.assertEqual(got["more magenta"], [5, 0, 20])  # [0, -5, 15]

    def test_tone_sectors(self):
        s = chain.clean({})
        up = chain.sector_settings(s, "tone", 2, 10)
        self.assertEqual((up["brightness"], up["contrast"]), (10, 1.8))
        self.assertEqual(chain.sector_settings(s, "tone", 6, 10)["brightness"], -10)
        self.assertAlmostEqual(chain.sector_settings(s, "tone", 0, 10)["contrast"], 2.0)
        self.assertAlmostEqual(chain.sector_settings(s, "tone", 4, 5)["contrast"], 1.7)
        both = chain.sector_settings(s, "tone", 1, 20)
        self.assertEqual((both["brightness"], round(both["contrast"], 6)), (20, 2.2))
        self.assertEqual(len(chain.TONE_SECTORS), 8)
        self.assertEqual([a for a, *_ in chain.TONE_SECTORS], list(range(0, 360, 45)))

    def test_contrast_stays_in_range(self):
        s = chain.clean({"contrast": 2.95})
        self.assertEqual(chain.sector_settings(s, "tone", 0, 20)["contrast"], 3.0)

    def test_label(self):
        self.assertEqual(chain.sector_label(chain.clean({}), "colour", 0, 5), "redder · C 5")


@unittest.skipIf(np is None, "numpy is not installed")
class Chain(unittest.TestCase):
    def test_default_settings_equal_positive(self):
        rng = np.random.default_rng(3)
        yy, xx = np.mgrid[0:120, 0:160]
        base = 8000 + 40000 * (0.5 + 0.5 * np.sin(xx / 17.0 + yy / 29.0))
        picture = (base[..., None] * np.array([1.0, 0.8, 0.6]) * rng.uniform(0.9, 1.1, (120, 160, 3))).astype(np.float32)
        low, high = positive.levels([picture])
        balance, exposure = positive.look([picture], low, high, 2.5, 0.18, True, None, True)
        d = positive.bend(positive.density(picture, low, high), balance)
        x = positive.linear(picture, low, high, 2.5, balance, exposure, 0.2)
        black, white = positive.ends(x)
        pivot = positive.middle(positive.finish(x, black, white, positive.SATURATION, 1.0))
        want = positive.finish(x, black, white, positive.SATURATION, positive.CONTRAST, pivot)
        got = chain.render(d, chain.clean(None), exposure, black, white, pivot)
        self.assertLess(float(np.abs(got - want).max()), 1e-4)

    def test_pack_takes_colour_out(self):
        d = np.full((2, 2, 3), 0.5, dtype=np.float32)
        plain = chain.render(d, chain.clean(None), 10.0, 0.0, 1.0, 0.4)
        cyan = chain.render(d, chain.clean({"cmy": [20, 0, 0]}), 10.0, 0.0, 1.0, 0.4)
        self.assertGreater(cyan[0, 0, 0], plain[0, 0, 0])  # more cyan filter -> redder, as in printing


if __name__ == "__main__":
    unittest.main()
