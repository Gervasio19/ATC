"""Hybrid ILS (atc/ils.py): real and simulated providers, provider selection, geometry validation,
deviation geometry, localizer and glide-path capture (independently), tracking, auto-follow,
disengagement, loss of guidance, no autoland, display identity and persistence."""
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from atc import ils, navigation
from atc.config import SessionConfig
from atc.navigation import IlsRecord
from atc.persistence import SaveFormatError, open_session, save_session
from atc.session import PositionSession, ils_config
from atc.ui.radar import ils_scope_label
from atc.ui.workstation import ils_rows

NM_FT = 6076.12


def approach(airport="VVTS", seed=3, **extra) -> PositionSession:
    sim = PositionSession(SessionConfig(position="approach", airport=airport, seed=seed, **extra))
    sim.aircraft.clear()
    sim.pending_readbacks.clear()
    sim.next_supplemental_seconds = 10**9
    sim.emergency_at = -1
    sim.weather_shift_at = -1
    return sim


def arrival(sim, along_nm, offset_nm=0.0, altitude=None, heading=None, speed=180.0, end=None):
    """An owned arrival at (along, offset) of the runway in use, by default on the localizer course."""
    end = end or sim.active_runways[0]
    plane = sim.spawn("arrival")
    plane.control = "OWNED"
    plane.navigation_mode, plane.flight_plan, plane.route_index = "VECTOR", [], 0
    plane.x, plane.y = sim.final_point(end, along_nm, offset_nm)
    course = sim.runway_headings[end]
    plane.heading = plane.assigned_heading = course if heading is None else heading % 360
    plane.altitude = plane.assigned_altitude = altitude if altitude is not None else 3000
    plane.speed = plane.assigned_speed = speed
    plane.history.clear()
    return plane


def real_record(sim, end, **extra):
    values = {"glide_slope_deg": 3.0, "threshold_crossing_height_ft": 55.0}
    values.update(extra)
    return IlsRecord(sim.hub["icao"], end, 110.30, sim.runway_headings[end], source="test fixture (not real data)",
                     provenance="unit test", **values)


def with_records(records, airport="VVTS"):
    with mock.patch.object(navigation, "bundled_ils_records", return_value=records):
        return approach(airport)


