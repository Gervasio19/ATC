"""Runtime airport surface and taxi routing: one test per rule on synthetic layouts, plus shipped airports.

Fixture layouts are built with the importer test helpers (tests/test_airport_data.py), then loaded
with a metre-plane projection so coordinates read in metres (converted to NM like the game).
"""
import copy
import json
import math
import unittest

from test_airport_data import PLANE, Fixture, build, reference, standard_airport

from atc.aviation_data import AirportDatabase
from atc.airportdata.schema import load_layout
from atc.config import hubs
from atc.surface.routing import MAX_DEFLECTION_DEG, TaxiRoute, TaxiRouter, _assemble, _sample_heading
from atc.surface.safety import check_route
from atc.surface.surface import (
    COMPATIBLE_APPROXIMATE, INCOMPATIBLE, NM_M, UNKNOWN, StandSize, SurfaceUnavailable, _wingspan,
    build_surface, load_surface,
)
from atc.world import build_world

USABLE = ("VVTS", "VVNB", "WSSS", "RJTT", "VIDP", "EGLL", "EDDF", "YSSY", "FAOR", "SBGR")
CRITICAL = ("VHHH", "VTBS", "OMDB", "KJFK", "KATL")


def project(lat, lon):
    x, y = PLANE.to_xy(lat, lon)
    return x / NM_M, y / NM_M


def surface_of(document):
    return build_surface(document, project)


def node_at(surface, x_m, y_m, tolerance_m=1.0):
    for node in surface.nodes.values():
        if math.hypot(node.x * NM_M - x_m, node.y * NM_M - y_m) <= tolerance_m:
            return node.id
    raise AssertionError(f"no node at {x_m},{y_m}")


def crossing_airport(far_hold=True):
    """Standard airport plus a taxiway crossing the runway at x=1500 to a north apron with stands."""
    fixture = Fixture()
    ref = standard_airport(fixture)
    north_hold = fixture.node(1500, 90, aeroway="holding_position", ref="C-N") if far_hold else (1500, 90)
    fixture.way([(1500, 0), north_hold, (1500, 200)], aeroway="taxiway", ref="C")
    fixture.way([(1000, 200), (1500, 200), (2000, 200)], aeroway="taxiway", ref="N")
    fixture.way([(1000, 200), (1000, 400), (2000, 400), (2000, 200)], aeroway="taxilane", ref="NL")
    for i in range(8):
        fixture.node(1100 + i * 100, 460, aeroway="parking_position", ref=f"N{i + 1}")
    document = build(fixture, ref)
    if not far_hold:
        # Remove the holding point the importer synthesised north of the runway, to model missing data.
        surface = surface_of(document)
        north = [h for h in document["holding_points"]
                 if surface.nodes[h["node"]].y * NM_M > 0 and abs(surface.nodes[h["node"]].x * NM_M - 1500) < 1]
        assert north, "fixture should have a north-side hold to remove"
        document["holding_points"] = [h for h in document["holding_points"] if h not in north]
    return document


class SurfaceModelTests(unittest.TestCase):
    def test_status_provenance_and_flags_are_carried_over_unchanged(self):
        fixture = Fixture()
        document = build(fixture, standard_airport(fixture))
        surface = surface_of(document)
        self.assertEqual(surface.status, document["validation"]["status"])
        self.assertEqual(surface.layout_version, document["layout_version"])
        self.assertEqual(surface.tower_playable, document["validation"]["tower_playable"])
        self.assertIn("OpenStreetMap", surface.attribution)
        raw_edges = {edge["id"]: edge for edge in document["edges"]}
        for edge in surface.edges.values():
            self.assertEqual(edge.approximate, raw_edges[edge.id]["approximate"])
            self.assertEqual(edge.inference, raw_edges[edge.id].get("inference", ""))
        raw_holds = {hold["node"]: hold for hold in document["holding_points"]}
        for hold in surface.holds.values():
            self.assertEqual(hold.source, raw_holds[hold.node]["source"])
            self.assertEqual(hold.approximate, raw_holds[hold.node]["approximate"])

    def test_edge_geometry_starts_and_ends_exactly_at_its_nodes(self):
        fixture = Fixture()
        surface = surface_of(build(fixture, standard_airport(fixture)))
        for edge in surface.edges.values():
            a, b = surface.nodes[edge.a], surface.nodes[edge.b]
            self.assertEqual(edge.points[0], (a.x, a.y))
            self.assertEqual(edge.points[-1], (b.x, b.y))

    def test_missing_or_malformed_layouts_are_refused(self):
        with self.assertRaises(SurfaceUnavailable):
            load_surface("ZZZZ", project)


