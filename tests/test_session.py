"""Position sessions: configuration effects, traffic generation, per-position rules and persistence."""
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from atc.aviation_data import great_circle_nm
from atc.config import DENSITIES, SessionConfig, hubs
from atc.persistence import SaveFormatError, load_session, open_session, save_session
from atc.session import PositionSession, tower_layout_status
from atc.simulation import Simulation


def session(**overrides) -> PositionSession:
    values = dict(position="approach", airport="VVTS", mode="standard", difficulty="normal", density="medium", seed=5)
    values.update(overrides)
    return PositionSession(SessionConfig(**values))


def quiet(sim: PositionSession) -> PositionSession:
    """Empty picture with generation switched off, for scripted single-aircraft scenarios."""
    sim.aircraft.clear()
    sim.pending_readbacks.clear()
    sim.next_supplemental_seconds = 10**9
    sim.emergency_at = -1
    sim.weather_shift_at = -1
    return sim


def run_until(sim, condition, limit=1500):
    for _ in range(limit):
        if condition():
            return True
        sim.tick()
    return condition()


def signature(sim):
    return [(p.callsign, p.aircraft_variant_id, p.origin, p.destination, round(p.x, 3), round(p.y, 3)) for p in sim.aircraft]


class ConfigurationTests(unittest.TestCase):
    def test_invalid_configuration_is_rejected(self):
        for field, value in (("position", "ground"), ("mode", "easy"), ("difficulty", "extreme"),
                             ("density", "huge"), ("airport", "ZZZZ"), ("weather", "snow")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                SessionConfig(**{field: value})
        with self.assertRaises(ValueError):
            SessionConfig(overrides={"traffic_rate": 9})
        with self.assertRaises(ValueError):
            SessionConfig(overrides={"unknown": True})

    def test_configuration_round_trips_through_a_dictionary(self):
        config = SessionConfig(position="tower", airport="EGLL", mode="realistic", difficulty="hard",
                               density="very_high", seed=77, weather="rain", time_of_day="night", duration_min=30,
                               overrides={"emergencies": False, "traffic_rate": 1.5})
        self.assertEqual(SessionConfig.from_dict(config.to_dict()), config)

    def test_game_mode_changes_assistance_and_separation(self):
        arcade, standard, realistic = (SessionConfig(mode=mode).rules() for mode in ("arcade", "standard", "realistic"))
        self.assertTrue(arcade["auto_accept_handoff"] and arcade["auto_transfer"])
        self.assertFalse(standard["auto_accept_handoff"])
        self.assertTrue(standard["auto_transfer"])
        self.assertFalse(realistic["auto_transfer"])
        self.assertLess(arcade["horizontal_separation_nm"], standard["horizontal_separation_nm"])
        self.assertFalse(arcade["pilot_requests"] or arcade["emergencies"])
        self.assertTrue(realistic["readback_errors"] and realistic["wake_rules"])

    def test_difficulty_changes_pressure_and_alerting(self):
        rules = {name: SessionConfig(difficulty=name).rules() for name in ("easy", "normal", "hard", "expert")}
        rates = [rules[name]["traffic_rate"] for name in rules]
        horizons = [rules[name]["prediction_horizon_min"] for name in rules]
        penalties = [rules[name]["penalty_factor"] for name in rules]
        self.assertEqual(rates, sorted(rates))
        self.assertEqual(horizons, sorted(horizons, reverse=True))
        self.assertEqual(penalties, sorted(penalties))
        self.assertFalse(rules["easy"]["emergencies"])
        self.assertTrue(rules["hard"]["weather_shift"])
        self.assertFalse(rules["expert"]["show_predictions"])

    def test_session_applies_rules_to_the_simulation_core(self):
        sim = session(mode="arcade", position="enroute")
        self.assertEqual(sim.settings["horizontal_separation_nm"], 4.0)
        self.assertEqual(sim.settings["vertical_separation_ft"], 800)
        custom = session(overrides={"horizontal_separation_nm": 7.5, "prediction_horizon_min": 20})
        self.assertEqual(custom.settings["horizontal_separation_nm"], 7.5)
        self.assertEqual(custom.settings["prediction_horizon_min"], 20.0)

    def test_density_changes_targets_and_the_number_of_generated_flights(self):
        targets, generated = [], []
        for density in DENSITIES:
            sim = session(density=density, mode="arcade")
            targets.append(sim.rules["traffic_target"])
            start = len(sim.aircraft)
            sim.tick(1500)
            generated.append(sim.supplemental_index)
            self.assertGreaterEqual(start, 2)
        self.assertEqual(targets, sorted(set(targets)))
        self.assertEqual(generated, sorted(generated))
        self.assertGreater(generated[-1], generated[0] * 1.8)

    def test_difficulty_and_time_of_day_change_the_flow(self):
        easy, expert = session(difficulty="easy", mode="arcade"), session(difficulty="expert", mode="arcade")
        easy.tick(1500)
        expert.tick(1500)
        self.assertGreater(expert.supplemental_index, easy.supplemental_index)
        self.assertEqual(session(time_of_day="night").clock[:2], "01")
        self.assertEqual(session(time_of_day="evening").clock[:2], "18")


class TrafficGenerationTests(unittest.TestCase):
    def test_fixed_seed_reproduces_traffic_and_seeds_differ(self):
        first, second, other = session(seed=31), session(seed=31), session(seed=32)
        self.assertEqual(signature(first), signature(second))
        first.tick(900)
        second.tick(900)
        self.assertEqual(signature(first), signature(second))
        self.assertEqual(first.snapshot(), second.snapshot())
        other.tick(900)
        self.assertNotEqual({row[0] for row in signature(first)}, {row[0] for row in signature(other)})

    def test_every_generated_flight_is_plausible_on_all_hubs_and_positions(self):
        for hub in hubs():
            for position in ("tower", "approach", "enroute"):
                if position == "tower" and not tower_layout_status(hub["icao"])[0]:
                    # Tower needs a validated airport layout; the classification is not overridden.
                    with self.assertRaisesRegex(ValueError, "Tower is not available"):
                        session(position=position, airport=hub["icao"])
                    continue
                sim = session(position=position, airport=hub["icao"], density="high", mode="arcade", seed=9)
                seen = {}
                for _ in range(8):
                    sim.tick(150)
                    for plane in sim.aircraft:
                        seen[plane.callsign] = plane
                self.assertGreaterEqual(len(seen), 4, f"{hub['icao']} {position}")
                for plane in seen.values():
                    with self.subTest(hub=hub["icao"], position=position, flight=plane.callsign):
                        variant = sim.aircraft_variants[plane.aircraft_variant_id]
                        self.assertTrue(any(row["airline_icao"] == plane.airline_icao
                                            and row["variant_id"] == variant["id"] and row["eligible_for_generation"]
                                            for row in sim.fleet_assignments), "type not in the airline's fleet")
                        self.assertIn((plane.airline_icao, frozenset((plane.origin, plane.destination))), sim.traffic.pairs)
                        origin, destination = sim.traffic.airport(plane.origin), sim.traffic.airport(plane.destination)
                        distance = great_circle_nm(origin["latitude"], origin["longitude"],
                                                   destination["latitude"], destination["longitude"])
                        self.assertGreaterEqual(variant["range_nm"], distance * 1.1)
                        self.assertTrue(sim.traffic.airport_accepts(variant, plane.origin, distance))
                        self.assertTrue(sim.traffic.airport_accepts(variant, plane.destination, distance))
                        self.assertEqual(plane.aircraft_type, variant["icao_type"])
                        self.assertTrue(plane.callsign.startswith(plane.airline_icao))
                        self.assertNotEqual(plane.origin, plane.destination)
                        if position != "enroute" or plane.flow != "OVF":
                            self.assertIn(hub["icao"], (plane.origin, plane.destination))

    def test_sessions_are_diverse_but_dominated_by_home_carriers(self):
        airlines, variants, routes, sessions = Counter(), Counter(), Counter(), set()
        for seed in range(6):
            sim = session(seed=seed, density="high", mode="arcade")
            seen = {}
            for _ in range(10):
                sim.tick(150)
                for plane in sim.aircraft:
                    seen[plane.callsign] = plane
            sessions.add(tuple(sorted(seen)))
            for plane in seen.values():
                airlines[plane.airline_icao] += 1
                variants[plane.aircraft_variant_id] += 1
                routes[frozenset((plane.origin, plane.destination))] += 1
        total = sum(airlines.values())
        self.assertEqual(len(sessions), 6)
        self.assertGreaterEqual(len(airlines), 12)
        self.assertGreaterEqual(len(variants), 12)
        self.assertGreaterEqual(len(routes), 25)
        self.assertGreater(airlines["HVN"] + airlines["VJC"], total * 0.3)
        self.assertLess(max(variants.values()), total * 0.4)
        self.assertLess(max(routes.values()), total * 0.25)

    def test_very_large_aircraft_only_use_capable_airports(self):
        sim = session(airport="VVTS")
        a380 = sim.aircraft_variants["A380-800"]
        self.assertFalse(sim.traffic.airport_accepts(a380, "VVTS"))
        self.assertTrue(sim.traffic.airport_accepts(a380, "EGLL"))
        for option in sim.traffic.arrivals + sim.traffic.departures:
            self.assertNotIn("A380-800", [item["variant"]["id"] for item in sim.traffic.fleet(option)])

    def test_sourced_route_restrictions_still_apply_in_sessions(self):
        sim = session(airport="VVTS")
        emirates = [option for option in sim.traffic.arrivals if option.operator == "UAE" and option.origin == "OMDB"]
        self.assertEqual(len(emirates), 1)
        self.assertEqual({item["variant"]["id"] for item in sim.traffic.fleet(emirates[0])}, {"A350-900"})

    def test_night_sessions_shift_the_mix_towards_cargo(self):
        def cargo_share(time_of_day):
            cargo = total = 0
            for seed in range(4):
                sim = session(airport="VHHH", time_of_day=time_of_day, density="very_high", mode="arcade", seed=seed)
                seen = {}
                for _ in range(8):
                    sim.tick(150)
                    for plane in sim.aircraft:
                        seen[plane.callsign] = plane
                total += len(seen)
                cargo += sum(sim.aircraft_variants[p.aircraft_variant_id]["category"] == "cargo" for p in seen.values())
            return cargo / total
        self.assertGreater(cargo_share("night"), cargo_share("midday") + 0.05)


class PositionScopeTests(unittest.TestCase):
    def test_positions_have_different_scope_traffic_and_commands(self):
        tower, approach, enroute = (session(position=name, density="high") for name in ("tower", "approach", "enroute"))
        self.assertLess(tower.radar_range_nm, approach.radar_range_nm)
        self.assertLess(approach.radar_range_nm, enroute.radar_range_nm)
        for sim in (tower, approach, enroute):
            sim.tick(600)
        self.assertTrue(any(plane.movement_domain == "SURFACE" for plane in tower.aircraft))
        self.assertFalse(any(plane.movement_domain == "SURFACE" for plane in approach.aircraft + enroute.aircraft))
        self.assertTrue(all(abs(plane.x) < 30 and abs(plane.y) < 30 for plane in tower.aircraft))
        self.assertTrue(any(plane.flow == "OVF" for plane in enroute.aircraft))
        self.assertFalse(any(plane.flow == "OVF" for plane in tower.aircraft + approach.aircraft))
        self.assertTrue(all(plane.altitude >= 9000 for plane in enroute.aircraft))
        self.assertTrue(all(plane.altitude <= 16000 for plane in approach.aircraft))
        tower_commands = {c for plane in tower.aircraft for c in tower.commands_for(plane)}
        enroute_commands = {c for plane in enroute.aircraft for c in enroute.commands_for(plane)}
        self.assertFalse(tower_commands & {"heading", "altitude", "direct", "handoff"})
        self.assertFalse(enroute_commands & {"taxi", "takeoff", "land", "lineup", "approach"})
        self.assertNotEqual(tower.profile["objectives"], enroute.profile["objectives"])
        self.assertNotEqual(tower.altitude_options(), enroute.altitude_options())

    def test_a_session_cannot_switch_position(self):
        with self.assertRaises(ValueError):
            session().change_game_mode("fir")

    # ---------------------------------------------------------------- tower
    def test_tower_departure_taxi_lineup_takeoff_and_automatic_transfer(self):
        sim = quiet(session(position="tower"))
        plane = sim.spawn("departure")
        self.assertEqual((plane.phase, plane.request, plane.movement_domain), ("PARKED", "TAXI", "SURFACE"))
        self.assertEqual(sim.commands_for(plane), ["taxi"])
        with self.assertRaises(ValueError):
            sim.clear_takeoff(plane.callsign)
        with self.assertRaises(ValueError):
            sim.issue_heading(plane.callsign, 90)
        sim.transmit_clearance(plane.callsign, sim.issue_taxi(plane.callsign))
        self.assertTrue(run_until(sim, lambda: plane.phase == "HOLD SHORT"))
        self.assertEqual(plane.request, "TAKEOFF")
        self.assertIn("ready for departure", sim.communication_log[-1]["text"])
        sim.line_up(plane.callsign)
        # Occupancy starts when the aircraft physically passes the holding bar, not with the clearance.
        runway = sim.runway_id(plane.surface_runway)
        self.assertIsNone(sim.ground.occupant(runway))
        self.assertTrue(run_until(sim, lambda: sim.ground.occupant(runway) == plane.callsign, 60))
        self.assertTrue(run_until(sim, lambda: plane.phase == "LINED UP", 120))
        sim.clear_takeoff(plane.callsign)
        self.assertTrue(run_until(sim, lambda: plane.movement_domain == "AIR"))
        self.assertTrue(run_until(sim, lambda: plane.control == "RELEASED"))
        self.assertIsNone(sim.ground.occupant(runway))
        self.assertEqual((sim.stats["departures"], sim.stats["handled"]), (1, 1))
        self.assertGreater(sim.score, 0)
        self.assertTrue(run_until(sim, lambda: sim.get(plane.callsign) is None))

    def test_tower_arrival_lands_vacates_and_taxis_to_a_stand(self):
        sim = quiet(session(position="tower"))
        plane = sim.spawn("arrival")
        self.assertTrue(plane.established)
        self.assertEqual(plane.request, "LANDING")
        self.assertIn("land", sim.commands_for(plane))
        text = sim.clear_landing(plane.callsign)
        self.assertIn("cleared to land", text)
        self.assertTrue(run_until(sim, lambda: plane.phase == "ROLLOUT"))
        self.assertEqual(sim.runway_occupied_by, plane.callsign)
        self.assertTrue(run_until(sim, lambda: plane.phase == "VACATED"))
        self.assertIsNone(sim.runway_occupied_by)
        self.assertEqual((sim.stats["landings"], plane.request), (1, "TAXI_IN"))
        sim.issue_taxi(plane.callsign)

        def at_gate():
            if plane.request == "CROSS":
                sim.clear_crossing(plane.callsign)
            return plane.phase == "AT GATE"
        self.assertTrue(run_until(sim, at_gate))
        self.assertTrue(run_until(sim, lambda: sim.get(plane.callsign) is None))

    def test_tower_arrival_without_clearance_goes_around_and_costs_points(self):
        sim = quiet(session(position="tower"))
        plane = sim.spawn("arrival")
        self.assertTrue(run_until(sim, lambda: plane.phase == "GO AROUND"))
        self.assertEqual(sim.stats["go_around"], 1)
        self.assertLess(sim.score, 0)
        self.assertGreater(plane.assigned_altitude, 2000)

    def test_tower_protects_the_runway(self):
        sim = quiet(session(position="tower"))
        sim.set_runway("25L")                                   # departures and arrivals on the same runway
        departure = sim.spawn("departure")
        sim.issue_taxi(departure.callsign)
        run_until(sim, lambda: departure.phase == "HOLD SHORT")
        arrival = sim.spawn("arrival")
        run_until(sim, lambda: sim.final_geometry(arrival.approach_runway, arrival.x, arrival.y)[0] < 2.0)
        with self.assertRaisesRegex(ValueError, "short final"):
            sim.clear_takeoff(departure.callsign)
        sim.clear_landing(arrival.callsign)
        run_until(sim, lambda: arrival.phase == "ROLLOUT")
        with self.assertRaisesRegex(ValueError, "occupied"):
            sim.line_up(departure.callsign)

    # ---------------------------------------------------------------- approach
    def test_approach_arrival_must_be_accepted_then_captures_the_ils_and_goes_to_tower(self):
        sim = quiet(session(position="approach"))
        plane = sim.spawn("arrival")
        self.assertEqual(plane.control, "PENDING")
        self.assertEqual(sim.commands_for(plane), ["accept"])
        self.assertEqual(sim.communication_log[-1]["speaker"], "COORD")
        with self.assertRaisesRegex(ValueError, "Accept the handoff"):
            sim.issue_heading(plane.callsign, 180)
        sim.accept_handoff(plane.callsign)
        self.assertEqual(plane.control, "OWNED")
        sim.tick(8)
        self.assertEqual(sim.communication_log[-1]["category"], "initial_contact")
        runway = sim.active_runways[0]
        course = sim.runway_headings[runway]
        plane.x, plane.y = sim.final_point(runway, 13.0, 0.6)
        plane.heading = plane.assigned_heading = (course - 20) % 360
        plane.altitude = plane.assigned_altitude = 3000
        plane.navigation_mode, plane.speed, plane.assigned_speed = "VECTOR", 200, 200
        self.assertIn("approach", sim.commands_for(plane))
        sim.clear_approach(plane.callsign)
        self.assertTrue(run_until(sim, lambda: plane.established, 300))
        self.assertTrue(run_until(sim, lambda: plane.control == "RELEASED", 400))
        self.assertEqual(plane.unit_to, sim.hub["tower_name"])
        self.assertEqual(sim.stats["handoffs"], 1)
        _, offset = sim.final_geometry(runway, plane.x, plane.y)
        self.assertLess(abs(offset), 0.3)
        self.assertTrue(run_until(sim, lambda: sim.get(plane.callsign) is None, 400))

    def test_unaccepted_arrival_is_forced_onto_frequency_with_a_penalty(self):
        sim = quiet(session(position="approach"))
        plane = sim.spawn("arrival")
        self.assertTrue(run_until(sim, lambda: plane.control == "OWNED", 400))
        self.assertEqual(sim.stats["late_acceptance"], 1)
        arcade = quiet(session(position="approach", mode="arcade"))
        offered = arcade.spawn("arrival")
        arcade.tick(6)
        self.assertEqual((offered.control, arcade.stats["late_acceptance"]), ("OWNED", 0))

    def test_approach_departure_exits_through_its_gate_or_is_penalised(self):
        good = quiet(session(position="approach"))
        plane = good.spawn("departure")
        self.assertEqual(plane.control, "OWNED")
        good.direct_to(plane.callsign, plane.exit_fix)
        good.issue_altitude(plane.callsign, 11000)
        self.assertTrue(run_until(good, lambda: plane.control == "RELEASED"))
        self.assertEqual((good.stats["handoffs"], good.stats["wrong_exit"]), (1, 0))
        bad = quiet(session(position="approach"))
        stray = bad.spawn("departure")       # left on runway heading at 5,000 ft
        self.assertTrue(run_until(bad, lambda: stray.control == "RELEASED"))
        self.assertEqual(bad.stats["wrong_exit"], 1)

    def test_realistic_mode_requires_a_manual_handoff(self):
        sim = quiet(session(position="approach", mode="realistic", overrides={"readback_errors": False}))
        plane = sim.spawn("departure")
        with self.assertRaisesRegex(ValueError, "too early"):
            sim.handoff(plane.callsign)
        sim.direct_to(plane.callsign, plane.exit_fix)
        sim.issue_altitude(plane.callsign, 11000)
        self.assertTrue(run_until(sim, lambda: sim._distance(plane) > 26 and plane.altitude > 8000))
        sim.transmit_clearance(plane.callsign, sim.handoff(plane.callsign))
        self.assertEqual((plane.control, sim.stats["missed_handoff"]), ("RELEASED", 0))
        missed = quiet(session(position="approach", mode="realistic", overrides={"readback_errors": False}))
        ignored = missed.spawn("departure")
        self.assertTrue(run_until(missed, lambda: ignored.control == "RELEASED"))
        self.assertEqual(missed.stats["missed_handoff"], 1)

    # ---------------------------------------------------------------- en-route
    def test_enroute_overflight_is_accepted_crosses_and_is_handed_off(self):
        sim = quiet(session(position="enroute"))
        plane = sim.spawn("overflight")
        self.assertEqual((plane.control, plane.flow), ("PENDING", "OVF"))
        self.assertGreaterEqual(plane.altitude, 17000)
        eastbound = plane.heading < 180
        self.assertEqual((plane.altitude // 1000) % 2, 1 if eastbound else 0)
        sim.accept_handoff(plane.callsign)
        self.assertIn(plane.exit_fix, sim.direct_options(plane))
        self.assertIn("handoff", sim.commands_for(plane))
        self.assertTrue(run_until(sim, lambda: plane.control == "RELEASED", 3000))
        self.assertEqual((sim.stats["handoffs"], sim.stats["wrong_exit"], sim.stats["missed_handoff"]), (1, 0, 0))
        # Past its old removal point it stays on the display for awareness only, then leaves at the coverage.
        self.assertTrue(run_until(sim, lambda: sim.display_only(plane), 600))
        self.assertNotIn(plane, sim.separation_traffic())
        with self.assertRaisesRegex(ValueError, "transferred"):
            sim.issue_altitude(plane.callsign, 20000)
        self.assertTrue(run_until(sim, lambda: sim.get(plane.callsign) is None, 4000))
        self.assertGreater(sim._distance(plane), sim.radar_coverage_nm - 5)

    def test_enroute_arrival_requests_descent_and_must_be_low_at_the_terminal_boundary(self):
        sim = quiet(session(position="enroute"))
        plane = sim.spawn("arrival")
        sim.accept_handoff(plane.callsign)
        self.assertTrue(run_until(sim, lambda: plane.request.startswith("ALT:"), 3000))
        self.assertEqual(sim.attention()[0][0], plane.callsign)
        sim.issue_altitude(plane.callsign, 15000)
        self.assertEqual(plane.request, "")
        self.assertTrue(run_until(sim, lambda: plane.control == "RELEASED", 3000))
        self.assertEqual(sim.stats["wrong_exit"], 0)
        self.assertEqual(plane.unit_to, sim.hub["approach_name"])
        high = quiet(session(position="enroute", overrides={"pilot_requests": False}))
        ignored = high.spawn("arrival")
        high.accept_handoff(ignored.callsign)
        self.assertTrue(run_until(high, lambda: ignored.control == "RELEASED", 3000))
        self.assertEqual(high.stats["wrong_exit"], 1)

    def test_levels_above_the_aircraft_ceiling_are_refused(self):
        sim = quiet(session(position="enroute"))
        plane = sim.spawn("overflight")
        sim.accept_handoff(plane.callsign)
        plane.aircraft_variant_id = "ATR72-600"
        with self.assertRaisesRegex(ValueError, "ceiling"):
            sim.issue_altitude(plane.callsign, 35000)

    # ---------------------------------------------------------------- shared behaviour
    def test_conflicts_raise_events_and_score_penalties_once(self):
        sim = quiet(session(position="enroute"))
        first, second = sim.spawn("overflight"), None
        for _ in range(20):
            second = sim.spawn("overflight")
            if second is not None:
                break
        for plane in (first, second):
            plane.control, plane.navigation_mode = "OWNED", "VECTOR"
            plane.altitude = plane.assigned_altitude = 35000
        first.x, first.y, first.heading, first.assigned_heading = -20.0, 0.0, 90.0, 90.0
        second.x, second.y, second.heading, second.assigned_heading = 20.0, 0.0, 270.0, 270.0
        sim.drain_events()
        sim.tick(4)
        categories = [event["category"] for event in sim.drain_events()]
        self.assertIn("conflict", categories)
        self.assertEqual(sim.stats["conflict_warning"], 1)
        sim.tick(200)
        self.assertEqual(sim.stats["separation_lost"], 1)
        self.assertEqual(sim.stats["conflict_warning"], 1)
        self.assertLess(sim.score, -250)

    def test_readback_errors_fly_the_wrong_value_until_repeated(self):
        sim = quiet(session(position="approach", mode="realistic", overrides={"readback_errors": True}))
        sim.rules["readback_error_rate"] = 1.0
        plane = sim.spawn("departure")
        sim.transmit_clearance(plane.callsign, sim.issue_heading(plane.callsign, 200))
        self.assertNotEqual(plane.assigned_heading, 200)
        self.assertEqual(plane.pending_error, "HDG:200")
        sim.tick(8)
        entry = sim.communication_log[-1]
        self.assertEqual((entry["speaker"], entry.get("category")), ("PILOT", "readback_error"))
        self.assertNotIn("heading 200", entry["text"])
        self.assertIn((plane.callsign, "Incorrect readback: repeat the instruction"), sim.attention())
        sim.issue_heading(plane.callsign, 200)
        self.assertEqual((plane.assigned_heading, plane.pending_error), (200, ""))

    def test_emergencies_are_announced_and_flagged(self):
        sim = session(position="approach", difficulty="hard", density="high")
        sim.emergency_at = sim.elapsed_seconds + 5
        for plane in sim.aircraft:
            plane.control = "OWNED"
        sim.drain_events()
        sim.tick(8)
        events = [event for event in sim.drain_events() if event["category"] == "emergency"]
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["speak"])
        self.assertEqual(sum(1 for plane in sim.aircraft if plane.emergency), 1)

    def test_wind_shift_changes_the_runway_in_use(self):
        sim = quiet(session(position="tower", difficulty="hard"))
        before = sim.active_runways[0]
        sim.weather_shift_at = sim.elapsed_seconds + 3
        sim.tick(5)
        self.assertNotEqual(sim.active_runways[0], before)
        self.assertEqual(sim.active_runways[0], sim.opposite_end(before))

    def test_session_ends_at_its_time_limit_and_reports_a_summary(self):
        sim = session(duration_min=15, mode="arcade")
        sim.tick(15 * 60 + 30)
        self.assertTrue(sim.finished)
        self.assertEqual(sim.elapsed_seconds, 900)
        summary = sim.summary()
        self.assertEqual(summary["score"], sim.score)
        self.assertTrue(summary["lines"])
        self.assertIn(summary["grade"], ("A", "B", "C", "D", "E", "-"))

    def test_pilot_calls_emit_spoken_events_matching_the_log(self):
        sim = quiet(session(position="tower"))
        sim.drain_events()
        plane = sim.spawn("departure")
        sim.tick(4)
        events = sim.drain_events()
        calls = [event for event in events if event["callsign"] == plane.callsign and event["speak"]]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["category"], "request")
        self.assertEqual(calls[0]["text"], sim.communication_log[-1]["text"])
        self.assertTrue(calls[0]["text"].startswith(plane.spoken_callsign))


class SessionPersistenceTests(unittest.TestCase):
    def test_every_position_round_trips_and_continues_identically(self):
        for position in ("tower", "approach", "enroute"):
            with self.subTest(position=position), TemporaryDirectory() as directory:
                original = session(position=position, mode="realistic", difficulty="hard", density="high", seed=12)
                original.tick(700)
                path = Path(directory) / "session.atc"
                save_session(original, path, {"radar_range_nm": 30.0})
                restored, view = open_session(path)
                self.assertIsInstance(restored, PositionSession)
                self.assertEqual(view, {"radar_range_nm": 30.0})
                self.assertEqual(restored.snapshot(), original.snapshot())
                original.tick(400)
                restored.tick(400)
                self.assertEqual(restored.snapshot(), original.snapshot())

    def test_legacy_saves_still_open_as_the_authored_scenario(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.atc"
            legacy = Simulation(game_mode_id="fir")
            legacy.tick(30)
            save_session(legacy, path)
            restored, _ = open_session(path)
            self.assertNotIsInstance(restored, PositionSession)
            self.assertEqual(restored.snapshot(), legacy.snapshot())

    def test_mismatched_or_damaged_session_saves_are_rejected_without_side_effects(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.atc"
            save_session(session(position="tower"), path)
            with self.assertRaises(SaveFormatError):
                load_session(Simulation(), path)
            other = session(position="approach")
            before = other.snapshot()
            with self.assertRaises(SaveFormatError):
                load_session(other, path)
            self.assertEqual(other.snapshot(), before)
            text = path.read_text(encoding="utf-8").replace('"control": "OWNED"', '"control": "MINE"', 1)
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(SaveFormatError):
                open_session(path)


if __name__ == "__main__":
    unittest.main()