class ProviderTests(unittest.TestCase):
    def test_simulated_provider_on_validated_geometry(self):
        sim = approach("VVTS")
        config = ils_config()
        for end in sim.usable_ends:
            with self.subTest(end=end):
                selection = sim.ils_selection(end)
                self.assertEqual(selection.kind, ils.SIMULATED)
                g = selection.guidance
                self.assertEqual(g.provider, ils.SIMULATED)
                self.assertEqual(g.course_deg, sim.runway_headings[end])             # the runway's true heading
                self.assertEqual(g.glide_slope_deg, config.glide_slope_deg)          # simulation setting
                self.assertEqual(g.threshold_crossing_height_ft, config.threshold_crossing_height_ft)
                self.assertIsNone(g.frequency_mhz)                                    # no fabricated frequency
                self.assertIn("simulated", g.source)
                self.assertEqual(g.threshold, sim.threshold_point(end))
        self.assertEqual(sim.ils, {})                                                # no real record exists

    def test_real_provider_passes_the_record_through_unchanged(self):
        base = approach("VVTS")
        end = base.active_runways[0]
        record = real_record(base, end)
        sim = with_records([record])
        selection = sim.ils_selection(end)
        self.assertEqual(selection.kind, ils.REAL)
        g = selection.guidance
        self.assertEqual((g.frequency_mhz, g.course_deg, g.glide_slope_deg, g.threshold_crossing_height_ft, g.source),
                         (record.frequency_mhz, record.localizer_course_deg, record.glide_slope_deg,
                          record.threshold_crossing_height_ft, record.source))
        self.assertIs(sim.ils[end], record)                                          # existing binding kept
        # The other ends, without a record, are simulated: the providers never mix on one end.
        for other in sim.usable_ends:
            if other != end:
                self.assertEqual(sim.ils_selection(other).kind, ils.SIMULATED)

    def test_localizer_only_real_record_has_no_glide_path_and_no_simulated_fill_in(self):
        base = approach("VVTS")
        end = base.active_runways[0]
        sim = with_records([real_record(base, end, glide_slope_deg=None, threshold_crossing_height_ft=None)])
        selection = sim.ils_selection(end)
        self.assertEqual(selection.kind, ils.REAL)
        self.assertFalse(selection.guidance.has_glide_path)
        self.assertIn("localizer only", selection.reason)
        plane = arrival(sim, 10)
        self.assertIn("localizer guidance only", sim.ils_auto_available(plane))
        self.assertIsNone(sim.ils_guidance(plane)["deviations"]["gs_dev_ft"])

    def test_invalid_real_record_makes_ils_unavailable_without_falling_back(self):
        base = approach("VVTS")
        end = base.active_runways[0]
        cases = {"frequency": IlsRecord("VVTS", end, 110.40, base.runway_headings[end], 3.0, 50.0, "fixture"),
                 "course": IlsRecord("VVTS", end, 110.30, (base.runway_headings[end] + 20) % 360, 3.0, 50.0, "fixture"),
                 "glide-slope": IlsRecord("VVTS", end, 110.30, base.runway_headings[end], 9.0, 50.0, "fixture"),
                 "crossing height": IlsRecord("VVTS", end, 110.30, base.runway_headings[end], 3.0, 400.0, "fixture")}
        for name, record in cases.items():
            with self.subTest(problem=name):
                sim = with_records([record])
                selection = sim.ils_selection(end)
                self.assertEqual(selection.kind, ils.UNAVAILABLE)                 # never SIMULATED instead
                self.assertIsNone(selection.guidance)
                self.assertIn("real ILS record not valid", selection.reason)
                self.assertIn(name, selection.reason)
                self.assertTrue(sim.ils_auto_available(arrival(sim, 10)))

    def test_record_without_source_information_is_legacy_unverified_and_unused(self):
        base = approach("VVTS")
        end = base.active_runways[0]
        sim = with_records([IlsRecord("VVTS", end, 110.30, base.runway_headings[end], 3.0, 50.0, "")])
        selection = sim.ils_selection(end)
        self.assertEqual((selection.kind, selection.label), (ils.LEGACY, "ILS UNVERIFIED (LEGACY)"))
        self.assertIsNone(selection.guidance)                                  # neither real nor simulated
        self.assertTrue(sim.ils_auto_available(arrival(sim, 10)))
        self.assertEqual(ils_scope_label(sim, end), f"{end} ILS UNVERIFIED (LEGACY)")

    def test_legacy_schematic_sessions_are_presented_as_unverified(self):
        """OMDB Approach and sessions restored from schema-13 saves keep the original "ILS" phraseology (the
        legacy fixtures continue byte for byte), but every display says ILS UNVERIFIED (LEGACY)."""
        sim = approach("OMDB")
        end = sim.active_runways[0]
        self.assertFalse(sim.real_runways)
        self.assertEqual(sim.ils_selection(end).kind, ils.LEGACY)
        self.assertEqual(sim.approach_label(end), "ILS UNVERIFIED (LEGACY)")
        self.assertEqual(sim.approach_kind(end), "ILS")                     # radio phraseology unchanged
        self.assertTrue(any("ILS UNVERIFIED (LEGACY)" in notice for notice in sim.approach_notices()))
        plane = sim.spawn("arrival")
        plane.control = "OWNED"
        rows = ils_rows(sim.ils_guidance(plane))
        self.assertTrue(rows[0].startswith("ILS UNVERIFIED (LEGACY)"))
        self.assertIn("No ILS", sim.ils_auto_available(plane))
        legacy, _ = open_session(Path(__file__).parent / "data" / "legacy" / "schema13_tower_vvts.atc")
        self.assertEqual(legacy.approach_label(legacy.active_runways[0]), "ILS UNVERIFIED (LEGACY)")
        self.assertEqual(legacy.ils_selection(legacy.active_runways[0]).kind, ils.LEGACY)

    def test_localizer_channels(self):
        for good in (108.10, 108.15, 109.90, 110.30, 111.95):
            self.assertTrue(ils.localizer_channel(good), good)
        for bad in (108.00, 108.20, 110.40, 112.10, 107.90, 109.93, float("nan")):
            self.assertFalse(ils.localizer_channel(bad), bad)

    def test_invalid_geometry_gives_no_ils(self):
        config = ils_config()
        # Excluded runways (failed validation) and the schematic runway.
        sim = approach("KJFK")
        for end in ("04L", "22R"):
            self.assertEqual(sim.ils_selection(end).kind, ils.UNAVAILABLE)
            self.assertIn("not validated", sim.ils_selection(end).reason)
        schematic = approach("OMDB")
        self.assertFalse(schematic.real_runways)
        legacy = schematic.ils_selection(schematic.active_runways[0])
        self.assertEqual(legacy.kind, ils.LEGACY)                    # ILS UNVERIFIED (LEGACY): no guidance either
        self.assertIsNone(legacy.guidance)
        # Ends that disagree with the heading, or a very short runway, fail the geometry check.
        bad = ils.select_provider("09", None, runway_heading=90.0, usable=True, threshold=(0.0, 0.0),
                                  opposite=(0.5, 0.2), length_nm=1.6, config=config, geometry_available=True)
        self.assertEqual(bad.kind, ils.UNAVAILABLE)
        self.assertIn("disagree", bad.reason)
        short = ils.select_provider("09", None, runway_heading=90.0, usable=True, threshold=(0.0, 0.0),
                                    opposite=(0.3, 0.0), length_nm=0.3, config=config, geometry_available=True)
        self.assertIn("shorter than 800 m", short.reason)

    def test_provider_identity_is_shown_and_simulated_never_shows_a_frequency(self):
        sim = approach("VVTS")
        end = sim.active_runways[0]
        self.assertEqual(ils_scope_label(sim, end), f"{end} SIMULATED ILS 3.0°")
        plane = arrival(sim, 10, altitude=3000)
        rows = ils_rows(sim.ils_guidance(plane))
        self.assertTrue(rows[0].startswith("<b>SIMULATED ILS</b>"))
        self.assertNotIn("MHz", " ".join(rows))
        self.assertTrue(rows[1].startswith("Simulated LOC"))
        self.assertTrue(any("SIMULATED ILS" in notice and "not real navigation data" in notice
                            for notice in sim.approach_notices()))
        real = with_records([real_record(sim, end)])
        self.assertEqual(ils_scope_label(real, end), f"{end} REAL ILS 110.30")
        self.assertIn("110.30 MHz", ils_rows(real.ils_guidance(arrival(real, 10)))[0])
        self.assertEqual(ils_scope_label(approach("KJFK"), "04L"), "04L ILS UNAVAILABLE")


