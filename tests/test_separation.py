"""Predictive ground separation (atc/surface/separation.py, atc/surface/ground.py).

Scenarios run on a synthetic layout built with the importer test helpers (coordinates in metres) so
that each geometry is exactly the one under test: head-on, rear-end, parallel taxiways (same and
opposite direction), a shallow merge, a crossing intersection and a turn where only the swept path of
the turning aircraft conflicts. Every pair is checked after every second against the pair rule
(max(60 m between reference points, footprint clearance buffer)). The real-airport regression replays
the increment-3 measurement that produced the 39-47 m close passes.
"""
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from test_airport_data import Fixture, build, standard_airport
from test_surface import node_at, surface_of

from atc.surface.ground import GroundControl, GroundState
from atc.surface.routing import TaxiRouter, _assemble
from atc.surface.separation import Footprint, Pose, SeparationRules, fallback_footprint
from atc.surface.surface import NM_M
from atc.session import separation_rules, taxi_performance

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

A320 = Footprint(37.6, 35.8, "profile")
A380 = Footprint(72.7, 79.8, "profile")


def scenario_layout():
    """The standard fixture airport plus separate taxiway groups, one per scenario (metres)."""
    fixture = Fixture()
    ref = standard_airport(fixture)
    way = lambda points, name: fixture.way(points, aeroway="taxiway", ref=name)    # noqa: E731
    # Parallel taxiways 45 m apart, with a branch from the north into P1 at x=200.
    way([(0, -1000), (200, -1000), (1000, -1000), (2000, -1000)], "P1")
    way([(0, -1045), (1000, -1045), (2000, -1045)], "P2")
    way([(200, -600), (200, -1000)], "PB")
    # One straight taxiway for head-on and rear-end.
    way([(3000, -1000), (4000, -1000), (5000, -1000)], "H")
    # A shallow merge (about 9 degrees between the branches) into a common taxiway.
    way([(5500, -1080), (6000, -1040), (6500, -1000)], "M1")
    way([(5500, -920), (6000, -960), (6500, -1000)], "M2")
    way([(6500, -1000), (7500, -1000)], "MC")
    # A crossing intersection.
    way([(8200, -1500), (8200, -1000), (8200, -500)], "X1")
    way([(7700, -1000), (8200, -1000), (8700, -1000)], "X2")
    # A right-angle turn, and a stub beside the leg after the corner (50 m east of it).
    way([(10000, -1000), (10500, -1000), (10500, -400)], "T")
    way([(10550, -600), (10550, -850)], "S")
    return surface_of(build(fixture, ref))


SURFACE = scenario_layout()


def plane(callsign, phase="TAXIING"):
    return SimpleNamespace(callsign=callsign, movement_domain="SURFACE", phase=phase, speed=0.0, heading=0.0,
                           x=0.0, y=0.0, assigned_speed=0.0, assigned_heading=0.0, aircraft_variant_id="")


