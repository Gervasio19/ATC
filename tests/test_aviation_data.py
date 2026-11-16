import unittest
import json
from pathlib import Path

from atc.aviation_data import AirportDatabase, check_compatibility, great_circle_nm
from atc.simulation import Simulation


class AviationDataTests(unittest.TestCase):
    def test_global_airport_database_resolves_icao_and_iata(self):
        airports = AirportDatabase()
        by_icao = airports.lookup("VVTS")
        by_iata = airports.lookup("SGN")
        self.assertIsNotNone(by_icao)
        self.assertEqual(by_icao["ident"], by_iata["ident"])
        self.assertGreater(len(by_icao["runways"]), 0)

    def test_runway_compatibility_and_route_range_screen(self):
        airports = AirportDatabase()
        runway = airports.lookup("VVTS")
        a321 = next(row for row in Simulation().aircraft_variants.values() if row["id"] == "A321neo")
        small_strip = {"runways": [{"id": 1, "length_ft": 1900, "width_ft": 60, "surface": "GRS"}]}
        self.assertTrue(check_compatibility(a321, runway)[0])
        self.assertFalse(check_compatibility(a321, small_strip)[0])
        singapore = airports.lookup("WSSS")
        self.assertGreater(great_circle_nm(runway["latitude"], runway["longitude"],
                                          singapore["latitude"], singapore["longitude"]), 550)

    def test_supplemental_traffic_uses_airline_fleet_and_published_route(self):
        sim = Simulation(seed=9)
        plane = sim.spawn()
        assignments = sim.fleet_assignments
        self.assertTrue(any(row["airline_icao"] == plane.airline_icao
                            and row["variant_id"] == plane.aircraft_variant_id
                            and row["eligible_for_generation"] for row in assignments))
        self.assertTrue(any(row["operator"] == plane.airline_icao and row["origin"] == plane.origin
                            and row["destination"] == plane.destination for row in sim.operator_routes))

    def test_session_seeds_produce_different_but_valid_traffic(self):
        results = []
        for seed in range(12):
            sim = Simulation(seed=seed)
            plane = sim.spawn()
            results.append((plane.airline_icao, plane.aircraft_variant_id, plane.origin, plane.destination))
        self.assertGreater(len(set(results)), 1)

    def test_authored_supplemental_schedule_matches_fleet_and_route_data(self):
        data_dir = Path(__file__).resolve().parents[1] / "data"
        schedule = json.loads((data_dir / "traffic_schedule.json").read_text(encoding="utf-8"))
        sim = Simulation()
        for mode_rows in (schedule["airport"], schedule["arrdep"], schedule["fir"]):
            for flight in mode_rows:
                self.assertTrue(any(row["airline_icao"] == flight["airline_icao"]
                                    and row["eligible_for_generation"]
                                    and sim.aircraft_variants[row["variant_id"]]["icao_type"] == flight["type"]
                                    for row in sim.fleet_assignments), flight["callsign"])
                origin = sim.airport_database.lookup(flight["origin"])
                destination = sim.airport_database.lookup(flight["destination"])
                self.assertIsNotNone(origin, flight["callsign"])
                self.assertIsNotNone(destination, flight["callsign"])
                self.assertTrue(any(row["operator"] == flight["airline_icao"]
                                    and sim.airport_database.lookup(row["origin"])["ident"] == origin["ident"]
                                    and sim.airport_database.lookup(row["destination"])["ident"] == destination["ident"]
                                    for row in sim.operator_routes), flight["callsign"])


if __name__ == "__main__":
    unittest.main()
