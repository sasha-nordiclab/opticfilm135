import contextlib
import io
import unittest
from unittest import mock

from optiscan import __main__ as cli
from optiscan import __version__, usbio


class VersionTests(unittest.TestCase):
    def test_version_option(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            cli.main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), "optiscan " + __version__)


class FindBackendTests(unittest.TestCase):
    def run_find(self, bundled, results):
        """results: backends returned by successive get_backend calls."""
        get = mock.Mock(side_effect=results)
        pkg = mock.Mock(find_library=mock.Mock()) if bundled else None
        with mock.patch.object(usbio, "libusb_package", pkg), \
                mock.patch.object(usbio.usb.backend.libusb1, "get_backend", get):
            try:
                return usbio.find_backend(), get
            except usbio.LibusbNotFound as e:
                return e, get

    def test_bundled_first(self):
        got, get = self.run_find(True, ["B"])
        self.assertEqual(got, "B")
        self.assertTrue(callable(get.call_args.kwargs["find_library"]))
        self.assertEqual(get.call_count, 1)

    def test_default_lookup_without_bundle(self):
        got, get = self.run_find(False, ["D"])
        self.assertEqual(got, "D")
        self.assertEqual(get.call_args.kwargs, {})

    def test_bundle_without_backend_falls_back(self):
        got, get = self.run_find(True, [None, "D"])
        self.assertEqual(got, "D")

    def test_homebrew_candidates(self):
        got, get = self.run_find(False, [None, None, "H"])
        self.assertEqual(got, "H")
        self.assertEqual(get.call_args.kwargs["find_library"]("usb-1.0"), usbio._LIBUSB_CANDIDATES[1])

    def test_nothing_found(self):
        got, _ = self.run_find(False, [None] * 4)
        self.assertIsInstance(got, usbio.LibusbNotFound)
        self.assertIn("brew install libusb", str(got))


if __name__ == "__main__":
    unittest.main()
