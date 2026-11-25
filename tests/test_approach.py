"""Approach on the real runway geometry (increment 4): runway geometry and orientation, threshold and
touchdown references, runway selection (wind proposal, ATC override), approach alignment, ILS data from
navigation data only, missing/unreliable data and safe-disable, persistence and regressions."""
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from atc import navigation
from atc.airportdata.schema import load_layout
from atc.config import SessionConfig, hubs
from atc.navigation import IlsRecord, bearing_to
from atc.persistence import SaveFormatError, open_session, save_session
from atc.session import PositionSession, approach_layout_status, runway_geometry_checks
from atc.surface.surface import NM_M


def approach(airport="VVTS", seed=3, **extra) -> PositionSession:
    return PositionSession(SessionConfig(position="approach", airport=airport, seed=seed, **extra))


def quiet(sim):
    sim.aircraft.clear()
    sim.pending_readbacks.clear()
    sim.next_supplemental_seconds = 10**9
    sim.emergency_at = -1
    sim.weather_shift_at = -1
    return sim


def run_until(sim, condition, limit=3000):
    for _ in range(limit):
        if condition():
            return True
        sim.tick()
    return condition()


def angle(a, b):
    return abs((a - b + 180) % 360 - 180)


class GeometryTests(unittest.TestCase):
    def test_runway_geometry_is_the_airport_surfaces(self):
        sim = approach("VVTS")
        self.assertEqual(sim.layout_mode, "real")
        self.assertIsNone(sim.ground)                     # no ground movement in Approach
        layout = load_layout("VVTS")
        for raw in layout["runways"]:
            for end in raw["designators"]:
                record = raw["ends"][end]
                self.assertEqual(sim.threshold_point(end), sim.world.project(record["lat"], record["lon"]))
                self.assertEqual(sim.runway_headings[end], record["true_heading"])
                self.assertAlmostEqual(sim.runway_length_nm(end), raw["length_m"] / NM_M)
                along, offset = sim.final_geometry(end, *sim.threshold_point(end))
                self.assertAlmostEqual(along, 0.0, places=12)
                self.assertAlmostEqual(offset, 0.0, places=12)

    def test_orientation_follows_each_real_runway_at_several_airports(self):
        for icao in ("VVTS", "YSSY", "RJTT", "FAOR", "EDDF", "VIDP"):
            sim = approach(icao)
            headings = {round(sim.runway_headings[end] / 10) for end in sim.usable_ends}
            if icao in ("YSSY", "RJTT", "EDDF", "VIDP"):
                self.assertGreater(len(headings), 2, icao)          # crossing runways: several orientations
            for end in sim.usable_ends:
                with self.subTest(icao=icao, end=end):
                    tx, ty = sim.threshold_point(end)
                    fx, fy = sim.final_point(end, 5.0)
                    # The final approach lies behind the threshold, on the reciprocal of the landing heading.
                    self.assertLess(angle(bearing_to(tx, ty, fx, fy), sim.runway_headings[end] + 180), 1e-6)
                    other = sim.opposite_end(end)
                    ox, oy = sim.threshold_point(other)
                    self.assertLess(angle(bearing_to(tx, ty, ox, oy), sim.runway_headings[end]), 1.0)
                    self.assertAlmostEqual(math.hypot(ox - tx, oy - ty), sim.runway_length_nm(end), delta=0.05)
                    faf = sim.navigation_points[f"FAF_{end}"]
                    along, offset = sim.final_geometry(end, faf.x, faf.y)
                    self.assertAlmostEqual(along, 6.0, places=2)
                    self.assertAlmostEqual(offset, 0.0, places=2)

    def test_touchdown_reference_uses_the_standard_aiming_point_rule(self):
        sim = approach("VVTS")
        for end in sim.usable_ends:
            x, y, aim = sim.touchdown_point(end)
            length_m = sim.runway_length_nm(end) * NM_M
            self.assertEqual(aim, 400.0 if length_m >= 2400 else 300.0)
            along, offset = sim.final_geometry(end, x, y)
            self.assertAlmostEqual(-along * NM_M, aim, places=6)
            self.assertAlmostEqual(offset, 0.0, places=9)


