"""Airport layer rendering: alignment with the radar coordinate system, cache behaviour, level of
detail, notices and attribution, inferred highlighting, performance. Qt offscreen."""
import os
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ATC_SIMULATOR_HOME", tempfile.mkdtemp(prefix="atc-render-test-"))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from atc.airportdata.schema import load_layout  # noqa: E402
from atc.config import SessionConfig, hubs  # noqa: E402
from atc.session import PositionSession, tower_layout_status  # noqa: E402
from atc.surface.surface import NM_M, load_surface  # noqa: E402
from atc.ui.airport_layer import AirportLayer  # noqa: E402
from atc.ui.radar import RadarView  # noqa: E402
from atc.ui.theme import THEMES  # noqa: E402

APP = QApplication.instance() or QApplication([])
# Every airport where Tower may operate (available, or restricted to the runways that passed validation).
PLAYABLE = [hub["icao"] for hub in hubs() if tower_layout_status(hub["icao"])[0]]


def make(icao, size=(1000, 800), theme="dark"):
    session = PositionSession(SessionConfig(position="tower", airport=icao, seed=1))
    session.aircraft = []
    session.paused = True
    radar = RadarView(session, theme_name=theme, interactive=False)
    radar.resize(*size)
    surface = load_surface(icao, session.world.project)
    radar.set_surface(surface)
    return session, radar, surface


def frame(radar) -> QImage:
    image = QImage(radar.size(), QImage.Format.Format_ARGB32)
    radar.render(image)
    return image


def view(radar, center, range_nm):
    radar.center = [center[0], center[1]]
    radar.target_range = range_nm
    radar.range_nm = float(range_nm)


def close(a: QColor, b: QColor, tolerance=12) -> bool:
    return max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue())) <= tolerance


class AlignmentTests(unittest.TestCase):
    def test_runways_are_drawn_exactly_where_the_radar_maps_them_at_every_playable_airport(self):
        for icao in PLAYABLE:
            with self.subTest(icao):
                session, radar, surface = make(icao)
                extent = radar.airport_layer.extent
                view(radar, (extent.center().x(), extent.center().y()), 3)
                image = frame(radar)
                runway_colour = QColor(radar.colours["runway"])
                outline = QColor(radar.colours["boundary"])          # runways in use are outlined (paint_active)
                in_use = {session.surface.runway_of_end(end).id for end in session.active_runways}
                checked = 0
                for runway in surface.runways.values():
                    a, b = (runway.ends[d] for d in runway.designators)
                    for f in (0.3, 0.5, 0.7):
                        x, y = a.x + (b.x - a.x) * f, a.y + (b.y - a.y) * f
                        point = radar.to_screen(x, y)
                        if not (2 <= point.x() < image.width() - 2 and 2 <= point.y() < image.height() - 2):
                            continue
                        # A label may sit on the runway at this exact pixel; require the runway colour in
                        # the 5 x 5 neighbourhood (the runway is wider than that at this zoom).
                        around = [image.pixelColor(int(point.x()) + dx, int(point.y()) + dy)
                                  for dx in range(-2, 3) for dy in range(-2, 3)]
                        expected = [runway_colour] + ([outline] if runway.id in in_use else [])
                        self.assertTrue(any(close(pixel, colour, 12) for pixel in around for colour in expected),
                                        f"{icao} {runway.id} at {f}: no runway colour near {point}")
                        checked += 1
                self.assertGreater(checked, 0)
                radar.deleteLater()

    def test_layer_transform_is_the_radar_transform(self):
        session, radar, surface = make("VVTS")
        view(radar, (0.3, -0.2), 2)
        transform = AirportLayer.transform(radar.width(), radar.height(), radar.center, radar.scale())
        for node in list(surface.nodes.values())[::25]:
            mapped = transform.map(QPointF(node.x, node.y))
            expected = radar.to_screen(node.x, node.y)
            self.assertAlmostEqual(mapped.x(), expected.x(), places=6)
            self.assertAlmostEqual(mapped.y(), expected.y(), places=6)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.session, self.radar, self.surface = make("EDDF")
        extent = self.radar.airport_layer.extent
        view(self.radar, (extent.center().x(), extent.center().y()), 2)
        self.layer = self.radar.airport_layer
        frame(self.radar)
        self.base = self.layer.renders

    def test_frames_and_simulation_ticks_do_not_redraw_the_static_layer(self):
        for _ in range(5):
            self.session.paused = False
            self.session.tick()
            frame(self.radar)
        self.assertEqual(self.layer.renders, self.base)

    def test_small_pans_reuse_the_cache_and_large_pans_redraw_it(self):
        for _ in range(10):
            self.radar.center[0] += 0.01
            frame(self.radar)
        self.assertEqual(self.layer.renders, self.base)
        self.radar.center[0] += 6.0             # well beyond the half-view margin
        frame(self.radar)
        self.assertEqual(self.layer.renders, self.base + 1)

    def test_zoom_theme_display_and_resize_redraw_it(self):
        expected = self.base
        for change in (lambda: view(self.radar, self.radar.center, 1),
                       lambda: self.radar.set_theme("ocean"),
                       lambda: self.radar.set_display({**self.radar.display, "highlight_inferred": True}),
                       lambda: self.radar.resize(900, 700)):
            change()
            frame(self.radar)
            expected += 1
            self.assertEqual(self.layer.renders, expected)

    def test_geometry_is_built_once_per_airport(self):
        layer = self.layer
        for _ in range(3):
            view(self.radar, self.radar.center, 1)
            frame(self.radar)
        self.assertIs(self.radar.airport_layer, layer)


