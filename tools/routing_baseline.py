"""Regenerate the reviewed routing baseline (tests/data/routing_baseline.json).

    python tools/routing_baseline.py            # every airport where Tower may operate

Runs atc.surface.coverage for every airport whose layout allows Tower play, in parallel, prints a
summary and writes the baseline: the exact stand/runway-end pairs and exit/stand pairs that have no
valid route under the routing rules. Regenerate only after reviewing why the set changed; the test
tests/test_surface_coverage.py fails whenever routing results differ from the committed baseline.
Refuses to write if any route is unsafe or any gap is not explained by the turn limit.
"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atc.airportdata.schema import load_layout  # noqa: E402
from atc.config import hubs  # noqa: E402
from atc.surface.capabilities import capabilities_from_validation  # noqa: E402
from atc.surface.coverage import baseline_view, merge, plan_tasks, run_task  # noqa: E402

BASELINE = ROOT / "tests" / "data" / "routing_baseline.json"


def playable() -> list[str]:
    """Airports where Tower may operate (available or restricted; atc/surface/capabilities.py)."""
    return [hub["icao"] for hub in hubs()
            if (layout := load_layout(hub["icao"]))
            and capabilities_from_validation(hub["icao"], layout["validation"], runways=layout["runways"]).tower.usable]


def main() -> None:
    codes = playable()
    with ProcessPoolExecutor() as pool:
        results = list(merge(list(pool.map(run_task, plan_tasks(codes)))).values())
    bad = False
    for result in results:
        dep, ex = result["departures"], result["exits"]
        pairs = dep["stands"] * len(dep["ends"])
        gaps = sum(len(v) for v in dep["unroutable"].values())
        misses = sum(len(v) for v in ex["misses"].values())
        print(f"{result['icao']}: departures {dep['routes']}/{pairs} ({gaps} unroutable, {len(dep['unsafe'])} unsafe, "
              f"{sum(len(v) for v in dep['unexplained'].values())} unexplained, {dep['seconds']} s); exits {ex['routes']} "
              f"routes, {sum(len(v) for v in ex['unusable_exits'].values())} unusable exits, {misses} misses, "
              f"{len(ex['unsafe'])} unsafe, {len(ex['unexplained'])} unexplained, {ex['seconds']} s")
        bad |= bool(dep["unsafe"] or ex["unsafe"] or dep["unexplained"] or ex["unexplained"])
    if bad:
        raise SystemExit("Unsafe routes or unexplained gaps: fix the router or the data; baseline not written.")
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"note": "Reviewed routing gaps per airport; see docs/AIRPORT_DATA.md (Taxi routing).",
               "airports": {r["icao"]: baseline_view(r) for r in sorted(results, key=lambda r: r["icao"])}}
    BASELINE.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"baseline written: {BASELINE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
