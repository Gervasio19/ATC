"""Tower gameplay on the real airport layout (increment 3): ground movement, taxi speeds, holding,
runway crossings and occupancy, conflict handling, stands, all Tower-playable airports, and saves."""
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from atc.airportdata.schema import load_layout
from atc.config import SessionConfig, hubs
from atc.persistence import SaveFormatError, load_session, open_session, save_session
from atc.session import PositionSession, airport_capabilities, runway_geometry_checks, taxi_performance, tower_layout_status
from atc.surface.ground import GroundPath, GroundState, TaxiPerformance
from atc.surface.safety import check_route
from atc.surface.surface import INCOMPATIBLE, NM_M

PLAYABLE = [hub["icao"] for hub in hubs() if load_layout(hub["icao"])["validation"]["tower_playable"]]
TOWER = [hub["icao"] for hub in hubs() if tower_layout_status(hub["icao"])[0]]       # available or restricted
RESTRICTED = ("VTBS", "VHHH", "KJFK", "KATL")
# The importer's classification, which this milestone must not change.
CLASSIFICATION = {"VVTS": "approximate", "VVNB": "approximate", "WSSS": "approximate", "VTBS": "critical_failure",
                  "VHHH": "critical_failure", "RJTT": "approximate", "VIDP": "approximate", "EGLL": "approximate",
                  "EDDF": "approximate", "OMDB": "critical_failure", "KJFK": "critical_failure",
                  "KATL": "critical_failure", "YSSY": "approximate", "FAOR": "approximate", "SBGR": "approximate"}
LEGACY = Path(__file__).parent / "data" / "legacy"


def tower(airport="VVTS", seed=5, **extra) -> PositionSession:
    return PositionSession(SessionConfig(position="tower", airport=airport, seed=seed, **extra))


def quiet(sim: PositionSession) -> PositionSession:
    sim.aircraft.clear()
    sim.pending_readbacks.clear()
    sim.next_supplemental_seconds = 10**9
    sim.emergency_at = -1
    sim.weather_shift_at = -1
    sim.ground.states.clear()
    sim.ground.runway_occupancy.clear()
    sim.parked_aircraft.clear()                 # an empty airport: no initial parked traffic either
    sim.ground.parked_stands.clear()
    sim._sync_occupancy()
    return sim


def run_until(sim, condition, limit=3000, each=None):
    for _ in range(limit):
        if condition():
            return True
        sim.tick()
        if each:
            each()
    return condition()


def distance_to_polyline(x, y, points) -> float:
    best = math.inf
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = 0.0 if length == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length))
        best = min(best, math.hypot(x - (ax + t * dx), y - (ay + t * dy)))
    return best


def answer_crossings(sim, plane):
    def each():
        if plane.request == "CROSS":
            sim.clear_crossing(plane.callsign)
    return each


def depart_to_holding_point(sim, plane):
    sim.issue_taxi(plane.callsign)
    return run_until(sim, lambda: plane.phase == "HOLD SHORT", 4000, answer_crossings(sim, plane))


class MovementTests(unittest.TestCase):
    def test_aircraft_follow_the_taxiway_geometry_smoothly(self):
        sim = quiet(tower())
        plane = sim.spawn("departure")
        sim.issue_taxi(plane.callsign)
        info = sim.ground.info(plane.callsign)
        perf = sim.ground.perf
        previous = (plane.x, plane.y, plane.heading)
        for _ in range(400):
            sim.tick()
            if plane.phase != "TAXIING":
                break
            # On the route polyline (no corner cutting, no off-route jumps).
            self.assertLess(distance_to_polyline(plane.x, plane.y, info.path.points) * NM_M, 0.01)
            # Continuous: never further than one second at the current speed (plus acceleration).
            step = math.hypot(plane.x - previous[0], plane.y - previous[1])
            self.assertLessEqual(step, (plane.speed + perf.accel_kt_s) / 3600.0 + 1e-9)
            # Smooth turns: heading changes at most the configured rate per second.
            turn = abs((plane.heading - previous[2] + 180) % 360 - 180)
            self.assertLessEqual(turn, perf.heading_rate_deg_s + 1e-9)
            previous = (plane.x, plane.y, plane.heading)
        self.assertEqual(plane.phase, "HOLD SHORT")

    def test_heading_follows_the_local_route_direction(self):
        path = GroundPath([([(0.0, 0.0), (0.0, 0.2), (0.2, 0.2)], "taxiway")])
        window = 10 / NM_M
        self.assertAlmostEqual(path.heading_at(0.1, window), 0.0, places=6)          # northbound leg
        self.assertAlmostEqual(path.heading_at(0.3, window), 90.0, places=6)         # eastbound leg
        self.assertAlmostEqual(path.heading_at(0.2, window), 45.0, places=6)         # corner: in between
        sim = quiet(tower())
        plane = sim.spawn("departure")
        sim.issue_taxi(plane.callsign)
        info = sim.ground.info(plane.callsign)
        aligned = 0
        for _ in range(300):
            sim.tick()
            if plane.phase != "TAXIING" or plane.speed < 8:
                continue
            target = info.path.heading_at(sim.ground.states[plane.callsign].progress_nm, window)
            aligned += abs((plane.heading - target + 180) % 360 - 180) < 10
        self.assertGreater(aligned, 50)

    def test_position_and_heading_use_the_radar_coordinate_system(self):
        sim = quiet(tower())
        plane = sim.spawn("departure")
        stand = sim.surface.stands[sim.ground.states[plane.callsign].stand]
        node = sim.surface.nodes[stand.node]
        self.assertEqual((plane.x, plane.y), (node.x, node.y))       # the same projected world NM
        layout = load_layout("VVTS")
        raw = next(row for row in layout["nodes"] if row["id"] == stand.node)
        self.assertEqual(sim.world.project(raw["lat"], raw["lon"]), (node.x, node.y))


