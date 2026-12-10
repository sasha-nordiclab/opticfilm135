"""The film editor as a Mac application: the server of app/server.py on a
free local port and a window of its own (pywebview) that shows it.

Built by packaging/macos/build.sh with PyInstaller. Nothing is sent to the
scanner until Connect is pressed in the window.

Scans are kept in ~/Pictures/OptiScan, or in the folder chosen in the
editor's settings (kept in ~/Library/Application Support/OptiScan 135/
settings.json); OPTISCAN_SCANS names another folder over both.
OPTISCAN_SELFTEST=<scan name> opens that scan (or the newest), runs the page's
shader check, prints its result and quits.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

BUNDLE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent.parent))
if not getattr(sys, "frozen", False):
    sys.path[:0] = [str(BUNDLE), str(BUNDLE / "app")]

import webview  # noqa: E402

import scanner  # noqa: E402  (app/scanner.py)
import server  # noqa: E402  (app/server.py)
from optiscan import moves, usbio  # noqa: E402

NAME = "OptiScan 135"


DEFAULT_SCANS = Path.home() / "Pictures" / "OptiScan"
SETTINGS = Path.home() / "Library" / "Application Support" / NAME / "settings.json"


def scans_folder() -> Path:
    """OPTISCAN_SCANS, else the folder chosen in the settings (if it can be made), else ~/Pictures/OptiScan."""
    chosen = None
    try:
        chosen = json.loads(SETTINGS.read_text()).get("scans")
    except (OSError, ValueError, AttributeError):
        pass
    for folder in (os.environ.get("OPTISCAN_SCANS"), chosen, DEFAULT_SCANS):
        if not folder:
            continue
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
            return Path(folder)
        except OSError:  # a disk that is not there now: the next one
            continue
    return DEFAULT_SCANS


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve() -> tuple[ThreadingHTTPServer, str]:
    """The editor's server on a thread; returns it and its address."""
    if getattr(sys, "frozen", False):
        server.STATIC = (BUNDLE / "static").resolve()  # resolved: the server compares resolved paths, and the bundle links this folder
        bundled = BUNDLE / "libusb-1.0.dylib"
        if bundled.is_file():  # the copy inside the application first
            usbio._LIBUSB_CANDIDATES = (str(bundled), *usbio._LIBUSB_CANDIDATES)
    scans = scans_folder()
    server.SCANS = scanner.SCANS = scans
    server.SETTINGS_FILE, server.DEFAULT_SCANS = SETTINGS, DEFAULT_SCANS
    moves.select = moves.DEFAULT  # fast holder moves in eighth steps, as the commands make them
    server.Handler.station = scanner.Station(scans=scans)
    httpd = ThreadingHTTPServer(("127.0.0.1", free_port()), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/"


def selftest(window) -> None:
    """Opens the newest scan, runs the page's own check and quits."""
    import time
    import urllib.request

    base = window.get_current_url().split("?")[0]
    names = json.loads(urllib.request.urlopen(base + "api/scans").read())
    result = {"error": "no scan to check with"}
    wanted = os.environ["OPTISCAN_SELFTEST"]
    name = wanted if any(n["name"] == wanted for n in names) else (names[0]["name"] if names else None)
    if name:
        body = json.dumps({"name": name}).encode()
        urllib.request.urlopen(urllib.request.Request(base + "api/open", data=body, method="POST")).read()
        window.load_url(base)
        ready = "typeof window.selfCheck === 'function' && !!(window.debug && window.debug.state.scan && window.debug.geom)"
        time.sleep(5)  # the page is being replaced: asking it earlier reaches the old one
        for _ in range(120):
            time.sleep(1)
            if window.evaluate_js(ready):
                break
        window.evaluate_js("document.querySelector('#tabs [data-tab=edit]').click()")  # the check draws in the Edit tab's canvas
        time.sleep(3)
        window.evaluate_js("window.__check = null; window.selfCheck().then(r => { window.__check = "
                           "{points: r.points, worst: r.worst, off: r.off_by_more_than_1, space: window.debug.space}; })"
                           ".catch(e => { window.__check = {error: String(e)}; });")
        for _ in range(120):
            time.sleep(1)
            result = window.evaluate_js("window.__check")
            if result:
                break
    print("SELFTEST " + json.dumps(result), flush=True)
    window.destroy()


def main() -> int:
    httpd, url = serve()
    window = webview.create_window(NAME, url, width=1500, height=950, min_size=(1100, 700), confirm_close=False)
    storage = Path.home() / "Library" / "Application Support" / "OptiScan"
    storage.mkdir(parents=True, exist_ok=True)
    if os.environ.get("OPTISCAN_SELFTEST"):
        webview.start(selftest, window, private_mode=False, storage_path=str(storage))
    else:
        webview.start(private_mode=False, storage_path=str(storage))
    httpd.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
