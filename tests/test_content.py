"""Validity of the expanded aviation content: airlines, aircraft, fleets, networks and hubs."""
from collections import Counter
import json
from pathlib import Path
import unittest

from atc.aviation_data import AirportDatabase, check_compatibility, great_circle_nm, normalize_surface
from atc.traffic import runway_screen, stage_suitability
from atc.world import build_world

DATA = Path(__file__).resolve().parents[1] / "data"


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


class ContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.airlines = load("airlines.json")
        cls.variants = load("aircraft_profiles.json")["variants"]
        cls.fleets = load("airline_fleets.json")
        cls.networks = load("airline_networks.json")
        cls.hubs = load("hubs.json")["hubs"]
        cls.database = AirportDatabase()
        cls.variant_by_id = {row["id"]: row for row in cls.variants}
        cls.airports = {}

    def airport(self, code):
        if code not in self.airports:
            self.airports[code] = self.database.lookup(code)
        return self.airports[code]

    def test_about_fifty_airlines_with_unique_identifiers_across_all_regions(self):
        self.assertGreaterEqual(len(self.airlines), 48)
        self.assertLessEqual(len(self.airlines), 60)
        for key in ("icao", "iata", "name", "radiotelephony"):
            values = [row[key] for row in self.airlines]
            self.assertEqual(len(values), len(set(values)), f"duplicate airline {key}")
        regions = {row["region"] for row in self.airlines}
        self.assertEqual(regions, {"North America", "Europe", "East Asia", "Southeast Asia", "South Asia",
                                   "Middle East", "Oceania", "Africa", "South America"})
        models = Counter(row["business_model"] for row in self.airlines)
        self.assertGreaterEqual(models["full_service"], 20)
        self.assertGreaterEqual(models["low_cost"] + models["low_cost_subsidiary"], 8)
        self.assertGreaterEqual(models["cargo"] + models["cargo_acmi"], 3)
        self.assertGreaterEqual(models["regional_capacity_purchase"], 1)
        for row in self.airlines:
            self.assertRegex(row["icao"], r"^[A-Z]{3}$")
            self.assertTrue(row["hubs"])

    def test_aircraft_variants_are_unique_complete_and_labelled_as_estimates(self):
        ids = [row["id"] for row in self.variants]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 70)
        required = ("family", "icao_type", "category", "wake", "cruise_speed_kt", "approach_speed_kt", "climb_ft_min",
                    "descent_ft_min", "range_nm", "typical_altitude_ft", "service_ceiling_ft",
                    "minimum_runway_length_ft", "minimum_runway_width_ft", "wingspan_m", "ground_class", "data_status")
        for row in self.variants:
            with self.subTest(variant=row["id"]):
                for key in required:
                    self.assertIn(key, row)
                self.assertEqual(row["data_status"], "estimated")
                self.assertIn(row["wake"], ("L", "M", "H", "J"))
                self.assertGreater(row["cruise_speed_kt"], row["approach_speed_kt"])
                self.assertGreaterEqual(row["service_ceiling_ft"], row["typical_altitude_ft"])
                self.assertGreater(row["range_nm"], 300)
        families = {row["family"] for row in self.variants}
        for family in ("A220", "A320", "A330", "A340", "A350", "A380", "737", "747", "757", "767", "777", "787",
                       "E-Jet", "ATR 42", "ATR 72", "Dash 8"):
            self.assertIn(family, families)

    def test_variants_of_one_family_differ_operationally(self):
        a321, a319 = self.variant_by_id["A321-200"], self.variant_by_id["A319-100"]
        self.assertGreater(a321["minimum_runway_length_ft"], a319["minimum_runway_length_ft"])
        self.assertGreater(self.variant_by_id["B777-200LR"]["range_nm"], self.variant_by_id["B777-300"]["range_nm"])
        self.assertLess(self.variant_by_id["ATR72-600"]["cruise_speed_kt"], self.variant_by_id["DHC8-Q400"]["cruise_speed_kt"])
        self.assertEqual(self.variant_by_id["A380-800"]["wake"], "J")

    def test_fleet_rows_reference_known_airlines_and_variants_without_duplicates(self):
        airline_codes = {row["icao"] for row in self.airlines}
        seen = set()
        for row in self.fleets["assignments"]:
            self.assertIn(row["airline_icao"], airline_codes)
            self.assertIn(row["variant_id"], self.variant_by_id)
            self.assertTrue(row["source_status"])
            if row["eligible_for_generation"]:
                key = (row["airline_icao"], row["variant_id"])
                self.assertNotIn(key, seen, "duplicate eligible fleet row")
                seen.add(key)
                self.assertGreater(row["count"], 0)
        eligible_operators = {airline for airline, _ in seen}
        self.assertGreaterEqual(len(eligible_operators), 48)

    def test_estimated_rows_are_labelled_and_cited_rows_are_preserved(self):
        statuses = Counter(row["source_status"] for row in self.fleets["assignments"])
        self.assertGreater(statuses["estimated_public_knowledge"], 250)
        self.assertGreaterEqual(sum(count for status, count in statuses.items() if status.startswith("verified")), 25)
        for row in self.fleets["assignments"]:
            if row["source_status"].startswith("verified"):
                self.assertTrue(row.get("source", "").startswith("https://"))
        self.assertEqual(self.networks["data_status"], "estimated_public_knowledge")

    def test_airlines_only_operate_types_from_their_own_fleet(self):
        fleet = {}
        for row in self.fleets["assignments"]:
            if row["eligible_for_generation"]:
                fleet.setdefault(row["airline_icao"], set()).add(row["variant_id"])
        self.assertFalse({v for v in fleet["SIA"] if v.startswith(("ATR", "DHC"))})
        self.assertTrue(all(v.startswith("B737") for v in fleet["SWA"] | fleet["RYR"]))
        self.assertTrue(all(self.variant_by_id[v]["category"] == "cargo" for v in fleet["FDX"] | fleet["UPS"] | fleet["CLX"]))
        self.assertEqual({self.variant_by_id[v]["category"] for v in fleet["SKW"]}, {"regional_jet"})
        self.assertNotIn("LDA", fleet)      # wet-lease subsidiary stays out of generated traffic

    def test_network_airports_exist_and_every_pair_has_a_capable_aircraft(self):
        airline_codes = {row["icao"] for row in self.airlines}
        fleets = {}
        for row in self.fleets["assignments"]:
            if row["eligible_for_generation"]:
                fleets.setdefault(row["airline_icao"], []).append(self.variant_by_id[row["variant_id"]])
        unreachable = []
        for operator, bases in self.networks["networks"].items():
            self.assertIn(operator, airline_codes)
            for base, destinations in bases.items():
                origin = self.airport(base)
                self.assertIsNotNone(origin, base)
                self.assertEqual(len(destinations), len(set(destinations)))
                for code in destinations:
                    destination = self.airport(code)
                    self.assertIsNotNone(destination, code)
                    distance = great_circle_nm(origin["latitude"], origin["longitude"],
                                               destination["latitude"], destination["longitude"])
                    self.assertGreater(distance, 60, f"{operator} {base}-{code}")
                    capable = [variant for variant in fleets.get(operator, [])
                               if variant["range_nm"] >= distance * 1.1 and variant["category"] != "very_large"
                               and runway_screen(variant, origin, distance) and runway_screen(variant, destination, distance)]
                    if not capable:
                        unreachable.append((operator, base, code, round(distance)))
        self.assertEqual(unreachable, [], "network pairs with no range- and runway-capable aircraft")
        excluded = self.networks["excluded_pairs"]
        self.assertTrue(all(row["reason"] in ("range", "runway") for row in excluded))
        self.assertLess(len(excluded), 80)

    def test_playable_hubs_resolve_and_build_a_world_with_real_runway_geometry(self):
        self.assertGreaterEqual(len(self.hubs), 12)
        codes = [hub["icao"] for hub in self.hubs]
        self.assertEqual(len(codes), len(set(codes)))
        for required in ("VVTS", "VVNB"):
            self.assertIn(required, codes)
        for hub in self.hubs:
            with self.subTest(hub=hub["icao"]):
                world = build_world(self.database, hub)
                low, high = world.runway_ends
                self.assertAlmostEqual((world.headings[low] + 180) % 360, world.headings[high], places=3)
                self.assertTrue(1.2 < world.runway_length_nm < 2.6)
                # runway idents agree with the surveyed direction within the usual magnetic-variation margin
                ident_heading = int(low[:2]) * 10
                difference = abs((world.headings[low] - ident_heading + 180) % 360 - 180)
                self.assertLess(difference, 30)
                self.assertEqual(len(world.stands), 6)
                along, offset = world.final_geometry(low, *world.final_point(low, 7.0, 0.5))
                self.assertAlmostEqual(along, 7.0, places=3)
                self.assertAlmostEqual(offset, 0.5, places=3)

    def test_surface_spellings_are_normalised_for_runway_screening(self):
        self.assertEqual(normalize_surface("ASPH"), "ASP")
        self.assertEqual(normalize_surface("conc"), "CON")
        delhi = self.airport("VIDP")
        self.assertTrue(check_compatibility(self.variant_by_id["A320neo"], delhi)[0])

    def test_stage_length_suitability_reflects_aircraft_role(self):
        a380, atr, a320 = (self.variant_by_id[key] for key in ("A380-800", "ATR72-600", "A320-200"))
        self.assertEqual(stage_suitability(a380, 500), 0.0)
        self.assertEqual(stage_suitability(a380, 5000), 1.0)
        self.assertGreater(stage_suitability(atr, 300), stage_suitability(atr, 700))
        self.assertGreater(stage_suitability(a320, 800), stage_suitability(self.variant_by_id["B777-300ER"], 300))


if __name__ == "__main__":
    unittest.main()
