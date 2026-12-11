"""The dust marks of a frame: what is replaced under a mark, and the samples kept for teaching a finder."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import dust  # noqa: E402
import samples  # noqa: E402


def film(h=200, w=260, seed=1):
    """A negative of even film with grain, and one speck that takes a third of the light in every colour."""
    rng = np.random.default_rng(seed)
    picture = (20000 * (1 + 0.02 * rng.normal(size=(h, w, 3)))).astype(np.float32)
    picture[98:103, 118:123] *= 0.67
    return picture


class Defects(unittest.TestCase):
    def test_only_what_stands_out_under_a_mark_is_replaced(self):
        positive = np.full((120, 120, 3), 0.3, dtype=np.float32)
        positive[58:62, 58:62] = 0.9
        mask = dust.defects(positive, [{"kind": "dust", "r": 12, "points": [[60, 60]]}])
        self.assertTrue(mask[59, 60])
        self.assertFalse(mask[60, 70])  # under the brush, but film like the film around
        self.assertLess(mask.sum(), 100)

    def test_a_mark_on_even_film_takes_the_whole_brush(self):
        positive = np.full((120, 120, 3), 0.3, dtype=np.float32)
        mask = dust.defects(positive, [{"kind": "dust", "r": 5, "points": [[60, 60]]}])
        self.assertTrue(mask[60, 60])


class MarksFile(unittest.TestCase):
    class Scan:
        windows = [None]

        def __init__(self, folder):
            self.dir = Path(folder)

    def test_no_folder_until_saved_and_damaged_file_kept(self):
        with tempfile.TemporaryDirectory() as t:
            marks = dust.Marks(self.Scan(t))
            self.assertFalse((Path(t) / "dust-marks").exists())
            marks.save()
            self.assertEqual(json.loads(marks.file.read_text()), {"frames": {}})
            marks.file.write_text("{broken")
            again = dust.Marks(self.Scan(t))
            self.assertEqual(again.data, {"frames": {}})
            self.assertEqual((marks.out / "marks.json.bak").read_text(), "{broken")


class Samples(unittest.TestCase):
    def collect(self, checked):
        kinds = np.zeros((200, 260), dtype=np.uint8)
        kinds[94:107, 114:127] = samples.DUST
        return samples.collect(film(), kinds, [{"kind": "dust", "r": 6, "points": [[120, 100]]}], checked)

    def test_a_marked_speck_is_a_sample_of_dust(self):
        found = self.collect([])
        self.assertEqual(found["patches"].shape[1:], (3, samples.PATCH, samples.PATCH))
        self.assertEqual(found["patches"].dtype, np.int8)
        self.assertGreaterEqual(int((found["labels"] == samples.DUST).sum()), 1)
        self.assertEqual(int((found["labels"] == samples.NOT_DUST).sum()), 0)  # nothing was checked: nothing is known to be clean
        middle = found["patches"][0][:, 12:20, 12:20].max(axis=(1, 2))
        self.assertTrue((middle > 0.1 * samples.SCALE).all())  # the speck, as density above the film around, in every colour

    def test_unmarked_places_count_only_inside_a_checked_area(self):
        picture = film()
        picture[40:44, 40:44] *= 0.7  # a second speck, left unmarked
        kinds = np.zeros((200, 260), dtype=np.uint8)
        kinds[94:107, 114:127] = samples.DUST
        marks = [{"kind": "dust", "r": 6, "points": [[120, 100]]}]
        self.assertEqual(int((samples.collect(picture, kinds, marks, [])["labels"] == samples.NOT_DUST).sum()), 0)
        self.assertGreaterEqual(int((samples.collect(picture, kinds, marks, [[20, 20, 80, 80]])["labels"] == samples.NOT_DUST).sum()), 1)

    def test_a_file_of_samples_says_nothing_of_the_scan(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "dust-samples"
            name = samples.name_of(folder, "20261209-102611", 1)
            self.assertNotIn("2026", name)
            self.assertEqual(name, samples.name_of(folder, "20261209-102611", 1))  # marking again replaces
            self.assertNotEqual(name, samples.name_of(folder, "20261209-102611", 2))
            samples.write(folder / name, self.collect([]), samples.meta("OpticFilm 135", 3600, 5184, False))
            kept, about = samples.read(folder / name)
            self.assertEqual(set(about), {"version", "patch", "scale", "scanner", "dpi", "width", "bw"})
            self.assertEqual(samples.counts(folder)["files"], 1)
            out = samples.export(folder, Path(d) / "export.npz")
            self.assertEqual(out["samples"], len(kept["labels"]))
            with np.load(Path(d) / "export.npz") as z:
                self.assertEqual(set(z.files), {"patches", "labels", "levels", "group", "meta"})
                self.assertNotIn("2026", str(z["meta"]))
                json.loads(str(z["meta"]))


if __name__ == "__main__":
    unittest.main()
