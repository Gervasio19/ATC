"""Independent departure and arrival runway configuration: allocation, manual and automatic behaviour,
operational restrictions, safety integration and persistence."""
import itertools
import json
import math
import tempfile
import unittest
from pathlib import Path

from atc import runway_config as rc
from atc.config import SessionConfig, hubs
from atc.persistence import load_session, save_session
from atc.session import PositionSession, airport_capabilities, tower_layout_status

NM = 1852.0


def end_pair(runway, low, high, heading, offset_m, length_m=3000.0, guidance=True):
    """Two ends of a straight runway whose centre lies `offset_m` to the right of the origin, measured
    across the runway direction (so equal headings make parallel runways); heading of the low end."""
    ux, uy = math.sin(math.radians(heading)), math.cos(math.radians(heading))
    half = length_m / 2 / NM
    cx, cy = uy * offset_m / NM, -ux * offset_m / NM
    a, b = (cx - ux * half, cy - uy * half), (cx + ux * half, cy + uy * half)
    return [rc.EndInfo(low, runway, heading % 360, length_m, a, b, approach_guidance=guidance),
            rc.EndInfo(high, runway, (heading + 180) % 360, length_m, b, a, approach_guidance=guidance)]


def airport(count, spacing_m=1500.0, heading=90.0):
    ends = []
    for index in range(count):
        ends += end_pair(f"R{index}", f"09{index}", f"27{index}", heading, index * spacing_m,
                         length_m=3000.0 + 100 * (count - index))
    return ends


def propose(ends, wind_from=270.0, wind_kt=10.0, visibility=10.0, closed=None, density="very_high", share=0.55,
            current=None):
    return rc.propose(ends, wind_from=wind_from, wind_kt=wind_kt, visibility_km=visibility, closed=closed or {},
                      density=density, arrival_share=share, current_arrivals=current)


def tower(icao, **values):
    return PositionSession(SessionConfig(position="tower", airport=icao, seed=values.pop("seed", 5), **values))


def approach(icao, **values):
    return PositionSession(SessionConfig(position="approach", airport=icao, seed=values.pop("seed", 5), **values))


def quiet(sim):
    sim.aircraft.clear()
    sim.pending_readbacks.clear()
    sim.next_supplemental_seconds = 10**9
    sim.emergency_at = sim.weather_shift_at = -1
    if sim.real_layout:
        sim.ground.states.clear()
    return sim