class World:
    """A GroundControl on the scenario layout with stand-in aircraft."""

    def __init__(self, footprints: dict) -> None:
        self.footprints = footprints
        self.perf = taxi_performance()
        self.ground = GroundControl(SURFACE, TaxiRouter(SURFACE), self.perf, separation_rules(),
                                    lambda p: self.footprints[p.callsign])
        self.rules = self.ground.separation
        self.planes = []
        self.trace = []

    def route(self, points_m):
        nodes = [node_at(SURFACE, x, y) for x, y in points_m]
        edges = []
        for a, b in zip(nodes, nodes[1:]):
            edge = next(e for e in SURFACE.adjacency[a] if SURFACE.edges[e].other(a) == b)
            edges.append(edge)
        return _assemble(SURFACE, "vacate", nodes, edges)

    def add(self, callsign, points_m, *, progress_m=0.0, hold=False, speed=0.0):
        p = plane(callsign)
        self.ground.states[callsign] = GroundState()
        self.ground.assign(callsign, self.route(points_m), progress=progress_m / NM_M)
        state = self.ground.states[callsign]
        if hold:
            state.atc_hold, state.atc_hold_nm = True, state.progress_nm
        p.x, p.y = self.ground.position(callsign)
        p.heading = self.ground.info(callsign).path.heading_at(state.progress_nm, 5 / NM_M) or 0.0
        p.speed = speed
        self.planes.append(p)
        return p

    def margins(self):
        found = {}
        for i, a in enumerate(self.planes):
            for b in self.planes[i + 1:]:
                found[(a.callsign, b.callsign)] = self.rules.margin_m(self.ground.pose_of(a), self.footprints[a.callsign],
                                                                     self.ground.pose_of(b), self.footprints[b.callsign])
        return found

    def run(self, seconds, test=None, each=None):
        """Advance; after every second check that no pair is closer than allowed (pairs that started
        too close may not get closer) and that every aircraft moved continuously along its route."""
        start = self.margins()
        worst = {pair: margin for pair, margin in start.items()}
        for _ in range(seconds):
            before = {p.callsign: (self.ground.states[p.callsign].progress_nm, p.speed) for p in self.planes}
            self.ground.step(self.planes, lambda p, kind: self.perf.base_speed(kind, "narrowbody"))
            for p in self.planes:
                state = self.ground.states[p.callsign]
                moved = (state.progress_nm - before[p.callsign][0]) * NM_M
                if test is not None:
                    test.assertGreaterEqual(moved, -1e-9, f"{p.callsign} moved backwards")
                    most = (before[p.callsign][1] + self.perf.accel_kt_s) * NM_M / 3600 + 1e-6
                    test.assertLessEqual(moved, most, f"{p.callsign} jumped")
                    x, y = self.ground.position(p.callsign)
                    test.assertAlmostEqual(math.hypot(x - p.x, y - p.y), 0.0, places=12)
            for pair, margin in self.margins().items():
                worst[pair] = min(worst[pair], margin)
                if test is not None:
                    test.assertGreaterEqual(margin, min(0.0, start[pair]) - 0.01, f"{pair} infringed: {margin:.2f} m")
            self.trace.append(tuple((p.callsign, round(self.ground.states[p.callsign].progress_nm, 12), p.speed)
                                    for p in self.planes))
            if each:
                each()
        return worst

    def progress_m(self, p):
        return self.ground.states[p.callsign].progress_nm * NM_M

    def done(self, p):
        state = self.ground.states[p.callsign]
        return state.progress_nm >= self.ground.info(p.callsign).path.length - 1e-9


class EnvelopeTests(unittest.TestCase):
    def test_required_separation_is_the_larger_of_the_baseline_and_the_footprints(self):
        rules = separation_rules()
        north = 0.0
        # In trail, between reference points: the leader's length plus the buffer when that exceeds 60 m.
        for leader, expected in ((A320, 60.0), (A380, 72.7 + rules.clearance_buffer_m)):
            lead = Pose(0.0, 500 / NM_M, north)
            behind = Pose(0.0, (500 - expected) / NM_M, north)
            self.assertAlmostEqual(rules.margin_m(behind, A320, lead, leader), 0.0, places=6)
            self.assertAlmostEqual(rules.required_m(behind, A320, lead, leader), expected, places=6)
        # Side by side: the half spans plus the buffer, or 60 m.
        a, b = Pose(0.0, 0.0, north), Pose(70 / NM_M, 0.0, north)
        self.assertAlmostEqual(rules.margin_m(a, A380, b, A380), 70 - (79.8 + rules.clearance_buffer_m), places=6)
        self.assertAlmostEqual(rules.margin_m(a, A320, b, A320), 70 - 60.0, places=6)
        # An A380 and an A320 do not get the same requirement.
        self.assertGreater(rules.required_m(a, A380, b, A320), rules.required_m(a, A320, b, A320))

    def test_the_geometry_condition_guarantees_the_physical_clearance(self):
        rules = separation_rules()
        for angle in range(0, 360, 15):
            for heading_b in range(0, 180, 30):
                a = Pose(0.0, 0.0, 10.0)
                d = 30.0
                while True:
                    b = Pose(math.sin(math.radians(angle)) * d / NM_M, math.cos(math.radians(angle)) * d / NM_M, heading_b)
                    if rules.margin_m(a, A380, b, A320) >= 0:
                        break
                    d += 1.0
                self.assertGreaterEqual(rules.clearance_m(a, A380, b, A320), rules.clearance_buffer_m - 1e-6)

    def test_missing_dimensions_use_the_dataset_maximum_never_zero(self):
        rules = separation_rules()
        variants = __import__("atc.config", fromlist=["load_data"]).load_data("aircraft_profiles.json")["variants"]
        largest = fallback_footprint(variants)
        self.assertEqual((largest.length_m, largest.wingspan_m),
                         (max(v["length_m"] for v in variants), max(v["wingspan_m"] for v in variants)))
        for variant in (None, {}, {"length_m": 0, "wingspan_m": None}, {"length_m": float("nan"), "wingspan_m": -3}):
            footprint = rules.footprint(variant)
            self.assertEqual((footprint.length_m, footprint.wingspan_m), (largest.length_m, largest.wingspan_m))
            self.assertTrue(footprint.source.startswith("fallback"))
        partial = rules.footprint({"length_m": 40.0})
        self.assertEqual((partial.length_m, partial.wingspan_m, partial.source), (40.0, largest.wingspan_m, "fallback:wingspan_m"))
        self.assertEqual(rules.footprint({"length_m": 37.6, "wingspan_m": 35.8}).source, "profile")

    def test_the_60_metre_baseline_cannot_be_lowered(self):
        raw = {"separation_m": 59, "clearance_buffer_m": 15, "prediction_horizon_s": 30, "prediction_sample_s": 0.5,
               "prediction_extended_s": 120, "prediction_extended_step_s": 2}
        with self.assertRaisesRegex(ValueError, "60 m baseline"):
            SeparationRules.from_profile(raw, A380)
        for key in ("clearance_buffer_m", "prediction_horizon_s", "prediction_sample_s", "prediction_extended_s"):
            with self.assertRaises(ValueError):
                SeparationRules.from_profile({**raw, "separation_m": 60, key: 0}, A380)
        self.assertEqual(separation_rules().baseline_m, 60.0)


