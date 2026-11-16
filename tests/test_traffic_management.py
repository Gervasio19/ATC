from types import SimpleNamespace
import unittest

from atc.traffic_management import sequence_arrivals


def plane(callsign, x, speed, wake, destination="VVTS", phase="ARRIVAL", domain="AIR"):
    return SimpleNamespace(callsign=callsign, x=x, y=0.0, speed=speed,
                           aircraft_variant_id=wake, destination=destination,
                           phase=phase, movement_domain=domain)


class TrafficManagementTests(unittest.TestCase):
    def test_sequence_orders_by_estimated_arrival_and_applies_wake_spacing(self):
        aircraft = [plane("HVY101", 10, 150, "heavy"), plane("REG202", 15, 120, "regional"),
                    plane("DEP303", 2, 100, "regional", phase="DEPARTURE"),
                    plane("OTHER404", 5, 120, "regional", destination="VVNB")]
        variants = {"heavy": {"wake": "H"}, "regional": {"wake": "M"}}
        sequence = sequence_arrivals(aircraft, variants)
        self.assertEqual([slot.callsign for slot in sequence], ["HVY101", "REG202"])
        self.assertEqual(sequence[1].required_spacing_nm, 5.0)
        self.assertGreaterEqual(sequence[1].sequence_eta_min,
                                sequence[0].sequence_eta_min + 5.0 / 150.0 * 60.0)

    def test_reduced_visibility_increases_spacing_advisory(self):
        aircraft = [plane("LEAD101", 12, 150, "heavy"), plane("FOLLOW202", 12, 150, "regional")]
        variants = {"heavy": {"wake": "H"}, "regional": {"wake": "M"}}
        good = sequence_arrivals(aircraft, variants, visibility_km=10)
        low = sequence_arrivals(aircraft, variants, visibility_km=1)
        self.assertGreater(low[1].sequence_eta_min, good[1].sequence_eta_min)
        self.assertGreater(low[1].required_spacing_nm, good[1].required_spacing_nm)

    def test_runway_occupancy_delays_first_arrival_slot(self):
        aircraft = [plane("ARR101", 12, 150, "regional"), plane("ARR202", 20, 180, "regional")]
        variants = {"regional": {"wake": "M"}}
        free = sequence_arrivals(aircraft, variants)
        occupied = sequence_arrivals(aircraft, variants, runway_occupied_by="DEP999")
        self.assertAlmostEqual(occupied[0].sequence_eta_min - free[0].sequence_eta_min, 1.5)


if __name__ == "__main__":
    unittest.main()