# ============================================================================== A. allocation (pure)
class AllocationTests(unittest.TestCase):
    def test_single_runway_serves_both_roles(self):
        config = propose(airport(1)).configuration
        self.assertEqual((config.departure, config.arrival), (("270",), ("270",)))

    def test_two_runways_separate_departures_and_arrivals(self):
        config = propose(airport(2), density="medium").configuration
        self.assertEqual(len(config.departure), 1)
        self.assertEqual(len(config.arrival), 1)
        self.assertTrue(set(config.departure).isdisjoint(config.arrival))
        self.assertTrue(all(end.startswith("27") for end in config.ends))          # into the westerly wind

    def test_four_runways_give_several_runways_per_role(self):
        config = propose(airport(4)).configuration
        self.assertEqual((len(config.departure), len(config.arrival)), (2, 2))

    def test_three_runways_follow_demand_not_a_fixed_ratio(self):
        arrivals_heavy = propose(airport(3), share=0.7).configuration
        departures_heavy = propose(airport(3), share=0.3).configuration
        self.assertEqual((len(arrivals_heavy.arrival), len(arrivals_heavy.departure)), (2, 1))
        self.assertEqual((len(departures_heavy.arrival), len(departures_heavy.departure)), (1, 2))

    def test_density_caps_the_number_of_runways(self):
        self.assertEqual(len(propose(airport(4), density="medium").configuration.ends), 2)
        self.assertEqual(len(propose(airport(4), density="high").configuration.ends), 3)

    def test_only_one_usable_runway_when_the_others_are_closed(self):
        config = propose(airport(3), closed={"R0": "works", "R1": "works"}).configuration
        self.assertEqual((config.departure, config.arrival), (("272",), ("272",)))
        result = propose(airport(2), closed={"R0": "works", "R1": "works"})
        self.assertIsNone(result.configuration)
        self.assertTrue(result.errors)

    def test_closure_redistributes_over_the_remaining_runways(self):
        before = propose(airport(4)).configuration
        after = propose(airport(4), closed={"R0": "inspection"}).configuration
        self.assertTrue(all(not end.endswith("0") for end in after.ends))
        self.assertEqual(len(after.ends), 3)
        self.assertNotEqual(before, after)

    def test_dependent_and_intersecting_runways_are_never_used_together(self):
        # Close parallels (2026-11-25 revision): used together only segregated, never the same role on both.
        close = airport(2, spacing_m=300.0)
        config = propose(close).configuration
        self.assertEqual(len(config.ends), 2)
        self.assertEqual((len(config.departure), len(config.arrival)), (1, 1))
        self.assertTrue(set(config.departure).isdisjoint(config.arrival))
        crossing = end_pair("A", "09", "27", 90.0, 0.0) + end_pair("B", "18", "36", 180.0, 0.0)
        self.assertEqual(len(propose(crossing, wind_from=225.0).configuration.ends), 1)
        refused = rc.validate(close, ["270", "271"], ["271"], wind_from=270.0, wind_kt=5, visibility_km=10, closed={})
        self.assertIsNone(refused.configuration)
        self.assertIn("300 m apart", refused.errors[0])
        self.assertIn("segregated", refused.errors[0])
        # Too close for segregated use, and converging runways: dependent, never together.
        too_close = airport(2, spacing_m=150.0)
        self.assertEqual(len(propose(too_close).configuration.ends), 1)
        self.assertIsNone(rc.validate(too_close, ["270"], ["271"], wind_from=270.0, wind_kt=5, visibility_km=10,
                                      closed={}).configuration)
        converging = end_pair("A", "09", "27", 90.0, 0.0) + end_pair("B", "10", "28", 103.0, 400.0)
        self.assertEqual(rc.relation(converging[0], converging[2], rc.DEFAULT_SETTINGS), rc.DEPENDENT)
        self.assertEqual(len(propose(converging, wind_from=270.0).configuration.ends), 1)

    def test_one_direction_per_runway_and_no_opposite_flows(self):
        ends = airport(2)
        same_runway = rc.validate(ends, ["090"], ["270"], wind_from=None, wind_kt=0, visibility_km=10, closed={})
        self.assertIn("both directions", same_runway.errors[0])
        opposite = rc.validate(ends, ["090"], ["271"], wind_from=None, wind_kt=0, visibility_km=10, closed={})
        self.assertIn("opposite directions", " ".join(opposite.errors))

    def test_wind_and_weather_guidelines(self):
        config = propose(airport(2), wind_from=90.0, wind_kt=12.0).configuration
        self.assertTrue(all(end.startswith("09") for end in config.ends))           # never the 12 kt tailwind
        manual = rc.validate(airport(2), ["270"], ["271"], wind_from=90.0, wind_kt=12.0, visibility_km=10, closed={})
        self.assertIsNotNone(manual.configuration)                                  # allowed, with a warning
        self.assertTrue(any("tailwind 12 kt" in warning for warning in manual.warnings))
        no_ils = end_pair("R0", "090", "270", 90.0, 0.0, guidance=False) + end_pair("R1", "091", "271", 90.0, 1500.0)
        fog = propose(no_ils, visibility=0.8).configuration
        self.assertEqual(fog.arrival, ("271",))                                      # the end with an approach

    def test_demand_changes_respect_the_hysteresis_band(self):
        settings = rc.DEFAULT_SETTINGS
        self.assertEqual(rc.arrival_count(3, 0.55, None, settings), 2)
        self.assertEqual(rc.arrival_count(3, 0.45, 2, settings), 2)          # small drift: no change
        self.assertEqual(rc.arrival_count(3, 0.2, 2, settings), 1)           # material change
        self.assertEqual(rc.arrival_count(1, 0.9, None, settings), 1)

    def test_proposal_is_deterministic(self):
        first = propose(airport(4), wind_from=None)
        second = propose(list(reversed(airport(4))), wind_from=None)
        self.assertEqual(first.configuration, second.configuration)


