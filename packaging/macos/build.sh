#!/bin/zsh
# Builds "OptiScan 135.app" into local/appbuild/dist with PyInstaller.
# Needs a Python environment with numpy, Pillow, pyusb, pyinstaller and pywebview:
#   python3 -m venv local/appbuild/venv
#   local/appbuild/venv/bin/pip install numpy Pillow pyusb pyinstaller pywebview
# and libusb from Homebrew (its dylib is copied into the application).
set -e
cd "${0:A:h}/../.."
PY=${PYTHON:-local/appbuild/venv/bin/python}
LIBUSB=${LIBUSB:-$(brew --prefix libusb)/lib/libusb-1.0.dylib}
VERSION=$($PY -c "import optiscan; print(optiscan.__version__)")
$PY -m PyInstaller --noconfirm --clean --windowed \
  --name "OptiScan 135" \
  --icon "$PWD/packaging/macos/OptiScan.icns" \
  --osx-bundle-identifier com.nordiclab.optiscan135 \
  --paths "$PWD" --paths "$PWD/app" --paths "$PWD/tools" \
  --hidden-import merge --hidden-import backtest \
  --add-data "$PWD/app/static:static" \
  --add-binary "$LIBUSB:." \
  --collect-submodules optiscan \
  --exclude-module tkinter \
  --distpath local/appbuild/dist --workpath local/appbuild/work --specpath local/appbuild \
  packaging/macos/optiscan_app.py
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "local/appbuild/dist/OptiScan 135.app/Contents/Info.plist"
echo "built: local/appbuild/dist/OptiScan 135.app"