class SpeedTests(unittest.TestCase):
    def test_speeds_depend_on_area_aircraft_and_curvature(self):
        perf = taxi_performance()
        self.assertGreater(perf.base_speed("taxiway", "narrowbody"), perf.base_speed("taxilane", "narrowbody"))
        self.assertGreater(perf.base_speed("taxilane", "narrowbody"), perf.base_speed("stand", "narrowbody"))
        self.assertLess(perf.base_speed("taxiway", "very_large"), perf.base_speed("taxiway", "narrowbody"))
        self.assertEqual(perf.base_speed("taxiway", "unknown-category"),
                         perf.speed_kt["taxiway"] * perf.unknown_category_factor)         # conservative default
        corner = GroundPath([([(0.0, 0.0), (0.0, 0.1), (0.1, 0.1)], "taxiway")])
        gentle = GroundPath([([(0.0, 0.0), (0.0, 0.1), (0.02, 0.2)], "taxiway")])
        (_, sharp), = corner.turn_limits(perf)
        (_, soft), = gentle.turn_limits(perf)
        self.assertLess(sharp, soft)
        self.assertLess(sharp, perf.speed_kt["taxiway"])
        self.assertGreaterEqual(sharp, perf.min_turn_speed_kt)

    def test_taxi_speed_stays_within_area_limits_and_slows_for_turns(self):
        sim = quiet(tower("EGLL", seed=3))
        plane = sim.spawn("departure")
        sim.issue_taxi(plane.callsign)
        info = sim.ground.info(plane.callsign)
        perf = sim.ground.perf
        factor = perf.factor(sim._category(plane))
        top = 0.0
        for _ in range(900):
            sim.tick()
            if plane.phase != "TAXIING":
                break
            s = sim.ground.states[plane.callsign].progress_nm
            kind = info.path.kind_at(s)
            self.assertLessEqual(plane.speed, perf.base_speed(kind, sim._category(plane)) + perf.accel_kt_s + 1e-9)
            top = max(top, plane.speed)
            for s_c, v_c in info.path.turn_limits(perf):
                if abs(s_c - s) * NM_M < 1.0:
                    # The limit applies where the speed is chosen: at most one step (+ the 1 m window) before the vertex.
                    step_m = plane.speed * 1852 / 3600
                    bound = math.sqrt((v_c * 1852 / 3600) ** 2 + 2 * perf.planning_decel_ms2 * (step_m + 1.0)) * 3600 / 1852
                    self.assertLessEqual(plane.speed, bound + 1e-6)
        self.assertGreater(top, perf.speed_kt["taxilane"] * factor)                    # reaches taxiway speed

    def test_configuration_is_validated(self):
        raw = dict(json.loads(Path("data/gameplay_profiles.json").read_text(encoding="utf-8"))["surface_movement"])
        raw.pop("note")
        TaxiPerformance.from_profile(raw)
        with self.assertRaises(ValueError):
            TaxiPerformance.from_profile({**raw, "separation_m": 0})
        with self.assertRaises(ValueError):
            TaxiPerformance.from_profile({**raw, "speed_kt": {"taxiway": 20}})


