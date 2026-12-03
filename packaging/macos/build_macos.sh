#!/usr/bin/env bash
# Build, verify and package ATC Simulator for macOS on the machine's NATIVE architecture.
#
#   packaging/macos/build_macos.sh <arm64|x86_64> <output-directory>
#
# Produces <output-directory>/ATC-Simulator-macOS-ARM64.dmg (arm64) or ATC-Simulator-macOS-Intel.dmg (x86_64)
# plus a .sha256 file. The script refuses to run on a different architecture than the one requested: it never
# cross-builds, so an Intel DMG always comes from an Intel machine and an ARM64 DMG from Apple Silicon.
#
# Checks: architecture of every Mach-O file, Qt cocoa platform plugin, bundled data, ad-hoc code signature,
# packaged --self-test, a plain launch, and a --self-test run from the mounted DMG.
# The app is ad-hoc signed only (no Developer ID, not notarized): see docs/CI_CD.md for Gatekeeper steps.
# Prerequisites: python -m pip install -r requirements.txt -r packaging/macos/requirements-macos.txt
set -euo pipefail

ARCH="${1:?usage: build_macos.sh <arm64|x86_64> <output-directory>}"
OUT_DIR="${2:?usage: build_macos.sh <arm64|x86_64> <output-directory>}"
case "$ARCH" in
  arm64) LABEL="ARM64" ;;
  x86_64) LABEL="Intel" ;;
  *) echo "Unsupported architecture '$ARCH' (use arm64 or x86_64)." >&2; exit 2 ;;
esac

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PYTHON="${PYTHON:-python3}"
APP_NAME="ATC-Simulator"
APP="dist/$APP_NAME.app"
DMG_NAME="ATC-Simulator-macOS-$LABEL.dmg"
SELFTEST_TIMEOUT=300

fail() { echo "ERROR: $*" >&2; exit 1; }
# Run a command with a time limit (macOS has no GNU timeout; the alarm survives exec).
with_timeout() { local seconds="$1"; shift; perl -e 'alarm shift; exec @ARGV' "$seconds" "$@"; }

[[ "$(uname -s)" == "Darwin" ]] || fail "This script must run on macOS."
MACHINE="$(uname -m)"
[[ "$MACHINE" == "$ARCH" ]] || fail "Requested $ARCH but this machine is $MACHINE. Build each architecture natively."
PY_MACHINE="$("$PYTHON" -c 'import platform; print(platform.machine())')"
[[ "$PY_MACHINE" == "$ARCH" ]] || fail "Python runs as $PY_MACHINE, expected $ARCH (Rosetta or wrong interpreter?)."
echo "Building on macOS $(sw_vers -productVersion), $MACHINE, $("$PYTHON" --version)"
"$PYTHON" -c "import PySide6, PyInstaller, PIL, PySide6.QtMultimedia, PySide6.QtTextToSpeech; print('PySide6', PySide6.__version__, 'PyInstaller', PyInstaller.__version__)" \
  || fail "Missing build dependencies. Run: $PYTHON -m pip install -r requirements.txt -r packaging/macos/requirements-macos.txt"
VERSION="$("$PYTHON" tools/check_version.py)"

# 1. Package (same PyInstaller options as build_windows.ps1, minus the Windows-only version resource).
rm -rf build "dist/$APP_NAME" "$APP"
"$PYTHON" -m PyInstaller --noconfirm --clean --windowed --onedir \
  --name "$APP_NAME" \
  --icon "assets/atc-simulator.ico" \
  --osx-bundle-identifier "io.github.gervasio19.atcsimulator" \
  --target-arch "$ARCH" \
  --add-data "data:data" \
  main.py
[[ -d "$APP" ]] || fail "PyInstaller did not produce $APP"

# 2. Bundle metadata and traceability, then (re)apply the ad-hoc signature over the final contents.
PLIST="$APP/Contents/Info.plist"
plutil -replace CFBundleName -string "ATC Simulator" "$PLIST"
plutil -replace CFBundleDisplayName -string "ATC Simulator" "$PLIST"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$PLIST"
plutil -replace CFBundleVersion -string "$VERSION" "$PLIST"
plutil -replace NSHighResolutionCapable -bool true "$PLIST"
"$PYTHON" tools/write_build_info.py --platform "macOS $LABEL ($ARCH)" --json "$APP/Contents/Resources/build-info.json"
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict --verbose=1 "$APP"