class SelectionTests(unittest.TestCase):
    def test_wind_proposes_the_most_into_wind_usable_end(self):
        for icao in ("VVTS", "YSSY", "EDDF"):
            sim = approach(icao)
            for preset in ("fair_a", "fair_b", "rain", "fog"):
                sim.set_weather(preset)
                wind = sim.weather_state["wind_direction_deg"]
                proposal = sim.proposed_runway()
                best = max(round(math.cos(math.radians(sim.runway_headings[end] - wind)), 2) for end in sim.usable_ends)
                with self.subTest(icao=icao, preset=preset):
                    self.assertIn(proposal, sim.usable_ends)
                    self.assertEqual(round(math.cos(math.radians(sim.runway_headings[proposal] - wind)), 2), best)
                    # The wind still leads: the proposal is in use, and no end in use exceeds the tailwind
                    # guideline (departure/arrival roles since 2026-11-25; see test_runway_config.py).
                    self.assertIn(proposal, sim.active_runways)
                    limit = sim._runway_settings()["max_tailwind_kt"]
                    speed = sim.weather_state["wind_speed_kt"]
                    for end in sim.active_runways:
                        tail = -speed * math.cos(math.radians(wind - sim.runway_headings[end]))
                        self.assertLessEqual(tail, limit + 1e-9, end)

    def test_atc_override_survives_wind_changes_and_can_be_cancelled(self):
        sim = quiet(approach("YSSY"))
        proposal = sim.proposed_runway()
        other = next(end for end in sim.usable_ends if angle(sim.runway_headings[end], sim.runway_headings[proposal]) > 45)
        text = sim.set_runway(other)
        self.assertIn(f"Runway {other} selected by ATC", text)
        self.assertEqual((sim.active_runways, sim.runway_override), ([other], other))
        sim.set_weather("fair_b")
        sim.set_weather("fair_a")
        self.assertEqual(sim.active_runways, [other])                  # the controller's choice stands
        sim.set_runway(None)
        self.assertIn(sim.proposed_runway(), sim.active_runways)        # automatic again, led by the wind
        self.assertEqual((sim.runway_mode("departure"), sim.runway_mode("arrival")), ("automatic", "automatic"))
        with self.assertRaisesRegex(ValueError, "not a runway end"):
            sim.set_runway("99X")

    def test_override_waits_while_the_runway_in_use_is_occupied(self):
        sim = PositionSession(SessionConfig(position="tower", airport="VVTS", seed=5))
        active = sim.active_runways[0]
        before = list(sim.active_runways)
        other = sim.opposite_end(active)
        sim.ground.occupy(sim.runway_id(active), "XXX")
        sim._sync_occupancy()
        sim.set_runway(other)
        self.assertEqual((sim.active_runways, sim.pending_runways), (before, [other]))
        sim.ground.release(sim.runway_id(active), "XXX")
        sim._apply_pending_runways()
        self.assertEqual(sim.active_runways, [other])

    def test_tower_and_approach_use_the_same_selection(self):
        for icao in ("VVTS", "EGLL", "RJTT"):
            tower = PositionSession(SessionConfig(position="tower", airport=icao, seed=4))
            app = approach(icao, seed=4)
            self.assertEqual(tower.usable_ends, app.usable_ends)
            self.assertEqual(tower.proposed_runway(), app.proposed_runway())
            self.assertEqual(tower.active_runways, app.active_runways)
            end = app.usable_ends[-1]
            tower.set_runway(end)
            app.set_runway(end)
            self.assertEqual(tower.active_runways, app.active_runways)


class ApproachFlightTests(unittest.TestCase):
    @staticmethod
    def vector_onto_intercept(sim, plane, end):
        """As an Approach controller would: 15 NM out, 2 NM left of the centreline, 30° intercept, 3,000 ft."""
        plane.x, plane.y = sim.final_point(end, 15.0, -2.0)
        course = sim.runway_headings[end]
        plane.heading = plane.assigned_heading = (course + 30) % 360
        plane.navigation_mode, plane.flight_plan = "VECTOR", []
        plane.altitude = plane.assigned_altitude = 3000

    def fly(self, sim, runway=None):
        plane = sim.spawn("arrival")
        plane.control = "OWNED"
        self.vector_onto_intercept(sim, plane, runway or sim.active_runways[0])
        sim.clear_approach(plane.callsign, runway)
        end = plane.approach_runway
        self.assertTrue(run_until(sim, lambda: plane.established or sim.get(plane.callsign) is None, 2500))
        return plane, end

    def test_arrivals_align_with_the_real_centreline_and_go_to_tower(self):
        for icao in ("VVTS", "YSSY", "FAOR"):
            with self.subTest(icao=icao):
                sim = quiet(approach(icao, mode="arcade"))
                plane, end = self.fly(sim)
                self.assertTrue(plane.established)
                checked = 0
                while plane.control == "OWNED":
                    along, offset = sim.final_geometry(end, plane.x, plane.y)
                    if along < 10:
                        self.assertLess(abs(offset), 0.3)
                        self.assertLess(angle(plane.heading, sim.runway_headings[end]), 20)
                        checked += 1
                    sim.tick()
                self.assertGreater(checked, 0)
                self.assertEqual(plane.unit_to, sim.hub["tower_name"])

    def test_approach_to_another_usable_runway(self):
        sim = quiet(approach("YSSY", mode="arcade"))
        other = next(end for end in sim.usable_ends if end not in sim.active_runways
                     and angle(sim.runway_headings[end], sim.runway_headings[sim.active_runways[0]]) > 45)
        # Approaches go only to arrival runways in use: make `other` one first.
        probe = sim.spawn("arrival")
        probe.control = "OWNED"
        with self.assertRaisesRegex(ValueError, "not an arrival runway in use"):
            sim.clear_approach(probe.callsign, other)
        sim.aircraft.remove(probe)
        sim.set_runway_roles("arrival", [other])
        self.assertIn(other, sim.arrival_runways)
        plane, end = self.fly(sim, other)
        self.assertEqual(end, other)
        along, offset = sim.final_geometry(other, plane.x, plane.y)
        self.assertLess(abs(offset), 1.0)