class DepartureTests(unittest.TestCase):
    def test_automatic_route_is_the_routers_shortest_safe_route(self):
        sim = quiet(tower())
        plane = sim.spawn("departure")
        stand = sim.ground.states[plane.callsign].stand
        sim.issue_taxi(plane.callsign)
        route = sim.ground.states[plane.callsign].route
        expected = sim.router.to_departure(stand, sim.departure_runways[0])
        self.assertEqual((route.nodes, route.edges), (expected.nodes, expected.edges))
        self.assertEqual(check_route(sim.surface, route), [])

    def test_stops_before_the_actual_holding_bar_then_lines_up_and_departs(self):
        sim = quiet(tower())
        plane = sim.spawn("departure")
        self.assertTrue(depart_to_holding_point(sim, plane))
        state, info = sim.ground.states[plane.callsign], sim.ground.info(plane.callsign)
        hold = sim.surface.holds[state.route.nodes[-1]]
        runway = sim.runway_id(plane.surface_runway)
        self.assertIn(runway, hold.protects)                                       # a mapped/synthesised bar of this runway
        self.assertAlmostEqual((info.bar_s - state.progress_nm) * NM_M, sim.ground.perf.hold_stop_m, places=6)
        node = sim.surface.nodes[hold.node]
        self.assertGreater(math.hypot(plane.x - node.x, plane.y - node.y) * NM_M, 9.0)
        self.assertEqual((plane.speed, plane.request), (0.0, "TAKEOFF"))
        sim.tick(60)
        self.assertEqual(plane.phase, "HOLD SHORT")                                # waits for the clearance
        self.assertIsNone(sim.ground.occupant(runway))
        sim.line_up(plane.callsign)
        self.assertIsNone(sim.ground.occupant(runway))                             # not yet on the runway
        self.assertTrue(run_until(sim, lambda: sim.ground.occupant(runway) == plane.callsign, 60))
        self.assertGreater(sim.ground.states[plane.callsign].progress_nm, info.bar_s)
        self.assertTrue(run_until(sim, lambda: plane.phase == "LINED UP", 120))
        self.assertAlmostEqual(plane.heading, sim.runway_headings[plane.surface_runway], delta=2.0)
        sim.clear_takeoff(plane.callsign)
        self.assertTrue(run_until(sim, lambda: plane.movement_domain == "AIR", 200))
        self.assertEqual(sim.ground.occupant(runway), plane.callsign)               # until the take-off transition ends
        self.assertTrue(run_until(sim, lambda: sim.ground.occupant(runway) is None, 200))
        self.assertGreaterEqual(plane.altitude, 300)

    def test_take_off_clearance_from_the_holding_point_is_a_rolling_take_off(self):
        sim = quiet(tower())
        plane = sim.spawn("departure")
        self.assertTrue(depart_to_holding_point(sim, plane))
        sim.clear_takeoff(plane.callsign)
        self.assertEqual(plane.phase, "LINING UP")
        phases = set()
        self.assertTrue(run_until(sim, lambda: plane.phase == "TAKEOFF ROLL", 200, lambda: phases.add(plane.phase)))
        self.assertNotIn("LINED UP", phases)
        self.assertGreater(plane.speed, 0)

    def test_unauthorised_runway_entry_is_impossible(self):
        sim = quiet(tower())
        plane = sim.spawn("departure")
        with self.assertRaises(ValueError):
            sim.clear_takeoff(plane.callsign)
        with self.assertRaises(ValueError):
            sim.line_up(plane.callsign)
        self.assertTrue(depart_to_holding_point(sim, plane))
        info = sim.ground.info(plane.callsign)
        for _ in range(300):
            sim.tick()
            self.assertLess(sim.ground.states[plane.callsign].progress_nm, info.bar_s)

    def test_take_off_and_line_up_refused_while_the_runway_is_occupied_or_reserved(self):
        sim = quiet(tower())
        first, second = sim.spawn("departure"), sim.spawn("departure")
        self.assertTrue(depart_to_holding_point(sim, first))
        # The second departure holds a line-up clearance for the same runway (it is still taxiing).
        sim.issue_taxi(second.callsign)
        sim.ground.states[second.callsign].clearance = "lineup"
        with self.assertRaisesRegex(ValueError, f"reserved for {second.callsign}"):
            sim.clear_takeoff(first.callsign)
        with self.assertRaisesRegex(ValueError, f"reserved for {second.callsign}"):
            sim.line_up(first.callsign)
        sim.ground.states[second.callsign].clearance = "taxi"
        sim.ground.occupy(sim.runway_id(first.surface_runway), second.callsign)
        with self.assertRaisesRegex(ValueError, f"occupied by {second.callsign}"):
            sim.line_up(first.callsign)
        sim.ground.release(sim.runway_id(first.surface_runway), second.callsign)
        sim.line_up(first.callsign)
        self.assertEqual(first.phase, "LINING UP")


class ReroutingTests(unittest.TestCase):
    def test_atc_can_change_the_departure_runway_while_taxiing(self):
        sim = quiet(tower())
        plane = sim.spawn("departure")
        sim.issue_taxi(plane.callsign)
        sim.tick(60)
        before = (plane.x, plane.y)
        # Taxi clearances go to departure runways in use (2026-11-25): ATC changes the departure runway
        # first, then re-routes the taxiing aircraft to it.
        new_end = next(end for end in sim.usable_ends if end != plane.surface_runway)
        sim.set_runway_configuration([new_end], None)
        other = f"RWY:{new_end}"
        self.assertIn(other, sim.taxi_options(plane))
        text = sim.issue_taxi(plane.callsign, other)
        self.assertIn(f"runway {other[4:]}", text)
        state = sim.ground.states[plane.callsign]
        self.assertEqual(state.route.runway_end, other[4:])
        self.assertEqual(plane.surface_runway, other[4:])
        self.assertEqual(check_route(sim.surface, state.route), [])
        self.assertAlmostEqual(math.dist(sim.ground.position(plane.callsign), before), 0.0, places=9)  # no jump
        self.assertTrue(run_until(sim, lambda: plane.phase == "HOLD SHORT", 3000, answer_crossings(sim, plane)))
        self.assertIn(sim.runway_id(other[4:]), sim.surface.holds[state.route.nodes[-1]].protects)

    def test_stopped_aircraft_never_turns_round_and_never_reroutes_inside_a_runway_area(self):
        # Product Owner decision 2026-11-22: no turnaround without taxiway width and swept-body validation;
        # the layouts have no widths, so a re-route that would need one is refused with the reason.
        sim = quiet(tower())
        plane = sim.spawn("departure")
        self.assertTrue(depart_to_holding_point(sim, plane))
        route = sim.ground.states[plane.callsign].route
        new_end = next(end for end in sim.usable_ends if end != plane.surface_runway)
        sim.set_runway_configuration([new_end], None)               # departures now use another runway
        other = f"RWY:{new_end}"
        self.assertEqual(len(sim.ground.reroute_start(plane.callsign, allow_turnaround=True)), 1)   # forward only
        with self.assertRaisesRegex(ValueError, "turning round is not permitted.*width data.*another instruction"):
            sim.issue_taxi(plane.callsign, other)                # would need the turn-round from the holding point
        self.assertIs(sim.ground.states[plane.callsign].route, route)          # nothing changed
        self.assertFalse(sim.ground.turnaround_permitted(plane.callsign))
        # On the runway (lining up), no taxi re-route is accepted.
        sim2 = quiet(tower())
        plane2 = sim2.spawn("departure")
        self.assertTrue(depart_to_holding_point(sim2, plane2))
        sim2.line_up(plane2.callsign)
        run_until(sim2, lambda: sim2.runway_occupied_by == plane2.callsign, 60)
        self.assertEqual(sim2.ground.reroute_start(plane2.callsign, allow_turnaround=True), [])

    def test_reroutes_can_avoid_edges_where_other_aircraft_stand(self):
        sim = quiet(tower("EGLL", seed=3))
        plane = sim.spawn("departure")
        stand = sim.surface.stands[sim.ground.states[plane.callsign].stand]
        plain = sim.router.departure_from(stand.node, None, sim.active_runways[0])
        avoid = frozenset(plain.edges[2:4])
        around = sim.router.departure_from(stand.node, None, sim.active_runways[0], avoid=avoid)
        if around is not None:
            self.assertFalse(set(around.edges) & avoid)
            self.assertEqual(check_route(sim.surface, around), [])
            self.assertGreaterEqual(around.length_nm, plain.length_nm)

    def test_hold_position_and_continue(self):
        sim = quiet(tower())
        plane = sim.spawn("departure")
        sim.issue_taxi(plane.callsign)
        sim.tick(40)
        sim.hold_position(plane.callsign)
        self.assertIn("continue_taxi", sim.commands_for(plane))
        self.assertTrue(run_until(sim, lambda: plane.speed == 0, 30))
        where = sim.ground.states[plane.callsign].progress_nm
        sim.tick(30)
        self.assertEqual(sim.ground.states[plane.callsign].progress_nm, where)
        self.assertEqual(sim.ground.states[plane.callsign].clearance, "taxi")     # the clearance is kept
        sim.continue_taxi(plane.callsign)
        sim.tick(10)
        self.assertGreater(sim.ground.states[plane.callsign].progress_nm, where)


