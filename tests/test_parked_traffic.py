"""Initial parked airport traffic: every Tower session on the real layout starts with 50-80 % of its parking
capacity occupied by parked aircraft. They stay outside the ATC lifecycle and off the radar until a
scheduled departure activates one of them. Covers airport coverage, parking integrity, radar and ATC
activation, the New Game lifecycle (fresh, varied, never leaking), persistence and regression."""
import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from atc.config import SessionConfig, hubs
from atc.persistence import load_session, save_session
from atc.session import PositionSession, tower_layout_status
from atc.surface.surface import INCOMPATIBLE

PLAYABLE = [hub["icao"] for hub in hubs() if tower_layout_status(hub["icao"])[0]]


def tower(icao="VVTS", seed=5, **values):
    return PositionSession(SessionConfig(position="tower", airport=icao, seed=seed, **values))


def signature(sim):
    """What a player would see of the parked traffic: who is parked where, in what."""
    return sorted((f.stand, f.plane.callsign, f.plane.registration, f.plane.aircraft_variant_id)
                  for f in sim.parked_aircraft)


def hold_traffic(sim):
    """No scheduled traffic, so parked aircraft can only change if something else moves them."""
    sim.next_supplemental_seconds = 10**9
    sim.emergency_at = sim.weather_shift_at = -1
    return sim


_CACHE: dict = {}


def session(icao):
    if icao not in _CACHE:
        _CACHE[icao] = tower(icao)
    return _CACHE[icao]


class AirportCoverageTests(unittest.TestCase):
    def test_fourteen_playable_airports(self):
        self.assertEqual(len(PLAYABLE), 14)

    def test_every_playable_airport_starts_50_to_80_percent_occupied(self):
        capacities = set()
        for icao in PLAYABLE:
            sim = session(icao)
            occupied, capacity = sim.parked_occupancy()
            capacities.add(capacity)
            with self.subTest(icao=icao, occupied=occupied, capacity=capacity):
                self.assertGreater(len(sim.parked_aircraft), 0)
                self.assertGreater(capacity, 0)
                self.assertGreaterEqual(occupied / capacity, 0.5)
                self.assertLessEqual(occupied / capacity, 0.8)
        self.assertGreater(len(capacities), 10)                  # capacities really differ (95 to 544 stands)

    def test_occupancy_stays_in_range_for_many_seeds(self):
        for seed in range(1, 13):
            sim = tower("VIDP", seed=seed)
            occupied, capacity = sim.parked_occupancy()
            with self.subTest(seed=seed):
                self.assertTrue(0.5 <= occupied / capacity <= 0.8, (occupied, capacity))

    def test_other_positions_have_no_parked_traffic(self):
        for position in ("approach", "enroute"):
            sim = PositionSession(SessionConfig(position=position, airport="VVTS", seed=5))
            self.assertEqual(sim.parked_aircraft, [])
            self.assertEqual(sim.parking_capacity(), [])

    def test_no_capacity_means_no_parked_traffic_and_nothing_invented(self):
        sim = tower("VVTS")
        stands_before = dict(sim.surface.stands)
        sim.parking_capacity = lambda: []                       # an airport without usable stand data
        sim._populate_parked_traffic()
        self.assertEqual((sim.parked_aircraft, sim.ground.parked_stands), ([], {}))
        self.assertEqual(sim.surface.stands, stands_before)


