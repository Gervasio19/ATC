"""Emit a concise coverage/quality report for bundled data and multiple traffic seeds."""
from __future__ import annotations

import json
from collections import Counter
from datetime import date
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from atc.aviation_data import AirportDatabase, check_compatibility, great_circle_nm  # noqa: E402
from atc.simulation import Simulation  # noqa: E402


def session_report(seeds: int = 3) -> dict:
    """Sample position sessions on every playable hub: route options and observed traffic mix."""
    from atc.config import SessionConfig, hubs
    from atc.session import PositionSession

    networks = json.loads((ROOT / "data/airline_networks.json").read_text(encoding="utf-8"))
    result = {"network_operators": len(networks["networks"]),
              "network_pairs": sum(len(dests) for bases in networks["networks"].values() for dests in bases.values()),
              "excluded_pairs": len(networks["excluded_pairs"]),
              "excluded_by_reason": dict(Counter(row["reason"] for row in networks["excluded_pairs"])),
              "data_status": networks["data_status"], "hubs": {}}
    airlines_seen, variants_seen = Counter(), Counter()
    for hub in hubs():
        row = {}
        for position in ("tower", "approach", "enroute"):
            flights, compositions = {}, set()
            options = None
            for seed in range(seeds):
                sim = PositionSession(SessionConfig(position=position, airport=hub["icao"], mode="arcade",
                                                    density="high", seed=seed))
                options = {"arrival": len(sim.traffic.arrivals), "departure": len(sim.traffic.departures),
                           "overflight": len(sim.traffic.overflights)}
                seen = {}
                for _ in range(6):
                    sim.tick(150)
                    for plane in sim.aircraft:
                        seen[plane.callsign] = plane
                compositions.add(tuple(sorted(seen)))
                for plane in seen.values():
                    flights[(seed, plane.callsign)] = plane
                    airlines_seen[plane.airline_icao] += 1
                    variants_seen[plane.aircraft_variant_id] += 1
            row[position] = {"route_options": options, "flights_sampled": len(flights),
                             "distinct_sessions": len(compositions),
                             "airlines": len({plane.airline_icao for plane in flights.values()}),
                             "variants": len({plane.aircraft_variant_id for plane in flights.values()}),
                             "top_airlines": dict(Counter(plane.airline_icao for plane in flights.values()).most_common(5))}
        result["hubs"][hub["icao"]] = row
    result["airlines_generated"] = len(airlines_seen)
    result["variants_generated"] = len(variants_seen)
    result["seeds_per_position"] = seeds
    return result


