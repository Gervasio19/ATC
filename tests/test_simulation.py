import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from atc.persistence import SaveFormatError, load_session, save_session
from atc.simulation import Simulation


class SimulationTests(unittest.TestCase):
    def test_simulation_clock_advances_in_seconds(self):
        sim = Simulation()
        sim.tick(65)
        self.assertEqual(sim.clock, "08:01:05Z")

    def test_aircraft_speed_uses_one_second_fixed_timestep(self):
        sim = Simulation()
        plane = sim.get("HVN214")
        plane.heading = plane.assigned_heading = 90
        plane.speed = plane.assigned_speed = 360
        plane.altitude = plane.assigned_altitude
        x, y = plane.x, plane.y
        sim.tick(10)
        self.assertAlmostEqual(plane.x - x, 1.0, places=6)
        self.assertAlmostEqual(plane.y, y, places=6)

    def test_pause_freezes_clock_and_aircraft(self):
        sim = Simulation()
        plane = sim.aircraft[0]
        start = (plane.x, plane.y, plane.altitude)
        sim.paused = True
        sim.tick(30)
        self.assertEqual(sim.clock, "08:00:00Z")
        self.assertEqual((plane.x, plane.y, plane.altitude), start)

    def test_heading_instruction_turns_toward_assigned_heading(self):
        sim = Simulation()
        plane = sim.get("HVN214")
        sim.issue_heading(plane.callsign, 180)
        original = plane.heading
        sim.tick(10)
        self.assertGreater(plane.heading, original)
        self.assertAlmostEqual(plane.heading, 165.0)

    def test_altitude_and_speed_clearances_change_aircraft_state(self):
        sim = Simulation()
        plane = sim.get("HVN214")
        sim.issue_altitude(plane.callsign, 6000)
        sim.issue_speed(plane.callsign, 220)
        sim.tick(10)
        self.assertEqual(plane.altitude, 8670)
        self.assertAlmostEqual(plane.speed, 238)

    def test_traffic_can_be_added_and_selected(self):
        sim = Simulation()
        plane = sim.spawn()
        sim.select(plane.callsign)
        self.assertEqual(len(sim.aircraft), 12)
        self.assertTrue(plane.selected)

    def test_flight_ident_and_spoken_airline_callsign_are_distinct(self):
        plane = Simulation().get("HVN214")
        self.assertEqual(plane.callsign, "HVN214")
        self.assertEqual(plane.spoken_callsign, "VIETNAM AIRLINES 214")

    def test_route_following_tracks_waypoints_and_finishes_the_plan(self):
        sim = Simulation()
        plane = sim.get("HVN214")
        self.assertEqual([fix.identifier for fix in plane.flight_plan], ["BMT", "VVTS"])
        sim.follow_route(plane.callsign)
        self.assertEqual(plane.navigation_mode, "ROUTE")
        sim.tick(600)
        self.assertEqual(plane.route_index, 2)
        self.assertEqual(plane.navigation_mode, "VECTOR")

    def test_heading_clearance_switches_from_route_to_vector_navigation(self):
        sim = Simulation()
        plane = sim.get("HVN214")
        sim.follow_route(plane.callsign)
        sim.issue_heading(plane.callsign, 180)
        self.assertEqual(plane.navigation_mode, "VECTOR")
        self.assertEqual(plane.assigned_heading, 180)

    def test_session_save_load_round_trip_preserves_simulation_and_view(self):
        original = Simulation()
        original.tick(67)
        original.issue_heading("HVN214", 188)
        original.issue_speed("VJC182", 215)
        original.follow_route("HVN214")
        original.spawn()
        original.select("ATC01")
        view = {"selected_callsign": "ATC01", "control_position": "Ho Chi Minh FIR", "radar_range_nm": 20.0}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.atc"
            save_session(original, path, view)
            restored = Simulation()
            loaded_view = load_session(restored, path)
        self.assertEqual(restored.snapshot(), original.snapshot())
        self.assertEqual(loaded_view, view)

    def test_session_rejects_unknown_version_without_changing_live_state(self):
        simulation = Simulation()
        before = simulation.snapshot()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "future.atc"
            path.write_text(json.dumps({"schema_version": 999, "simulation": {}}), encoding="utf-8")
            with self.assertRaises(SaveFormatError):
                load_session(simulation, path)
        self.assertEqual(simulation.snapshot(), before)

    def test_version_one_sessions_migrate_to_vector_mode(self):
        simulation = Simulation()
        old_state = simulation.snapshot()
        for aircraft in old_state["aircraft"]:
            aircraft.pop("flight_plan")
            aircraft.pop("route_index")
            aircraft.pop("navigation_mode")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "v1.atc"
            path.write_text(json.dumps({"schema_version": 1, "simulation": old_state}), encoding="utf-8")
            load_session(simulation, path)
        plane = simulation.get("HVN214")
        self.assertEqual(plane.navigation_mode, "VECTOR")
        self.assertEqual([fix.identifier for fix in plane.flight_plan], ["BMT", "VVTS"])

    def test_session_rejects_duplicate_callsigns_without_partial_restore(self):
        simulation = Simulation()
        before = simulation.snapshot()
        snapshot = simulation.snapshot()
        snapshot["aircraft"].append(dict(snapshot["aircraft"][0]))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.atc"
            path.write_text(json.dumps({"schema_version": 1, "simulation": snapshot}), encoding="utf-8")
            with self.assertRaises(SaveFormatError):
                load_session(simulation, path)
        self.assertEqual(simulation.snapshot(), before)

    def test_scenario_has_deterministic_conflict_result(self):
        first, second = Simulation(), Simulation()
        self.assertEqual(first.conflicts(), second.conflicts())

    def test_predicts_a_conflict_before_horizontal_separation_is_lost(self):
        sim = Simulation()
        first, second = sim.get("HVN214"), sim.get("VJC182")
        first.x, first.y, first.heading, first.speed = 0, 0, 90, 120
        second.x, second.y, second.heading, second.speed = 10, 0, 270, 120
        first.altitude = first.assigned_altitude = 10000
        second.altitude = second.assigned_altitude = 10000
        conflicts = sim.conflicts()
        pair = next(c for c in conflicts if {c.first, c.second} == {first.callsign, second.callsign})
        self.assertEqual(pair.severity, "WARNING")
        self.assertGreater(pair.minutes, 0)
        self.assertLess(pair.distance_nm, 5)

    def test_does_not_pair_low_vertical_separation_with_a_different_horizontal_time(self):
        sim = Simulation()
        first, second = sim.get("HVN214"), sim.get("VJC182")
        first.x, first.y, first.heading, first.speed = 0, 0, 90, 120
        second.x, second.y, second.heading, second.speed = 10, 0, 270, 120
        first.altitude, first.assigned_altitude = 10000, 30000
        second.altitude = second.assigned_altitude = 10500
        conflicts = sim.conflicts()
        self.assertNotIn({first.callsign, second.callsign}, [{c.first, c.second} for c in conflicts])


if __name__ == "__main__":
    unittest.main()
