#!/bin/sh
# Builds Compass.app, then dist/Compass-<version>-macos-<arm64|x64>.dmg and its .sha256, on a Mac of that kind
# (PyInstaller cannot cross-build). The version comes from VERSION in app/__init__.py.
#
#   python3 -m pip install pyinstaller==6.22.3
#   sh packaging/build-mac.sh                      # PYTHON=/path/to/python sh packaging/build-mac.sh
set -eu

fail() { echo "build-mac.sh: $*" >&2; exit 1; }

cd "$(dirname "$0")/.."
PYTHON=${PYTHON:-python3}

[ "$(uname -s)" = Darwin ] || fail "this needs macOS."
case "$(uname -m)" in
    arm64) ARCH=arm64 ;;
    x86_64) ARCH=x64 ;;
    *) fail "unknown processor $(uname -m)." ;;
esac
VERSION=$(sed -n 's/^VERSION *= *"\([^"]*\)".*/\1/p' app/__init__.py)
[ -n "$VERSION" ] || fail "could not read VERSION from app/__init__.py."
"$PYTHON" -m PyInstaller --version >/dev/null || fail "PyInstaller is not installed for $PYTHON."
echo "Building Compass $VERSION for $ARCH"

# The icon: sizes from the 512 px logo, packed by macOS' own tools.
ICONSET=build/Compass.iconset
rm -rf "$ICONSET" dist/Compass dist/Compass.app
mkdir -p "$ICONSET" dist
for size in 16 32 128 256; do
    double=$((size * 2))
    sips -z "$size" "$size" web/img/logo-512.png --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
    sips -z "$double" "$double" web/img/logo-512.png --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
done
cp web/img/logo-512.png "$ICONSET/icon_512x512.png"
iconutil -c icns "$ICONSET" -o build/Compass.icns

# PyInstaller signs the bundle ad hoc (no developer account); a signing problem must stop the build.
PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR=1 "$PYTHON" -m PyInstaller --noconfirm --clean \
    --distpath dist --workpath build packaging/compass-mac.spec

APP=dist/Compass.app
for name in Compass CompassServer; do
    [ -x "$APP/Contents/MacOS/$name" ] || fail "$APP/Contents/MacOS/$name was not produced."
done
plutil -lint "$APP/Contents/Info.plist"
[ "$(plutil -extract CFBundleExecutable raw "$APP/Contents/Info.plist")" = Compass ] \
    || fail "the launcher is not the app's main program."
codesign --verify --deep --strict "$APP"

DMG="Compass-$VERSION-macos-$ARCH.dmg"
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
ditto "$APP" "$STAGE/Compass.app"                  # keeps the symlinks and the signature
ln -s /Applications "$STAGE/Applications"
tries=1
until hdiutil create -volname Compass -srcfolder "$STAGE" -format UDZO -ov "dist/$DMG"; do
    [ "$tries" -lt 3 ] || fail "hdiutil could not make the disk image."
    tries=$((tries + 1))                           # hdiutil sometimes says "Resource busy" on a runner
    sleep 5
done
(cd dist && shasum -a 256 -b "$DMG" > "$DMG.sha256")
echo "Done: dist/$DMG"
cat "dist/$DMG.sha256"