# ============================================================================== B. session behaviour
class SessionConfigurationTests(unittest.TestCase):
    def test_automatic_initial_configuration_at_each_airport(self):
        for hub in hubs():
            icao = hub["icao"]
            if not tower_layout_status(icao)[0]:
                continue
            with self.subTest(icao=icao):
                sim = tower(icao)
                config = sim.runway_configuration()
                self.assertTrue(config.departure and config.arrival)
                self.assertTrue(set(config.ends) <= set(sim.usable_ends))
                self.assertIn(sim.proposed_runway(), config.ends)
                self.assertEqual(sim.active_runways, config.ends)
                self.assertEqual(tower(icao).runway_configuration(), config)                 # deterministic
        self.assertEqual(len(tower("VHHH").runway_configuration().ends), 1)                    # one usable runway
        egll = tower("EGLL").runway_configuration()
        self.assertTrue(set(egll.departure).isdisjoint(egll.arrival))                          # two runways split

    def test_manual_departure_and_arrival_selections_are_independent(self):
        sim = quiet(tower("EGLL"))
        dep, arr = sim.departure_runways[0], sim.arrival_runways[0]
        sim.set_runway_roles("departure", [arr])
        self.assertEqual((sim.runway_mode("departure"), sim.runway_mode("arrival")), ("manual", "automatic"))
        self.assertEqual(sim.departure_runways, [arr])
        self.assertNotIn(arr, sim.arrival_runways)                     # the automatic role moved out of its way
        sim.set_runway_roles("arrival", [dep])
        self.assertEqual((sim.departure_runways, sim.arrival_runways), ([arr], [dep]))
        sim.set_weather("fair_b")
        sim.set_weather("rain")
        self.assertEqual((sim.departure_runways, sim.arrival_runways), ([arr], [dep]))   # manual persists
        sim.set_runway_roles("departure", None)
        self.assertEqual(sim.runway_mode("departure"), "automatic")
        self.assertEqual(sim.arrival_runways, [dep])

    def test_mixed_mode_on_one_runway_is_a_valid_manual_choice(self):
        sim = quiet(tower("EGLL"))
        end = sim.arrival_runways[0]
        sim.set_runway_configuration([end], [end])
        self.assertEqual(sim.active_runways, [end])
        self.assertEqual(sim.runway_configuration().roles_of(end), ("departure", "arrival"))

    def test_invalid_manual_selections_are_refused_and_change_nothing(self):
        sim = quiet(tower("VVTS"))
        before = (sim.runway_configuration(), dict(sim.runway_manual))
        cases = [(["25R", "25L"], ["25L"], "367 m apart"),                # close parallels, DEP on both
                 (["25L"], ["25L", "25R"], "segregated"),                 # close parallels, ARR on both
                 (["25L"], ["07R"], "both directions"),                   # reciprocal ends of one runway
                 (["07L"], ["25L"], "opposite directions"),
                 (["07L", "25R"], ["25R"], "both directions"),
                 ([], None, "at least one runway"),
                 (["99X"], None, "not a runway end")]
        for departure, arrival, text in cases:
            with self.subTest(departure=departure, arrival=arrival):
                with self.assertRaisesRegex(ValueError, text):
                    sim.set_runway_configuration(departure, arrival)
                self.assertEqual((sim.runway_configuration(), dict(sim.runway_manual)), before)

    def test_closure_reassigns_and_reopening_recovers(self):
        sim = quiet(tower("EGLL"))
        auto = sim.runway_configuration()
        arrival_runway = sim.runway_id(sim.arrival_runways[0])
        text = sim.close_runway(arrival_runway, "inspection")
        self.assertIn("closed", text)
        self.assertEqual(len(sim.active_runways), 1)                         # the other runway takes both roles
        self.assertTrue(all(sim.runway_id(end) != arrival_runway for end in sim.active_runways))
        with self.assertRaisesRegex(ValueError, "closed"):
            sim.set_runway_configuration(None, [auto.arrival[0]])
        with self.assertRaisesRegex(ValueError, "last runway"):
            sim.close_runway(sim.runway_id(sim.active_runways[0]))
        sim.reopen_runway(arrival_runway)
        self.assertEqual(sim.runway_configuration(), auto)

    def test_manual_selection_invalidated_by_a_closure_falls_back_with_a_warning(self):
        sim = quiet(tower("EGLL"))
        end = sim.arrival_runways[0]
        sim.set_runway_configuration(None, [end])
        sim.close_runway(sim.runway_id(end))
        self.assertEqual(sim.runway_mode("arrival"), "automatic")
        self.assertNotIn(end, sim.arrival_runways)
        self.assertTrue(any("ARR selection lost runway" in item["text"] for item in sim.communication_log[-3:]))

    def test_occupied_runway_leaving_use_keeps_the_change_pending(self):
        sim = quiet(tower("EGLL"))
        dep = sim.departure_runways[0]
        arr = sim.arrival_runways[0]
        sim.ground.occupy(sim.runway_id(dep), "XXX")
        with self.assertRaisesRegex(ValueError, "occupied by XXX"):
            sim.close_runway(sim.runway_id(dep))
        sim.set_runway_configuration([arr], [arr])
        self.assertIsNotNone(sim.pending_configuration)
        self.assertIn(dep, sim.departure_runways)                               # still in use while occupied
        sim.ground.release(sim.runway_id(dep), "XXX")
        sim._apply_pending_runways()
        self.assertIsNone(sim.pending_configuration)
        self.assertEqual(sim.active_runways, [arr])

    def test_demand_review_only_changes_on_a_material_shift(self):
        sim = quiet(tower("WSSS", density="very_high"))
        before = sim.runway_configuration()
        sim._next_demand_review = 0
        sim._review_runway_demand()
        self.assertEqual(sim.runway_configuration(), before)                    # no traffic: base mix, no change
        for _ in range(8):
            plane = sim.spawn("departure")
            if plane is not None:
                plane.control = "OWNED"
        self.assertLess(sim.arrival_demand_share(), 0.2)
        sim._next_demand_review = 0
        sim._review_runway_demand()
        after = sim.runway_configuration()
        self.assertGreater(len(after.departure), len(before.departure))

    def test_configuration_survives_save_and_load(self):
        sim = quiet(tower("EGLL"))
        end = sim.arrival_runways[0]
        sim.set_runway_configuration(None, [end])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "roles.atc"
            save_session(sim, path, {})
            restored = quiet(tower("EGLL"))
            restored.set_runway_configuration([end], [end])                   # different before loading
            load_session(restored, path)
            self.assertEqual(restored.runway_configuration(), sim.runway_configuration())
            self.assertEqual(restored.runway_manual, sim.runway_manual)
            raw = json.loads(path.read_text(encoding="utf-8"))
            roles = raw["simulation"]["session"]["runway_roles"]
            self.assertEqual(roles["manual"]["arrival"], [end])
            roles["departure"], roles["arrival"] = ["27L"], ["09L"]           # opposite flows: refused
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(Exception):
                load_session(quiet(tower("EGLL")), path)

    def test_saves_without_roles_keep_their_single_runway(self):
        sim = quiet(tower("EGLL"))
        end = sim.arrival_runways[0]
        sim.set_runway(end)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.atc"
            save_session(sim, path, {})
            raw = json.loads(path.read_text(encoding="utf-8"))
            del raw["simulation"]["session"]["runway_roles"]                    # as written before this change
            path.write_text(json.dumps(raw), encoding="utf-8")
            restored = quiet(tower("EGLL"))
            load_session(restored, path)
            self.assertEqual((restored.departure_runways, restored.arrival_runways), ([end], [end]))
            self.assertEqual(restored.runway_manual, {"departure": [end], "arrival": [end]})