class IlsTests(unittest.TestCase):
    def test_bundled_navigation_data_has_no_ils_so_none_is_reported(self):
        for hub in hubs():
            self.assertEqual(navigation.bundled_ils_records(hub["icao"]), [])
        sim = quiet(approach("VVTS"))
        self.assertEqual(sim.ils, {})
        plane = sim.spawn("arrival")
        plane.control = "OWNED"
        ApproachFlightTests.vector_onto_intercept(sim, plane, sim.active_runways[0])
        text = sim.clear_approach(plane.callsign)
        self.assertNotIn("ILS", text)
        self.assertIn("straight-in approach", text)
        self.assertIsNone(sim.glide_path(plane))
        # Hybrid ILS (2026-11-22): still no real ILS; a simulated ILS is announced as such (tests/test_ils.py).
        self.assertTrue(any("No real ILS data" in notice and "no real glide path" in notice
                            for notice in sim.approach_notices()))
        self.assertTrue(any("SIMULATED ILS" in notice and "not real navigation data" in notice
                            for notice in sim.approach_notices()))
        self.assertTrue(run_until(sim, lambda: plane.established, 2500))
        self.assertFalse(any("ILS" in entry["text"] for entry in sim.communication_log if entry["callsign"] == plane.callsign))
        # Safe-disable is narrow: vectoring and approach clearances still work.
        self.assertLessEqual({"heading", "altitude", "speed", "direct"}, set(sim.commands_for(plane)))

    def record(self, end, heading, **extra):
        return IlsRecord("VVTS", end, 109.9, heading, source="test fixture (not real data)", **extra)

    def test_ils_parameters_come_only_from_navigation_data(self):
        base = approach("VVTS")
        end = base.active_runways[0]
        heading = base.runway_headings[end]
        good = self.record(end, heading, glide_slope_deg=3.0, threshold_crossing_height_ft=50.0)
        with mock.patch.object(navigation, "bundled_ils_records", return_value=[good]):
            sim = quiet(approach("VVTS"))
        self.assertIs(sim.ils[end], good)                     # passed through unchanged, nothing derived
        plane = sim.spawn("arrival")
        plane.control = "OWNED"
        self.assertIn(f"cleared ILS approach runway {end}", sim.clear_approach(plane.callsign))
        plane.x, plane.y = sim.final_point(end, 8.0)
        plane.altitude = 2600
        glide = sim.glide_path(plane)
        expected = 50.0 + math.tan(math.radians(3.0)) * 8.0 * NM_M / 0.3048
        self.assertAlmostEqual(glide["path_ft"], expected, places=6)
        self.assertAlmostEqual(glide["deviation_ft"], 2600 - expected, places=6)
        self.assertEqual(glide["source"], good.source)
        # Localizer only: an ILS approach, but no glide path is shown.
        localizer = self.record(end, heading)
        with mock.patch.object(navigation, "bundled_ils_records", return_value=[localizer]):
            sim = quiet(approach("VVTS"))
        plane = sim.spawn("arrival")
        plane.approach_runway = end
        self.assertEqual(sim.approach_kind(end), "ILS")
        self.assertIsNone(sim.glide_path(plane))

    def test_inconsistent_or_unmatched_ils_data_is_rejected_with_a_warning(self):
        base = approach("VVTS")
        end = base.active_runways[0]
        wrong = self.record(end, (base.runway_headings[end] + 20) % 360, glide_slope_deg=3.0,
                            threshold_crossing_height_ft=50.0)
        unknown = self.record("99", 0.0)
        with mock.patch.object(navigation, "bundled_ils_records", return_value=[wrong, unknown]):
            sim = approach("VVTS")
        self.assertEqual(sim.ils, {})
        self.assertIn("does not match the runway heading", sim.ils_rejected[end])
        self.assertIn("not in the airport layout", sim.ils_rejected["99"])
        self.assertEqual(sim.approach_kind(end), "straight-in")
        self.assertTrue(any(f"ILS data for {end} not used" in notice for notice in sim.approach_notices()))