class CrossingTests(unittest.TestCase):
    def setUp(self):
        # VVNB: departures to 11L cross 11R on the way from the terminal.
        self.sim = quiet(tower("VVNB", seed=4))
        self.sim.active_runways = ["11L"]
        self.plane = self.sim.spawn("departure")
        self.sim.issue_taxi(self.plane.callsign, "RWY:11L")
        self.runway = self.sim.runway_id("11R")
        self.assertIn(self.runway, [item[0] for item in self.sim.ground.states[self.plane.callsign].route.crossings])

    def test_aircraft_hold_short_of_a_crossing_until_cleared(self):
        sim, plane = self.sim, self.plane
        self.assertTrue(run_until(sim, lambda: plane.request == "CROSS", 2000))
        info = sim.ground.info(plane.callsign)
        hold_s = next(item[1] for item in info.crossings if item[0] == self.runway)
        # 10 m before the holding point, or earlier where that point is inside the runway's separation
        # envelope (this one is): the protected holding point.
        progress = sim.ground.states[plane.callsign].progress_nm
        protected = sim.ground.hold_point(info, self.runway, hold_s, sim._footprint(plane))
        self.assertAlmostEqual(progress, protected, places=9)
        self.assertLessEqual((hold_s - progress) * NM_M, sim.ground.perf.hold_stop_m + 400.0)
        self.assertGreaterEqual((hold_s - progress) * NM_M, sim.ground.perf.hold_stop_m - 1e-6)
        self.assertTrue(sim.ground.outside_runway_envelope(sim.ground.pose_of(plane), sim._footprint(plane), self.runway))
        sim.tick(60)
        self.assertEqual(plane.speed, 0)
        self.assertIsNone(sim.ground.occupant(self.runway))
        self.assertIn("cross", sim.commands_for(plane))
        self.assertIn("cross runway 11R", sim.clear_crossing(plane.callsign))
        self.assertEqual(plane.request, "")
        self.assertTrue(run_until(sim, lambda: sim.ground.occupant(self.runway) == plane.callsign, 60))
        far = next(item[2] for item in info.crossings if item[0] == self.runway)
        # Occupied all the way across, released only after the far-side holding point.
        while sim.ground.occupant(self.runway) == plane.callsign:
            self.assertLess(sim.ground.states[plane.callsign].progress_nm,
                            far + sim.ground.perf.vacate_release_m / NM_M + 1e-9)
            sim.tick()
        self.assertGreaterEqual(sim.ground.states[plane.callsign].progress_nm, far + sim.ground.perf.vacate_release_m / NM_M)
        self.assertNotIn(self.runway, sim.ground.states[plane.callsign].crossings)

    def test_crossing_refused_while_the_runway_is_in_use(self):
        sim, plane = self.sim, self.plane
        self.assertTrue(run_until(sim, lambda: plane.request == "CROSS", 2000))
        sim.ground.occupy(self.runway, "XXX")
        with self.assertRaisesRegex(ValueError, "occupied by XXX"):
            sim.clear_crossing(plane.callsign)
        sim.ground.release(self.runway, "XXX")
        arrival = sim.spawn("arrival")
        arrival.approach_runway = "11R"
        arrival.x, arrival.y = sim.final_point("11R", 2.0)
        with self.assertRaisesRegex(ValueError, "short final"):
            sim.clear_crossing(plane.callsign)

    def test_a_crossing_clearance_reserves_the_runway_for_other_clearances(self):
        sim, plane = self.sim, self.plane
        self.assertTrue(run_until(sim, lambda: plane.request == "CROSS", 2000))
        sim.clear_crossing(plane.callsign)
        self.assertEqual(sim._runway_user(self.runway), ("reserved", plane.callsign))


