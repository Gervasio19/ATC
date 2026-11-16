"""Emit a concise coverage/quality report for bundled data and multiple traffic seeds."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from atc.aviation_data import AirportDatabase, check_compatibility, great_circle_nm  # noqa: E402
from atc.simulation import Simulation  # noqa: E402


def create_report(seed_count: int = 100) -> dict:
    aircraft_data = json.loads((ROOT / "data/aircraft_profiles.json").read_text(encoding="utf-8"))
    airline_data = json.loads((ROOT / "data/airlines.json").read_text(encoding="utf-8"))
    fleet_data = json.loads((ROOT / "data/airline_fleets.json").read_text(encoding="utf-8"))
    routes_data = json.loads((ROOT / "data/airline_routes.json").read_text(encoding="utf-8"))
    variants = {row["id"]: row for row in aircraft_data["variants"]}
    airlines = {row["icao"]: row for row in airline_data}
    assignments = fleet_data["assignments"]
    database = AirportDatabase()
    metadata = database.metadata()
    with __import__("sqlite3").connect(database.path) as db:
        airport_count = db.execute("SELECT COUNT(*) FROM airport").fetchone()[0]
        runway_count = db.execute("SELECT COUNT(*) FROM runway WHERE closed=0").fetchone()[0]
        country_count = db.execute("SELECT COUNT(DISTINCT iso_country) FROM airport WHERE iso_country IS NOT NULL").fetchone()[0]
    eligible = [row for row in assignments if row["eligible_for_generation"]]
    invalid = [row for row in eligible if row["airline_icao"] not in airlines or row["variant_id"] not in variants]
    sessions = []
    generated_count = 0
    for seed in range(seed_count):
        sim = Simulation(seed=seed)
        generated = [sim.spawn() for _ in range(8)]
        generated_count += len(generated)
        sessions.append(tuple((p.airline_icao, p.aircraft_variant_id, p.origin, p.destination) for p in generated))
    unique_first_contacts = len({session[0] for session in sessions})
    return {
        "generated_at": "2026-11-16",
        "aircraft": {
            "variant_count": len(variants),
            "manufacturers": len({row["manufacturer"] for row in variants.values()}),
            "families": len({row["family"] for row in variants.values()}),
            "categories": dict(sorted(__import__("collections").Counter(row["category"] for row in variants.values()).items())),
            "performance_values_status": "estimated gameplay planning values; not dispatch data",
        },
        "airlines": {
            "operator_count": len(airlines),
            "countries": len({row["country"] for row in airlines.values()}),
            "fleet_assignment_count": len(assignments),
            "generation_eligible_count": len(eligible),
            "generation_eligible_operators": len({row["airline_icao"] for row in eligible}),
            "invalid_eligible_assignments": invalid,
        },
        "airports": {"count": airport_count, "countries": country_count, "open_runways": runway_count,
                     "source": metadata.get("source"), "license": metadata.get("license"),
                     "quality": metadata.get("quality")},
        "routes": {"published_route_records": len(routes_data["routes"]),
                   "operators": len({row["operator"] for row in routes_data["routes"]}),
                   "airport_pairs": len({tuple(sorted((row["origin"], row["destination"]))) for row in routes_data["routes"]})},
        "traffic_generation": {"seeds_tested": seed_count, "contacts_generated": generated_count,
                               "distinct_first_contact_compositions": unique_first_contacts,
                               "generation_rule": "Fleet-weighted among source-eligible assignments after airport runway and route-range screening."},
    }


if __name__ == "__main__":
    report = create_report()
    output = ROOT / "docs/reports/2026-11-16-aviation-data-quality.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
