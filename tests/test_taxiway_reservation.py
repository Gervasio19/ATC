"""Taxiway reservations, directional control and deadlock handling (atc/surface/reservation.py).

Synthetic layouts (built with the importer test helpers, coordinates in metres) give each scenario the
exact topology under test: a single-lane taxiway between two junctions with an entry and an exit branch
at each end (opposing flows), a crossing intersection, a lane with a mid junction and a bypass (recovery),
parallel taxiways (coupling), one-way edges. Every second every pair is checked against the separation
rule, exclusive resources are checked for a single owner and the wait-for graph for cycles. The real
airport regression replays the YSSY 30-minute run that gridlocked before this change.
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from test_airport_data import Fixture, build, standard_airport
from test_surface import node_at, surface_of

from atc.surface.ground import GroundControl, GroundState
from atc.surface.reservation import find_cycles
from atc.surface.routing import TaxiRouter, _assemble
from atc.surface.separation import Footprint
from atc.surface.surface import NM_M
from atc.session import separation_rules, taxi_performance

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

A320 = Footprint(37.6, 35.8, "profile")


def layout():
    """The standard fixture airport plus one taxiway group per scenario (metres, well apart)."""
    fixture = Fixture()
    ref = standard_airport(fixture)
    way = lambda points, name: fixture.way(points, aeroway="taxiway", ref=name)    # noqa: E731
    # Opposing flows: lane L from W (0,-3000) to E (1500,-3000); branches NW, SW at W and NE, SE at E.
    way([(0, -3000), (750, -3000), (1500, -3000)], "L")
    way([(-1000, -2533), (-500, -2767), (0, -3000)], "NW")
    way([(0, -3000), (-1000, -3467)], "SW")
    way([(2500, -2533), (2000, -2767), (1500, -3000)], "NE")
    way([(1500, -3000), (2500, -3467)], "SE")
    # Crossing intersection.
    way([(5000, -3500), (5000, -3000), (5000, -2500)], "X1")
    way([(4500, -3000), (5000, -3000), (5500, -3000)], "X2")
    # Recovery: lane R (0,-6000)-(2400,-6000) with a mid junction M (1000) and junction E (2000); a spur
    # from M to a bypass that rejoins the exit towards stand "R1" beyond X (2600,-6150).
    way([(-400, -6000), (0, -6000), (1000, -6000), (2000, -6000), (2400, -6000)], "R")
    way([(1000, -6000), (1200, -6300)], "RS")
    way([(1200, -6300), (2300, -6300), (2600, -6150)], "RB")
    way([(2000, -6000), (2600, -6150), (3000, -6150)], "RX")
    fixture.node(2900, -6110, aeroway="parking_position", ref="R1")
    # Parallel taxiways 45 m apart (coupled) and 150 m apart (not coupled).
    way([(7000, -3000), (8000, -3000), (9000, -3000)], "P1")
    way([(7000, -3045), (8000, -3045), (9000, -3045)], "P2")
    way([(7000, -3195), (8000, -3195), (9000, -3195)], "P3")
    return surface_of(build(fixture, ref))


SURFACE = layout()


def plane(callsign):
    return SimpleNamespace(callsign=callsign, movement_domain="SURFACE", phase="TAXIING", speed=0.0, heading=0.0,
                           x=0.0, y=0.0, assigned_speed=0.0, assigned_heading=0.0, aircraft_variant_id="")


def edge_between(surface, a, b):
    return next(e for e in surface.adjacency[a] if surface.edges[e].other(a) == b)


class World:
    """A GroundControl with stand-in aircraft on a synthetic layout."""

    def __init__(self, surface=SURFACE) -> None:
        self.surface = surface
        self.perf = taxi_performance()
        self.ground = GroundControl(surface, TaxiRouter(surface), self.perf, separation_rules(), lambda p: A320)
        self.rules = self.ground.separation
        self.planes = []
        self.events = []
        self.finished = []

    def route(self, points_m, stand=""):
        nodes = [node_at(self.surface, x, y) for x, y in points_m]
        edges = [edge_between(self.surface, a, b) for a, b in zip(nodes, nodes[1:])]
        if stand:
            # The lead-in joins the taxiway at the node the importer made where the stand links to it.
            node = self.surface.stands[stand].node
            lead = next(e for e in self.surface.adjacency[node] if self.surface.edges[e].kind == "stand")
            link = self.surface.edges[lead].other(node)
            edges.append(edge_between(self.surface, nodes[-1], link))
            nodes.append(link)
            edges.append(lead)
            nodes.append(node)
            return _assemble(self.surface, "to_stand", nodes, edges, stand=stand)
        return _assemble(self.surface, "vacate", nodes, edges)

    def add(self, callsign, points_m, *, progress_m=0.0, stand=""):
        p = plane(callsign)
        self.ground.states[callsign] = GroundState()
        self.ground.assign(callsign, self.route(points_m, stand), progress=progress_m / NM_M)
        state = self.ground.states[callsign]
        if stand:
            state.stand, state.stand_assigned = stand, True
        p.x, p.y = self.ground.position(callsign)
        p.heading = self.ground.info(callsign).path.heading_at(state.progress_nm, 5 / NM_M) or 0.0
        self.planes.append(p)
        return p

    def step(self):
        events = self.ground.step(self.planes, lambda p, kind: self.perf.base_speed(kind, "narrowbody"))
        self.events += events
        return events

    def margins(self):
        found = {}
        for i, a in enumerate(self.planes):
            for b in self.planes[i + 1:]:
                found[(a.callsign, b.callsign)] = self.rules.margin_m(self.ground.pose_of(a), A320,
                                                                     self.ground.pose_of(b), A320)
        return found

    def run(self, seconds, test, until=None):
        """Advance; every second: separation kept, exclusive resources single-owned, no opposite directions
        on a directional segment, nobody moves backwards. An aircraft that reaches the end of its route
        leaves the movement network (as at a stand or on take-off) and is recorded in `finished`."""
        start = self.margins()
        for _ in range(seconds):
            before = {p.callsign: self.ground.states[p.callsign].progress_nm for p in self.planes}
            self.step()
            for p in self.planes:
                test.assertGreaterEqual(self.ground.states[p.callsign].progress_nm, before[p.callsign] - 1e-12)
            for pair, margin in self.margins().items():
                if pair in start:
                    test.assertGreaterEqual(margin, min(0.0, start[pair]) - 0.01, f"{pair} infringed ({margin:.1f} m)")
            self.check_ownership(test)
            for p in list(self.planes):
                if self.done(p):
                    self.finished.append(p.callsign)
                    self.planes.remove(p)
                    self.ground.forget(p.callsign)
            if until is not None and until():
                return True
        return until() if until else True

    def gone(self, *planes):
        return all(p.callsign in self.finished for p in planes)

    def check_ownership(self, test):
        resources = self.ground.resources
        for rid, owners in self.ground.reservations.holders.items():
            res = resources.resources[rid]
            if res.kind == "junction":
                test.assertLessEqual(len(owners), 1, f"{rid} owned by {owners}")
            elif res.directional:
                for other in (rid, *resources.coupled.get(rid, {})):
                    for c1, (d1, s1) in owners.items():
                        for c2, (d2, s2) in self.ground.reservations.holders.get(other, {}).items():
                            if c1 != c2:
                                test.assertFalse(resources.conflicting(rid, d1, s1, other, d2, s2),
                                                 f"{c1} on {rid} and {c2} on {other} in opposite directions")
        test.assertEqual(self.ground.reservations.conflicting_ownership, 0)

    def done(self, p):
        state = self.ground.states[p.callsign]
        return state.progress_nm >= self.ground.info(p.callsign).path.length - 1e-9

    def cycles(self):
        return [key for key in self.ground.deadlock_watch if not key.startswith("head-on:")]


WEST_TO_EAST = [(-1000, -2533), (0, -3000), (1500, -3000), (2500, -3467)]
EAST_TO_WEST = [(2500, -2533), (1500, -3000), (0, -3000), (-1000, -3467)]


class ResourceMapTests(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.map = self.world.ground.resources

    def resource_of(self, a, b):
        return self.map.edge_resource[edge_between(SURFACE, node_at(SURFACE, *a), node_at(SURFACE, *b))]

    def test_segments_run_between_junctions_and_carry_a_direction(self):
        west = self.resource_of((0, -3000), (1500, -3000))     # the lane, from junction W to junction E
        segment = self.map.resources[west[0]]
        self.assertEqual(segment.kind, "segment")
        self.assertEqual(segment.mode, "dynamic")
        self.assertEqual(segment.taxiways, ("L",))
        self.assertEqual(abs(west[1]), 1)
        for node in (node_at(SURFACE, 0, -3000), node_at(SURFACE, 1500, -3000)):
            self.assertIn(node, self.world.ground.junction_cluster)

    def test_runway_links_are_left_to_runway_occupancy(self):
        hold_link = self.resource_of((1500, -90), (1500, 0))
        self.assertEqual(self.map.resources[hold_link[0]].mode, "bidirectional")

    def test_parallel_taxiways_closer_than_the_separation_minimum_are_coupled(self):
        p1 = self.resource_of((7000, -3000), (9000, -3000))[0]
        p2 = self.resource_of((7000, -3045), (9000, -3045))[0]
        p3 = self.resource_of((7000, -3195), (9000, -3195))[0]
        self.assertIn(p2, self.map.coupled.get(p1, {}))
        orient, side_p1, side_p2 = self.map.coupled[p1][p2]
        self.assertEqual(orient, self.map.edge_resource[edge_between(SURFACE, node_at(SURFACE, 7000, -3000),
                                                                     node_at(SURFACE, 9000, -3000))][1]
                         * self.map.edge_resource[edge_between(SURFACE, node_at(SURFACE, 7000, -3045),
                                                               node_at(SURFACE, 9000, -3045))][1])
        self.assertGreater((side_p1[1] - side_p1[0]) * NM_M, 1500)      # side by side over most of the length
        self.assertNotIn(p3, self.map.coupled.get(p1, {}))
        self.assertNotIn(p3, self.map.coupled.get(p2, {}))
        # Crossing taxiways are not coupled (the intersection is the shared resource there).
        x1 = self.resource_of((5000, -3500), (5000, -3000))[0]
        x2 = self.resource_of((4500, -3000), (5000, -3000))[0]
        self.assertNotIn(x2, self.map.coupled.get(x1, {}))

    def test_route_visits_follow_the_path_in_order(self):
        world = World()
        p = world.add("A", WEST_TO_EAST)
        visits = world.ground.route_visits(p.callsign)
        kinds = [v.kind for v in visits]
        self.assertEqual(kinds, ["segment", "junction", "segment", "junction", "segment"])
        self.assertEqual(sorted(visits, key=lambda v: v.s_in), visits)
        lane = visits[2]
        self.assertEqual(self.map.resources[lane.resource].taxiways, ("L",))
        world.add("B", EAST_TO_WEST)
        lane_back = world.ground.route_visits("B")[2]
        self.assertEqual(lane_back.resource, lane.resource)
        self.assertEqual(lane_back.direction, -lane.direction)        # the same segment, the other way


class OpposingFlowTests(unittest.TestCase):
    def test_opposing_aircraft_never_meet_on_a_single_lane(self):
        world = World()
        a = world.add("AAA", WEST_TO_EAST, progress_m=300)
        b = world.add("BBB", EAST_TO_WEST, progress_m=200)
        lane = world.ground.route_visits("AAA")[2].resource
        both = []

        def check():
            owners = world.ground.reservations.holders.get(lane, {})
            if len(owners) > 1:
                both.append(dict(owners))
            return world.gone(a, b)
        self.assertTrue(world.run(900, self, check), "both aircraft should cross the lane")
        self.assertEqual(both, [])                  # never both on (or granted) the lane at once
        self.assertEqual(world.cycles(), [])
        # One waited for the other with a reservation reason, at a point outside the junction zone.
        waits = [e for e in world.events if e[0] == "stopped" and e[2].startswith("reservation:")]
        self.assertTrue(waits)

    def test_waiting_aircraft_waits_outside_the_junction_and_clear_of_its_traffic(self):
        world = World()
        a = world.add("AAA", WEST_TO_EAST, progress_m=900)     # on NW, close to W
        b = world.add("BBB", EAST_TO_WEST, progress_m=1050)    # already on the lane, heading west
        seen = []

        def check():
            state = world.ground.states["AAA"]
            if state.hold_reason.startswith("reservation:") and a.speed == 0:
                junction = world.ground.route_visits("AAA")[1]
                seen.append((state.progress_nm, junction.s_in))
            return world.gone(b)
        world.run(600, self, check)
        self.assertTrue(seen, "AAA waits for BBB")
        for s, zone in seen:
            self.assertLessEqual(s, zone + 1e-9)               # never inside the intersection zone

    def test_queues_from_both_sides_all_cross_without_gridlock_or_starvation(self):
        world = World()
        west = [world.add(f"W{i}", WEST_TO_EAST, progress_m=p) for i, p in enumerate((600, 400, 200))]
        east = [world.add(f"E{i}", EAST_TO_WEST, progress_m=p) for i, p in enumerate((600, 400, 200))]
        self.assertTrue(world.run(2400, self, lambda: world.gone(*west, *east)), f"finished {world.finished}")
        self.assertEqual(world.cycles(), [])
        self.assertEqual(world.ground.deadlocks, [])
        self.assertFalse(world.ground.recoveries)        # nothing needed re-routing: the lane alternated

    def test_starving_aircraft_gets_the_lane_although_the_other_flow_continues(self):
        perf = taxi_performance()
        world = World()
        waiter = world.add("WAIT", WEST_TO_EAST, progress_m=900)
        stream = [world.add(f"S{i}", EAST_TO_WEST, progress_m=1100 - 150 * i) for i in range(5)]
        self.assertTrue(world.run(3000, self, lambda: world.gone(waiter, *stream)), f"finished {world.finished}")
        self.assertLess(perf.starvation_wait_s, 3000)
        self.assertEqual(world.cycles(), [])


class IntersectionTests(unittest.TestCase):
    def test_no_entry_into_an_intersection_whose_way_out_is_held_the_other_way(self):
        world = World()
        # HELD sits on X2 east of the crossing, heading west towards it, held by ATC.
        held = world.add("HELD", [(5500, -3000), (5000, -3000), (5000, -2500)], progress_m=200)
        state = world.ground.states["HELD"]
        state.atc_hold, state.atc_hold_nm = True, state.progress_nm
        # GO comes from the south on X1 and wants to turn east onto X2 (HELD's segment, opposite way).
        go = world.add("GO", [(5000, -3500), (5000, -3000), (5500, -3000)], progress_m=0)
        junction = world.ground.route_visits("GO")[1]
        for _ in range(300):
            world.step()
            world.check_ownership(self)
            self.assertLessEqual(world.ground.states["GO"].progress_nm, junction.s_in + 1e-9)
        self.assertEqual(world.ground.states["GO"].hold_reason, "reservation:HELD")
        self.assertEqual(world.ground.reservations.refused["GO"][1], "HELD")
        self.assertEqual(world.cycles(), [])            # HELD waits for ATC, not for GO: a queue, not a deadlock
        state.atc_hold = False
        self.assertTrue(world.run(600, self, lambda: world.gone(held, go)))

    def test_one_aircraft_per_intersection(self):
        world = World()
        world.add("N", [(5000, -2500), (5000, -3000), (5000, -3500)], progress_m=380)
        world.add("W", [(4500, -3000), (5000, -3000), (5500, -3000)], progress_m=380)
        inside = []

        def check():
            owners = {}
            for item in world.ground.reservations.table:
                if item.resource.startswith("J:") and item.state in ("occupied", "granted"):
                    owners.setdefault(item.resource, set()).add(item.callsign)
            inside.extend(o for o in owners.values() if len(o) > 1)
            return not world.planes
        self.assertTrue(world.run(600, self, check))
        self.assertEqual(inside, [])


class LifecycleTests(unittest.TestCase):
    def granted(self, world, callsign):
        return [r for r in world.ground.reservations.table if r.callsign == callsign and r.state == "granted"]

    def test_hold_releases_lookahead_grants_and_keeps_what_the_aircraft_stands_on(self):
        world = World()
        p = world.add("AAA", WEST_TO_EAST, progress_m=700)
        for _ in range(20):
            world.step()
        self.assertTrue(self.granted(world, "AAA"))
        state = world.ground.states["AAA"]
        state.atc_hold, state.atc_hold_nm = True, state.progress_nm + world.perf.braking_nm(p.speed)
        for _ in range(30):
            world.step()
        self.assertEqual(p.speed, 0)
        for item in self.granted(world, "AAA"):
            self.assertLess(item.s_in, state.atc_hold_nm + 1e-9)          # nothing beyond the hold point
        occupied = [r for r in world.ground.reservations.table if r.callsign == "AAA" and r.state == "occupied"]
        self.assertTrue(occupied)

    def test_route_change_and_leaving_the_network_drop_reservations(self):
        world = World()
        world.add("AAA", [(5000, -2500), (5000, -3000), (5000, -3500)], progress_m=150)
        for _ in range(10):
            world.step()
        old = {r.resource for r in world.ground.reservations.table if r.callsign == "AAA"}
        # ATC re-route: turn east at the crossing instead of continuing south.
        world.ground.assign("AAA", world.route([(5000, -2500), (5000, -3000), (5500, -3000)]),
                            progress=world.ground.states["AAA"].progress_nm)
        self.assertNotIn("AAA", world.ground.reservations.granted)
        world.step()
        new = {r.resource for r in world.ground.reservations.table if r.callsign == "AAA"}
        south = world.ground.resources.edge_resource[edge_between(SURFACE, node_at(SURFACE, 5000, -3000),
                                                                  node_at(SURFACE, 5000, -3500))][0]
        east = world.ground.resources.edge_resource[edge_between(SURFACE, node_at(SURFACE, 5000, -3000),
                                                                 node_at(SURFACE, 5500, -3000))][0]
        self.assertIn(south, old)
        self.assertNotIn(south, new)                 # the old route's segment is no longer reserved
        self.assertIn(east, new)
        world.ground.forget("AAA")
        world.planes.clear()
        world.step()
        self.assertFalse([r for r in world.ground.reservations.table if r.callsign == "AAA"])
        self.assertNotIn("AAA", world.ground.reservations.granted)

    def test_completed_segments_are_released_once_the_tail_has_left(self):
        world = World()
        p = world.add("AAA", WEST_TO_EAST, progress_m=0)
        first = world.ground.route_visits("AAA")[0]
        world.run(400, self, lambda: world.ground.states["AAA"].progress_nm > first.s_out + A320.length_m / NM_M + 1e-6)
        world.step()                        # reservations are computed at the start of a second, before the move
        held = {r.resource for r in world.ground.reservations.table if r.callsign == "AAA" and r.state != "claimed"}
        self.assertNotIn(first.resource, held)
        del p

    def test_reservations_survive_a_save_round_trip(self):
        world = World()
        world.add("AAA", WEST_TO_EAST, progress_m=300)
        world.add("BBB", EAST_TO_WEST, progress_m=200)
        for _ in range(120):
            world.step()
        saved = world.ground.to_dict(["AAA", "BBB"])
        other = World()
        other.planes = world.planes
        other.ground.restore(*other.ground.parse(saved))
        self.assertEqual(other.ground.to_dict(["AAA", "BBB"]), saved)
        # Saves without the reservation blocks (written before this change) still load.
        legacy = {k: v for k, v in saved.items() if k not in ("reservations", "deadlock_watch")}
        states, occupancy, extra = other.ground.parse(legacy)
        self.assertEqual(extra, {"granted": {}, "waiting": {}, "rerouted": [], "watch": {}, "passes": {}, "gap": {}})
        with self.assertRaises(ValueError):
            other.ground.parse({**saved, "reservations": {"granted": {"AAA": ["S:999999"]}}})


class DirectionalModeTests(unittest.TestCase):
    def test_one_way_edges_are_respected_by_the_router_reservations_and_assignment(self):
        surface = layout()                             # a separate surface: the restriction is configuration
        west, east = node_at(surface, 0, -3000), node_at(surface, 1500, -3000)
        lane = edge_between(surface, west, east)
        surface.one_way_edges = {lane: west}            # eastbound only
        world = World(surface)
        rid = world.ground.resources.edge_resource[lane][0]
        self.assertEqual(world.ground.resources.resources[rid].mode, "one_way")
        with self.assertRaisesRegex(ValueError, "one-way"):
            world.add("BAD", EAST_TO_WEST)
        router = TaxiRouter(surface)
        self.assertFalse([s for s in router._steps(None, east) if s[0] == lane])
        self.assertTrue([s for s in router._steps(None, west) if s[0] == lane])
        # Same-direction traffic shares a one-way segment.
        a = world.add("A1", WEST_TO_EAST, progress_m=700)
        b = world.add("A2", WEST_TO_EAST, progress_m=450)
        self.assertTrue(world.run(900, self, lambda: world.gone(a, b)))
        self.assertEqual(world.cycles(), [])

    def test_bidirectional_segments_take_no_direction_lock(self):
        world = World()
        res = next(r for r in world.ground.resources.resources.values() if r.mode == "bidirectional")
        self.assertFalse(res.directional)


class DeadlockTests(unittest.TestCase):
    def test_wait_for_graph_cycles_and_queues(self):
        self.assertEqual(find_cycles({"A": "B", "B": "C"}), [])                  # a queue
        self.assertEqual(find_cycles({"A": "B", "B": "A"}), [("A", "B")])
        self.assertEqual(find_cycles({"C": "A", "A": "B", "B": "C", "D": "A"}), [("A", "B", "C")])
        self.assertEqual(find_cycles({}), [])

    def test_face_to_face_without_alternative_stays_stopped_and_asks_atc_once(self):
        world = World()
        # Both already on the lane, nose to nose: no forward route can avoid the other.
        a = world.add("AAA", WEST_TO_EAST, progress_m=1500)
        b = world.add("BBB", EAST_TO_WEST, progress_m=1500)
        positions = []
        for _ in range(120):
            world.step()
            positions.append((world.ground.states["AAA"].progress_nm, world.ground.states["BBB"].progress_nm))
        alerts = [e for e in world.events if e[0] in ("gridlock", "head_on")]
        self.assertTrue(alerts)
        self.assertEqual(len([e for e in alerts if e[0] == "gridlock"]), 1)       # once, not every second
        self.assertEqual(positions[-1], positions[-40])                           # stopped, safely
        self.assertTrue(world.ground.deadlocks)
        self.assertFalse(world.ground.recoveries)                                # no unsafe turnaround
        self.assertEqual((a.speed, b.speed), (0.0, 0.0))

    def test_head_on_is_resolved_by_a_forward_re_route_where_one_exists(self):
        world = World()
        stand = next(s.id for s in SURFACE.stands.values() if s.ref == "R1")
        a = world.add("AAA", [(-400, -6000), (1000, -6000), (2000, -6000), (2600, -6150)], progress_m=600, stand=stand)
        b = world.add("BBB", [(2400, -6000), (2000, -6000), (1000, -6000), (-400, -6000)], progress_m=500)
        self.assertTrue(world.run(900, self, lambda: world.gone(a, b)))
        self.assertTrue(world.ground.recoveries, "one aircraft must have been re-routed")
        recovery = world.ground.recoveries[0]
        self.assertEqual(recovery["rerouted"], "AAA")             # BBB has no alternative; AAA takes the bypass
        self.assertIn("RB", recovery["text"])                     # via the bypass, forward (no turnaround)
        self.assertTrue(any(e[0] == "rerouted" and e[1] == "AAA" for e in world.events))
        self.assertEqual(world.cycles(), [])

    def test_go_first_recovery_never_overrides_occupation_and_prefers_the_longest_wait(self):
        world = World()
        a = world.add("AAA", WEST_TO_EAST, progress_m=300)
        b = world.add("BBB", EAST_TO_WEST, progress_m=300)
        for _ in range(5):
            world.step()
        ground = world.ground
        for c in ("AAA", "BBB"):
            ground.states[c].hold_reason = "traffic:" + ("BBB" if c == "AAA" else "AAA")
        ground.reservations.waiting_s.update({"AAA": 10, "BBB": 50})
        ground.reservations.head_on.clear()
        ground.reservations.refused.clear()
        released = ground._release_one(("AAA", "BBB"), {p.callsign: p for p in world.planes})
        self.assertEqual(released[0], "BBB")                                  # the longer wait goes first
        ground.passes.clear()
        # What the chosen aircraft waits for is physically occupied by another: no pass, ATC decides.
        occupied = next(r for r in ground.reservations.table if r.callsign == "AAA" and r.state == "occupied")
        ground.reservations.refused["BBB"] = (occupied.resource, "AAA")
        self.assertIsNone(ground._release_one(("AAA", "BBB"), {p.callsign: p for p in world.planes}))
        self.assertEqual(ground.passes, {})
        del a, b

    def test_a_short_wait_behind_a_leader_is_not_a_deadlock(self):
        world = World()
        leader = world.add("LEAD", WEST_TO_EAST, progress_m=900)
        follower = world.add("FOLL", WEST_TO_EAST, progress_m=700)
        state = world.ground.states["LEAD"]
        state.atc_hold, state.atc_hold_nm = True, state.progress_nm
        for _ in range(60):
            world.step()
        self.assertTrue(world.ground.states["FOLL"].hold_reason)
        self.assertEqual(world.cycles(), [])
        self.assertFalse(world.ground.recoveries)
        state.atc_hold = False
        self.assertTrue(world.run(900, self, lambda: world.gone(leader, follower)))
        self.assertFalse(world.ground.recoveries)


class RealAirportTests(unittest.TestCase):
    def test_yssy_thirty_minute_run_no_longer_gridlocks(self):
        """The increment-3 measurement (high density, Arcade, seed 7, a controller that grants everything
        and never sequences) gridlocked at YSSY after about 3.5 minutes (1 landing, 0 departures). Measured as
        when this test was written: without the initial parked traffic added on 2026-11-25."""
        from measure_tower import measure
        result = measure("YSSY", 1800, parked=False)
        self.assertEqual(result["unresolved_deadlocks_at_end"], 0)
        self.assertEqual(result["conflicting_ownership"], 0)
        self.assertEqual(result["infringing_pair_seconds"]["taxi"], 0)
        self.assertEqual(result["infringing_pair_seconds"]["runway"], 0)
        self.assertGreaterEqual(result["landings"] + result["departures"], 6)

    def test_yssy_thirty_minute_run_with_parked_traffic(self):
        """The same scenario with the initial parked traffic (half to four fifths of the stands occupied): no
        gridlock left, no conflicting ownership, no infringement, and traffic keeps moving."""
        from measure_tower import measure
        result = measure("YSSY", 1800)
        self.assertEqual(result["unresolved_deadlocks_at_end"], 0)
        self.assertEqual(result["conflicting_ownership"], 0)
        self.assertEqual(result["infringing_pair_seconds"]["taxi"], 0)
        self.assertEqual(result["infringing_pair_seconds"]["runway"], 0)
        self.assertGreaterEqual(result["landings"], 3)
        self.assertGreaterEqual(result["departures"], 1)


if __name__ == "__main__":
    unittest.main()