class ArrivalTests(unittest.TestCase):
    def land(self, sim):
        plane = sim.spawn("arrival")
        sim.clear_landing(plane.callsign)
        self.assertTrue(run_until(sim, lambda: plane.phase == "ROLLOUT", 600))
        return plane

    def test_lands_rolls_out_and_vacates_through_a_real_exit(self):
        sim = quiet(tower())
        plane = self.land(sim)
        end, runway = plane.surface_runway, sim.runway_id(plane.surface_runway)
        state = sim.ground.states[plane.callsign]
        exit_node = state.route.nodes[0]
        access = next(a for a in sim.surface.exits(end) if a.node == exit_node)
        self.assertGreaterEqual(access.along_m[end], 0.35 * sim.surface.runway_of_end(end).length_nm * NM_M)
        self.assertEqual(sim.ground.occupant(runway), plane.callsign)
        info = sim.ground.info(plane.callsign)
        while plane.phase == "ROLLOUT":
            self.assertEqual(sim.ground.occupant(runway), plane.callsign)            # no premature release
            sim.tick()
        self.assertIsNone(sim.ground.occupant(runway))
        self.assertGreaterEqual(state.progress_nm, info.vacate_s + sim.ground.perf.vacate_release_m / NM_M)
        self.assertEqual((plane.phase, plane.request), ("VACATED", "TAXI_IN"))
        sim.tick(60)
        self.assertEqual(plane.phase, "VACATED")                                    # waits for its stand
        self.assertFalse(state.stand_assigned)

    def test_stand_is_proposed_compatible_assigned_by_atc_and_occupied(self):
        sim = quiet(tower())
        plane = self.land(sim)
        run_until(sim, lambda: plane.phase == "VACATED", 600)
        state = sim.ground.states[plane.callsign]
        wingspan = sim._wingspan(plane)
        self.assertEqual(sim.surface.stands[state.stand].size.accepts(wingspan), "compatible_approximate")
        options = sim.taxi_options(plane)
        self.assertEqual(options[0], f"STAND:{state.stand}")
        for option in options:
            self.assertNotEqual(sim.surface.stands[option[6:]].size.accepts(wingspan), INCOMPATIBLE)
        chosen = options[1][6:]
        text = sim.issue_taxi(plane.callsign, options[1])
        self.assertIn("taxi to stand", text)
        self.assertEqual((state.stand, sim.ground.states[plane.callsign].stand_assigned), (chosen, True))
        self.assertEqual(sim.ground.stand_status()[chosen], (plane.callsign, "reserved"))
        self.assertTrue(run_until(sim, lambda: plane.phase == "AT GATE", 2000, answer_crossings(sim, plane)))
        node = sim.surface.nodes[sim.surface.stands[chosen].node]
        self.assertAlmostEqual(math.hypot(plane.x - node.x, plane.y - node.y), 0.0, places=9)
        self.assertEqual(sim.ground.stand_status()[chosen], (plane.callsign, "occupied"))
        run_until(sim, lambda: sim.get(plane.callsign) is None, 120)
        self.assertNotIn(chosen, sim.ground.stand_status())                          # freed when it leaves

    def test_incompatible_stands_are_never_assigned_automatically(self):
        sim = quiet(tower())
        compatible, unknown = sim.ground.stand_options(80.0)
        for stand in compatible:
            self.assertEqual(sim.surface.stands[stand].size.accepts(80.0), "compatible_approximate")
        every = {s.id for s in sim.surface.operational_stands()}
        incompatible = {s for s in every if sim.surface.stands[s].size.accepts(80.0) == INCOMPATIBLE}
        self.assertTrue(incompatible)
        self.assertFalse(incompatible & set(compatible + unknown))
        plane = sim.spawn("arrival")
        plane.aircraft_variant_id = next(v for v, row in sim.aircraft_variants.items() if row["wingspan_m"] >= 79)
        sim.clear_landing(plane.callsign)
        run_until(sim, lambda: plane.phase == "ROLLOUT", 600)
        stand = sim.ground.states[plane.callsign].stand
        if stand:
            self.assertEqual(sim.surface.stands[stand].size.accepts(sim._wingspan(plane)), "compatible_approximate")

    def test_landing_on_an_occupied_runway_is_prevented(self):
        sim = quiet(tower())
        sim.set_runway("25L")                                   # departures and arrivals on the same runway
        departure = sim.spawn("departure")
        self.assertTrue(depart_to_holding_point(sim, departure))
        sim.line_up(departure.callsign)
        run_until(sim, lambda: sim.runway_occupied_by == departure.callsign, 60)
        arrival = sim.spawn("arrival")
        sim.clear_landing(arrival.callsign)                     # far out: a conditional clearance is accepted
        self.assertTrue(run_until(sim, lambda: arrival.phase == "GO AROUND", 600))
        self.assertEqual(sim.ground.occupant(sim.runway_id(departure.surface_runway)), departure.callsign)


