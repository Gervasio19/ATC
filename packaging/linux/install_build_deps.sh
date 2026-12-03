#!/usr/bin/env bash
# System packages needed to BUILD and smoke-test the Linux packages on Ubuntu 22.04+ / Debian 12+.
# Run with sudo. Python packages come from requirements.txt.
#
# The runtime libraries below are every library outside the PySide6 wheels that the Qt modules and plugins used
# by ATC Simulator link to (QtCore/Gui/Widgets/Multimedia/TextToSpeech/Network/DBus, xcb platform plugin, FFmpeg
# multimedia backend, speech-dispatcher TTS plugin); checked against PySide6 6.12.1. PyInstaller needs them
# present to collect and verify the bundle. The .deb's own Depends are derived from the built bundle
# (linux_deps.py), not from this list.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  file curl xvfb xauth dpkg-dev \
  libegl1 libgl1 libopengl0 libfontconfig1 libfreetype6 libdbus-1-3 libglib2.0-0 zlib1g libzstd1 \
  libbrotli1 libbz2-1.0 libgssapi-krb5-2 libdrm2 libva2 libva-drm2 libpulse0 libspeechd2 \
  libx11-6 libx11-xcb1 libxext6 libxrandr2 libxkbcommon0 libxkbcommon-x11-0 \
  libxcb1 libxcb-cursor0 libxcb-glx0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 \
  libxcb-render0 libxcb-render-util0 libxcb-shape0 libxcb-shm0 libxcb-sync1 libxcb-util1 libxcb-xfixes0 \
  libxcb-xinerama0 libxcb-xkb1 \
  fonts-dejavu-core