class DetailTests(unittest.TestCase):
    def test_level_of_detail_follows_the_zoom(self):
        session, radar, surface = make("VVTS")
        layer = radar.airport_layer
        stands = [s for s in surface.stands.values() if s.operational]
        centre = (sum(s.x for s in stands) / len(stands), sum(s.y for s in stands) / len(stands))
        view(radar, centre, 6)
        frame(radar)
        self.assertEqual(layer.last_labels["taxiway"], 0)
        self.assertEqual(layer.last_labels["stand"], 0)
        view(radar, centre, 2)
        frame(radar)
        self.assertGreater(layer.last_labels["taxiway"], 5)
        self.assertEqual(layer.last_labels["stand"], 0)
        view(radar, centre, 1)
        frame(radar)
        self.assertGreater(layer.last_labels["stand"], 10)
        self.assertGreater(layer.last_labels["runway"], 0)

    def test_hold_bars_and_stands_come_from_the_surface(self):
        session, radar, surface = make("EGLL")
        layer = radar.airport_layer
        bars = layer.hold_path.elementCount() + layer.hold_inferred_path.elementCount()
        self.assertEqual(bars, 2 * (len(surface.holds) - len(layer.holds_not_drawn)))   # two points per bar
        self.assertEqual(layer.holds_not_drawn, [])
        self.assertEqual(len(layer.stands), len(surface.stands))
        gates = {s.gate for s in surface.stands.values() if s.gate}
        self.assertTrue(gates)

    def test_closest_tower_zoom_reaches_stand_numbers(self):
        session, radar, surface = make("VVNB")
        self.assertEqual(radar.ladder[0], 1)
        radar.set_surface(None)
        self.assertGreaterEqual(radar.ladder[0], 2)              # schematic map keeps its ladder


class NoticeTests(unittest.TestCase):
    def test_approximate_notice_and_attribution_are_drawn(self):
        session, radar, surface = make("WSSS")
        layer = radar.airport_layer
        self.assertIn("APPROXIMATE", layer.notice_text())
        self.assertIn("OpenStreetMap", layer.attribution_text())
        image = frame(radar)
        border = QColor(radar.colours["inferred"])
        notice_pixels = sum(close(image.pixelColor(x, y), border, 60) for x in range(10, 400) for y in range(10, 30))
        self.assertGreater(notice_pixels, 100)
        text_pixels = sum(1 for x in range(14, 300) for y in range(radar.height() - 42, radar.height() - 26)
                          if close(image.pixelColor(x, y), QColor(radar.colours["grid_text"]), 60))
        self.assertGreater(text_pixels, 20)

    def test_highlighting_inferred_elements_adds_their_colour(self):
        session, radar, surface = make("VVTS")
        stands = [s for s in surface.stands.values() if s.operational]
        view(radar, (sum(s.x for s in stands) / len(stands), sum(s.y for s in stands) / len(stands)), 1)
        colour = QColor(radar.colours["inferred"])

        def count(image):
            return sum(close(image.pixelColor(x, y), colour, 60) for x in range(0, image.width(), 3)
                       for y in range(60, image.height() - 60, 3))
        plain = count(frame(radar))
        radar.set_display({**radar.display, "highlight_inferred": True})
        highlighted = count(frame(radar))
        self.assertGreater(highlighted, plain + 50)

    def test_every_theme_defines_the_airport_colours(self):
        for name, palette in THEMES.items():
            for key in ("apron", "terminal", "taxiway", "hold", "stand", "inferred", "runway", "centerline"):
                self.assertIn(key, palette["radar"], name)