class GeometryTests(unittest.TestCase):
    def test_deviations_are_consistent_with_the_runway_geometry(self):
        sim = approach("VVTS")
        config = ils_config()
        end = sim.active_runways[0]
        g = sim.ils_selection(end).guidance
        on_path = g.threshold_crossing_height_ft + math.tan(math.radians(g.glide_slope_deg)) * 8.0 * NM_FT
        dev = g.deviations(8.0, 0.0, on_path, config)
        self.assertAlmostEqual(dev["loc_deg"], 0.0, places=9)
        self.assertAlmostEqual(dev["gs_dev_ft"], 0.0, places=6)
        self.assertAlmostEqual(dev["gs_deg"], 0.0, places=9)                # on the path: zero angle too
        self.assertTrue(dev["in_localizer"] and dev["in_glide_path"])
        # Lateral: angle seen from the localizer at the far end of the runway; sign follows the side.
        right = g.deviations(8.0, 0.2, on_path, config)
        left = g.deviations(8.0, -0.2, on_path, config)
        expected = math.degrees(math.atan2(0.2, 8.0 + sim.runway_length_nm(end)))
        self.assertAlmostEqual(right["loc_deg"], expected, places=9)
        self.assertAlmostEqual(left["loc_deg"], -expected, places=9)
        self.assertAlmostEqual(right["loc_dots"], expected / config.loc_dot_deg, places=9)
        # Vertical: height and angle deviations agree.
        high = g.deviations(8.0, 0.0, on_path + 300.0, config)
        self.assertAlmostEqual(high["gs_dev_ft"], 300.0, places=6)
        origin = 8.0 * NM_FT + g.threshold_crossing_height_ft / math.tan(math.radians(g.glide_slope_deg))
        self.assertAlmostEqual(high["gs_deg"], math.degrees(math.atan2(on_path + 300.0, origin)) - g.glide_slope_deg,
                               places=9)
        self.assertGreater(high["gs_deg"], 0)
        # The session's deviations use the same geometry as the radar and the approach logic.
        plane = arrival(sim, 8.0, 0.2, altitude=on_path + 300.0)
        live = sim.ils_guidance(plane)["deviations"]
        self.assertAlmostEqual(live["loc_deg"], expected, places=6)
        self.assertAlmostEqual(live["gs_dev_ft"], 300.0, delta=0.5)
        # Coverage: beyond the localizer range, or far off the course, there is no valid signal.
        self.assertFalse(g.deviations(30.0, 0.0, 9000, config)["in_localizer"])
        self.assertFalse(g.deviations(8.0, 6.0, on_path, config)["in_localizer"])
        self.assertFalse(g.deviations(8.0, 2.0, on_path, config)["in_glide_path"])