class SideCompletionTests(unittest.TestCase):
    def test_geometric_side_agrees_with_every_side_the_layout_lists(self):
        from atc.surface.surface import geometric_side
        database = AirportDatabase()
        for hub in hubs():
            world = build_world(database, hub)
            surface = load_surface(hub["icao"], world.project)
            filled = set(surface.sides_from_geometry)
            for items in surface.access.values():
                for access in items:
                    for side, edges in access.sides.items():
                        for edge in edges:
                            if (access.node, edge) not in filled:
                                # Never the opposite side; None (within 0.5 m of the centreline 25 m out)
                                # is ambiguous and is never used to fill a side.
                                self.assertIn(geometric_side(surface, access.runway, access.node, edge), (side, None),
                                              f"{hub['icao']} {access.node} {edge}")

    def test_sides_missing_from_the_file_are_filled_and_recorded(self):
        fixture = Fixture()
        surface = surface_of(build(fixture, standard_airport(fixture, hold_on_way=False)))
        self.assertTrue(surface.sides_from_geometry)
        for node, edge in surface.sides_from_geometry:
            self.assertIsNotNone(surface.side_of(node, edge))


class StandSizeTests(unittest.TestCase):
    def test_wingspan_limit_is_spacing_minus_clearance_and_always_approximate(self):
        size = _wingspan((0.0, 0.0), "A", [("A", (0.0, 0.0)), ("B", (50 / NM_M, 0.0))])
        self.assertEqual(size.basis, "spacing_heuristic")
        self.assertAlmostEqual(size.max_wingspan_m, 42.5)
        self.assertEqual(size.neighbour, "B")
        self.assertTrue(size.approximate)
        self.assertEqual(size.accepts(36.0), COMPATIBLE_APPROXIMATE)
        self.assertEqual(size.accepts(60.0), INCOMPATIBLE)
        self.assertIsNone(_wingspan((0, 0), "A", [("B", (200 / NM_M, 0))]).max_wingspan_m)   # isolated

    def test_unknown_never_means_unlimited(self):
        isolated = _wingspan((0.0, 0.0), "A", [("B", (400 / NM_M, 0.0))])
        overlapping = _wingspan((0.0, 0.0), "A", [("B", (5 / NM_M, 0.0))])
        for size in (isolated, overlapping, StandSize(None, "not_connected", None, None)):
            self.assertIsNone(size.max_wingspan_m)
            self.assertEqual(size.accepts(1.0), UNKNOWN)
            self.assertEqual(size.accepts(80.0), UNKNOWN)
        self.assertEqual(isolated.basis, "isolated")
        self.assertEqual(overlapping.basis, "overlapping_positions")

    def test_limit_is_capped_at_the_largest_aircraft_class(self):
        size = _wingspan((0.0, 0.0), "A", [("B", (120 / NM_M, 0.0))])
        self.assertEqual(size.max_wingspan_m, 80.0)