class SafetyTests(unittest.TestCase):
    def test_in_trail_aircraft_keep_60_metres_and_say_why_they_stop(self):
        sim = quiet(tower())
        leader, follower = sim.spawn("departure"), sim.spawn("departure")
        sim.issue_taxi(leader.callsign)
        route = sim.ground.states[leader.callsign].route
        # Put the follower on the same route, behind the leader, and stop the leader.
        sim.ground.states[follower.callsign] = GroundState(stand="")
        sim.ground.assign(follower.callsign, route, progress=0.0)
        follower.phase = "TAXIING"
        sim.ground.states[leader.callsign].progress_nm = 400 / NM_M
        leader.x, leader.y = sim.ground.position(leader.callsign)
        sim.hold_position(leader.callsign)
        self.assertTrue(run_until(sim, lambda: sim.ground.states[follower.callsign].hold_reason.startswith("traffic"), 600))
        gap = math.hypot(leader.x - follower.x, leader.y - follower.y) * NM_M
        self.assertGreaterEqual(gap, sim.ground.perf.separation_m - 0.5)
        self.assertEqual(sim.ground.states[follower.callsign].hold_reason, f"traffic:{leader.callsign}")
        self.assertTrue(any(f"{follower.callsign} holding position for traffic {leader.callsign}" in entry["text"]
                            for entry in sim.communication_log))
        self.assertEqual(sim.ground.states[follower.callsign].clearance, "taxi")     # clearance untouched
        sim.continue_taxi(leader.callsign)
        self.assertTrue(run_until(sim, lambda: not sim.ground.states[follower.callsign].hold_reason, 120))

    def test_busy_airports_never_share_an_intersection_or_a_runway(self):
        for icao in ("VVTS", "EGLL"):
            with self.subTest(icao=icao):
                sim = tower(icao, seed=7, density="very_high", mode="arcade")
                zone_eps = 1.0 / NM_M
                for _ in range(1500):
                    for plane in list(sim.aircraft):
                        if plane.control != "OWNED":
                            continue
                        try:
                            if plane.request in ("TAXI", "TAXI_IN"):
                                sim.issue_taxi(plane.callsign)
                            elif plane.request == "TAKEOFF":
                                sim.clear_takeoff(plane.callsign)
                            elif plane.request == "LANDING" and plane.established:
                                sim.clear_landing(plane.callsign)
                            elif plane.request == "CROSS":
                                sim.clear_crossing(plane.callsign)
                        except ValueError:
                            pass
                    sim.tick()
                    inside, stop = {}, sim.ground.perf.hold_stop_m / NM_M
                    for plane in sim.aircraft:
                        state, info = sim.ground.states.get(plane.callsign), sim.ground.info(plane.callsign)
                        if not state or not info or plane.phase in ("PARKED", "AT GATE"):
                            continue
                        s = state.progress_nm
                        for first, last, node in info.junctions:
                            if s > zone_eps and first + zone_eps < s < last - zone_eps:
                                self.assertNotIn(node, inside, f"{plane.callsign} and {inside.get(node)} share {node}")
                                inside[node] = plane.callsign
                        for runway, hold_s, _ in info.crossings:
                            if hold_s is not None and runway not in state.crossings and s < hold_s:
                                self.assertLessEqual(s, hold_s - stop + 1e-9)
                        if info.bar_s is not None and state.clearance == "taxi":
                            self.assertLessEqual(s, info.bar_s - stop + 1e-9)
                        # Occupancy is consistent with where aircraft physically are.
                        runway = sim.ground.inside_runway_area(plane.callsign)
                        if runway:
                            self.assertEqual(sim.ground.occupant(runway), plane.callsign)
                    for runway, holder in sim.ground.runway_occupancy.items():
                        self.assertIsNotNone(sim.get(holder))
                self.assertGreater(sim.stats["departures"] + sim.stats["landings"], 5)


