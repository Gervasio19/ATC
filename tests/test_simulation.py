import unittest

from atc.simulation import Simulation


class SimulationTests(unittest.TestCase):
    def test_simulation_clock_advances_in_seconds(self):
        sim = Simulation()
        sim.tick(65)
        self.assertEqual(sim.clock, "08:01:05Z")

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

    def test_scenario_has_deterministic_conflict_result(self):
        first, second = Simulation(), Simulation()
        self.assertEqual(first.conflicts(), second.conflicts())


if __name__ == "__main__":
    unittest.main()