class RoutingRuleTests(unittest.TestCase):
    def setUp(self):
        fixture = Fixture()
        self.document = build(fixture, standard_airport(fixture))
        self.surface = surface_of(self.document)
        self.router = TaxiRouter(self.surface)

    def assert_safe(self, route, surface=None):
        self.assertIsNotNone(route)
        self.assertEqual(check_route(surface or self.surface, route), [])

    def test_departure_route_ends_at_the_holding_point_of_the_full_length_entry(self):
        stand = sorted(s.id for s in self.surface.operational_stands())[0]
        route = self.router.to_departure(stand, "09")
        self.assert_safe(route)
        self.assertEqual(route.entry_node, node_at(self.surface, 0, 0))
        hold = self.surface.holds[route.nodes[-1]]
        self.assertIn("09/27", hold.protects)
        self.assertEqual(route.events[-1].kind, "holding_point")
        self.assertTrue(route.lineup)
        self.assertNotIn(route.entry_node, route.nodes)

    def test_no_route_ever_uses_a_runway_edge(self):
        for stand in self.surface.operational_stands():
            for route in self.router.departure_routes(stand.id).values():
                self.assertFalse(any(self.surface.edges[e].kind == "runway" for e in route.edges))

    def test_single_route_and_all_ends_queries_agree(self):
        for stand in self.surface.operational_stands():
            many = self.router.departure_routes(stand.id)
            for end in ("09", "27"):
                one = self.router.to_departure(stand.id, end)
                self.assertEqual(one.nodes, many[end].nodes)

    def test_routes_are_deterministic(self):
        stand = sorted(s.id for s in self.surface.operational_stands())[3]
        first = TaxiRouter(self.surface).to_departure(stand, "27")
        for _ in range(3):
            self.assertEqual(TaxiRouter(surface_of(copy.deepcopy(self.document))).to_departure(stand, "27").nodes,
                             first.nodes)

    def test_never_passes_through_another_stand(self):
        for stand in self.surface.operational_stands():
            route = self.router.to_departure(stand.id, "09")
            inner = route.edges[1:]
            self.assertFalse(any(self.surface.edges[e].kind == "stand" for e in inner))

    def test_landing_exit_route_vacates_past_the_holding_point_first(self):
        exit_node = node_at(self.surface, 1500, 0)
        stand = sorted(s.id for s in self.surface.operational_stands())[0]
        route = self.router.to_stand(exit_node, "09", stand)
        self.assert_safe(route)
        kinds = [event.kind for event in route.events]
        self.assertEqual(kinds.index("vacated"), min(i for i, k in enumerate(kinds) if k != "taxiway"))
        self.assertEqual(route.events[-1].kind, "stand")
        self.assertEqual(route.start_runway, "09/27")

    def test_exit_angled_against_the_landing_direction_is_refused(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(2000, 0), (2150, -200)], aeroway="taxiway", ref="RX")    # rapid exit for runway 09
        fixture.way([(2800, -200), (2800, -400)], aeroway="taxiway", ref="B2")  # so eastbound traffic can reach L
        surface = surface_of(build(fixture, ref))
        router = TaxiRouter(surface)
        exit_node = node_at(surface, 2000, 0)
        stand = sorted(s.id for s in surface.operational_stands())[0]
        self.assertIsNotNone(router.to_stand(exit_node, "09", stand))
        self.assertIsNone(router.to_stand(exit_node, "27", stand))      # would need a 127 degree turn

    def test_turns_sharper_than_the_limit_are_refused_and_measured_on_geometry(self):
        fixture = Fixture()
        ref = standard_airport(fixture, stands=0)
        # Spur leaving taxilane L eastwards at about 18 degrees; a stand at its end.
        fixture.way([(1000, -400), (1150, -350)], aeroway="taxilane", ref="S")
        fixture.node(1170, -330, aeroway="parking_position", ref="SPUR")
        for i in range(8):
            fixture.node(400 + i * 60, -460, aeroway="parking_position", ref=f"P{i}")
        surface = surface_of(build(fixture, ref))
        router = TaxiRouter(surface)
        route = router.to_stand(node_at(surface, 3000, 0), "27", "SPUR")
        self.assert_safe(route, surface)
        junction = node_at(surface, 1000, -400)
        i = route.nodes.index(junction)
        arrive = router.arrive[(route.edges[i - 1], junction)]
        leave = router.leave[(route.edges[i], junction)]
        self.assertLessEqual(abs((leave - arrive + 180) % 360 - 180), MAX_DEFLECTION_DEG)
        self.assertIn(node_at(surface, 200, -400), route.nodes)     # had to come round via B1 heading east

    def test_heading_uses_the_geometry_nearest_the_junction(self):
        hook = ((0.0, 0.0), (0.0, 10 / NM_M), (30 / NM_M, 10 / NM_M))        # north 10 m then east 30 m
        self.assertAlmostEqual(_sample_heading(hook), math.degrees(math.atan2(5, 10)) % 360, delta=0.5)
        chord = math.degrees(math.atan2(30, 10))
        self.assertGreater(abs(_sample_heading(hook) - chord), 20)        # not the node-to-node chord


