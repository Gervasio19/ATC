"""Per-runway capability model (atc/surface/capabilities.py): Tower availability, individual runway
availability (take-off/landing versus crossing/occupancy) and runway geometry verification status are
separate, and a runway only takes part in crossings and occupancy when its position is reliable."""
import math
import unittest

from atc.config import SessionConfig, hubs
from atc.session import PositionSession, airport_capabilities, apply_operational_blocks
from atc.surface.capabilities import (CONFIRMED, EXTENT_DISPUTED, FAILED_REFERENCE, NOT_IN_LAYOUT, PASSED, UNRELIABLE,
                                      capabilities_from_validation, runway_position)
from atc.surface.routing import TaxiRouter, _assemble
from atc.surface.surface import NM_M, load_surface

M_PER_DEG = 111194.9


def runway(width=45.0):
    """An east-west runway 3000 m long at the equator, 09 at lon 0."""
    return {"id": "09/27", "designators": ["09", "27"], "width_m": width,
            "ends": {"09": {"lat": 0.0, "lon": 0.0}, "27": {"lat": 0.0, "lon": 3000 / M_PER_DEG}}}


def comparison(end, east_m, north_m, ok=False, withheld=False):
    return {"runway": "09/27", "check": f"end {end} position", "pass": ok,
            "reference": None if withheld else [north_m / M_PER_DEG, east_m / M_PER_DEG],
            "reference_source": {"tier": "official" if withheld else "secondary"}}


def validation(comparisons, *, tower_playable=False):
    return {"status": "critical_failure", "tower_playable": tower_playable,
            "critical": [{"code": "runway_geometry", "runway": "09/27", "message": "09/27 does not match"}],
            "runway_comparisons": comparisons + [
                {"runway": "18/36", "check": "length", "pass": True, "reference": 1, "reference_source": {}}],
            "inventory": {"runway_end_capabilities": {
                "09": {"runway": "09/27", "arrival": True, "departure": True},
                "27": {"runway": "09/27", "arrival": True, "departure": True},
                "18": {"runway": "18/36", "arrival": True, "departure": True},
                "36": {"runway": "18/36", "arrival": True, "departure": True}}}}


class RunwayPositionTests(unittest.TestCase):
    def test_extent_disputed_when_the_mapped_runway_covers_the_reference(self):
        status, uncertainty, _ = runway_position(runway(), [comparison("09", 0, 3, ok=True), comparison("27", 2800, -10)])
        self.assertEqual(status, EXTENT_DISPUTED)
        self.assertAlmostEqual(uncertainty, 10.0, delta=0.1)

    def test_unreliable_when_the_reference_lies_off_the_mapped_runway(self):
        status, _, why = runway_position(runway(width=45.0), [comparison("09", 0, 0, ok=True), comparison("27", 2900, 30)])
        self.assertEqual(status, UNRELIABLE)
        self.assertIn("half the runway width", why)

    def test_unreliable_when_the_reference_runway_is_longer_than_the_mapped_one(self):
        status, _, why = runway_position(runway(), [comparison("09", 0, 0, ok=True), comparison("27", 3200, 0)])
        self.assertEqual(status, UNRELIABLE)
        self.assertIn("extends beyond", why)

    def test_unreliable_without_reference_positions(self):
        self.assertEqual(runway_position(runway(), [comparison("09", 0, 0, ok=True), comparison("27", 0, 0, withheld=True)])[0],
                         UNRELIABLE)
        self.assertEqual(runway_position(runway(), [comparison("27", 2800, 0)])[0], UNRELIABLE)   # one end only