# ============================================================================== C. restrictions
class RestrictionTests(unittest.TestCase):
    def test_runways_failing_geometry_or_unreliable_never_get_a_role(self):
        for icao in ("KJFK", "KATL", "VHHH"):
            sim = tower(icao)
            capabilities = airport_capabilities(icao)
            excluded = set(capabilities.excluded_runways)
            self.assertTrue(excluded)
            for runway in excluded:
                for end in runway.split("/"):
                    self.assertNotIn(end, sim.active_runways)
                    self.assertNotIn(end, [info.end for info in sim.runway_end_infos()])
                    with self.assertRaisesRegex(ValueError, "cannot be selected"):
                        sim.set_runway_configuration([end], None)
            rows = {row["end"]: row for row in sim.runway_status()}
            for runway in excluded:
                self.assertTrue(rows[runway].get("excluded"))

    def test_end_without_departure_and_arrival_access_is_excluded(self):
        sim = tower("YSSY")
        self.assertIn("end 34R", sim.excluded_runways)
        with self.assertRaisesRegex(ValueError, "no usable arrival and departure"):
            sim.set_runway_configuration(None, ["34R"])

    def test_tower_unavailable_and_schematic_sessions_have_no_runway_roles_to_change(self):
        self.assertFalse(tower_layout_status("OMDB")[0])
        sim = approach("OMDB")
        self.assertFalse(sim.real_runways)
        self.assertEqual(sim.departure_runways, sim.arrival_runways)
        for call in (lambda: sim.set_runway_configuration(None, None), lambda: sim.close_runway("12/30")):
            with self.assertRaisesRegex(ValueError, "real airport layout"):
                call()

    def test_aircraft_compatibility_limits_the_runways_offered(self):
        sim = quiet(tower("EGLL"))
        variant = next(iter(sim.aircraft_variants))
        sim.aircraft_variants[variant] = {**sim.aircraft_variants[variant], "minimum_runway_length_ft": 10**6}
        self.assertEqual(sim._compatible(variant, sim.usable_ends), [])
        sim.aircraft_variants[variant] = {**sim.aircraft_variants[variant], "minimum_runway_length_ft": 0}
        self.assertEqual(sim._compatible(variant, sim.usable_ends), list(sim.usable_ends))

    def test_weather_guideline_warnings_for_a_manual_tailwind_choice(self):
        sim = quiet(approach("EGLL"))
        sim.set_weather("rain")
        wind = sim.weather_state["wind_direction_deg"]
        downwind = max(sim.usable_ends, key=lambda end: math.cos(math.radians(wind - sim.runway_headings[end]) + math.pi))
        sim.set_runway_configuration([downwind], [downwind])
        self.assertTrue(any("tailwind" in warning for warning in sim.runway_warnings))
        self.assertEqual(sim.active_runways, [downwind])                       # allowed, not silent


