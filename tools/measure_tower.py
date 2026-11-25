"""Measure Tower ground traffic on the real airport layouts: separation, stops, throughput, tick time.

Reproduces the increment-3 measurement (docs/reports/2026-11-20-tower-gameplay.md): high density,
Arcade, seed 7, 30 simulated minutes, with a test controller that grants every request at once (taxi
to the proposed target, crossings, take-offs, landings) and never sequences, holds or re-routes.

Every second, every pair of surface aircraft that are not parked is measured:
  * centre distance (reference point to reference point),
  * margin = centre distance - required distance (max(60 m, footprint-derived)),
  * footprint clearance (gap between the two bounding rectangles).

Gridlock (taxiway reservations): circular waits observed, predicted head-ons, seconds during which a
confirmed deadlock was unresolved, automatic re-routes, conflicting exclusive ownership.

Pairs are classified: "taxi" (both taxiing outside runway areas), "runway" (one of them is on a runway:
rollout, line-up, take-off roll, crossing), "stand" (one has not left its stand yet). The closest pair of
each class is reported with phases and positions so that any close pass can be replayed.

    python tools/measure_tower.py                 # every Tower airport
    python tools/measure_tower.py VVTS RJTT --seconds 900 --density very_high --json out.json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atc.config import SessionConfig, hubs  # noqa: E402
from atc.session import PositionSession, tower_layout_status  # noqa: E402
from atc.surface.separation import Footprint, Pose, SeparationRules, fallback_footprint, pose_from  # noqa: E402
from atc.surface.surface import NM_M  # noqa: E402

PARKED = ("PARKED", "AT GATE")


def _rules(sim) -> SeparationRules:
    rules = getattr(sim.ground, "separation", None)
    if rules is not None:
        return rules
    # A build without the separation layer (baseline measurement): the same envelope definition.
    from atc.config import load_data
    raw = {"separation_m": 60, "clearance_buffer_m": 15, "prediction_horizon_s": 30, "prediction_sample_s": 0.5,
           "prediction_extended_s": 120, "prediction_extended_step_s": 2}
    return SeparationRules.from_profile(raw, fallback_footprint(load_data("aircraft_profiles.json")["variants"]))


def _pose(sim, plane, fp) -> Pose:
    """Nose at the aircraft position, body along the route behind it (atc/surface/separation.py)."""
    if hasattr(sim.ground, "pose_of"):
        return sim.ground.pose_of(plane)
    info, state = sim.ground.info(plane.callsign), sim.ground.states.get(plane.callsign)
    if info is None:
        return Pose(plane.x, plane.y, plane.heading)
    s, back, path = state.progress_nm, fp.length_m / NM_M, info.path
    if s - back >= 0:
        tail = path.point_at(s - back)
    else:
        (x0, y0), (x1, y1) = path.points[0], path.points[min(1, len(path.points) - 1)]
        d = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 or 1.0
        tail = (x0 - (x1 - x0) / d * (back - s), y0 - (y1 - y0) / d * (back - s))
    return pose_from(path.point_at(s), tail, plane.heading)


def _class(sim, plane) -> str:
    state = sim.ground.states.get(plane.callsign)
    if plane.phase in ("TAKEOFF ROLL", "ROLLOUT", "LINING UP", "LINED UP"):
        return "runway"
    if state is not None and sim.ground.inside_runway_area(plane.callsign):
        return "runway"
    if state is not None and state.route is not None and state.progress_nm <= 1e-9 and plane.speed == 0 and state.stand:
        return "stand"
    return "taxi"


def controller(sim) -> None:
    for plane in list(sim.aircraft):
        if plane.control != "OWNED":
            continue
        try:
            if plane.request in ("TAXI", "TAXI_IN"):
                sim.issue_taxi(plane.callsign)
            elif plane.request == "TAKEOFF":
                sim.clear_takeoff(plane.callsign)
            elif plane.request == "LANDING" and plane.established:
                sim.clear_landing(plane.callsign)
            elif plane.request == "CROSS":
                sim.clear_crossing(plane.callsign)
        except ValueError:
            pass


def measure(icao: str, seconds: int = 1800, density: str = "high", seed: int = 7, parked: bool = True) -> dict:
    sim = PositionSession(SessionConfig(position="tower", airport=icao, seed=seed, density=density, mode="arcade"))
    if not parked:
        # The scenario as measured before initial parked traffic existed (2026-11-25): the parked aircraft are
        # removed before the first second. Scheduled traffic draws do not depend on them, so this reproduces
        # the earlier runs.
        sim.parked_aircraft.clear()
        sim.ground.parked_stands.clear()
    rules = _rules(sim)
    footprint = {}

    def fp(plane) -> Footprint:
        if plane.callsign not in footprint:
            footprint[plane.callsign] = rules.footprint(sim.aircraft_variants.get(plane.aircraft_variant_id))
        return footprint[plane.callsign]

    closest = {}
    infringements = {"taxi": 0, "runway": 0, "stand": 0}
    stops, ticks, stopped_since = 0, [], {}
    cycles, head_ons, deadlocked_seconds, longest_wait = set(), set(), 0, 0
    for second in range(seconds):
        controller(sim)
        start = time.perf_counter()
        sim.tick()
        ticks.append((time.perf_counter() - start) * 1000)
        surface = [p for p in sim.aircraft if p.movement_domain == "SURFACE" and p.phase not in PARKED]
        for plane in surface:
            state = sim.ground.states.get(plane.callsign)
            reason = state.hold_reason if state else ""
            if reason.startswith(("traffic:", "intersection:", "reservation:")):
                if plane.callsign not in stopped_since:
                    stops += 1
                    stopped_since[plane.callsign] = second
            else:
                stopped_since.pop(plane.callsign, None)
        watch = getattr(sim.ground, "deadlock_watch", {})
        cycles |= {key for key in watch if not key.startswith("head-on:")}
        head_ons |= {key for key in watch if key.startswith("head-on:")}
        deadlocked_seconds += 1 if getattr(sim.ground, "deadlocks", []) else 0
        if stopped_since:
            longest_wait = max(longest_wait, second - min(stopped_since.values()))
        for i, a in enumerate(surface):
            for b in surface[i + 1:]:
                if abs(a.x - b.x) > 0.2 or abs(a.y - b.y) > 0.2:
                    continue
                pa, pb = _pose(sim, a, fp(a)), _pose(sim, b, fp(b))
                centre = math.hypot(a.x - b.x, a.y - b.y) * NM_M
                margin = rules.margin_m(pa, fp(a), pb, fp(b))
                classes = {_class(sim, a), _class(sim, b)}
                kind = "runway" if "runway" in classes else "stand" if "stand" in classes else "taxi"
                if margin < -0.5:
                    infringements[kind] += 1
                best = closest.get(kind)
                if best is None or margin < best["margin_m"]:
                    closest[kind] = {"margin_m": round(margin, 1), "centre_m": round(centre, 1),
                                     "required_m": round(rules.required_m(pa, fp(a), pb, fp(b)), 1),
                                     "clearance_m": round(rules.clearance_m(pa, fp(a), pb, fp(b)), 1),
                                     "second": second + 1,
                                     "pair": [f"{a.callsign} {a.aircraft_variant_id} {a.phase}",
                                              f"{b.callsign} {b.aircraft_variant_id} {b.phase}"]}
    long_waits = sum(1 for since in stopped_since.values() if seconds - since > 600)
    ticks.sort()
    return {"airport": icao, "seconds": seconds, "density": density, "seed": seed,
            "landings": sim.stats["landings"], "departures": sim.stats["departures"],
            "go_arounds": sim.stats["go_around"], "traffic_stops": stops,
            "waiting_over_10_min_at_end": long_waits,
            "infringing_pair_seconds": infringements, "closest": closest,
            "tick_ms": {"median": round(ticks[len(ticks) // 2], 2), "p99": round(ticks[int(len(ticks) * 0.99)], 2),
                        "max": round(ticks[-1], 2)},
            "emergency_stops": getattr(sim.ground, "emergency_stops", None),
            # Taxiway reservations (absent in builds without them).
            "circular_waits": len(cycles), "predicted_head_ons": len(head_ons),
            "seconds_with_unresolved_deadlock": deadlocked_seconds,
            "unresolved_deadlocks_at_end": len(getattr(sim.ground, "deadlocks", [])),
            "automatic_reroutes": len(getattr(sim.ground, "recoveries", [])),
            "conflicting_ownership": getattr(getattr(sim.ground, "reservations", None), "conflicting_ownership", None),
            "longest_traffic_wait_s": longest_wait}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("airports", nargs="*")
    parser.add_argument("--seconds", type=int, default=1800)
    parser.add_argument("--density", default="high")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--json")
    parser.add_argument("--no-parked", action="store_true", help="remove the initial parked traffic (older baselines)")
    args = parser.parse_args()
    airports = args.airports or [hub["icao"] for hub in hubs() if tower_layout_status(hub["icao"])[0]]
    results = []
    for icao in airports:
        result = measure(icao.upper(), args.seconds, args.density, args.seed, parked=not args.no_parked)
        results.append(result)
        c = result["closest"]
        print(f"{icao}: landings {result['landings']} departures {result['departures']} go-arounds "
              f"{result['go_arounds']} stops {result['traffic_stops']} long waits {result['waiting_over_10_min_at_end']} "
              f"infringing pair-seconds {result['infringing_pair_seconds']} tick {result['tick_ms']} "
              f"emergency stops {result['emergency_stops']} cycles {result['circular_waits']} "
              f"head-ons {result['predicted_head_ons']} deadlocked-s {result['seconds_with_unresolved_deadlock']} "
              f"reroutes {result['automatic_reroutes']} conflicting {result['conflicting_ownership']}")
        for kind in ("taxi", "stand", "runway"):
            if kind in c:
                print(f"    {kind:6s} {c[kind]}")
        sys.stdout.flush()
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