class CapabilitySeparationTests(unittest.TestCase):
    def test_takeoff_landing_crossing_and_verification_are_separate(self):
        caps = capabilities_from_validation("ZZZZ", validation([comparison("09", 0, 0, ok=True), comparison("27", 2800, 0)]),
                                            runways=[runway()])
        rc, other = caps.runways["09/27"], caps.runways["18/36"]
        self.assertEqual((rc.geometry, rc.position, rc.takeoff_landing, rc.crossing_occupancy),
                         (FAILED_REFERENCE, EXTENT_DISPUTED, False, True))
        self.assertEqual((other.geometry, other.position, other.takeoff_landing, other.crossing_occupancy),
                         (PASSED, CONFIRMED, True, True))
        self.assertEqual(caps.tower.state, "restricted")
        self.assertEqual(caps.usable_ends, ("18", "36"))

    def test_an_unreliable_runway_is_never_crossed_and_disables_tower(self):
        caps = capabilities_from_validation("ZZZZ", validation([comparison("09", 0, 0, ok=True), comparison("27", 2900, 40)]),
                                            runways=[runway()])
        rc = caps.runways["09/27"]
        self.assertEqual((rc.position, rc.takeoff_landing, rc.crossing_occupancy), (UNRELIABLE, False, False))
        self.assertEqual(caps.tower.state, "unavailable")
        self.assertIn("position of runway 09/27 is not reliable", caps.tower.reason)
        self.assertEqual(caps.approach.state, "restricted")            # Approach uses the runway that passed
        # Without the layout's runway records nothing can be confirmed: the conservative answer.
        unknown = capabilities_from_validation("ZZZZ", validation([comparison("09", 0, 0, ok=True), comparison("27", 2800, 0)]))
        self.assertEqual(unknown.runways["09/27"].position, UNRELIABLE)
        self.assertEqual(unknown.tower.state, "unavailable")

    def test_shipped_airports(self):
        expected = {"VTBS": {"02L/20R": (NOT_IN_LAYOUT, False)},
                    "VHHH": {"07C/25C": (EXTENT_DISPUTED, True), "07L/25R": (EXTENT_DISPUTED, True)},
                    "KJFK": {"04L/22R": (EXTENT_DISPUTED, True)}, "KATL": {"09L/27R": (EXTENT_DISPUTED, True)},
                    "OMDB": {"12L/30R": (EXTENT_DISPUTED, True), "12R/30L": (EXTENT_DISPUTED, True)}}
        for hub in hubs():
            icao = hub["icao"]
            with self.subTest(icao=icao):
                caps = airport_capabilities(icao)
                odd = {rid: (rc.position, rc.crossing_occupancy) for rid, rc in caps.runways.items() if rc.geometry != PASSED}
                self.assertEqual(odd, expected.get(icao, {}))
                for rc in caps.runways.values():
                    self.assertEqual(rc.takeoff_landing and rc.geometry != PASSED, False)  # take-off/landing only if passed
                    self.assertTrue(rc.crossing_occupancy == (rc.position in (CONFIRMED, EXTENT_DISPUTED)))
        self.assertAlmostEqual(airport_capabilities("VHHH").runways["07C/25C"].position_uncertainty_m, 12.4, delta=0.1)
        # OMDB: positions agree laterally, but no runway passed for take-off or landing: Tower stays unavailable.
        self.assertEqual(airport_capabilities("OMDB").tower.state, "unavailable")