class CrossingRuleTests(unittest.TestCase):
    def test_crossing_needs_both_holding_points_and_records_them(self):
        surface = surface_of(crossing_airport(far_hold=True))
        router = TaxiRouter(surface)
        south = node_at(surface, 1500, 0)
        route = router.to_stand(node_at(surface, 0, 0), "09", "N1")
        self.assertIsNotNone(route)
        self.assertEqual(check_route(surface, route), [])
        self.assertIn(south, route.nodes)
        (runway, before, after), = route.crossings
        self.assertEqual(runway, "09/27")
        self.assertLess(surface.nodes[before].y, 0)
        self.assertGreater(surface.nodes[after].y, 0)
        kinds = [e.kind for e in route.events if e.kind != "taxiway"]
        self.assertEqual(kinds, ["vacated", "hold_short", "cross_runway", "vacated", "stand"])
        hold_short = next(e for e in route.events if e.kind == "hold_short")
        self.assertEqual(hold_short.node, before)

    def test_crossing_without_a_far_side_hold_is_never_routed(self):
        surface = surface_of(crossing_airport(far_hold=False))
        router = TaxiRouter(surface)
        self.assertIsNone(router.to_stand(node_at(surface, 0, 0), "09", "N1"))
        self.assertEqual(router.departure_routes("N1"), {})

    def test_hold_for_another_runway_does_not_protect_this_one(self):
        fixture = Fixture()
        fixture.way([(0, 0), (3000, 0)], aeroway="runway", ref="09L/27R", width="45")
        fixture.way([(0, -500), (3000, -500)], aeroway="runway", ref="09R/27L", width="45")
        fixture.way([(0, -250), (3000, -250)], aeroway="taxiway", ref="M")
        fixture.way([(0, -800), (3000, -800)], aeroway="taxiway", ref="A")
        for x in (0, 3000):
            fixture.way([(x, 0), (x, -250), (x, -500), (x, -800)], aeroway="taxiway", ref=f"X{x}")
        fixture.way([(200, -800), (200, -1000), (2800, -1000)], aeroway="taxilane", ref="L")
        for i in range(10):
            fixture.node(400 + i * 200, -1060, aeroway="parking_position", ref=str(i))
        ref = reference((("09L", "27R"), {"09L": (0, 0), "27R": (3000, 0)}),
                        (("09R", "27L"), {"09R": (0, -500), "27L": (3000, -500)}))
        document = build(fixture, ref)
        surface = surface_of(document)
        router = TaxiRouter(surface)
        route = router.to_departure("0", "09L")
        self.assertIsNotNone(route)
        self.assertEqual(check_route(surface, route), [])
        self.assertEqual([c[0] for c in route.crossings], ["09R/27L"])
        # Strip every hold protecting 09L/27R: the north runway must become unreachable, even though
        # holds for 09R/27L still lie on the way.
        document["holding_points"] = [h for h in document["holding_points"] if "09L/27R" not in h["protects"]]
        surface = surface_of(document)
        self.assertIsNone(TaxiRouter(surface).to_departure("0", "09L"))
        self.assertIsNotNone(TaxiRouter(surface).to_departure("0", "09R"))

    def test_same_side_runway_excursion_is_never_a_step(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(2100, -200), (2200, 0)], aeroway="taxiway", ref="V1")
        fixture.way([(2300, -200), (2200, 0)], aeroway="taxiway", ref="V2")
        surface = surface_of(build(fixture, ref))
        router = TaxiRouter(surface)
        apex = node_at(surface, 2200, 0)
        for incoming in surface.adjacency[apex]:
            if surface.edges[incoming].kind == "runway":
                continue
            onward = [step[0] for step in router._steps(incoming, apex)]
            same_side = [e for e in onward if surface.side_of(apex, e) == surface.side_of(apex, incoming)]
            self.assertEqual(same_side, [])