# ============================================================================== D. safety and regression
class SafetyTests(unittest.TestCase):
    def test_no_dependent_or_opposed_runways_are_ever_active_together(self):
        settings = rc.DEFAULT_SETTINGS
        for hub in hubs():
            icao = hub["icao"]
            if not tower_layout_status(icao)[0]:
                continue
            sim = tower(icao, density="very_high")
            infos = {info.end: info for info in sim.runway_end_infos()}
            for preset in ("fair_a", "fair_b", "rain", "fog"):
                sim.set_weather(preset)
                ends = [infos[end] for end in sim.active_runways]
                config = sim.runway_configuration()
                with self.subTest(icao=icao, preset=preset):
                    self.assertEqual(len({info.runway for info in ends}), len(ends))
                    for first, second in itertools.combinations(ends, 2):
                        self.assertFalse(rc.dependent(first, second, settings), (first.end, second.end))
                        self.assertFalse(rc.opposed(first, second, settings), (first.end, second.end))
                        if rc.close_parallel(first, second, settings):          # segregated only
                            self.assertFalse(set(config.roles_of(first.end)) & set(config.roles_of(second.end)),
                                             (first.end, second.end))

    def test_departures_only_use_departure_runways(self):
        sim = quiet(tower("EGLL", seed=6))
        for _ in range(6):
            plane = sim.spawn("departure", prefill=0.5)
            if plane is not None:
                self.assertIn(plane.surface_runway, sim.departure_runways)
                options = sim.taxi_options(plane)
                self.assertTrue(options)
                self.assertTrue(all(option[4:] in sim.departure_runways for option in options))
        # An aircraft holding short of the arrival runway may not take off from it.
        plane = next(p for p in sim.aircraft if p.flow == "DEP")
        plane.surface_runway, plane.phase = sim.arrival_runways[0], "HOLD SHORT"
        with self.assertRaisesRegex(ValueError, "not a departure runway in use"):
            sim._runway_checks(plane, "take off")

    def test_arrivals_only_use_arrival_runways(self):
        sim = quiet(tower("EGLL", seed=6))
        for _ in range(6):
            plane = sim.spawn("arrival", prefill=0.3)
            if plane is not None:
                self.assertIn(plane.approach_runway, sim.arrival_runways)
        app = quiet(approach("EGLL"))
        plane = app.spawn("arrival")
        plane.control = "OWNED"
        with self.assertRaisesRegex(ValueError, "not an arrival runway in use"):
            app.clear_approach(plane.callsign, app.departure_runways[0])
        app.clear_approach(plane.callsign)
        self.assertIn(plane.approach_runway, app.arrival_runways)

    def test_runway_occupancy_stays_shared_across_roles(self):
        sim = quiet(tower("EGLL"))
        arr = sim.arrival_runways[0]
        plane = sim.spawn("arrival", prefill=0.2)
        self.assertEqual(plane.approach_runway, arr)
        sim.ground.occupy(sim.runway_id(arr), "CROSSER")          # e.g. a departure crossing the arrival runway
        while sim.final_geometry(arr, plane.x, plane.y)[0] > 1.9:
            plane.x, plane.y = sim.final_point(arr, sim.final_geometry(arr, plane.x, plane.y)[0] - 0.2)
        with self.assertRaisesRegex(ValueError, "occupied by CROSSER"):
            sim.clear_landing(plane.callsign)

    def test_closing_a_runway_sends_its_arrivals_around(self):
        sim = quiet(tower("EGLL"))
        plane = sim.spawn("arrival", prefill=0.5)
        runway = sim.runway_id(plane.approach_runway)
        sim.close_runway(runway)
        self.assertEqual(plane.phase, "GO AROUND")
        with self.assertRaises(ValueError):
            sim.clear_landing(plane.callsign)

    def test_committed_arrivals_keep_their_runway_when_roles_change(self):
        sim = quiet(tower("EGLL"))
        plane = sim.spawn("arrival", prefill=0.5)
        runway = plane.approach_runway
        dep = sim.departure_runways[0]
        sim.set_runway_configuration([runway], [dep])               # roles swapped
        self.assertEqual(plane.approach_runway, runway)              # established: committed, not moved
        sim.clear_landing(plane.callsign)
        self.assertTrue(plane.landing_cleared)

    def test_role_change_waits_while_an_aircraft_is_lined_up_on_the_runway(self):
        # Acceptance review 2026-11-25 (defect D1): a role swap used to apply at once and strand an aircraft
        # lined up on a runway that was no longer a departure runway.
        from test_ground import depart_to_holding_point, run_until
        sim = quiet(tower("EGLL", seed=6))
        dep, arr = sim.departure_runways[0], sim.arrival_runways[0]
        plane = sim.spawn("departure", prefill=0.5)
        self.assertTrue(depart_to_holding_point(sim, plane))
        sim.line_up(plane.callsign)
        self.assertTrue(run_until(sim, lambda: sim.ground.occupant(sim.runway_id(dep)) == plane.callsign, 120))
        sim.set_runway_configuration([arr], [dep])
        self.assertIsNotNone(sim.pending_configuration)
        self.assertIn(dep, sim.departure_runways)                     # unchanged while it is lined up
        sim.clear_takeoff(plane.callsign)
        self.assertTrue(run_until(sim, lambda: sim.pending_configuration is None, 300))
        self.assertEqual((sim.departure_runways, sim.arrival_runways), ([arr], [dep]))

    def test_a_take_off_clearance_also_holds_the_change_and_blocks_a_closure(self):
        # Defect D2: a runway reserved by an outstanding take-off clearance could be closed.
        from test_ground import depart_to_holding_point
        sim = quiet(tower("EGLL", seed=6))
        plane = sim.spawn("departure", prefill=0.5)
        self.assertTrue(depart_to_holding_point(sim, plane))
        sim.clear_takeoff(plane.callsign)
        runway = sim.runway_id(plane.surface_runway)
        self.assertIsNone(sim.ground.occupant(runway))
        with self.assertRaisesRegex(ValueError, f"reserved for {plane.callsign}"):
            sim.close_runway(runway)
        self.assertNotIn(runway, sim.closed_runways)
        sim.set_runway_configuration([sim.arrival_runways[0]], [plane.surface_runway])
        self.assertIsNotNone(sim.pending_configuration)            # reserved: the swap waits as well

    def test_closure_beside_a_busy_runway_is_partial_or_refused_never_unsafe(self):
        sim = quiet(tower("WSSS", density="very_high"))
        busy_runway = sim.runway_id("20C")
        sim._runway_busy = lambda runway: ("occupied", "XXX") if runway == busy_runway else None
        # Closing 20R while 20C (busy) would lose its arrival role: 20R leaves at once, the rest waits.
        sim._roles = rc.Configuration(("20L",), ("20C", "20R"))
        sim._desired_configuration = lambda current=None: (rc.Configuration(("20C",), ("20L",)), [])
        sim.close_runway(sim.runway_id("20R"))
        self.assertEqual(sim.runway_configuration(), rc.Configuration(("20L",), ("20C",)))
        self.assertEqual(sim.pending_configuration, rc.Configuration(("20C",), ("20L",)))
        # A closure that would leave a role empty while the busy runway loses its role is refused, unchanged.
        other = quiet(tower("WSSS", density="very_high"))
        other._runway_busy = sim._runway_busy
        other._roles = rc.Configuration(("20R",), ("20C",))
        other._desired_configuration = lambda current=None: (rc.Configuration(("20L",), ("20L",)), [])
        with self.assertRaisesRegex(ValueError, "cannot be closed now"):
            other.close_runway(other.runway_id("20R"))
        self.assertEqual((other.closed_runways, other.runway_configuration()), ({}, rc.Configuration(("20R",), ("20C",))))

    def test_departure_routes_to_a_departure_runway_include_runway_crossings(self):
        sim = quiet(tower("EGLL", seed=6))
        checked = 0
        for _ in range(10):
            plane = sim.spawn("departure", prefill=0.5)
            if plane is None:
                continue
            sim.issue_taxi(plane.callsign)
            state = sim.ground.states[plane.callsign]
            self.assertEqual(state.route.runway_end, plane.surface_runway)
            for runway_id, *_ in state.route.crossings:
                self.assertIn(runway_id, sim.surface.runways)          # crossings carried by the route
            checked += 1
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