def create_report(seed_count: int = 100, include_sessions: bool = False) -> dict:
    aircraft_data = json.loads((ROOT / "data/aircraft_profiles.json").read_text(encoding="utf-8"))
    airline_data = json.loads((ROOT / "data/airlines.json").read_text(encoding="utf-8"))
    fleet_data = json.loads((ROOT / "data/airline_fleets.json").read_text(encoding="utf-8"))
    routes_data = json.loads((ROOT / "data/airline_routes.json").read_text(encoding="utf-8"))
    variants = {row["id"]: row for row in aircraft_data["variants"]}
    airlines = {row["icao"]: row for row in airline_data}
    assignments = fleet_data["assignments"]
    database = AirportDatabase()
    validation_sim = Simulation(seed=0)
    metadata = database.metadata()
    with __import__("sqlite3").connect(database.path) as db:
        airport_count = db.execute("SELECT COUNT(*) FROM airport").fetchone()[0]
        runway_count = db.execute("SELECT COUNT(*) FROM runway WHERE closed=0").fetchone()[0]
        country_count = db.execute("SELECT COUNT(DISTINCT iso_country) FROM airport WHERE iso_country IS NOT NULL").fetchone()[0]
        airport_country_counts = dict(db.execute("SELECT iso_country,COUNT(*) FROM airport WHERE iso_country IS NOT NULL GROUP BY iso_country ORDER BY COUNT(*) DESC LIMIT 20"))
        airport_type_counts = dict(db.execute("SELECT type,COUNT(*) FROM airport GROUP BY type ORDER BY COUNT(*) DESC"))
    eligible = [row for row in assignments if row["eligible_for_generation"]]
    invalid = [row for row in eligible if row["airline_icao"] not in airlines or row["variant_id"] not in variants]
    airports = {code: database.lookup(code) for route in routes_data["routes"]
                for code in (route["origin"], route["destination"])}
    invalid_routes = []
    route_candidates = {}
    for route in routes_data["routes"]:
        errors = []
        if route["operator"] not in airlines:
            errors.append("unknown operator")
        if not airports.get(route["origin"]) or not airports.get(route["destination"]):
            errors.append("unknown airport")
        if route.get("allowed_variant_ids") and any(item not in variants for item in route["allowed_variant_ids"]):
            errors.append("unknown route aircraft variant")
        frequency = route.get("frequency_per_day", 1)
        if type(frequency) not in (int, float) or not math.isfinite(frequency) or frequency <= 0:
            errors.append("invalid daily frequency weight")
        if not isinstance(route.get("source"), str) or not route["source"].startswith("https://"):
            errors.append("missing source provenance")
        candidates = [] if errors else validation_sim._fleet_for_route(route)
        route_candidates[(route["operator"], route["origin"], route["destination"])] = candidates
        if not candidates:
            errors.append("no fleet, range and airport-compatible aircraft")
        if errors:
            invalid_routes.append({"operator": route["operator"], "origin": route["origin"],
                                   "destination": route["destination"], "errors": errors})
    sessions = Counter()
    airline_counts, family_counts, variant_counts = Counter(), Counter(), Counter()
    pair_counts, category_counts, region_counts = Counter(), Counter(), Counter()
    generated_count = 0
    invalid_generated = 0
    for seed in range(seed_count):
        sim = Simulation(seed=seed)
        generated = [sim.spawn() for _ in range(8)]
        signature = []
        for plane in generated:
            generated_count += 1
            signature.append((plane.airline_icao, plane.aircraft_variant_id, plane.origin, plane.destination))
            airline_counts[plane.airline_icao] += 1
            variant_counts[plane.aircraft_variant_id] += 1
            profile = variants[plane.aircraft_variant_id]
            family_counts[profile["family"]] += 1
            category_counts[profile["category"]] += 1
            pair_counts["-".join(sorted((plane.origin, plane.destination)))] += 1
            countries = tuple(sorted({(airports.get(code) or {}).get("iso_country") or "unknown"
                                      for code in (plane.origin, plane.destination)}))
            region_counts["-".join(countries)] += 1
            candidates = route_candidates.get((plane.airline_icao, plane.origin, plane.destination), [])
            eligible_match = any(row["variant"]["id"] == plane.aircraft_variant_id for row in candidates)
            if not eligible_match:
                invalid_generated += 1
        sessions[tuple(sorted(signature))] += 1
    distinct_first_contacts = len({session[0] for session in sessions}) if sessions else 0
    position_sessions = session_report() if include_sessions else None
    return {
        "generated_at": date.today().isoformat(),
        **({"position_sessions": position_sessions} if position_sessions else {}),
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
            "operators_by_country": dict(sorted(Counter(row["country"] for row in airlines.values()).items())),
            "fleet_assignment_count": len(assignments),
            "generation_eligible_count": len(eligible),
            "generation_eligible_operators": len({row["airline_icao"] for row in eligible}),
            "eligible_variants_by_operator": dict(sorted((operator, len({row["variant_id"] for row in eligible if row["airline_icao"] == operator}))
                                                          for operator in {row["airline_icao"] for row in eligible})),
            "estimated_assignment_count": sum(row.get("source_status") == "estimated_public_knowledge" for row in assignments),
            "verified_or_reported_assignment_share": round(sum(row.get("source_status", "").startswith("verified") for row in assignments) / max(1, len(assignments)), 3),
            "invalid_eligible_assignments": invalid,
            "generated_frequency": dict(sorted(airline_counts.items())),
        },
        "airports": {"count": airport_count, "countries": country_count, "open_runways": runway_count,
                     "top_20_country_counts": airport_country_counts, "type_distribution": airport_type_counts,
                     "source": metadata.get("source"), "license": metadata.get("license"),
                     "quality": metadata.get("quality")},
        "routes": {"published_route_records": len(routes_data["routes"]),
                   "operators": len({row["operator"] for row in routes_data["routes"]}),
                   "airport_pairs": len({tuple(sorted((row["origin"], row["destination"]))) for row in routes_data["routes"]}),
                   "eligible_route_records": len(routes_data["routes"]) - len(invalid_routes),
                   "invalid_routes": invalid_routes},
        "traffic_generation": {"seeds_tested": seed_count, "contacts_generated": generated_count,
                               "distinct_first_contact_compositions": distinct_first_contacts,
                               "distinct_session_compositions": len(sessions),
                               "repeated_session_compositions": sum(count > 1 for count in sessions.values()),
                               "aircraft_family_frequency": dict(sorted(family_counts.items())),
                               "aircraft_variant_frequency": dict(sorted(variant_counts.items())),
                               "flight_category_frequency": dict(sorted(category_counts.items())),
                               "airport_pair_frequency": dict(sorted(pair_counts.items())),
                               "country_pair_frequency": dict(sorted(region_counts.items())),
                               "invalid_generated_contacts": invalid_generated,
                               "generation_rule": "Route choice is weighted by published daily frequency when available (unknown frequency defaults to neutral weight 1); aircraft variants are weighted by dated eligible fleet counts after route-range and airport-runway screening."},
    }


if __name__ == "__main__":
    report = create_report(include_sessions=True)
    output = ROOT / "docs/reports" / f"{date.today().isoformat()}-aviation-data-quality.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sessions = report["position_sessions"]
    print(json.dumps({"written": str(output), "aircraft": report["aircraft"]["variant_count"],
                      "airlines": report["airlines"]["operator_count"],
                      "generation_eligible_operators": report["airlines"]["generation_eligible_operators"],
                      "network_pairs": sessions["network_pairs"], "excluded_pairs": sessions["excluded_pairs"],
                      "airlines_generated": sessions["airlines_generated"],
                      "variants_generated": sessions["variants_generated"]}, indent=2))
