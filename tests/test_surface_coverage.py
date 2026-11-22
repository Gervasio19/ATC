"""Exhaustive taxi-routing coverage on every shipped airport where Tower may operate.

Every operational stand is routed to every departure-capable runway end, and every usable landing
exit to every operational stand; every route is re-checked by the independent safety checker. Gaps
must (a) all be explained by the turn limit, and (b) match the reviewed baseline in
tests/data/routing_baseline.json exactly, so improvements and regressions are both reported.
Runs the work in parallel processes (atc.surface.coverage.plan_tasks).
"""
import json
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from atc.airportdata.schema import load_layout
from atc.config import hubs
from atc.surface.capabilities import capabilities_from_validation
from atc.surface.coverage import baseline_view, merge, plan_tasks, run_task

BASELINE = Path(__file__).resolve().parent / "data" / "routing_baseline.json"


class RoutingCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Every airport where Tower may operate (available or restricted), not only the layouts the
        # importer classified Tower-playable.
        cls.codes = [hub["icao"] for hub in hubs()
                     if (layout := load_layout(hub["icao"]))
                     and capabilities_from_validation(hub["icao"], layout["validation"], runways=layout["runways"]).tower.usable]
        with ProcessPoolExecutor() as pool:
            cls.results = merge(list(pool.map(run_task, plan_tasks(cls.codes))))
        cls.baseline = json.loads(BASELINE.read_text(encoding="utf-8"))["airports"]

    def test_all_playable_airports_are_covered(self):
        self.assertEqual(sorted(self.results), sorted(self.codes))
        self.assertEqual(len(self.codes), 14)

    def test_every_stand_and_runway_end_pair_was_tried(self):
        for icao, result in self.results.items():
            with self.subTest(icao):
                departures = result["departures"]
                gaps = sum(len(v) for v in departures["unroutable"].values())
                self.assertEqual(departures["routes"] + gaps, departures["stands"] * len(departures["ends"]))

    def test_no_route_is_unsafe(self):
        for icao, result in self.results.items():
            with self.subTest(icao):
                self.assertEqual(result["departures"]["unsafe"], [])
                self.assertEqual(result["exits"]["unsafe"], [])

    def test_every_gap_is_explained_by_the_turn_limit(self):
        for icao, result in self.results.items():
            with self.subTest(icao):
                self.assertEqual(result["departures"]["unexplained"], {})
                self.assertEqual(result["exits"]["unexplained"], {})

    def test_gaps_match_the_reviewed_baseline(self):
        for icao, result in self.results.items():
            with self.subTest(icao):
                self.assertIn(icao, self.baseline, "airport missing from the routing baseline")
                self.assertEqual(baseline_view(result), self.baseline[icao],
                                 "routing changed: review and regenerate with tools/routing_baseline.py")


if __name__ == "__main__":
    unittest.main()
