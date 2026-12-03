#!/usr/bin/env bash
# Install the .deb in CLEAN distribution containers (apt resolves its Depends from scratch), run the
# packaged self-test under Xvfb, then remove the package. Also runs the AppImage on the same clean systems
# after installing only the libraries the .deb declares.
#
#   packaging/linux/test_packages_in_containers.sh <directory-with-packages> [image ...]
#
# Default images: ubuntu:22.04 ubuntu:24.04 debian:12. Requires Docker.
set -euo pipefail
PKG_DIR="$(cd "${1:?usage: test_packages_in_containers.sh <package-dir> [image ...]}" && pwd)"
shift
IMAGES=("$@"); [[ ${#IMAGES[@]} -gt 0 ]] || IMAGES=(ubuntu:22.04 ubuntu:24.04 debian:12)
BASE="ATC-Simulator-Linux-x86_64"
[[ -f "$PKG_DIR/$BASE.deb" ]] || { echo "Missing $PKG_DIR/$BASE.deb" >&2; exit 1; }
[[ -f "$PKG_DIR/$BASE.AppImage" ]] || { echo "Missing $PKG_DIR/$BASE.AppImage" >&2; exit 1; }

FAILED=()
for image in "${IMAGES[@]}"; do
  echo "::group::Package test on $image"
  if docker run --rm -v "$PKG_DIR:/pkg:ro" "$image" bash -euo pipefail -c '
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y -qq /pkg/'"$BASE"'.deb xvfb xauth >/dev/null
      echo "Installed: $(dpkg-query -W -f="\${Package} \${Version}" atc-simulator)"
      test -x /usr/bin/atc-simulator
      test -f /opt/atc-simulator/build-info.json && cat /opt/atc-simulator/build-info.json
      check() {  # label, command...
        local label="$1"; shift
        rm -rf /tmp/home; mkdir -p /tmp/home
        ATC_SIMULATOR_HOME=/tmp/home xvfb-run -a timeout 300 "$@" --self-test /tmp/home/report.json || true
        test -f /tmp/home/report.json || { echo "$label: no self-test report"; return 1; }
        # Top-level "ok" only: the report is written with indent=2, so top-level keys have exactly two spaces;
        # nested results such as runway_panel.ok are indented further and must not count.
        grep -qE "^  \"ok\": true,?\$" /tmp/home/report.json || { echo "$label: self-test failed"; cat /tmp/home/report.json; return 1; }
        echo "$label self-test: ok"
      }
      check ".deb" atc-simulator
      APPIMAGE_EXTRACT_AND_RUN=1 check "AppImage" /pkg/'"$BASE"'.AppImage
      apt-get remove -y -qq atc-simulator >/dev/null
      test ! -e /opt/atc-simulator/ATC-Simulator || { echo "files left after removal"; exit 1; }
      echo "Removal: ok"
    '; then
    echo "PASS: $image"
  else
    echo "::error::Linux package test failed on $image"
    FAILED+=("$image")
  fi
  echo "::endgroup::"
done
if [[ ${#FAILED[@]} -gt 0 ]]; then echo "Failed on: ${FAILED[*]}" >&2; exit 1; fi
echo "Linux packages passed on: ${IMAGES[*]}"
