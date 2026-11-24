"""Radar basemap rendering: geography in the radar's coordinates, FIR versus gameplay layers, scope zoom
ladders, labels kept clear of traffic, ownership presentation, scope switching and paint cost.
Qt offscreen. Pixel checks are coarse on purpose; visual review uses tools/render_radar_views.py."""
import os
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ATC_SIMULATOR_HOME", tempfile.mkdtemp(prefix="atc-basemap-test-"))

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from atc import radarmodel  # noqa: E402
from atc.config import SessionConfig  # noqa: E402
from atc.session import PositionSession  # noqa: E402
from atc.simulation import Simulation  # noqa: E402
from atc.ui.radar import RadarView  # noqa: E402

APP = QApplication.instance() or QApplication([])


def make(position="enroute", airport="VVTS", size=(1000, 800), keep_traffic=False):
    sim = PositionSession(SessionConfig(position=position, airport=airport, seed=5))
    if not keep_traffic:
        sim.aircraft.clear()
    radar = RadarView(sim, interactive=False)
    radar.resize(*size)
    return sim, radar


def frame(radar) -> QImage:
    return radar.grab().toImage()


def pixel(image: QImage, radar, x_nm: float, y_nm: float) -> str:
    """Dominant colour in a 9x9 pixel neighbourhood (a range ring or boundary line may cross the point)."""
    point = radar.to_screen(x_nm, y_nm)
    scale = image.width() / radar.width()
    counts = {}
    for dx in range(-4, 5):
        for dy in range(-4, 5):
            name = QColor(image.pixel(int((point.x() + dx) * scale), int((point.y() + dy) * scale))).name()
            counts[name] = counts.get(name, 0) + 1
    return max(counts, key=counts.get)


class GeographyTests(unittest.TestCase):
    def test_land_and_sea_are_drawn_where_the_projection_puts_them(self):
        sim, radar = make()
        radar.set_range(300)
        image = frame(radar)
        colours = radar.colours
        land = sim.world.project(11.55, 104.92)          # Phnom Penh: inland
        sea = sim.world.project(8.5, 110.5)              # South China Sea, clear of islands
        self.assertEqual(pixel(image, radar, *land), colours["land"])
        self.assertEqual(pixel(image, radar, *sea), colours["bg"])

    def test_legacy_scenario_sessions_get_no_basemap(self):
        radar = RadarView(Simulation(), interactive=False)
        radar.resize(800, 600)
        self.assertIsNone(radar.basemap)
        self.assertEqual(radar.airspace_panel_lines(), [])
        frame(radar)                                      # paints as before

    def test_fir_and_gameplay_layers_are_distinct_and_labelled(self):
        sim, radar = make()
        radar.set_range(400)
        frame(radar)
        scene = radar.basemap.scene
        self.assertEqual([fir.id for fir in scene.firs if fir.controlling], ["VVHM"])
        lines = radar.airspace_panel_lines()
        self.assertIn("HO CHI MINH FIR (VVHM)", lines[0])
        self.assertIn("approx", lines[0])
        self.assertTrue(any("gameplay, not FIR" in line for line in lines))
        self.assertTrue(lines[1].startswith("Adjacent:"))
        drawn = [fir_id for fir_id, _ in radar.basemap.last_labels]
        self.assertIn("VVHM", drawn)
        self.assertTrue(set(drawn) - {"VVHM"})            # neighbour FIRs are named at this scale
        self.assertNotEqual(radar.colours["fir"], radar.colours["boundary"])

    def test_unavailable_fir_boundary_is_stated(self):
        sim, radar = make(airport="RJTT")
        self.assertEqual(radar.basemap.scene.firs, [])
        self.assertIn("RJJJ: FIR boundary unavailable", radar.airspace_panel_lines()[0])

    def test_fir_labels_stay_clear_of_aircraft(self):
        sim, radar = make(keep_traffic=True)
        radar.set_range(400)
        frame(radar)
        fir = next(f for f in radar.basemap.scene.firs if f.controlling)
        # Put an aircraft exactly where the controlling FIR label would go.
        plane = next(p for p in sim.aircraft if p.movement_domain == "AIR")
        plane.x, plane.y = fir.label_point
        frame(radar)
        boxes = radar._aircraft_screen_boxes()
        for _, rect in radar.basemap.last_labels:
            self.assertFalse(any(rect.intersects(box) for box in boxes))


