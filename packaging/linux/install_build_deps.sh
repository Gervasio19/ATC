#!/usr/bin/env bash
# System packages needed to BUILD and smoke-test the Linux packages on Ubuntu 22.04+ / Debian 12+.
# Run with sudo. Python packages come from requirements.txt.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  file curl xvfb xauth dpkg-dev \
  libegl1 libgl1 libopengl0 libfontconfig1 libfreetype6 libdbus-1-3 \
  libxkbcommon0 libxkbcommon-x11-0 libx11-xcb1 \
  libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 \
  libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 \
  libpulse0 libspeechd2 fonts-dejavu-core