# 3. Verify architecture: every Mach-O file must contain $ARCH.
MAIN_EXE="$APP/Contents/MacOS/$APP_NAME"
[[ -x "$MAIN_EXE" ]] || fail "Executable missing or not executable: $MAIN_EXE"
echo "Main executable: $(lipo -archs "$MAIN_EXE")"
lipo -archs "$MAIN_EXE" | tr ' ' '\n' | grep -qx "$ARCH" || fail "Main executable does not contain $ARCH."
MACHO_COUNT=0; MISSING=0
while IFS= read -r -d '' file; do
  if file -b "$file" | grep -q "Mach-O"; then
    MACHO_COUNT=$((MACHO_COUNT + 1))
    if ! lipo -archs "$file" 2>/dev/null | tr ' ' '\n' | grep -qx "$ARCH"; then
      echo "  missing $ARCH: $file ($(lipo -archs "$file" 2>/dev/null || echo unknown))"; MISSING=$((MISSING + 1))
    fi
  fi
done < <(find "$APP" -type f -print0)
echo "Mach-O files checked: $MACHO_COUNT, without $ARCH: $MISSING"
[[ "$MISSING" -eq 0 ]] || fail "$MISSING Mach-O files lack $ARCH; the bundle would not run natively."

# 4. Verify Qt plugins and resources.
for required in "libqcocoa.dylib" "aviation.sqlite3" "airports.json" "basemap.json.gz" "build-info.json"; do
  found="$(find "$APP" -name "$required" -print -quit)"
  [[ -n "$found" ]] || fail "Required file missing from bundle: $required"
  echo "  found ${found#"$APP"/}"
done
for plugin_dir in multimedia texttospeech; do
  [[ -n "$(find "$APP" -type d -path "*plugins/$plugin_dir" -print -quit)" ]] || fail "Qt plugin folder missing: $plugin_dir"
done

# 5. Smoke tests: packaged self-test, then a plain launch that must stay up.
run_self_test() {  # $1 = executable, $2 = label
  local home report
  home="$(mktemp -d)"; report="$home/self-test.json"
  ATC_SIMULATOR_HOME="$home" with_timeout "$SELFTEST_TIMEOUT" "$1" --self-test "$report" || true
  [[ -f "$report" ]] || fail "$2 self-test produced no report (crash or timeout)."
  "$PYTHON" - "$report" "$2" <<'EOF'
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
run_self_test "$MAIN_EXE" "Packaged app"

LAUNCH_HOME="$(mktemp -d)"
ATC_SIMULATOR_HOME="$LAUNCH_HOME" "$MAIN_EXE" & LAUNCH_PID=$!
sleep 8
if ! kill -0 "$LAUNCH_PID" 2>/dev/null; then wait "$LAUNCH_PID" || true; fail "Application exited during the 8-second launch check."; fi
kill "$LAUNCH_PID"; wait "$LAUNCH_PID" 2>/dev/null || true
rm -rf "$LAUNCH_HOME"
echo "Launch check: still running after 8 seconds."

# 6. DMG with the app and an Applications shortcut.
mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
STAGE="$(mktemp -d)"
ditto "$APP" "$STAGE/ATC Simulator.app"
ln -s /Applications "$STAGE/Applications"
rm -f "$OUT_DIR/$DMG_NAME"
for attempt in 1 2 3; do  # hdiutil occasionally reports "Resource busy" on CI machines
  if hdiutil create -volname "ATC Simulator" -srcfolder "$STAGE" -ov -format UDZO "$OUT_DIR/$DMG_NAME"; then break; fi
  [[ "$attempt" -lt 3 ]] || fail "hdiutil create failed three times."
  sleep 10
done
rm -rf "$STAGE"
hdiutil verify "$OUT_DIR/$DMG_NAME"

# 7. Run the self-test from the mounted, read-only DMG (what a user does before dragging to Applications).
MOUNT="$(mktemp -d)"
hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT" "$OUT_DIR/$DMG_NAME" >/dev/null
trap 'hdiutil detach "$MOUNT" -force >/dev/null 2>&1 || true' EXIT
[[ -x "$MOUNT/ATC Simulator.app/Contents/MacOS/$APP_NAME" ]] || fail "App missing from the DMG."
[[ -L "$MOUNT/Applications" ]] || fail "Applications shortcut missing from the DMG."
run_self_test "$MOUNT/ATC Simulator.app/Contents/MacOS/$APP_NAME" "DMG copy"
hdiutil detach "$MOUNT" >/dev/null; trap - EXIT

(cd "$OUT_DIR" && shasum -a 256 "$DMG_NAME" > "$DMG_NAME.sha256")
SIZE="$(stat -f %z "$OUT_DIR/$DMG_NAME")"
[[ "$SIZE" -gt 1000000 ]] || fail "DMG is suspiciously small ($SIZE bytes)."
echo "macOS $LABEL package: $OUT_DIR/$DMG_NAME ($SIZE bytes)"
cat "$OUT_DIR/$DMG_NAME.sha256"