class AirportCoverageTests(unittest.TestCase):
    def test_every_tower_airport_runs_departures_and_arrivals_on_its_layout(self):
        self.assertEqual(len(TOWER), 14)
        self.assertEqual(sorted(set(TOWER) - set(PLAYABLE)), sorted(RESTRICTED))
        for icao in TOWER:
            with self.subTest(icao=icao):
                sim = quiet(tower(icao, seed=4))
                self.assertEqual(sim.layout_mode, "real")
                self.assertTrue(set(sim.active_runways) <= set(sim.usable_ends))
                departure = sim.spawn("departure")
                self.assertIsNotNone(departure)
                self.assertTrue(depart_to_holding_point(sim, departure))
                self.assertNotIn(sim.runway_id(departure.surface_runway), sim.excluded_runways)
                sim.clear_takeoff(departure.callsign)
                self.assertTrue(run_until(sim, lambda: departure.control == "RELEASED", 600))
                arrival = sim.spawn("arrival")
                self.assertIn(arrival.approach_runway, sim.usable_ends)
                sim.clear_landing(arrival.callsign)
                self.assertTrue(run_until(sim, lambda: arrival.phase == "VACATED", 900))
                sim.issue_taxi(arrival.callsign)
                stand = sim.ground.states[arrival.callsign].stand
                self.assertNotEqual(sim.surface.stands[stand].size.accepts(sim._wingspan(arrival)), INCOMPATIBLE)
                self.assertTrue(run_until(sim, lambda: arrival.phase == "AT GATE", 4000, answer_crossings(sim, arrival)))
                self.assertEqual(sim.ground.runway_occupancy, {})

    def test_classification_is_unchanged_and_tower_capability_is_per_runway(self):
        for hub in hubs():
            icao = hub["icao"]
            with self.subTest(icao=icao):
                validation = load_layout(icao)["validation"]
                self.assertEqual(validation["status"], CLASSIFICATION[icao])          # data classification untouched
                self.assertEqual(validation["tower_playable"], CLASSIFICATION[icao] != "critical_failure")
                capability = airport_capabilities(icao)
                failing = {runway for runway, ok in runway_geometry_checks(icao).items() if not ok}
                self.assertEqual(set(capability.excluded_runways), failing)
                if icao in RESTRICTED:
                    self.assertEqual(capability.tower.state, "restricted")
                    self.assertEqual(capability.ground.state, "available")
                    # Only runway-local findings: every taxi-network check passed.
                    self.assertTrue(all(item["code"] in ("runway_geometry", "runway_missing")
                                        for item in validation["critical"]))
                    self.assertIn("uses runway", tower_layout_status(icao)[2])
                elif icao == "OMDB":
                    self.assertEqual(capability.tower.state, "unavailable")
                    self.assertIn("no runway passed every geometry check", capability.tower.reason)
                else:
                    self.assertEqual(capability.tower.state, "available")
                    self.assertEqual(capability.excluded_runways, {})
                self.assertEqual(capability.geometry, "unverified_real")         # nothing is official yet
        with self.assertRaisesRegex(ValueError, "Tower is not available at OMDB: no runway passed"):
            tower("OMDB")
        PositionSession(SessionConfig(position="approach", airport="OMDB", seed=1))   # Approach stays available
        self.assertEqual(tower_layout_status("ZZZZ")[:2], (False, "missing"))
        self.assertEqual(airport_capabilities("VTBS").missing_runways, ("02L/20R",))

    def test_restricted_airports_never_use_an_excluded_runway_for_take_off_or_landing(self):
        for icao in ("VHHH", "KJFK", "KATL"):
            with self.subTest(icao=icao):
                sim = quiet(tower(icao, seed=4))
                excluded = set(sim.excluded_runways)
                self.assertTrue(excluded)
                self.assertFalse({sim.runway_id(end) for end in sim.usable_ends} & excluded)
                for end in sim.surface.runway_ends():
                    if sim.runway_id(end) in excluded:
                        with self.assertRaisesRegex(ValueError, "cannot be selected"):
                            sim.set_runway(end)
                plane = sim.spawn("departure")
                offered = {option[4:] for option in sim.taxi_options(plane)}
                self.assertTrue(offered)
                self.assertFalse({sim.runway_id(end) for end in offered} & excluded)
                for end in sim.surface.runway_ends():
                    if sim.runway_id(end) in excluded:
                        with self.assertRaises(ValueError):
                            sim.issue_taxi(plane.callsign, f"RWY:{end}")
                self.assertTrue(any(f"Runway {runway} not available" in note for note in sim.approach_notices()
                                    for runway in excluded))
        sim = quiet(tower("VTBS", seed=4))
        self.assertTrue(any("02L/20R is not in the airport layout" in note for note in sim.approach_notices()))
        self.assertIn("Tower restricted", sim.layout_text())

    def test_an_excluded_runway_is_still_a_runway_for_crossings(self):
        # KATL: departures to 09R cross 09L/27R, whose geometry failed validation.
        sim = quiet(tower("KATL", seed=4))
        self.assertIn("09L/27R", sim.excluded_runways)
        sim.active_runways = ["09R"]
        plane = None
        for _ in range(12):
            candidate = sim.spawn("departure")
            stand = sim.ground.states[candidate.callsign].stand
            route = sim.router.to_departure(stand, "09R")
            if route is not None and "09L/27R" in [item[0] for item in route.crossings]:
                plane = candidate
                break
        self.assertIsNotNone(plane, "no KATL stand whose route to 09R crosses 09L/27R")
        for other in list(sim.aircraft):
            if other is not plane:
                sim._remove(other)
        self.assertIn("hold short runway 09L", sim.issue_taxi(plane.callsign, "RWY:09R"))

        def at_excluded_runway():
            return plane.request == "CROSS" and (sim.ground.upcoming_crossing(plane.callsign) or ("",))[0] == "09L/27R"

        def other_crossings():
            if plane.request == "CROSS" and not at_excluded_runway():
                sim.clear_crossing(plane.callsign)
        self.assertTrue(run_until(sim, at_excluded_runway, 3000, other_crossings))
        info = sim.ground.info(plane.callsign)
        hold_s = next(item[1] for item in info.crossings if item[0] == "09L/27R")
        sim.tick(30)
        self.assertLess(sim.ground.states[plane.callsign].progress_nm, hold_s)
        self.assertIsNone(sim.ground.occupant("09L/27R"))
        sim.clear_crossing(plane.callsign)
        self.assertTrue(run_until(sim, lambda: sim.ground.occupant("09L/27R") == plane.callsign, 120))
        self.assertTrue(run_until(sim, lambda: plane.phase == "HOLD SHORT", 3000, answer_crossings(sim, plane)))
        self.assertIsNone(sim.ground.occupant("09L/27R"))

    def test_disconnected_parts_and_unreachable_runways_are_refused_not_improvised(self):
        sim = quiet(tower("FAOR", seed=2))
        plane = sim.spawn("departure")
        stand = sim.ground.states[plane.callsign].stand
        operational = {s.id for s in sim.surface.operational_stands()}
        self.assertIn(stand, operational)
        if sim.router.to_departure(stand, "03R") is None:          # known data limitation (OSM_CORRECTIONS.md)
            sim.set_runway_configuration(["03R"], None)              # taxi only to a departure runway in use
            with self.assertRaisesRegex(ValueError, "No valid taxi route"):
                sim.issue_taxi(plane.callsign, "RWY:03R")
            self.assertEqual(plane.phase, "PARKED")
        compatible, unknown = sim.ground.stand_options(0.0)
        self.assertTrue(set(compatible + unknown) <= operational)