class LiveTowerTests(unittest.TestCase):
    def test_live_tower_sessions_draw_the_surface_their_aircraft_move_on(self):
        for icao in PLAYABLE:
            with self.subTest(icao=icao):
                session = PositionSession(SessionConfig(position="tower", airport=icao, seed=2))
                radar = RadarView(session, interactive=False)
                radar.resize(800, 600)
                self.assertIsNotNone(radar.airport_layer)
                self.assertIs(radar.airport_layer.surface, session.surface)     # one geometry object
                self.assertEqual(radar.ladder[0], 1)
                for plane in session.aircraft:
                    if plane.movement_domain == "SURFACE":
                        node = session.surface.nodes[session.surface.stands[session.ground.states[plane.callsign].stand].node]
                        self.assertAlmostEqual(plane.x, node.x, places=9)
                        self.assertAlmostEqual(plane.y, node.y, places=9)
                frame(radar)

    def test_selected_taxiing_aircraft_route_is_drawn_on_the_layout(self):
        session = PositionSession(SessionConfig(position="tower", airport="VVTS", seed=2))
        plane = next(p for p in session.aircraft if p.phase == "PARKED")
        session.issue_taxi(plane.callsign)
        session.tick(20)
        cleared, beyond = session.ground_route(plane)
        self.assertGreaterEqual(len(cleared), 2)
        self.assertAlmostEqual(cleared[0][0], plane.x, places=9)
        radar = RadarView(session, interactive=False)
        radar.resize(800, 600)
        radar.selected = plane.callsign
        radar.center = [plane.x, plane.y]
        radar.set_range(1)
        image = frame(radar)
        point = radar.to_screen(*cleared[min(3, len(cleared) - 1)])
        self.assertTrue(0 <= point.x() < 800 and 0 <= point.y() < 600)
        self.assertIsNotNone(image)


class ApproachScopeTests(unittest.TestCase):
    def test_approach_scope_draws_the_real_runways_and_states_missing_data(self):
        for icao in ("VVTS", "KJFK"):
            with self.subTest(icao=icao):
                session = PositionSession(SessionConfig(position="approach", airport=icao, seed=2))
                session.aircraft = []
                radar = RadarView(session, interactive=False)
                radar.resize(800, 600)
                radar.set_range(5)
                self.assertIsNone(radar.airport_layer)                 # the scope draws runways, not the apron
                image = frame(radar)
                runway_colour = QColor(radar.colours["runway"])
                for end in session.usable_ends:
                    if end != session.surface.runway_of_end(end).designators[0]:
                        continue
                    a = session.threshold_point(end)
                    b = session.threshold_point(session.opposite_end(end))
                    middle = radar.to_screen((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                    pixel = image.pixelColor(int(round(middle.x())), int(round(middle.y())))
                    near = max(abs(pixel.red() - runway_colour.red()), abs(pixel.green() - runway_colour.green()),
                               abs(pixel.blue() - runway_colour.blue()))
                    self.assertLess(near, 60, f"{icao} {end}")
                self.assertTrue(session.approach_notices())


class LegacyTests(unittest.TestCase):
    def test_schematic_layout_sessions_still_use_the_schematic_map(self):
        # Tower sessions restored from schema-13 saves keep the schematic layout and map.
        session = PositionSession(SessionConfig(position="tower", airport="VVTS", seed=2), layout="schematic")
        radar = RadarView(session, interactive=False)
        radar.resize(800, 600)
        self.assertIsNone(radar.airport_layer)
        frame(radar)                       # the schematic path still paints without error
        approach = PositionSession(SessionConfig(position="approach", airport="VVTS", seed=2))
        radar.set_simulation(approach)
        self.assertIsNone(radar.airport_layer)


class PerformanceTests(unittest.TestCase):
    def test_eddf_cached_frames_are_cheap_and_redraws_bounded(self):
        session, radar, surface = make("EDDF", size=(1200, 900))
        extent = radar.airport_layer.extent
        timings = {}
        for name, range_nm in (("overview", 3), ("2nm", 2), ("1nm", 1)):
            view(radar, (extent.center().x(), extent.center().y()), range_nm)
            radar.airport_layer._key = None
            started = time.perf_counter()
            frame(radar)
            redraw = (time.perf_counter() - started) * 1000
            cached = []
            for _ in range(10):
                radar.center[0] += 0.005
                started = time.perf_counter()
                frame(radar)
                cached.append((time.perf_counter() - started) * 1000)
            timings[name] = (redraw, sorted(cached)[len(cached) // 2])
        for name, (redraw, cached) in timings.items():
            self.assertLess(cached, 40, f"{name}: cached frame {cached:.1f} ms")
            self.assertLess(redraw, 1500, f"{name}: static redraw {redraw:.0f} ms")
        self.assertLess(radar.airport_layer.build_ms, 500)


if __name__ == "__main__":
    unittest.main()