class BaselineSemanticsTests(unittest.TestCase):
    """The 60 m baseline is between aircraft reference points; the 15 m physical clearance is an
    additional constraint, never a replacement."""

    def test_the_baseline_is_measured_between_the_aircraft_reference_points(self):
        import measure_tower
        from atc.config import SessionConfig
        from atc.session import PositionSession
        sim = PositionSession(SessionConfig(position="tower", airport="RJTT", seed=7, density="high", mode="arcade"))
        checked = 0
        for _ in range(400):
            measure_tower.controller(sim)
            sim.tick()
            surface = [p for p in sim.aircraft if p.movement_domain == "SURFACE" and p.phase not in ("PARKED", "AT GATE")]
            for p in surface:
                pose = sim.ground.pose_of(p)
                self.assertEqual((pose.x, pose.y), (p.x, p.y))          # the simulation's reference point, exactly
            for i, a in enumerate(surface):
                for b in surface[i + 1:]:
                    reference = math.hypot(a.x - b.x, a.y - b.y) * NM_M
                    margin = sim.ground.separation.margin_m(sim.ground.pose_of(a), sim._footprint(a),
                                                            sim.ground.pose_of(b), sim._footprint(b))
                    self.assertLessEqual(margin, reference - 60.0 + 1e-6)   # never looser than the baseline
                    checked += 1
        self.assertGreater(checked, 100)

    def test_the_baseline_applies_whatever_the_footprints(self):
        rules = separation_rules()
        tiny = Footprint(1.0, 1.0, "probe")
        for heading_b in (0.0, 90.0, 180.0):
            a = Pose(0.0, 0.0, 0.0)
            near, far = Pose(59.0 / NM_M, 0.0, heading_b), Pose(61.0 / NM_M, 0.0, heading_b)
            self.assertGreater(rules.clearance_m(a, tiny, near, tiny), 50.0)    # physically far apart ...
            self.assertLess(rules.margin_m(a, tiny, near, tiny), 0.0)           # ... but inside 60 m: infringed
            self.assertGreater(rules.margin_m(a, tiny, far, tiny), 0.0)

    def test_the_physical_clearance_is_required_in_addition(self):
        rules = separation_rules()
        a, b = Pose(0.0, 0.0, 0.0), Pose(80.0 / NM_M, 0.0, 0.0)                 # 80 m apart, abreast
        self.assertGreater(math.hypot(b.x - a.x, b.y - a.y) * NM_M, 60.0)       # the baseline alone is met
        self.assertLess(rules.clearance_m(a, A380, b, A380), 15.0)
        self.assertLess(rules.margin_m(a, A380, b, A380), 0.0)                  # the footprints still infringe
        self.assertAlmostEqual(rules.required_m(a, A380, b, A380), 79.8 + 15.0, places=6)