class SaveTests(unittest.TestCase):
    def busy(self):
        sim = quiet(tower("VVNB", seed=4))
        sim.active_runways = ["11L"]
        crossing = sim.spawn("departure")
        sim.issue_taxi(crossing.callsign, "RWY:11L")
        run_until(sim, lambda: crossing.request == "CROSS", 2000)
        sim.clear_crossing(crossing.callsign)
        holding = sim.spawn("departure")
        sim.issue_taxi(holding.callsign, "RWY:11L")
        arrival = sim.spawn("arrival")
        sim.clear_landing(arrival.callsign)
        run_until(sim, lambda: arrival.phase == "ROLLOUT", 600)
        sim.tick(5)
        return sim

    def test_schema_14_round_trip_is_exact_and_deterministic(self):
        sim = self.busy()
        self.assertTrue(sim.ground.runway_occupancy)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "tower.atc"
            save_session(sim, path, {"radar_range_nm": 3})
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["schema_version"], 14)
            layout = raw["simulation"]["session"]["airport_layout"]
            self.assertEqual(layout, {"mode": "real", "icao": "VVNB", "layout_version": sim.surface.layout_version})
            surface = raw["simulation"]["session"]["surface"]
            # Taxiway reservations (2026-11-22) add two blocks; still ids only, no geometry.
            self.assertEqual(set(surface), {"aircraft", "runway_occupancy", "reservations", "deadlock_watch",
                                            "deadlock_gap", "passes"})
            self.assertEqual(set(surface["reservations"]), {"granted", "waiting_s", "rerouted"})
            for state in surface["aircraft"].values():          # ids only, no derived geometry
                self.assertNotIn("points", state["route"] or {})
            restored, view = open_session(path)
            self.assertEqual(view, {"radar_range_nm": 3})
            self.assertEqual(restored.layout_mode, "real")
            self.assertEqual(restored.snapshot(), sim.snapshot())
            sim.tick(400)
            restored.tick(400)
            self.assertEqual(restored.snapshot(), sim.snapshot())

    def test_damaged_or_mismatched_layout_references_are_refused_without_side_effects(self):
        sim = self.busy()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "tower.atc"
            save_session(sim, path)
            original = path.read_text(encoding="utf-8")

            def broken(change):
                raw = json.loads(original)
                change(raw["simulation"]["session"])
                path.write_text(json.dumps(raw), encoding="utf-8")
                with self.assertRaises(SaveFormatError) as caught:
                    open_session(path)
                return str(caught.exception)

            first = next(iter(sim.ground.states))

            def bad_edge(s):
                route = next(st["route"] for st in s["surface"]["aircraft"].values() if st["route"])
                route["edges"][0] = "e999999"
            self.assertIn("not in this layout", broken(bad_edge))

            def other_version(s):
                s["airport_layout"]["layout_version"] = "VVNB-2020-01-01-000000000000"
            self.assertIn("never moved to a different layout", broken(other_version))
            self.assertIn("unknown aircraft", broken(lambda s: s["surface"]["runway_occupancy"].update({"11L/29R": "NOPE"})))
            self.assertIn("without surface state", broken(lambda s: s["surface"]["aircraft"].pop(first)))
            self.assertIn("beyond the end", broken(lambda s: s["surface"]["aircraft"][next(
                cs for cs, st in s["surface"]["aircraft"].items() if st["route"])].update({"progress_nm": 99.0})))
            self.assertIn("does not say which airport layout",
                          broken(lambda s: s.update({"airport_layout": {"mode": "other"}})))
            other = tower("VVNB", seed=4)
            before = other.snapshot()
            raw = json.loads(original)
            raw["simulation"]["session"]["surface"]["runway_occupancy"] = {"11L/29R": "NOPE"}
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(SaveFormatError):
                load_session(other, path)
            self.assertEqual(other.snapshot(), before)


class LegacyCompatibilityTests(unittest.TestCase):
    """Schema-13 files written by the previous release (tests/data/legacy, produced at commit b9bee29)."""

    def test_schema_13_saves_play_on_exactly_as_before(self):
        for name in ("tower_vvts", "tower_vtbs", "approach_eddf"):
            with self.subTest(save=name):
                sim, view = open_session(LEGACY / f"schema13_{name}.atc")
                self.assertEqual(sim.layout_mode, "schematic")
                self.assertIsNone(sim.radar_surface)
                self.assertEqual(view, {"radar_range_nm": 10})
                sim.tick(300)
                snapshot = json.loads(json.dumps(sim.snapshot(), sort_keys=True))
                self.assertEqual(snapshot["session"].pop("airport_layout"), {"mode": "schematic"})
                expected = json.loads((LEGACY / f"schema13_{name}.after300.json").read_text(encoding="utf-8"))
                # Since 2026-11-24 aircraft handed off by the player stay on the display past the point where
                # they used to be removed (display-only: no conflicts, spawning, scoring or commands). They are
                # the only permitted difference; everything else must replay exactly.
                lingering = {plane.callsign for plane in sim.aircraft if sim.display_only(plane)}
                self.assertFalse(lingering & {row["callsign"] for row in expected["aircraft"]})
                snapshot["aircraft"] = [row for row in snapshot["aircraft"] if row["callsign"] not in lingering]
                self.assertEqual(snapshot, expected)

    def test_schema_13_is_not_silently_converted_to_the_real_layout(self):
        real = tower("VVTS", seed=5, density="high", mode="realistic", difficulty="hard")
        before = real.snapshot()
        with self.assertRaisesRegex(SaveFormatError, "schematic airport layout"):
            load_session(real, LEGACY / "schema13_tower_vvts.atc")
        self.assertEqual(real.snapshot(), before)

    def test_a_reloaded_legacy_session_saves_as_schema_14_and_stays_schematic(self):
        sim, _ = open_session(LEGACY / "schema13_tower_vtbs.atc")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "again.atc"
            save_session(sim, path)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["schema_version"], 14)
            self.assertEqual(raw["simulation"]["session"]["airport_layout"], {"mode": "schematic"})
            restored, _ = open_session(path)
            self.assertEqual(restored.layout_mode, "schematic")
            self.assertEqual(restored.snapshot(), sim.snapshot())


if __name__ == "__main__":
    unittest.main()
