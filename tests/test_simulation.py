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
        self.assertAlmostEqual(plane.altitude, 8716.66666666666)
        self.assertAlmostEqual(plane.speed, 238)

    def test_traffic_can_be_added_and_selected(self):
        sim = Simulation()
        plane = sim.spawn()
        sim.select(plane.callsign)
        self.assertEqual(len(sim.aircraft), 12)
        self.assertTrue(plane.selected)

    def test_control_scopes_load_distinct_scenarios_and_radar_ranges(self):
        airport = Simulation(game_mode_id="airport")
        arrdep = Simulation(game_mode_id="arrdep")
        fir = Simulation(game_mode_id="fir")
        self.assertEqual((len(airport.aircraft), len(arrdep.aircraft), len(fir.aircraft)), (7, 11, 8))
        self.assertEqual((airport.radar_range_nm, arrdep.radar_range_nm, fir.radar_range_nm), (20, 40, 120))
        self.assertTrue(all(plane.altitude < 3000 for plane in airport.aircraft))
        self.assertTrue(any(plane.phase == "ENROUTE" for plane in fir.aircraft))
        self.assertEqual(len(fir.airports["airports"]), 8)

    def test_changing_scope_resets_clock_and_loads_its_traffic_bank(self):
        sim = Simulation()
        sim.tick(90)
        sim.change_game_mode("fir")
        self.assertEqual(sim.clock, "08:00:00Z")
        self.assertEqual(sim.game_mode_id, "fir")
        self.assertEqual(len(sim.aircraft), 8)

    def test_difficulty_presets_and_custom_conflict_settings(self):
        sim = Simulation()
        sim.set_difficulty("Arcade")
        self.assertEqual(sim.settings, {"horizontal_separation_nm": 3.0, "vertical_separation_ft": 500,
                                        "prediction_horizon_min": 8.0})
        sim.set_difficulty("Custom", horizontal_nm=4.5, vertical_ft=800, horizon_min=20.0)
        self.assertEqual(sim.difficulty, "Custom")
        self.assertEqual(sim.settings["horizontal_separation_nm"], 4.5)
        self.assertEqual(sim.settings["vertical_separation_ft"], 800)
        self.assertEqual(sim.settings["prediction_horizon_min"], 20.0)
        with self.assertRaises(ValueError):
            sim.set_difficulty("Custom", horizontal_nm=0.5)

    def test_save_load_preserves_difficulty_and_custom_settings(self):
        sim = Simulation()
        sim.set_difficulty("Custom", horizontal_nm=4.5, vertical_ft=800, horizon_min=20.0)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.atc"
            save_session(sim, path)
            restored = Simulation()
            load_session(restored, path)
        self.assertEqual(restored.difficulty, "Custom")
        self.assertEqual(restored.settings, sim.settings)

    def test_ai_pilot_readback_arrives_after_simulated_radio_delay(self):
        sim = Simulation()
        phrase = sim.issue_heading("HVN214", 210)
        sim.transmit_clearance("HVN214", phrase)
        delay = sim.pending_readbacks[0]["due_seconds"]
        self.assertEqual([item["speaker"] for item in sim.communication_log], ["ATC"])
        sim.tick(delay - 1)
        self.assertEqual([item["speaker"] for item in sim.communication_log], ["ATC"])
        sim.tick(1)
        self.assertEqual([item["speaker"] for item in sim.communication_log], ["ATC", "PILOT"])
        self.assertIn("heading 210", sim.communication_log[-1]["text"])

    def test_session_preserves_pending_readback_and_radio_history(self):
        sim = Simulation()
        phrase = sim.issue_altitude("HVN214", 7000)
        sim.transmit_clearance("HVN214", phrase)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "radio.atc"
            save_session(sim, path)
            restored = Simulation()
            load_session(restored, path)
        self.assertEqual(restored.communication_log, sim.communication_log)
        self.assertEqual(restored.pending_readbacks, sim.pending_readbacks)
        restored.tick(restored.pending_readbacks[0]["due_seconds"] - restored.elapsed_seconds)
        self.assertEqual(restored.communication_log[-1]["speaker"], "PILOT")

    def test_fir_sector_crossing_offers_handoff_until_controller_accepts(self):
        sim = Simulation(game_mode_id="fir")
        plane = sim.get("HVN450")
        self.assertEqual(plane.sector_owner, "WEST")
        plane.x = -19.0
        sim.tick(1)
        self.assertEqual(plane.sector_owner, "WEST")
        self.assertEqual(plane.handoff_to, "CENTRAL")
        self.assertIn("transferred WEST to CENTRAL", sim.accept_handoff(plane.callsign))
        self.assertEqual((plane.sector_owner, plane.handoff_to), ("CENTRAL", None))

    def test_fir_save_load_preserves_pending_handoff(self):
        sim = Simulation(game_mode_id="fir")
        plane = sim.get("HVN450")
        plane.handoff_to = "CENTRAL"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fir.atc"
            save_session(sim, path)
            restored = Simulation()
            load_session(restored, path)
        loaded = restored.get(plane.callsign)
        self.assertEqual((loaded.sector_owner, loaded.handoff_to), ("WEST", "CENTRAL"))

    def test_scheduled_and_density_based_traffic_arrive_over_time(self):
        sim = Simulation()
        initial_count = len(sim.aircraft)
        sim.tick(119)
        self.assertIsNone(sim.get("HVN902"))
        sim.tick(1)
        scheduled = sim.get("HVN902")
        self.assertIsNotNone(scheduled)
        self.assertEqual(scheduled.airline_icao, "HVN")
        self.assertEqual(len(sim.aircraft), initial_count + 1)
        sim.tick(60)
        self.assertEqual(len(sim.aircraft), initial_count + 2)
        self.assertTrue(any(a.callsign.startswith(("HVN", "VJC", "THA", "SIA", "UAE"))
                            and a.registration.startswith("SIM") for a in sim.aircraft))

    def test_save_load_resumes_schedule_without_duplicate_flight(self):
        sim = Simulation(game_mode_id="arrdep")
        sim.tick(120)
        self.assertIsNotNone(sim.get("HVN902"))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "schedule.atc"
            save_session(sim, path)
            restored = Simulation()
            load_session(restored, path)
        self.assertEqual(restored.schedule_index, sim.schedule_index)
        restored.tick(240)
        self.assertEqual(sum(1 for a in restored.aircraft if a.callsign == "HVN902"), 1)

    def test_save_load_restores_the_selected_scope_traffic_schedule(self):
        sim = Simulation(game_mode_id="fir", seed=57)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fir-schedule.atc"
            save_session(sim, path)
            restored = Simulation(seed=1, game_mode_id="airport")
            load_session(restored, path)
        self.assertEqual(restored.seed, 57)
        self.assertEqual(restored.game_mode_id, "fir")
        restored.tick(240)
        self.assertIsNotNone(restored.get("SIA921"))
        self.assertIsNone(restored.get("HVN902"))

    def test_taxi_clearance_moves_aircraft_to_hold_short_then_takeoff_uses_runway(self):
        sim = Simulation(game_mode_id="airport")
        sim.set_weather("clear_easterly")
        plane = sim.get("HVN126")
        self.assertEqual((plane.movement_domain, plane.phase), ("SURFACE", "PARKED"))
        sim.issue_taxi(plane.callsign, "GATE_A_TO_HS_07L")
        sim.tick(1000)
        self.assertEqual((plane.phase, plane.navigation_mode), ("HOLD SHORT", "VECTOR"))
        self.assertAlmostEqual(plane.speed, 0)
        clearance = sim.clear_takeoff(plane.callsign)
        self.assertIn("runway 07L", clearance)
        self.assertEqual(sim.runway_occupied_by, plane.callsign)
        sim.tick(180)
        self.assertEqual(plane.phase, "DEPARTURE")
        self.assertEqual(plane.movement_domain, "AIR")
        self.assertGreater(plane.altitude, 0)
        self.assertIsNone(sim.runway_occupied_by)

    def test_landing_clearance_touches_down_and_runway_stays_occupied(self):
        sim = Simulation(game_mode_id="airport")
        plane = sim.get("SIA178")
        self.assertIn("cleared to land", sim.clear_landing(plane.callsign))
        self.assertEqual(sim.runway_occupied_by, plane.callsign)

    def test_landing_reservation_does_not_release_while_on_final(self):
        sim = Simulation(game_mode_id="airport")
        plane = sim.get("SIA178")
        plane.x, plane.y = 1.4, 0.509
        plane.heading = sim.runway_headings["25R"]
        plane.altitude = 500
        sim.clear_landing(plane.callsign)
        sim.tick(1)
        self.assertEqual(sim.runway_occupied_by, plane.callsign)
        sim.tick(60)
        self.assertEqual((plane.phase, plane.movement_domain), ("LANDED", "SURFACE"))
        self.assertEqual((plane.altitude, plane.speed), (0, 0))
        self.assertEqual(sim.runway_occupied_by, plane.callsign)

    def test_runway_occupancy_blocks_a_second_clearance(self):
        sim = Simulation(game_mode_id="airport")
        inbound = sim.get("SIA178")
        departure = sim.get("HVN126")
        sim.clear_landing(inbound.callsign)
        departure.phase = "HOLD SHORT"
        with self.assertRaisesRegex(ValueError, "Runway occupied"):
            sim.clear_takeoff(departure.callsign)

    def test_weather_selects_runway_and_changes_capacity(self):
        sim = Simulation(game_mode_id="airport")
        self.assertEqual(sim.active_runways, ["25R"])
        self.assertLess(sim.runway_headings["25R"], 270)
        sim.set_weather("clear_easterly")
        self.assertEqual(sim.active_runways, ["07L"])
        self.assertEqual(sim.weather_capacity_factor, 1.0)
        sim.set_weather("fog")
        self.assertEqual(sim.active_runways, ["07L"])
        self.assertEqual(sim.weather_capacity_factor, 0.65)

    def test_weather_runway_change_waits_for_occupied_runway(self):
        sim = Simulation(game_mode_id="airport")
        sim.runway_occupied_by = "SIA178"
        sim.set_weather("clear_easterly")
        self.assertEqual(sim.active_runways, ["25R"])
        self.assertEqual(sim.pending_runways, ["07L"])
        sim.runway_occupied_by = None
        sim._apply_pending_runways()
        self.assertEqual(sim.active_runways, ["07L"])
        self.assertIsNone(sim.pending_runways)

    def test_taxi_route_must_start_at_the_aircrafts_current_stand(self):
        sim = Simulation(game_mode_id="airport")
        with self.assertRaisesRegex(ValueError, "not at the origin"):
            sim.issue_taxi("HVN126", "GATE_B_TO_HS_25R")
        self.assertEqual(sim.get("HVN126").phase, "PARKED")

    def test_airport_save_load_preserves_surface_and_runway_state(self):
        original = Simulation(game_mode_id="airport")
        original.set_weather("clear_easterly")
        original.issue_taxi("HVN126", "GATE_A_TO_HS_07L")
        original.tick(30)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "surface.atc"
            save_session(original, path)
            restored = Simulation()
            load_session(restored, path)
        self.assertEqual(restored.snapshot(), original.snapshot())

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
        original = Simulation(game_mode_id="fir")
        original.set_weather("fog")
        original.tick(67)
        original.issue_heading("HVN450", 188)
        original.issue_speed("VJC182", 215)
        original.follow_route("HVN450")
        original.spawn()
        original.select("ATC01")
        view = {"selected_callsign": "ATC01", "radar_range_nm": 120.0}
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
        old_state.pop("game_mode_id")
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
        self.assertEqual(simulation.game_mode_id, "arrdep")

    def test_version_two_sessions_migrate_with_the_saved_aircraft_bank(self):
        simulation = Simulation(game_mode_id="fir")
        state = simulation.snapshot()
        state.pop("game_mode_id")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "v2.atc"
            path.write_text(json.dumps({"schema_version": 2, "simulation": state}), encoding="utf-8")
            restored = Simulation()
            load_session(restored, path)
        self.assertEqual(restored.game_mode_id, "arrdep")
        self.assertEqual([a.callsign for a in restored.aircraft], [a.callsign for a in simulation.aircraft])

    def test_version_three_sessions_migrate_to_default_surface_fields(self):
        simulation = Simulation(game_mode_id="airport")
        state = simulation.snapshot()
        for aircraft in state["aircraft"]:
            aircraft.pop("movement_domain")
            aircraft.pop("surface_destination_phase")
            aircraft.pop("landing_cleared")
            aircraft.pop("surface_runway")
        state.pop("runway_occupied_by")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "v3.atc"
            path.write_text(json.dumps({"schema_version": 3, "simulation": state}), encoding="utf-8")
            restored = Simulation()
            load_session(restored, path)
        self.assertEqual(restored.game_mode_id, "airport")
        self.assertEqual(restored.get("HVN126").movement_domain, "AIR")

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
