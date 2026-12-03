#!/usr/bin/env bash
# Build, verify and package ATC Simulator for Linux x86_64 (Debian/Ubuntu build host).
#
#   packaging/linux/build_linux.sh <output-directory>
#
# Produces in <output-directory>:
#   ATC-Simulator-Linux-x86_64.AppImage   portable, needs FUSE (or --appimage-extract-and-run) and the host
#                                         libraries listed in ATC-Simulator-Linux-x86_64.deps.txt
#   ATC-Simulator-Linux-x86_64.deb        installs to /opt/atc-simulator, command `atc-simulator`
#   *.sha256, ATC-Simulator-Linux-x86_64.deps.txt (dependency report)
#
# Prerequisites (Ubuntu): sudo packaging/linux/install_build_deps.sh
#                         python3 -m pip install -r requirements.txt
# Build on the OLDEST distribution you want to support: the result needs at least the build machine's glibc.
set -euo pipefail

OUT_DIR="${1:?usage: build_linux.sh <output-directory>}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PYTHON="${PYTHON:-python3}"
APP_NAME="ATC-Simulator"
DIST="dist/$APP_NAME"
BASE="ATC-Simulator-Linux-x86_64"
SELFTEST_TIMEOUT=300
# Pinned AppImage tooling (verified by SHA-256 before use).
APPIMAGETOOL_URL="https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage"
APPIMAGETOOL_SHA256="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
RUNTIME_URL="https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64"
RUNTIME_SHA256="2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"

fail() { echo "ERROR: $*" >&2; exit 1; }
[[ "$(uname -s)" == "Linux" ]] || fail "This script must run on Linux."
[[ "$(uname -m)" == "x86_64" ]] || fail "This script builds x86_64 only; this machine is $(uname -m)."
for tool in dpkg-deb dpkg ldd file xvfb-run curl sha256sum; do
  command -v "$tool" >/dev/null || fail "Missing tool '$tool'. Run: sudo packaging/linux/install_build_deps.sh"
done
"$PYTHON" -c "import PySide6, PyInstaller, PySide6.QtMultimedia, PySide6.QtTextToSpeech; print('PySide6', PySide6.__version__, 'PyInstaller', PyInstaller.__version__)" \
  || fail "PySide6/PyInstaller import failed (traceback above). A missing Python package: $PYTHON -m pip install -r requirements.txt; a missing .so library: sudo packaging/linux/install_build_deps.sh"
VERSION="$("$PYTHON" tools/check_version.py)"
echo "Building ATC Simulator $VERSION on $(. /etc/os-release && echo "$PRETTY_NAME"), $("$PYTHON" --version)"

# 1. Package with PyInstaller (same options as build_windows.ps1, minus Windows-only icon/version resource).
rm -rf build "$DIST"
"$PYTHON" -m PyInstaller --noconfirm --clean --windowed --onedir --name "$APP_NAME" --add-data "data:data" main.py
[[ -x "$DIST/$APP_NAME" ]] || fail "PyInstaller did not produce $DIST/$APP_NAME"
"$PYTHON" tools/write_build_info.py --platform "Linux x86_64" --json "$DIST/build-info.json"

# 2. Verify architecture, Qt plugins and resources.
EXE_TYPE="$(file -b "$DIST/$APP_NAME")"; echo "Executable: $EXE_TYPE"
[[ "$EXE_TYPE" == *"ELF 64-bit LSB"*"x86-64"* ]] || fail "Executable is not an x86-64 ELF."
for required in libqxcb.so aviation.sqlite3 airports.json basemap.json.gz build-info.json; do
  found="$(find "$DIST" -name "$required" -print -quit)"
  [[ -n "$found" ]] || fail "Required file missing from bundle: $required"
  echo "  found ${found#"$DIST"/}"
done
for plugin_dir in multimedia texttospeech xcbglintegrations; do
  [[ -n "$(find "$DIST" -type d -path "*plugins/$plugin_dir" -print -quit)" ]] || fail "Qt plugin folder missing: $plugin_dir"
done
mkdir -p "$OUT_DIR"; OUT_DIR="$(cd "$OUT_DIR" && pwd)"
"$PYTHON" packaging/linux/linux_deps.py "$DIST" --depends-out build/deb-depends.txt --report-out "$OUT_DIR/$BASE.deps.txt"
DEPENDS="$(cat build/deb-depends.txt)"

