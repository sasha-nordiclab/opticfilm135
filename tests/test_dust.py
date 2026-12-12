"""The dust marks of a frame: what is replaced under a mark, and the samples kept for teaching a finder."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import dust  # noqa: E402
import dustfind  # noqa: E402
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
        """What Marks asks of the editor's scan to say which frame its marks are of."""
        windows = [(0, 300, 0, 200)]
        mirror, dpi, width, labels = False, 3600, 5184, [1]

        def __init__(self, folder):
            self.dir = Path(folder)

        def settings(self, n):
            return {"rotation": 0}

        def look(self, s):
            return s

        def final_size(self, n, rotation):
            return (300, 200) if rotation % 180 == 0 else (200, 300)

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


class RepairPicture(unittest.TestCase):
    """dust.repair_picture: the one repair of the Dust page and of the export, here with a fill that is not the model."""

    MARKS = [{"kind": "dust", "r": 8, "points": [[202, 102]]}, {"kind": "dust", "r": 8, "points": [[412, 272]]},
             {"kind": "scratch", "r": 5, "points": [[4, 6], [9, 7]]}]

    def setUp(self):
        for name, value in (("SIDE", 128), ("INNER", 16)):  # small pieces, so that a small frame takes several
            p = mock.patch.object(dust, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.calls = []

    def frame(self):
        frame = (0.4 + 0.01 * np.random.default_rng(3).normal(size=(290, 426, 3))).astype(np.float32)
        frame[100:104, 200:204] = 0.95
        frame[270:274, 410:414] = 0.95
        frame[5:8, 5:8] = 0.95
        return frame

    def flat(self, tile, hidden):
        self.calls.append(int(hidden.sum()))
        return np.where(hidden[..., None], np.float32(0.4), tile)

    def test_only_the_mask_changes_and_the_specks_go(self):
        frame, seen = self.frame(), []
        before = frame.copy()
        mask = dust.repair_picture(frame, self.MARKS, self.flat, 1, lambda done, total: seen.append((done, total)))
        self.assertEqual(mask.shape, frame.shape[:2])
        self.assertTrue(np.array_equal(frame[~mask], before[~mask]))
        self.assertFalse(np.array_equal(frame[mask], before[mask]))
        for speck in (frame[100:104, 200:204], frame[270:274, 410:414], frame[5:8, 5:8]):
            self.assertLess(float(speck.max()), 0.5)
        self.assertGreater(len(self.calls), 1)  # more than one piece
        self.assertEqual(seen[-1], (int(mask.sum()), int(mask.sum())))
        self.assertEqual(sorted(seen), seen)

    def test_the_same_seed_gives_the_same_picture(self):
        a, b, c = self.frame(), self.frame(), self.frame()
        dust.repair_picture(a, self.MARKS, self.flat, 4)
        dust.repair_picture(b, self.MARKS, self.flat, 4)
        dust.repair_picture(c, self.MARKS, self.flat, 5)
        self.assertTrue(np.array_equal(a, b))
        self.assertFalse(np.array_equal(a, c))  # the grain put on top is drawn from the seed

    def test_a_progress_that_raises_ends_the_work(self):
        class Stop(Exception):
            pass

        def stop(done, total):
            raise Stop

        with self.assertRaises(Stop):
            dust.repair_picture(self.frame(), self.MARKS, self.flat, 1, stop)
        self.assertEqual(len(self.calls), 1)

    def test_a_frame_smaller_than_a_piece_is_not_repaired(self):
        with mock.patch.object(dust, "SIDE", 512), self.assertRaisesRegex(dust.NotRepaired, "smaller"):
            dust.repair_picture(self.frame(), self.MARKS, self.flat)
        self.assertEqual(self.calls, [])
        self.assertTrue(issubclass(dust.Misfit, dust.NotRepaired))

    def test_no_model_and_no_onnxruntime_say_so(self):
        with mock.patch.object(dust, "_lama", None), mock.patch.object(dust, "MODEL", Path("/nonexistent/lama.onnx")):
            with self.assertRaisesRegex(dust.NotRepaired, "no model"):
                dust.lama()
        with tempfile.TemporaryDirectory() as t, mock.patch.object(dust, "_lama", None), \
                mock.patch.object(dust, "MODEL", Path(t) / "lama.onnx"), mock.patch.dict(sys.modules, {"onnxruntime": None}):
            (Path(t) / "lama.onnx").write_bytes(b"")
            with self.assertRaisesRegex(dust.NotRepaired, "onnxruntime"):
                dust.lama()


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


class Finder(unittest.TestCase):
    def two_specks(self):
        picture = film(h=220, w=300)
        picture[148:153, 218:223] *= 0.6
        return picture

    def test_planes_have_the_shape_and_numbers_of_the_teaching(self):
        found = samples.collect(film(), np.zeros((200, 260), dtype=np.uint8), [], [])
        patches = np.full((2, 3, samples.PATCH, samples.PATCH), 40, dtype=np.int8)
        levels = np.array([[0.1, 0.2, 0.3], [0, 0, 0]], dtype=np.float16)
        x = dustfind.planes(patches, levels)
        self.assertEqual(x.shape, (2, 6, 32, 32))
        self.assertEqual(x.dtype, np.float32)
        self.assertAlmostEqual(float(x[0, 0, 5, 5]), 40 * 5 / samples.SCALE, places=5)
        self.assertAlmostEqual(float(x[0, 5, 9, 9]), 0.6, places=3)
        self.assertEqual(found["patches"].shape[1:], (3, 32, 32))

    def test_planes_are_those_of_dusttrain(self):
        try:
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("no torch")
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import dusttrain
        rng = np.random.default_rng(3)
        patches = rng.integers(-100, 100, size=(4, 3, 32, 32)).astype(np.int8)
        levels = rng.normal(size=(4, 3)).astype(np.float16)
        want = dusttrain.inputs({"patches": patches, "levels": levels}).numpy()
        np.testing.assert_allclose(dustfind.planes(patches, levels), want, rtol=1e-6, atol=1e-6)

    def test_find_gives_both_specks_once_with_a_size(self):
        seen = []

        def score(patches, levels):
            seen.append(len(patches))
            return patches[:, :, 13:19, 13:19].astype(np.float32).max(axis=(1, 2, 3)) / 10 - 1  # darker middles score higher
        found = dustfind.find(self.two_specks(), score=score)
        self.assertEqual(len(found), 2, found)
        self.assertEqual(sorted((round(f["x"], -1), round(f["y"], -1)) for f in found), [(120, 100), (220, 150)])
        for f in found:
            self.assertTrue(4 <= f["r"] <= 12)
            self.assertGreater(f["score"], 0)
        self.assertGreater(found[0]["score"], found[1]["score"])  # best first

    def test_near_places_keep_the_best_only(self):
        picture = film()
        picture[98:103, 118:123] *= 0.9
        picture[98:103, 124:127] *= 0.9  # a second dip 3 to 5 pixels from the first
        found = dustfind.find(picture, score=lambda p, l: np.full(len(p), 1.0))
        for a in found:
            for b in found:
                if a is not b:
                    self.assertGreaterEqual(max(abs(a["x"] - b["x"]), abs(a["y"] - b["y"])), 4)

    def test_no_model_says_so(self):
        with self.assertRaises(FileNotFoundError):
            dustfind.find(film(), model_path="/nonexistent/dust-finder.onnx")


class AutoMarks(unittest.TestCase):
    class Scan(MarksFile.Scan):
        pass

    def test_put_keeps_auto_and_score_only_for_auto(self):
        with tempfile.TemporaryDirectory() as t:
            marks = dust.Marks(self.Scan(t))
            marks.put(1, {"marks": [
                {"kind": "dust", "r": 5, "points": [[10, 10]], "auto": True, "score": 4.567},
                {"kind": "dust", "r": 5, "points": [[30, 10]], "score": 9}]})
            kept = marks.entry(1)["marks"]
            self.assertEqual(kept[0]["auto"], True)
            self.assertEqual(kept[0]["score"], 4.57)
            self.assertNotIn("auto", kept[1])
            self.assertNotIn("score", kept[1])
            # a new record says at once which frame its marks are of
            self.assertEqual({k: marks.entry(1)[k] for k in dust.GEOMETRY}, {"size": [300, 200], "mirror": False, "rotation": 0, "window": [0, 300, 0, 200]})

    def test_auto_marks_give_no_samples_and_keep_clear_places_away(self):
        picture = film()
        picture[40:44, 40:44] *= 0.7  # a speck under an auto mark, inside the checked area
        kinds = np.zeros((200, 260), dtype=np.uint8)
        auto = np.zeros((200, 260), dtype=bool)
        auto[36:48, 36:48] = True
        checked = [[20, 20, 80, 80]]
        without = samples.collect(picture, kinds, [], checked)
        with_auto = samples.collect(picture, kinds, [], checked, auto=auto)
        self.assertGreaterEqual(int((without["labels"] == samples.NOT_DUST).sum()), 1)
        self.assertEqual(len(with_auto["labels"]), 0)  # neither dust nor not dust
        self.assertEqual(int((with_auto["labels"] == samples.DUST).sum()), 0)

    def test_a_job_refuses_a_second_one(self):
        with tempfile.TemporaryDirectory() as t:
            marks = dust.Marks(self.Scan(t))
            marks.job["running"] = True
            self.assertFalse(marks.start("find", 1))


if __name__ == "__main__":
    unittest.main()
