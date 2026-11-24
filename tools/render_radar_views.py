"""Render the radar at a scope and range to PNG files for visual review (offscreen, no window).

    python tools/render_radar_views.py OUT_DIR [--airport VVTS] [--position enroute] [--ranges 40,170,400,1000]
                                       [--minutes 20] [--seed 5] [--density high] [--theme dark]

The session runs for --minutes of simulated time first so traffic (including aircraft transferred out of
the position) is on the scope. Used for the manual validation scenarios in docs/RADAR_AND_AIRSPACE.md.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":       # the offscreen platform does not find system fonts by itself
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from atc.config import SessionConfig  # noqa: E402
from atc.session import PositionSession  # noqa: E402
from atc.ui.radar import RadarView  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--airport", default="VVTS")
    parser.add_argument("--position", default="enroute", choices=("tower", "approach", "enroute"))
    parser.add_argument("--ranges", default="")
    parser.add_argument("--minutes", type=int, default=20)
    parser.add_argument("--seed", type=int, default=5)
    parser.add_argument("--density", default="high")
    parser.add_argument("--theme", default="dark")
    parser.add_argument("--size", default="1280x860")
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    sim = PositionSession(SessionConfig(position=args.position, airport=args.airport, seed=args.seed,
                                        density=args.density))
    for _ in range(args.minutes * 60):
        sim.tick()
    width, height = (int(v) for v in args.size.split("x"))
    radar = RadarView(sim, theme_name=args.theme, interactive=False)
    radar.resize(width, height)
    radar.conflicts = sim.conflicts()
    ranges = [int(v) for v in args.ranges.split(",") if v] or radar.ladder
    args.out.mkdir(parents=True, exist_ok=True)
    shown = sum(1 for plane in sim.aircraft if sim.display_only(plane))
    print(f"{args.airport} {args.position}: {len(sim.aircraft)} aircraft ({shown} display-only); ladder {radar.ladder}")
    for range_nm in ranges:
        radar.set_range(range_nm)
        path = args.out / f"{args.airport}_{args.position}_{radar.target_range:04d}nm.png"
        radar.grab().save(str(path))
        print(" ", path.name, radar.band)
    app.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