class ParkingIntegrityTests(unittest.TestCase):
    def test_stands_unique_compatible_real_and_occupied_at_their_position(self):
        for icao in PLAYABLE:
            sim = session(icao)
            capacity = set(sim.parking_capacity())
            operational = {stand.id for stand in sim.surface.operational_stands()}
            active_stands = [state.stand for state in sim.ground.states.values() if state.stand]
            parked_stands = [flight.stand for flight in sim.parked_aircraft]
            with self.subTest(icao=icao):
                self.assertEqual(len(parked_stands + active_stands), len(set(parked_stands + active_stands)))
                self.assertTrue(capacity <= operational)            # capacity is a subset of the real layout
                for flight in sim.parked_aircraft:
                    stand = sim.surface.stands[flight.stand]
                    span = float(sim.aircraft_variants[flight.plane.aircraft_variant_id]["wingspan_m"])
                    self.assertIn(flight.stand, capacity)
                    self.assertNotEqual(stand.size.accepts(span), INCOMPATIBLE, flight.stand)
                    node = sim.surface.nodes[stand.node]
                    self.assertAlmostEqual((flight.plane.x, flight.plane.y), (node.x, node.y))
                    self.assertEqual(sim.ground.stand_status()[flight.stand], (flight.plane.callsign, "occupied"))

    def test_layout_capacity_is_never_modified(self):
        fresh = tower("EGLL")
        layout = {stand_id: (stand.x, stand.y, stand.operational) for stand_id, stand in fresh.surface.stands.items()}
        for seed in (1, 2, 3):
            sim = tower("EGLL", seed=seed)
            self.assertEqual({k: (s.x, s.y, s.operational) for k, s in sim.surface.stands.items()}, layout)

    def test_identities_are_unique_and_varied(self):
        for icao in PLAYABLE:
            sim = session(icao)
            planes = list(sim.aircraft) + [flight.plane for flight in sim.parked_aircraft]
            with self.subTest(icao=icao):
                callsigns = [plane.callsign for plane in planes]
                registrations = [plane.registration for plane in planes]
                self.assertEqual(len(callsigns), len(set(callsigns)))
                self.assertEqual(len(registrations), len(set(registrations)))
                self.assertEqual(len({id(plane) for plane in planes}), len(planes))
                parked = [flight.plane for flight in sim.parked_aircraft]
                if len(parked) >= 20:
                    self.assertGreaterEqual(len({p.aircraft_type for p in parked}), 3)
                    self.assertGreaterEqual(len({p.airline_icao for p in parked}), 3)