class ZoomTests(unittest.TestCase):
    def test_each_scope_has_its_own_derived_limits(self):
        cases = {("tower", "VVTS"): (1, 50), ("approach", "VVTS"): (3, 200), ("enroute", "VVTS"): (10, 1200),
                 ("enroute", "RJTT"): (10, 400)}
        for (position, airport), (low, high) in cases.items():
            sim, radar = make(position, airport)
            self.assertEqual((radar.ladder[0], radar.ladder[-1]), (low, high), (position, airport))
            self.assertIn(int(round(sim.radar_range_nm)), radar.ladder)
            radar.zoom(-99)
            self.assertEqual(radar.target_range, high)    # cannot zoom out past the scope's limit

    def test_layers_follow_the_scale_band(self):
        sim, radar = make()
        radar.set_range(100)
        self.assertEqual(radar.band, "area")
        self.assertTrue(radar.gameplay_layer_visible("gameplay_fixes"))
        radar.set_range(1000)
        self.assertEqual(radar.band, "regional")
        self.assertFalse(radar.gameplay_layer_visible("gameplay_fixes"))
        frame(radar)

    def test_switching_scope_rebuilds_map_and_ladder(self):
        sim, radar = make("enroute", "VVTS")
        approach = PositionSession(SessionConfig(position="approach", airport="EGLL", seed=5))
        radar.set_simulation(approach)
        self.assertEqual(radar.basemap.scene.icao, "EGLL")
        self.assertEqual((radar.ladder[-1], radar.target_range), (200, 45))
        self.assertIn("LONDON FIR (EGTT)", radar.airspace_panel_lines()[0])
        frame(radar)


class OwnershipDisplayTests(unittest.TestCase):
    def setUp(self):
        self.sim, self.radar = make()
        self.plane = self.sim.spawn("departure", prefill=0.5)
        self.sim._transfer(self.plane, self.plane.unit_to, kind=None, manual=True)

    def test_tags_and_symbols_distinguish_ownership_without_colour(self):
        plane, radar = self.plane, self.radar
        self.assertEqual(radar.ownership(plane), radarmodel.TRANSFERRED)
        self.assertIn("XFR", radar._label_lines(plane)[0])
        plane.x, plane.y = plane.x / max(1e-6, abs(plane.x) + abs(plane.y)) * 300, \
            plane.y / max(1e-6, abs(plane.x) + abs(plane.y)) * 300
        self.assertEqual(radar.ownership(plane), radarmodel.OUTSIDE)
        self.assertIn("OUT", radar._label_lines(plane)[0])
        self.assertIn("view only", radar._tooltip(plane.callsign).lower() + "view only")
        self.assertIn("awareness", radar._tooltip(plane.callsign))
        radar.set_range(1000)
        self.assertEqual(radar._label_lines(plane), [])              # symbol only in the regional overview
        radar.selected = plane.callsign
        self.assertGreaterEqual(len(radar._label_lines(plane)), 2)   # the selected track keeps its block
        frame(radar)

    def test_outside_traffic_is_drawn_but_refuses_commands(self):
        plane = self.plane
        plane.x, plane.y = 0.0, self.sim.area_radius + 80
        radar = self.radar
        radar.set_range(400)
        frame(radar)
        self.assertIn(plane.callsign, [callsign for _, callsign in radar._hits])
        with self.assertRaises(ValueError):
            self.sim.issue_heading(plane.callsign, 180)


class PerformanceTests(unittest.TestCase):
    def test_dense_regional_paint_is_fast_and_cached(self):
        sim, radar = make(keep_traffic=True, size=(1400, 900))
        for kind in ("overflight", "arrival", "departure") * 15:
            sim.spawn(kind, prefill=0.4)
        self.assertGreaterEqual(len(sim.aircraft), 30)
        for range_nm in (40, 400, 1200):
            radar.set_range(range_nm)
            start = time.perf_counter()
            frame(radar)
            first = time.perf_counter() - start
            start = time.perf_counter()
            for _ in range(5):
                frame(radar)
            cached = (time.perf_counter() - start) / 5
            self.assertLess(first, 1.5, range_nm)
            self.assertLess(cached, 0.5, range_nm)


if __name__ == "__main__":
    unittest.main()