class DataQualityTests(unittest.TestCase):
    def test_runways_that_failed_validation_are_excluded_with_a_reason(self):
        for icao, failing in (("KJFK", "04L/22R"), ("KATL", "09L/27R"), ("VHHH", "07C/25C")):
            with self.subTest(icao=icao):
                self.assertFalse(runway_geometry_checks(icao)[failing])
                sim = approach(icao)
                self.assertEqual(sim.layout_mode, "real")
                self.assertIn(failing, sim.excluded_runways)
                for end in failing.split("/"):
                    self.assertNotIn(end, sim.usable_ends)
                    with self.assertRaisesRegex(ValueError, "failed validation"):
                        sim.set_runway(end)
                    plane = quiet(sim).spawn("arrival")
                    plane.control = "OWNED"
                    with self.assertRaisesRegex(ValueError, "not usable"):
                        sim.clear_approach(plane.callsign, end)
                self.assertTrue(any(failing in notice for notice in sim.approach_notices()))

    def test_no_reliable_runway_keeps_the_schematic_runway_with_a_warning(self):
        usable, reason = approach_layout_status("OMDB")
        self.assertFalse(usable)
        sim = approach("OMDB")
        self.assertEqual(sim.layout_mode, "schematic")
        self.assertFalse(sim.real_runways)
        notices = sim.approach_notices()
        self.assertEqual(notices[0], reason)
        self.assertEqual(len(notices), 2)
        self.assertIn("ILS UNVERIFIED (LEGACY)", notices[1])               # presentation of the legacy wording
        self.assertIn("unverified", reason)
        with self.assertRaises(ValueError):
            PositionSession(SessionConfig(position="approach", airport="OMDB", seed=1), layout="real")
        with self.assertRaises(ValueError):
            sim.set_runway(None)

    def test_classifications_and_layout_data_are_not_changed(self):
        before = {hub["icao"]: load_layout(hub["icao"])["layout_version"] for hub in hubs()}
        for hub in hubs():
            approach(hub["icao"])
        self.assertEqual(before, {hub["icao"]: load_layout(hub["icao"])["layout_version"] for hub in hubs()})


class RegressionTests(unittest.TestCase):
    def test_schematic_approach_behaves_as_before(self):
        sim = quiet(PositionSession(SessionConfig(position="approach", airport="VVTS", seed=3), layout="schematic"))
        self.assertEqual(sim.runway_choices(), [])
        self.assertEqual(sim.approach_kind(sim.active_runways[0]), "ILS")
        plane = sim.spawn("arrival")
        plane.control = "OWNED"
        self.assertIn("cleared ILS approach", sim.clear_approach(plane.callsign))
        self.assertEqual(sim.threshold_point(sim.active_runways[0]),
                         (sim.world.threshold(sim.active_runways[0]).x, sim.world.threshold(sim.active_runways[0]).y))
        with self.assertRaises(ValueError):
            sim.set_runway(sim.active_runways[0])

    def test_enroute_is_unchanged(self):
        sim = PositionSession(SessionConfig(position="enroute", airport="VVTS", seed=3))
        self.assertEqual(sim.layout_mode, "schematic")
        self.assertEqual(sim.approach_notices(), [])

    def test_real_approach_saves_round_trip_with_the_runway_selection(self):
        sim = approach("YSSY", density="high")
        sim.tick(200)
        other = next(end for end in sim.usable_ends if end not in sim.active_runways)
        sim.set_runway(other)
        sim.tick(100)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "approach.atc"
            save_session(sim, path)
            raw = json.loads(path.read_text(encoding="utf-8"))
            session = raw["simulation"]["session"]
            self.assertEqual(session["airport_layout"]["mode"], "real")
            self.assertEqual(session["runway_override"], other)
            self.assertNotIn("surface", session)
            restored, _ = open_session(path)
            self.assertEqual((restored.runway_override, restored.active_runways), (other, sim.active_runways))
            self.assertEqual(restored.snapshot(), sim.snapshot())
            sim.tick(300)
            restored.tick(300)
            self.assertEqual(restored.snapshot(), sim.snapshot())
            session["runway_override"] = "04L"          # not a runway of YSSY
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(SaveFormatError):
                open_session(path)


if __name__ == "__main__":
    unittest.main()