# 3. Smoke tests of the bundle on a real X server (Xvfb, xcb platform plugin).
run_self_test() {  # $1 = label, rest = command
  local label="$1"; shift
  local home; home="$(mktemp -d)"
  ATC_SIMULATOR_HOME="$home" xvfb-run -a timeout "$SELFTEST_TIMEOUT" "$@" --self-test "$home/self-test.json" || true
  [[ -f "$home/self-test.json" ]] || fail "$label self-test produced no report (crash or timeout)."
  "$PYTHON" - "$home/self-test.json" "$label" <<'EOF'
import json, sys
report = json.load(open(sys.argv[1], encoding="utf-8"))
print(f"{sys.argv[2]} self-test: ok={report.get('ok')} frozen={report.get('frozen')} version={report.get('version')} "
      f"sessions={report.get('sessions')} audio={report.get('audio')} tone_started={report.get('tone_playback_started')}")
if not report.get("ok"):
    print(report.get("error", "no error text"), file=sys.stderr)
    sys.exit(1)
EOF
  rm -rf "$home"
}
run_self_test "Bundle" "$DIST/$APP_NAME"
LAUNCH_HOME="$(mktemp -d)"
ATC_SIMULATOR_HOME="$LAUNCH_HOME" xvfb-run -a bash -c '"$1" & pid=$!; sleep 8; if kill -0 $pid 2>/dev/null; then kill $pid; wait $pid 2>/dev/null; exit 0; else wait $pid; exit 1; fi' _ "$DIST/$APP_NAME" \
  || fail "Application exited during the 8-second launch check."
rm -rf "$LAUNCH_HOME"
echo "Launch check: still running after 8 seconds."

# 4. Shared desktop integration: icon (from the Windows .ico) and .desktop entry.
ICON="build/atc-simulator.png"
QT_QPA_PLATFORM=offscreen "$PYTHON" - "assets/atc-simulator.ico" "$ICON" <<'EOF'
import sys
from PySide6.QtGui import QGuiApplication, QImageReader
app = QGuiApplication(sys.argv[:1])
reader = QImageReader(sys.argv[1])
best = None
for index in range(max(1, reader.imageCount())):
    reader.jumpToImage(index)
    image = reader.read()
    if not image.isNull() and (best is None or image.width() > best.width()):
        best = image
if best is None or not best.save(sys.argv[2], "PNG"):
    sys.exit("Could not convert the application icon.")
print(f"Icon: {best.width()}x{best.height()}")
EOF
DESKTOP="build/atc-simulator.desktop"
cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=ATC Simulator
Comment=Air traffic control game
Exec=atc-simulator
Icon=atc-simulator
Terminal=false
Categories=Game;Simulation;
EOF

# 5. AppImage.
APPDIR="build/AppDir"
rm -rf "$APPDIR"; mkdir -p "$APPDIR/usr/lib/atc-simulator" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -a "$DIST/." "$APPDIR/usr/lib/atc-simulator/"
cp "$DESKTOP" "$APPDIR/atc-simulator.desktop"; cp "$DESKTOP" "$APPDIR/usr/share/applications/"
cp "$ICON" "$APPDIR/atc-simulator.png"; cp "$ICON" "$APPDIR/usr/share/icons/hicolor/256x256/apps/"
cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/lib/atc-simulator/ATC-Simulator" "$@"
EOF
chmod 755 "$APPDIR/AppRun"
TOOLS="build/appimage-tools"; mkdir -p "$TOOLS"
fetch() {  # url, sha256, destination
  [[ -f "$3" ]] && echo "$2  $3" | sha256sum -c --status && return 0
  curl -fsSL --retry 3 -o "$3" "$1"
  echo "$2  $3" | sha256sum -c - || fail "Checksum mismatch for $1"
}
fetch "$APPIMAGETOOL_URL" "$APPIMAGETOOL_SHA256" "$TOOLS/appimagetool"
fetch "$RUNTIME_URL" "$RUNTIME_SHA256" "$TOOLS/runtime-x86_64"
chmod +x "$TOOLS/appimagetool"
rm -f "$OUT_DIR/$BASE.AppImage"
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$TOOLS/appimagetool" --no-appstream --runtime-file "$TOOLS/runtime-x86_64" \
  "$APPDIR" "$OUT_DIR/$BASE.AppImage"
