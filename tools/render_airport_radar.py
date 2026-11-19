"""Capture radar screenshots of the real airport layer (review and the rendering report).

    python tools/render_airport_radar.py                 # all Tower-playable airports
    python tools/render_airport_radar.py EDDF --theme ocean --inferred

For each airport a Tower session is built (aircraft removed), its AirportSurface attached to a
RadarView exactly as the game does, and three views are captured: the whole airport, 2 NM over the
stands (taxiway names), and 1 NM over the densest stand area (stand and gate numbers). The 2 NM and
1 NM views are steps of the radar's real zoom ladder. Output: docs/reports/assets/airport-rendering/.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
os.environ.setdefault("ATC_SIMULATOR_HOME", str(ROOT / "build" / "render-home"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from atc.airportdata.schema import load_layout  # noqa: E402
from atc.config import SessionConfig, hubs  # noqa: E402
from atc.session import PositionSession  # noqa: E402
from atc.surface.surface import NM_M, load_surface  # noqa: E402
from atc.ui.radar import RadarView  # noqa: E402

OUT = ROOT / "docs" / "reports" / "assets" / "airport-rendering"


def playable() -> list[str]:
    return [hub["icao"] for hub in hubs()
            if (layout := load_layout(hub["icao"])) and layout["validation"]["tower_playable"]]


def make_radar(icao: str, theme: str = "dark", inferred: bool = False, size=(1200, 900)):
    session = PositionSession(SessionConfig(position="tower", airport=icao, seed=1))
    session.aircraft = []
    session.paused = True
    radar = RadarView(session, theme_name=theme, interactive=False)
    radar.resize(*size)
    radar.set_display({**radar.display, "highlight_inferred": inferred})
    surface = load_surface(icao, session.world.project)
    radar.set_surface(surface)
    return session, radar, surface


def densest_stand_point(surface, radius_nm: float = 0.25):
    stands = [s for s in surface.stands.values() if s.operational]
    best = max(stands, key=lambda s: sum(1 for o in stands if (o.x - s.x) ** 2 + (o.y - s.y) ** 2 <= radius_nm ** 2))
    return best.x, best.y


def views(radar, surface):
    extent = radar.airport_layer.extent
    w, h = radar.width(), radar.height()

    def fits(step):            # visible half-extent per axis at this range (RadarView.scale)
        scale = min(w, h) * 0.46 / step
        return w / 2 / scale >= extent.width() / 2 * 1.05 and h / 2 / scale >= extent.height() / 2 * 1.05
    fit = next((step for step in radar.ladder if fits(step)), radar.ladder[-1])
    stands = [s for s in surface.stands.values() if s.operational]
    cx = sum(s.x for s in stands) / len(stands)
    cy = sum(s.y for s in stands) / len(stands)
    return [("overview", (extent.center().x(), extent.center().y()), fit),
            ("2nm", (cx, cy), 2), ("1nm", densest_stand_point(surface), 1)]


def capture(radar, center, range_nm):
    radar.center = [center[0], center[1]]
    radar.target_range = range_nm
    radar.range_nm = float(range_nm)
    started = time.perf_counter()
    image = radar.grab().toImage()
    return image, (time.perf_counter() - started) * 1000


def save(image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".raw.png")
    image.save(str(tmp))
    try:
        from PIL import Image          # optional, dev only: shrink with an adaptive palette
        Image.open(tmp).convert("RGB").quantize(colors=128, method=Image.Quantize.MEDIANCUT,
                                                dither=Image.Dither.NONE).save(path, optimize=True)
        tmp.unlink()
    except ImportError:
        tmp.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("icao", nargs="*")
    parser.add_argument("--theme", default="dark")
    parser.add_argument("--inferred", action="store_true", help="highlight inferred elements")
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args()
    QApplication.instance() or QApplication([])
    for icao in (code.upper() for code in args.icao) if args.icao else playable():
        session, radar, surface = make_radar(icao, args.theme, args.inferred)
        for name, center, range_nm in views(radar, surface):
            image, ms = capture(radar, center, range_nm)
            suffix = f"-{args.theme}" if args.theme != "dark" else ""
            suffix += "-inferred" if args.inferred else ""
            path = Path(args.out) / f"{icao}-{name}{suffix}.png"
            save(image, path)
            metres = radar.scale() / NM_M
            print(f"{icao} {name}: range {range_nm} NM ({metres:.3f} px/m), first frame {ms:.0f} ms, "
                  f"static redraw {radar.airport_layer.last_render_ms:.0f} ms -> {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
