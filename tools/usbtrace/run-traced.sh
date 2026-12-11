#!/bin/sh
# Start the re-signed copy of QuickScan Plus with usbtrace loaded.
# usage: tools/usbtrace/run-traced.sh [label]
# Log: local/captures/usb-<time>-<label>.log (+ .bulk). Quit the app with Cmd+Q to finish.
set -e
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LIB="$ROOT/local/build/libusbtrace.dylib"
APP="$ROOT/local/vendor-copy/OpticFilm135/QuickScan Plus.app/Contents/MacOS/QuickScan Plus"
[ -f "$LIB" ] || { echo "build the tracer first (see tools/usbtrace/README.md)" >&2; exit 1; }
[ -x "$APP" ] || { echo "make the app copy first (see tools/usbtrace/README.md)" >&2; exit 1; }
if ps -axo comm= | grep -q "QuickScan Plus"; then
    echo "QuickScan Plus is already running; quit it first" >&2
    exit 1
fi
mkdir -p "$ROOT/local/captures"
OUT="$ROOT/local/captures/usb-$(date +%Y%m%d-%H%M%S)-${1:-scan}.log"
echo "$OUT"
DYLD_INSERT_LIBRARIES="$LIB" OPTISCAN_TRACE="$OUT" exec "$APP"