class GuidanceBehaviourTests(unittest.TestCase):
    def test_guidance_only_is_the_default_and_moves_nothing(self):
        sim = approach("VVTS")
        end = sim.active_runways[0]
        plane = arrival(sim, 12, 1.5, altitude=4000, heading=sim.runway_headings[end] + 40)
        heading, altitude = plane.assigned_heading, plane.assigned_altitude
        guidance = sim.ils_guidance(plane)
        self.assertEqual((guidance["mode"], guidance["state"]), ("guidance", "available"))
        for _ in range(60):
            sim.tick()
        self.assertEqual((plane.assigned_heading, plane.assigned_altitude), (heading, altitude))
        self.assertFalse(plane.established)
        self.assertNotIn(plane.callsign, sim.ils_tracks)
        self.assertIn("ils_auto", sim.commands_for(plane))
        self.assertIn("approach", sim.commands_for(plane))        # the straight-in clearance is still there

    def intercept(self, sim, along=14.0, offset=2.0, altitude=2500, angle=30.0):
        end = sim.active_runways[0]
        plane = arrival(sim, along, offset, altitude=altitude, heading=sim.runway_headings[end] - angle, speed=180)
        text = sim.engage_ils_auto(plane.callsign)
        self.assertIn(f"cleared simulated ils approach runway {end}".lower(), text.lower())
        return plane, end

    def test_localizer_captures_on_its_own_criteria(self):
        sim = approach("VVTS")
        # Above the glide path: the localizer captures, the glide path does not.
        plane, end = self.intercept(sim, altitude=6000)
        track = sim.ils_tracks[plane.callsign]
        self.assertEqual(sim.ils_guidance(plane)["state"], "armed")
        states = []
        for _ in range(240):
            sim.tick()
            states.append(sim.ils_guidance(plane)["state"])
            if track.loc:
                break
        self.assertTrue(track.loc)
        self.assertFalse(track.gs)
        self.assertEqual(states[-1], "loc_captured")
        along, offset = sim.final_geometry(end, plane.x, plane.y)
        self.assertLess(abs(offset), 0.8)                       # captured near the course, from the turn lead
        self.assertGreater(abs(offset), 0.02)                   # not merely because it was on the centreline
        self.assertEqual(plane.assigned_altitude, 6000)        # no descent: the glide path is not captured
        # It now tracks the localizer.
        for _ in range(150):
            sim.tick()
        along, offset = sim.final_geometry(end, plane.x, plane.y)
        self.assertLess(abs(offset), 0.1)
        self.assertFalse(track.gs)

    def test_no_capture_without_a_valid_intercept(self):
        sim = approach("VVTS")
        end = sim.active_runways[0]
        # Close to the centreline but flying away from the runway: no capture.
        away = arrival(sim, 10, 0.05, altitude=2500, heading=sim.runway_headings[end] + 180)
        sim.engage_ils_auto(away.callsign)
        # Diverging from the course (right of it and turning further right).
        diverging = arrival(sim, 12, 0.3, altitude=2500, heading=sim.runway_headings[end] + 30)
        sim.engage_ils_auto(diverging.callsign)
        for _ in range(20):
            sim.tick()
        self.assertFalse(sim.ils_tracks[away.callsign].loc)
        self.assertFalse(sim.ils_tracks[diverging.callsign].loc)

    def test_glide_path_captures_on_its_own_criteria(self):
        sim = approach("VVTS")
        end = sim.active_runways[0]
        config = ils_config()
        g = sim.ils_selection(end).guidance
        # Laterally outside localizer capture (a 60 degree intercept) but inside glide-path coverage, level
        # just below the path: the glide path captures, the localizer does not.
        along = 7.0
        path = g.threshold_crossing_height_ft + math.tan(math.radians(g.glide_slope_deg)) * along * NM_FT
        plane = arrival(sim, along, 0.4, altitude=int(path - 30), heading=sim.runway_headings[end] - 60, speed=160)
        sim.engage_ils_auto(plane.callsign)
        track = sim.ils_tracks[plane.callsign]
        for _ in range(30):
            sim.tick()
            if track.gs:
                break
        self.assertTrue(track.gs)
        self.assertFalse(track.loc)
        self.assertEqual(sim.ils_guidance(plane)["state"], "gs_captured")
        # Far above the path it never captures (no steep descent onto it).
        high = arrival(sim, 9.0, 0.0, altitude=9000, speed=180)
        sim.engage_ils_auto(high.callsign)
        for _ in range(20):
            sim.tick()
        self.assertFalse(sim.ils_tracks[high.callsign].gs)
        self.assertGreater(config.gs_capture_above_deg, 0)

    def test_tracking_follows_both_with_aircraft_limits_and_hands_over_to_tower(self):
        sim = approach("VVTS")
        plane, end = self.intercept(sim, along=16.0, offset=2.0, altitude=2500, angle=30.0)
        track = sim.ils_tracks[plane.callsign]
        max_turn, max_vs = 0.0, 0.0
        previous = (plane.heading, plane.altitude)
        while plane.control == "OWNED":
            sim.tick()
            turn = abs((plane.heading - previous[0] + 180) % 360 - 180)
            max_turn, max_vs = max(max_turn, turn), max(max_vs, abs(plane.altitude - previous[1]))
            previous = (plane.heading, plane.altitude)
            if sim.elapsed_seconds > 2000:
                break
        self.assertTrue(track.loc and track.gs)
        self.assertTrue(plane.established)
        self.assertEqual(sim.ils_guidance(plane)["state"], "tracking")
        self.assertEqual(plane.unit_to, sim.hub["tower_name"])               # transferred like any approach
        along, offset = sim.final_geometry(end, plane.x, plane.y)
        dev = sim.ils_guidance(plane)["deviations"]
        self.assertLess(abs(offset), 0.1)
        self.assertLess(abs(dev["gs_dev_ft"]), 120)
        profile = sim._profile_for(plane)
        self.assertLessEqual(max_turn, profile["turn_rate_deg_s"] + 1e-6)     # no sudden heading change
        limit = max(profile["descent_ft_min"], profile["climb_ft_min"]) / 60.0
        self.assertLessEqual(max_vs, limit + 1e-6)                           # no unrealistic descent
        self.assertTrue(any("established simulated ils" in e["text"].lower() for e in sim.communication_log))

    def test_disengage_returns_control_to_atc(self):
        sim = approach("VVTS")
        plane, end = self.intercept(sim, along=14.0, offset=1.0, altitude=2500, angle=20.0)
        track = sim.ils_tracks[plane.callsign]
        for _ in range(300):
            sim.tick()
            if track.loc:
                break
        self.assertTrue(track.loc)
        self.assertIn("ils_disengage", sim.commands_for(plane))
        text = sim.disengage_ils(plane.callsign)
        self.assertIn("cancel approach clearance", text)
        self.assertEqual((track.mode, sim.ils_guidance(plane)["state"]), ("disengaged", "disengaged"))
        self.assertEqual(plane.approach_runway, "")
        heading, altitude = plane.assigned_heading, plane.assigned_altitude
        for _ in range(60):
            sim.tick()
        self.assertEqual((plane.assigned_heading, plane.assigned_altitude), (heading, altitude))   # nothing automatic
        with self.assertRaises(ValueError):
            sim.disengage_ils(plane.callsign)
        # A heading instruction after localizer capture also ends auto-follow.
        other, _ = self.intercept(sim, along=14.0, offset=1.0, altitude=2500, angle=20.0)
        for _ in range(300):
            sim.tick()
            if sim.ils_tracks[other.callsign].loc:
                break
        sim.issue_heading(other.callsign, 270)
        self.assertEqual(sim.ils_tracks[other.callsign].mode, "disengaged")
        self.assertEqual(other.assigned_heading, 270)

    def test_loss_of_valid_guidance_ends_auto_follow_safely(self):
        sim = approach("VVTS")
        plane, end = self.intercept(sim, along=14.0, offset=1.0, altitude=2500, angle=20.0)
        track = sim.ils_tracks[plane.callsign]
        for _ in range(300):
            sim.tick()
            if track.loc:
                break
        # The aircraft leaves the localizer coverage (displaced far to the side).
        plane.x, plane.y = sim.final_point(end, 12.0, 5.0)
        for _ in range(ils_config().lost_after_s + 1):
            sim.tick()
        self.assertEqual(track.mode, "disengaged")
        self.assertEqual(sim.ils_guidance(plane)["state"], "lost")
        self.assertEqual(plane.approach_runway, "")
        heading = plane.assigned_heading                        # maintains its heading: no automatic turn
        sim.tick(10)
        self.assertEqual(plane.assigned_heading, heading)
        self.assertTrue(any("ILS guidance runway" in e["text"] and "lost" in e["text"] for e in sim.communication_log))
        # The provider disappearing (runway no longer usable) is also a loss.
        other, _ = self.intercept(sim, along=14.0, offset=1.0, altitude=2500, angle=20.0)
        sim.ils_selections[end] = ils.IlsSelection(end, ils.UNAVAILABLE, None, "test: guidance withdrawn")
        sim.tick()
        self.assertEqual(sim.ils_tracks[other.callsign].mode, "disengaged")
        self.assertIn("guidance withdrawn", sim.ils_tracks[other.callsign].reason)

    def test_auto_follow_is_not_an_autoland(self):
        """In Approach the aircraft goes to Tower and leaves the scope at the threshold, as before; nothing
        in auto-follow puts it on the ground. Below the decision height auto-follow commands nothing."""
        sim = approach("VVTS")
        plane, end = self.intercept(sim, along=16.0, offset=2.0, altitude=2500, angle=30.0)
        domains = set()
        while plane in sim.aircraft and sim.elapsed_seconds < 3000:
            sim.tick()
            domains.add(plane.movement_domain)
        self.assertEqual(domains, {"AIR"})
        self.assertNotIn(plane, sim.aircraft)

    def test_auto_follow_availability(self):
        tower = PositionSession(SessionConfig(position="tower", airport="VVTS", seed=3))
        plane = next(p for p in tower.aircraft if p.movement_domain == "AIR") if any(
            p.movement_domain == "AIR" for p in tower.aircraft) else tower.spawn("arrival")
        self.assertIn("Approach control", tower.ils_auto_available(plane))
        sim = approach("KJFK")
        excluded = arrival(sim, 10, end=sim.active_runways[0])
        with self.assertRaisesRegex(ValueError, "not usable"):
            sim.engage_ils_auto(excluded.callsign, "04L")