class ScenarioTests(unittest.TestCase):
    def test_rear_end_follower_stops_at_the_aircraft_specific_distance(self):
        for leader_fp, follower_fp, expected in ((A380, A320, 72.7 + 15.0), (A320, A380, 60.0)):
            with self.subTest(leader=leader_fp.length_m):
                world = World({"LEAD": leader_fp, "FOLL": follower_fp})
                world.add("LEAD", [(3000, -1000), (5000, -1000)], progress_m=600, hold=True)
                follower = world.add("FOLL", [(3000, -1000), (5000, -1000)], progress_m=0)
                world.run(240, self)
                gap = world.progress_m(world.planes[0]) - world.progress_m(follower)
                self.assertEqual(follower.speed, 0.0)
                self.assertGreaterEqual(gap, expected - 0.01)
                self.assertLess(gap, expected + 25.0)                   # it closes up, it does not stop far back
                self.assertTrue(world.ground.states["FOLL"].hold_reason.startswith("traffic:LEAD"))

    def test_head_on_on_one_taxiway_both_stop_separated(self):
        # Since taxiway reservations (2026-11-22): the taxiway is used in one direction at a time, so the
        # second aircraft never enters it; the first stops separated from it; with no way round, the pair
        # is reported to ATC as a gridlock (tests/test_taxiway_reservation.py covers the mechanism).
        world = World({"EAST": A320, "WEST": A320})
        east = world.add("EAST", [(3000, -1000), (5000, -1000)])
        west = world.add("WEST", [(5000, -1000), (3000, -1000)])
        world.run(300, self)
        self.assertEqual((east.speed, west.speed), (0.0, 0.0))
        self.assertTrue(world.ground.states["EAST"].hold_reason.startswith("traffic:"))
        self.assertEqual(world.ground.states["WEST"].hold_reason, "reservation:EAST")
        self.assertEqual(world.progress_m(west), 0.0)
        self.assertTrue(world.ground.deadlocks)

    def test_parallel_taxiways_closer_than_60_metres_are_not_passed_side_by_side(self):
        # Opposite directions: the aircraft about to enter P1 waits on its branch until the other has passed.
        world = World({"BRANCH": A320, "P2": A320})
        branch = world.add("BRANCH", [(200, -600), (200, -1000), (2000, -1000)])
        other = world.add("P2", [(2000, -1045), (0, -1045)], progress_m=400)
        waited = []
        worst = world.run(400, self, lambda: waited.append(branch.speed == 0 and world.progress_m(branch) < 400))
        self.assertTrue(any(waited))
        self.assertTrue(world.done(other) and world.done(branch))
        self.assertGreaterEqual(min(worst.values()), -0.01)
        # Same direction, nearly abreast: the one behind stays behind (it never pulls up alongside), and
        # stops short of drawing level with the other once that one has stopped at the end of its lane.
        world = World({"LEFT": A320, "RIGHT": A320})
        left = world.add("LEFT", [(0, -1000), (200, -1000), (2000, -1000)], progress_m=0)
        right = world.add("RIGHT", [(0, -1045), (2000, -1045)], progress_m=70)
        world.run(400, self)
        self.assertTrue(world.done(right))
        self.assertEqual(left.speed, 0.0)
        self.assertTrue(world.ground.states["LEFT"].hold_reason.startswith("traffic:RIGHT"))
        self.assertLess(world.progress_m(left), world.progress_m(right) - 45.0)

    def test_shallow_merge_is_resolved_before_the_junction(self):
        world = World({"M1": A320, "M2": A320})
        a = world.add("M1", [(5500, -1080), (6500, -1000), (7500, -1000)])
        b = world.add("M2", [(5500, -920), (6500, -1000), (7500, -1000)])
        conflicts = []
        world.run(400, self, lambda: conflicts.extend(world.ground.predicted_conflicts))
        # The old rule (60 m only to traffic within 20 m of the path ahead) let these two converge to under
        # 60 m before the junction; here the conflict is predicted while they are still far apart, one
        # gives way, and the minimum is held throughout (checked every second in run()).
        self.assertTrue(conflicts)
        leader, follower = (a, b) if world.done(a) else (b, a)
        self.assertTrue(world.done(leader))
        self.assertGreater(world.progress_m(follower), 1000.0)              # past the junction, in trail
        self.assertTrue(world.ground.states[follower.callsign].hold_reason.startswith(f"traffic:{leader.callsign}"))

    def test_crossing_intersection_one_at_a_time(self):
        world = World({"NORTH": A380, "EAST": A320})
        a = world.add("NORTH", [(8200, -1500), (8200, -1000), (8200, -500)])
        b = world.add("EAST", [(7700, -1000), (8200, -1000), (8700, -1000)])
        world.run(400, self)
        self.assertTrue(world.done(a) and world.done(b))

    def test_turn_conflict_is_predicted_along_the_route_not_the_heading(self):
        world = World({"TURN": A320, "STUB": A320})
        stub = world.add("STUB", [(10550, -600), (10550, -850)], progress_m=250, hold=True)
        turner = world.add("TURN", [(10000, -1000), (10500, -400)], progress_m=100)
        # Precondition: extrapolating the current heading (east) over the whole horizon sees no conflict;
        # the route turns north past the stub, 50 m from it.
        rules, stub_pose = world.rules, world.ground.pose_of(stub)
        straight = [rules.margin_m(Pose(turner.x + d / NM_M, turner.y, 90.0), A320, stub_pose, A320)
                    for d in range(0, 1000, 5)]
        self.assertGreaterEqual(min(straight), 0.0)
        world.run(240, self)
        self.assertEqual(turner.speed, 0.0)
        self.assertTrue(world.ground.states["TURN"].hold_reason.startswith("traffic:STUB"))
        # It turned the corner (500 m) and waits at the last point clear of the stub: the stub's reference point is
        # 50 m east of the leg after the turn, so the 60 m baseline starts at 1000 - (850 + 33) = 117 m up it.
        self.assertGreater(world.progress_m(turner), 500.0)
        self.assertLess(world.progress_m(turner), 500.0 + 117.0)
        # The other aircraft leaves (parked): the turning aircraft resumes and completes its route.
        stub.phase = "AT GATE"
        world.planes.remove(stub)
        world.run(240, self)
        self.assertTrue(world.done(turner))

    def test_the_body_follows_the_route_through_a_turn(self):
        """Swept path: in a turn the footprint lies along the route behind the reference point (rotated
        towards the inside of the turn), not along the heading at the reference point."""
        world = World({"TURN": A380})
        world.add("TURN", [(10000, -1000), (10500, -400)], progress_m=0)
        info, ground = world.ground.info("TURN"), world.ground
        corner = 500.0 / NM_M
        for after_m, low, high in ((5.0, 70.0, 90.0), (36.0, 30.0, 60.0), (72.7, 0.0, 2.0)):
            pose = ground._pose_on(info, corner + after_m / NM_M, A380, 0.0)
            self.assertAlmostEqual(info.path.heading_at(corner + after_m / NM_M, 1 / NM_M), 0.0, delta=1.0)
            self.assertTrue(low <= pose.axis <= high, (after_m, pose.axis))
        # A point inside the corner: the swept body (reference point 36 m past the corner) covers it, a body
        # aligned with the heading at the reference point would leave it about 19 m clear.
        point = Footprint(1.0, 1.0, "probe")
        probe = Pose(10465 / NM_M, -945 / NM_M, 0.0)
        swept = ground._pose_on(info, corner + 36.0 / NM_M, A380, 0.0)
        aligned = Pose(swept.x, swept.y, 0.0)
        self.assertEqual(world.rules.clearance_m(swept, A380, probe, point), 0.0)
        self.assertGreater(world.rules.clearance_m(aligned, A380, probe, point), 15.0)

    def test_results_are_deterministic(self):
        traces = []
        for _ in range(2):
            world = World({"M1": A320, "M2": A380, "X": A320})
            world.add("M1", [(5500, -1080), (6500, -1000), (7500, -1000)])
            world.add("M2", [(5500, -920), (6500, -1000), (7500, -1000)])
            world.add("X", [(7500, -1000), (6500, -1000), (5500, -920)], progress_m=900)
            world.run(300)
            traces.append(world.trace)
        self.assertEqual(traces[0], traces[1])


class RealAirportRegressionTests(unittest.TestCase):
    def test_the_increment_3_close_passes_no_longer_occur(self):
        """The 39-47 m passes were measured at VVTS 47, RJTT 39, EDDF 45 and YSSY 44 m (30 minutes, high
        density, Arcade, seed 7, every request granted). The same runs now keep every pair separated."""
        from measure_tower import measure
        for icao in ("VVTS", "RJTT", "EDDF", "YSSY"):
            with self.subTest(icao=icao):
                result = measure(icao, seconds=1800, density="high", seed=7)
                self.assertEqual(result["infringing_pair_seconds"]["taxi"], 0, result["closest"])
                self.assertEqual(result["infringing_pair_seconds"]["runway"], 0, result["closest"])
                self.assertGreaterEqual(result["closest"]["taxi"]["margin_m"], -0.5)
                self.assertGreaterEqual(result["closest"]["taxi"]["centre_m"], 60.0 - 0.5)


if __name__ == "__main__":
    unittest.main()