class RadarAndActivationTests(unittest.TestCase):
    def test_parked_aircraft_are_not_active_traffic(self):
        sim = hold_traffic(tower("VVTS"))
        parked = {flight.plane.callsign for flight in sim.parked_aircraft}
        self.assertFalse(parked & {plane.callsign for plane in sim.aircraft})
        self.assertFalse(parked & {plane.callsign for plane in sim.separation_traffic()})
        self.assertFalse(parked & {callsign for callsign, _ in sim.attention()})
        for callsign in list(parked)[:3]:
            with self.assertRaises((KeyError, ValueError)):
                sim.issue_taxi(callsign)                       # not in the ATC lifecycle: no instructions

    def test_parked_aircraft_are_not_radar_targets(self):
        from PySide6.QtWidgets import QApplication
        from atc.ui.radar import RadarView
        self.app = QApplication.instance() or QApplication([])
        sim = hold_traffic(tower("VVTS"))
        radar = RadarView(sim, interactive=False)
        radar.resize(1000, 800)
        for range_nm in (2, 10):
            radar.set_range(range_nm)
            self.assertFalse(radar.grab().toImage().isNull())
            hits = {callsign for _, callsign in radar._hits}
            self.assertFalse(hits & {flight.plane.callsign for flight in sim.parked_aircraft})
            self.assertTrue(hits <= {plane.callsign for plane in sim.aircraft})

    def test_parked_aircraft_stay_put_until_activated(self):
        sim = hold_traffic(tower("VVTS"))
        before = [(f.plane.callsign, f.stand, f.plane.x, f.plane.y, f.plane.heading, f.plane.phase)
                  for f in sim.parked_aircraft]
        sim.tick(300)
        after = [(f.plane.callsign, f.stand, f.plane.x, f.plane.y, f.plane.heading, f.plane.phase)
                 for f in sim.parked_aircraft]
        self.assertEqual(after, before)

    def test_a_scheduled_departure_activates_the_parked_instance(self):
        sim = hold_traffic(tower("VVTS"))
        by_id = {id(flight.plane): flight for flight in sim.parked_aircraft}
        total = len(sim.aircraft) + len(sim.parked_aircraft)
        plane = sim.spawn("departure")
        self.assertIn(id(plane), by_id)                           # the existing instance, not a new aircraft
        flight = by_id[id(plane)]
        self.assertEqual((plane.callsign, plane.registration, plane.aircraft_variant_id),
                         (flight.plane.callsign, flight.plane.registration, flight.plane.aircraft_variant_id))
        self.assertNotIn(flight, sim.parked_aircraft)
        self.assertNotIn(flight.stand, sim.ground.parked_stands)
        self.assertEqual(sim.ground.states[plane.callsign].stand, flight.stand)
        self.assertEqual(sim.ground.stand_status()[flight.stand][0], plane.callsign)
        self.assertEqual((plane.phase, plane.request), ("PARKED", "TAXI"))
        self.assertIn(plane.surface_runway, sim.departure_runways)
        self.assertEqual(len(sim.aircraft) + len(sim.parked_aircraft), total)     # nothing created or lost
        self.assertEqual([p.callsign for p in sim.aircraft].count(plane.callsign), 1)
        # The existing taxi, line-up and take-off workflow then runs as for any departure.
        sim.tick(3)
        sim.issue_taxi(plane.callsign)
        for _ in range(900):
            sim.tick()
            if plane.request == "CROSS":
                sim.clear_crossing(plane.callsign)
            if plane.phase == "HOLD SHORT":
                break
        self.assertEqual(plane.phase, "HOLD SHORT")
        self.assertNotIn(flight.stand, sim.ground.stand_status())           # its stand is free again
        sim.clear_takeoff(plane.callsign)
        for _ in range(300):
            sim.tick()
            if plane.movement_domain == "AIR":
                break
        self.assertEqual(plane.movement_domain, "AIR")

    def test_activation_never_duplicates_over_a_session(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import measure_tower
        sim = tower("SBGR", seed=7, density="high", mode="arcade")
        parked_ids = {id(flight.plane) for flight in sim.parked_aircraft}
        activated = set()
        for _ in range(900):
            measure_tower.controller(sim)
            sim.tick()
            planes = list(sim.aircraft) + [flight.plane for flight in sim.parked_aircraft]
            callsigns = [plane.callsign for plane in planes]
            self.assertEqual(len(callsigns), len(set(callsigns)))
            stands = [f.stand for f in sim.parked_aircraft] + [s.stand for s in sim.ground.states.values() if s.stand]
            self.assertEqual(len(stands), len(set(stands)))
            activated |= {id(plane) for plane in sim.aircraft if id(plane) in parked_ids}
        self.assertGreater(len(activated), 0)                        # departures came from the parked traffic
        self.assertGreater(sim.stats["departures"] + sim.stats["landings"], 0)


class NewGameLifecycleTests(unittest.TestCase):
    def test_same_seed_reproduces_and_a_finished_session_leaks_nothing(self):
        reference = signature(tower("WSSS", seed=42))
        first = tower("WSSS", seed=42)
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import measure_tower
        for _ in range(300):                                          # play the first session for a while
            measure_tower.controller(first)
            first.tick()
        second = tower("WSSS", seed=42)                               # New Game, same airport
        self.assertEqual(signature(second), reference)
        self.assertIsNot(second.ground, first.ground)
        self.assertIsNot(second.ground.parked_stands, first.ground.parked_stands)
        shared = {id(f.plane) for f in first.parked_aircraft} | {id(p) for p in first.aircraft}
        self.assertFalse(shared & ({id(f.plane) for f in second.parked_aircraft} | {id(p) for p in second.aircraft}))

    def test_different_seeds_change_the_distribution_not_only_callsigns(self):
        sims = [tower("VTBS", seed=seed) for seed in (11, 12, 13, 14, 15)]
        stand_sets = [{f.stand for f in sim.parked_aircraft} for sim in sims]
        for a in range(len(sims)):
            for b in range(a + 1, len(sims)):
                overlap = len(stand_sets[a] & stand_sets[b]) / len(stand_sets[a] | stand_sets[b])
                self.assertLess(overlap, 0.85, (a, b))               # different stands are occupied
        counts = {len(sim.parked_aircraft) for sim in sims}
        self.assertGreater(len(counts), 1)                            # occupancy varies within 50-80 %
        mixes = [Counter(f.plane.aircraft_variant_id for f in sim.parked_aircraft) for sim in sims]
        self.assertGreater(len({tuple(sorted(mix.items())) for mix in mixes}), 1)
        types_at = [{f.stand: f.plane.aircraft_variant_id for f in sim.parked_aircraft} for sim in sims]
        common = set(types_at[0]) & set(types_at[1])
        self.assertTrue(any(types_at[0][s] != types_at[1][s] for s in common))   # same stand, other aircraft

    def test_repeated_initialisation_does_not_accumulate(self):
        counts = []
        for _ in range(4):
            sim = tower("FAOR", seed=9)
            counts.append((len(sim.parked_aircraft), len(sim.aircraft), len(sim.ground.parked_stands)))
            sim._populate_parked_traffic()                            # re-running replaces, never adds
            counts.append((len(sim.parked_aircraft), len(sim.aircraft), len(sim.ground.parked_stands)))
        self.assertEqual(len(set(counts)), 1, counts)

    # A fresh random seed for every New Game from the setup page is covered by
    # tests/test_ui.py::test_last_setup_is_remembered_and_random_seeds_differ.


class PersistenceTests(unittest.TestCase):
    def test_parked_traffic_survives_save_and_load_and_replaces_stale_traffic(self):
        sim = hold_traffic(tower("VVNB", seed=3))
        sim.spawn("departure")                                        # one activated, the rest parked
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "parked.atc"
            save_session(sim, path, {})
            target = tower("VVNB", seed=3)
            target._populate_parked_traffic()
            load_session(target, path)
            self.assertEqual(signature(target), signature(sim))
            self.assertEqual(target.ground.parked_stands, sim.ground.parked_stands)
            self.assertEqual(sorted(p.callsign for p in target.aircraft), sorted(p.callsign for p in sim.aircraft))

    def test_old_saves_without_parked_traffic_get_none(self):
        sim = hold_traffic(tower("VVNB", seed=3))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.atc"
            save_session(sim, path, {})
            raw = json.loads(path.read_text(encoding="utf-8"))
            del raw["simulation"]["session"]["parked_traffic"]         # written before this feature
            path.write_text(json.dumps(raw), encoding="utf-8")
            target = tower("VVNB", seed=3)
            load_session(target, path)
            self.assertEqual((target.parked_aircraft, target.ground.parked_stands), ([], {}))

    def test_corrupted_parked_traffic_is_refused(self):
        sim = hold_traffic(tower("VVNB", seed=3))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.atc"
            save_session(sim, path, {})
            raw = json.loads(path.read_text(encoding="utf-8"))
            parked = raw["simulation"]["session"]["parked_traffic"]
            parked[1]["stand"] = parked[0]["stand"]                     # two aircraft on one stand
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(Exception):
                load_session(tower("VVNB", seed=3), path)
            parked[1]["stand"] = "no-such-stand"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(Exception):
                load_session(tower("VVNB", seed=3), path)


class RegressionTests(unittest.TestCase):
    def test_scheduled_arrivals_still_get_free_stands(self):
        sim = hold_traffic(tower("EGLL"))
        parked = set(sim.ground.parked_stands)
        compatible, unknown = sim.ground.stand_options(36.0)
        self.assertTrue(compatible or unknown)
        self.assertFalse(parked & (set(compatible) | set(unknown)))
        plane = sim.spawn("arrival")
        self.assertIsNotNone(plane)
        self.assertNotIn(id(plane), {id(f.plane) for f in sim.parked_aircraft})

    def test_fresh_departure_when_no_parked_aircraft_remain(self):
        sim = hold_traffic(tower("VVTS"))
        for flight in list(sim.parked_aircraft):
            sim.ground.parked_stands.pop(flight.stand)
        sim.parked_aircraft.clear()
        plane = sim.spawn("departure")
        self.assertIsNotNone(plane)
        self.assertEqual(plane.request, "TAXI")


if __name__ == "__main__":
    unittest.main()