class SafetyCheckerTests(unittest.TestCase):
    """check_route must catch unsafe routes on its own, without the router's help."""

    def setUp(self):
        self.surface = surface_of(crossing_airport(far_hold=True))
        self.router = TaxiRouter(self.surface)

    def path(self, *points_m):
        nodes = [node_at(self.surface, x, y) for x, y in points_m]
        edges = []
        for a, b in zip(nodes, nodes[1:]):
            edge = next(e for e in self.surface.adjacency[a] if self.surface.edges[e].other(a) == b)
            edges.append(edge)
        return nodes, edges

    def test_taxiing_along_the_runway_is_reported(self):
        nodes, edges = self.path((0, 0), (1500, 0))
        route = _assemble(self.surface, "to_stand", nodes, edges, stand="")
        self.assertTrue(any("runway edge" in p for p in check_route(self.surface, route)))

    def test_entering_a_runway_without_its_hold_is_reported(self):
        hold = next(h.node for h in self.surface.holds.values() if abs(self.surface.nodes[h.node].x * NM_M - 1500) < 1
                    and self.surface.nodes[h.node].y < 0)
        start = node_at(self.surface, 1500, -200)
        # Remove the hold, then walk straight across: the checker must object.
        surface = surface_of(crossing_airport(far_hold=True))
        del surface.holds[hold]
        nodes = [start, hold, node_at(surface, 1500, 0)]
        edges = [next(e for e in surface.adjacency[a] if surface.edges[e].other(a) == b) for a, b in zip(nodes, nodes[1:])]
        route = _assemble(surface, "departure", nodes[:2], edges[:1], runway_end="09", entry_node=nodes[2])
        self.assertTrue(any("without passing its holding point" in p for p in check_route(surface, route)))

    def test_route_for_another_layout_version_is_refused(self):
        route = self.router.to_departure("1", "09")
        route.layout_version = "ZZZZ-other"
        self.assertEqual(check_route(self.surface, route), ["route was made for a different layout version"])


class RouteSerialisationTests(unittest.TestCase):
    def test_round_trip_rebuilds_the_same_route_and_refuses_other_layouts(self):
        surface = surface_of(crossing_airport(far_hold=True))
        router = TaxiRouter(surface)
        for route in (router.to_departure("1", "27"), router.to_stand(node_at(surface, 0, 0), "09", "N1")):
            raw = json.loads(json.dumps(route.to_dict()))
            again = TaxiRoute.from_dict(surface, raw)
            self.assertEqual((again.nodes, again.edges, again.events, again.crossings, again.lineup),
                             (route.nodes, route.edges, route.events, route.crossings, route.lineup))
            raw["layout_version"] = "other"
            with self.assertRaises(ValueError):
                TaxiRoute.from_dict(surface, raw)


class ShippedSurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = AirportDatabase()
        cls.worlds, cls.surfaces = {}, {}
        for hub in hubs():
            world = build_world(database, hub)
            cls.worlds[hub["icao"]] = world
            cls.surfaces[hub["icao"]] = load_surface(hub["icao"], world.project)

    def test_classifications_are_preserved(self):
        for icao in USABLE:
            self.assertTrue(self.surfaces[icao].tower_playable, icao)
            self.assertEqual(self.surfaces[icao].status, "approximate")
        for icao in CRITICAL:
            self.assertFalse(self.surfaces[icao].tower_playable, icao)
            self.assertEqual(self.surfaces[icao].status, "critical_failure")
        for icao, surface in self.surfaces.items():
            self.assertEqual(surface.layout_version, load_layout(icao)["layout_version"])

    def test_surface_uses_the_world_projection(self):
        for icao in ("VVTS", "EGLL", "KATL"):
            layout, world, surface = load_layout(icao), self.worlds[icao], self.surfaces[icao]
            for raw in layout["nodes"][::97]:
                x, y = world.project(raw["lat"], raw["lon"])
                node = surface.nodes[raw["id"]]
                self.assertAlmostEqual(node.x, x, places=12)
                self.assertAlmostEqual(node.y, y, places=12)

    def test_operational_stands_match_the_validation_report(self):
        for icao in USABLE + CRITICAL:
            expected = load_layout(icao)["validation"]["inventory"]["stands"]["operational"]
            self.assertEqual(len(self.surfaces[icao].operational_stands()), expected, icao)

    def test_every_stand_records_how_its_size_was_derived(self):
        for surface in self.surfaces.values():
            for stand in surface.stands.values():
                self.assertIn(stand.size.basis, ("spacing_heuristic", "overlapping_positions", "isolated", "not_connected"))
                self.assertTrue(stand.size.approximate)
                if stand.size.basis != "spacing_heuristic":
                    self.assertIsNone(stand.size.max_wingspan_m)


if __name__ == "__main__":
    unittest.main()