class PersistenceTests(unittest.TestCase):
    def test_tracking_state_round_trips_and_continues_identically(self):
        sim = approach("VVTS", mode="arcade")
        end = sim.active_runways[0]
        plane = arrival(sim, 15.0, 1.5, altitude=2500, heading=sim.runway_headings[end] - 30)
        sim.engage_ils_auto(plane.callsign)
        for _ in range(120):
            sim.tick()
        self.assertTrue(sim.ils_tracks)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "approach.atc"
            save_session(sim, path)
            restored, _ = open_session(path)
            self.assertEqual(restored.snapshot(), sim.snapshot())
            self.assertEqual(restored.ils_tracks[plane.callsign].to_dict(), sim.ils_tracks[plane.callsign].to_dict())
            sim.tick(200)
            restored.tick(200)
            self.assertEqual(restored.snapshot(), sim.snapshot())

    def test_damaged_ils_state_is_refused(self):
        sim = approach("VVTS")
        plane = arrival(sim, 15.0)
        sim.engage_ils_auto(plane.callsign)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "approach.atc"
            save_session(sim, path)
            import json
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["simulation"]["session"]["ils_guidance"][plane.callsign]["mode"] = "autoland"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(SaveFormatError):
                open_session(path)

    def test_saves_without_ils_state_still_open(self):
        sim = approach("VVTS")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "approach.atc"
            save_session(sim, path)
            import json
            raw = json.loads(path.read_text(encoding="utf-8"))
            del raw["simulation"]["session"]["ils_guidance"]
            path.write_text(json.dumps(raw), encoding="utf-8")
            restored, _ = open_session(path)
            self.assertEqual(restored.ils_tracks, {})


if __name__ == "__main__":
    unittest.main()