class BlockTests(unittest.TestCase):
    def fresh(self, icao):
        sim = PositionSession(SessionConfig(position="tower", airport=icao, seed=4))
        surface = load_surface(icao, sim.world.project)
        apply_operational_blocks(surface, icao, sim.world.project)
        return sim, surface

    def test_a_runway_whose_position_is_unreliable_is_never_entered(self):
        # KATL: departures to 09R cross 09L/27R. Mark it unreliable on a private copy of the surface.
        sim, surface = self.fresh("KATL")
        plain = TaxiRouter(surface)
        crossing = None
        for stand in sorted(s.id for s in surface.operational_stands())[:200]:
            route = plain.to_departure(stand, "09R")
            if route is not None and "09L/27R" in [c[0] for c in route.crossings]:
                crossing = (stand, route)
                break
        self.assertIsNotNone(crossing)
        surface.blocked_runways = frozenset({"09L/27R"})
        blocked = TaxiRouter(surface)
        again = blocked.to_departure(crossing[0], "09R")
        self.assertTrue(again is None or "09L/27R" not in [c[0] for c in again.crossings])
        for stand in sorted(s.id for s in surface.operational_stands())[:60]:
            for route in blocked.departure_routes(stand).values():
                self.assertFalse(any("09L/27R" in surface.nodes[n].runways for n in route.nodes + [route.entry_node]))
        from atc.surface.ground import GroundControl
        ground = GroundControl(surface, blocked, sim.ground.perf, sim.ground.separation, sim._footprint)
        with self.assertRaisesRegex(ValueError, "enters runway 09L/27R"):
            ground.assign("TEST1", crossing[1])

    def test_taxiways_onto_a_runway_missing_from_the_layout_are_closed(self):
        sim, surface = self.fresh("VTBS")
        self.assertTrue({"e306", "e307"} <= surface.blocked_edges)        # F8, F9: reachable, lead onto 02L/20R
        self.assertTrue(any("02L/20R" in note for note in surface.block_notes))
        router = TaxiRouter(surface)
        for stand in sorted(s.id for s in surface.operational_stands())[:60]:
            for route in router.departure_routes(stand).values():
                self.assertFalse(set(route.edges) & surface.blocked_edges)
        edge = surface.edges["e306"]
        closed = _assemble(surface, "vacate", [edge.a, edge.b], [edge.id])
        with self.assertRaisesRegex(ValueError, "closed taxi edge e306"):
            sim.ground.assign("TEST2", closed)
        live = PositionSession(SessionConfig(position="tower", airport="VTBS", seed=4))
        self.assertTrue(any("are closed" in note for note in live.approach_notices()))

    def test_position_uncertainty_widens_the_runway_envelope(self):
        """VHHH 07C/25C: the mapped centreline is up to 12.4 m off the reference, so an aircraft must stand
        12.4 m farther away from it before it is outside the runway's separation envelope."""
        from atc.surface.ground import GroundControl
        from atc.surface.separation import Pose
        sim, surface = self.fresh("VHHH")
        self.assertAlmostEqual(surface.runway_uncertainty_m["07C/25C"], 12.4, delta=0.1)
        ground = GroundControl(surface, TaxiRouter(surface), sim.ground.perf, sim.ground.separation, sim._footprint)
        rw = surface.runways["07C/25C"]
        (x1, y1), (x2, y2) = [(rw.ends[d].x, rw.ends[d].y) for d in rw.designators]
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        length = math.hypot(x2 - x1, y2 - y1)
        nx, ny = -(y2 - y1) / length, (x2 - x1) / length              # unit normal to the centreline
        heading = math.degrees(math.atan2(-nx, -ny)) % 360             # facing the runway
        fp = sim._footprint(SimpleAircraft())

        def first_clear():
            d = 30.0
            while not ground.outside_runway_envelope(Pose(mx + nx * d / NM_M, my + ny * d / NM_M, heading), fp, "07C/25C"):
                d += 0.1
            return d
        with_uncertainty = first_clear()
        saved, surface.runway_uncertainty_m = surface.runway_uncertainty_m, {}
        try:
            without = first_clear()
        finally:
            surface.runway_uncertainty_m = saved
        self.assertGreaterEqual(without, 60.0 - 0.1)
        # The geometry part is evaluated with the runway user at several points along the centreline, so the
        # widening is close to, and never more than, the uncertainty.
        self.assertGreaterEqual(with_uncertainty - without, 0.85 * 12.4)
        self.assertLessEqual(with_uncertainty - without, 12.4 + 0.2)


class SimpleAircraft:
    aircraft_variant_id = ""


if __name__ == "__main__":
    unittest.main()