[[ -x "$OUT_DIR/$BASE.AppImage" ]] || fail "AppImage missing or not executable."
APPIMAGE_TYPE="$(file -b "$OUT_DIR/$BASE.AppImage")"; echo "AppImage: $APPIMAGE_TYPE"
[[ "$APPIMAGE_TYPE" == *"ELF 64-bit"*"x86-64"* ]] || fail "AppImage is not an x86-64 executable."
# CI machines often lack FUSE, so the AppImage is tested in extract-and-run mode (same files, no mount).
export APPIMAGE_EXTRACT_AND_RUN=1
run_self_test "AppImage" "$OUT_DIR/$BASE.AppImage"
unset APPIMAGE_EXTRACT_AND_RUN

# 6. Debian package (/opt/atc-simulator, /usr/bin/atc-simulator launcher).
DEB_VERSION="$VERSION"
if [[ "${ATC_BUILD_TYPE:-Local}" == "Pre-release" && "${ATC_BUILD_TAG:-}" == *-* ]]; then
  DEB_VERSION="${VERSION}~${ATC_BUILD_TAG#*-}"   # v0.3.0-rc.1 -> 0.3.0~rc.1 (sorts before 0.3.0)
elif [[ "${ATC_BUILD_TYPE:-Local}" != "Stable Release" ]]; then
  SHORT="$(echo "${ATC_BUILD_COMMIT:-$(git -c safe.directory="$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)}" | cut -c1-7)"
  DEB_VERSION="${VERSION}~dev$(date -u +%Y%m%d)+g${SHORT}"
fi
PKG="build/deb-root"
rm -rf "$PKG"; umask 022
mkdir -p "$PKG/DEBIAN" "$PKG/opt/atc-simulator" "$PKG/usr/bin" "$PKG/usr/share/applications" \
         "$PKG/usr/share/icons/hicolor/256x256/apps" "$PKG/usr/share/doc/atc-simulator"
cp -a "$DIST/." "$PKG/opt/atc-simulator/"
cat > "$PKG/usr/bin/atc-simulator" <<'EOF'
#!/bin/sh
exec /opt/atc-simulator/ATC-Simulator "$@"
EOF
chmod 755 "$PKG/usr/bin/atc-simulator"
cp "$DESKTOP" "$PKG/usr/share/applications/"
cp "$ICON" "$PKG/usr/share/icons/hicolor/256x256/apps/"
cp LICENSE "$PKG/usr/share/doc/atc-simulator/copyright"
chmod -R u+rwX,go+rX,go-w "$PKG"
INSTALLED_SIZE="$(du -sk --exclude=DEBIAN "$PKG" | cut -f1)"
cat > "$PKG/DEBIAN/control" <<EOF
Package: atc-simulator
Version: $DEB_VERSION
Architecture: amd64
Maintainer: ATC Simulator <Gervasio19@users.noreply.github.com>
Installed-Size: $INSTALLED_SIZE
Depends: $DEPENDS
Recommends: fonts-dejavu-core, speech-dispatcher
Section: games
Priority: optional
Homepage: https://github.com/Gervasio19/ATC
Description: Air traffic control game (Tower, Approach/Departure, En-route)
 Work Tower, Approach/Departure or En-route at 15 world hubs. For
 entertainment and training only, not for real-world use.
EOF
rm -f "$OUT_DIR/$BASE.deb"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$OUT_DIR/$BASE.deb"
dpkg-deb --info "$OUT_DIR/$BASE.deb"
dpkg-deb --contents "$OUT_DIR/$BASE.deb" | grep -E "opt/atc-simulator/ATC-Simulator$|usr/bin/atc-simulator|build-info.json|aviation.sqlite3" \
  || fail "Debian package contents incomplete."

# 7. Checksums and sizes.
cd "$OUT_DIR"
for asset in "$BASE.AppImage" "$BASE.deb"; do
  size="$(stat -c %s "$asset")"; [[ "$size" -gt 1000000 ]] || fail "$asset is suspiciously small ($size bytes)."
  sha256sum "$asset" > "$asset.sha256"; echo "$asset: $size bytes, $(cut -d' ' -f1 "$asset.sha256")"
done
