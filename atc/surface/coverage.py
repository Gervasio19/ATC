"""Exhaustive routing coverage for one airport (used by the tests and tools/routing_baseline.py).

For every operational stand and every departure-capable runway end, and for every landing exit and
every operational stand, the router is asked for a route and each route is re-checked with
atc.surface.safety.check_route. Pairs without a route are re-tried with only the turn limit lifted
(rule 3); a gap that persists without the turn limit would mean a connectivity or rule defect and is
reported as `unexplained`.

"Usable exit" for a landing direction: an exit from which at least one stand can be reached (exits
angled for the opposite direction are not usable for this one).
"""
from __future__ import annotations

import time
from contextlib import contextmanager

import atc.surface.routing as routing
from atc.surface.routing import TaxiRouter
from atc.surface.safety import check_route
from atc.surface.surface import AirportSurface


@contextmanager
def _turn_limit_lifted():
    saved = routing.MAX_DEFLECTION_DEG
    routing.MAX_DEFLECTION_DEG = 180.0
    try:
        yield
    finally:
        routing.MAX_DEFLECTION_DEG = saved


def departure_coverage(surface: AirportSurface, stands: list[str] | None = None) -> dict:
    router = TaxiRouter(surface)
    ends = sorted(end for end, cap in surface.capabilities.items() if cap["departure"])
    stands = stands if stands is not None else sorted(s.id for s in surface.operational_stands())
    unsafe, unroutable, routes = [], {}, 0
    started = time.perf_counter()
    for stand in stands:
        found = router.departure_routes(stand, ends)
        for end in ends:
            route = found.get(end)
            if route is None:
                unroutable.setdefault(end, []).append(stand)
                continue
            routes += 1
            problems = check_route(surface, route)
            if problems:
                unsafe.append({"stand": stand, "end": end, "problems": problems})
    elapsed = time.perf_counter() - started
    unexplained = {}
    if unroutable:
        with _turn_limit_lifted():
            relaxed = TaxiRouter(surface)
            for stand in sorted({s for items in unroutable.values() for s in items}):
                again = relaxed.departure_routes(stand, ends)
                for end, items in unroutable.items():
                    if stand in items and end not in again:
                        unexplained.setdefault(end, []).append(stand)
    return {"ends": ends, "stands": len(stands), "routes": routes, "unsafe": unsafe,
            "unroutable": {end: sorted(items) for end, items in sorted(unroutable.items())},
            "unexplained": {end: sorted(items) for end, items in sorted(unexplained.items())},
            "seconds": round(elapsed, 2)}


def exit_coverage(surface: AirportSurface) -> dict:
    router = TaxiRouter(surface)
    ends = sorted(end for end, cap in surface.capabilities.items() if cap["arrival"])
    stands = sorted(s.id for s in surface.operational_stands())
    unsafe, unusable, misses, routes = [], {}, {}, 0
    started = time.perf_counter()
    for end in ends:
        for access in surface.exits(end):
            found = router.stand_routes(access.node, end, stands)
            if not found:
                unusable.setdefault(end, []).append(access.node)
                continue
            for stand, route in found.items():
                routes += 1
                problems = check_route(surface, route)
                if problems:
                    unsafe.append({"exit": access.node, "end": end, "stand": stand, "problems": problems})
            missing = sorted(set(stands) - set(found))
            if missing:
                misses[f"{end}@{access.node}"] = missing
    elapsed = time.perf_counter() - started
    unexplained = {}
    if misses:
        with _turn_limit_lifted():
            relaxed = TaxiRouter(surface)
            for key, missing in misses.items():
                end, node = key.split("@")
                again = relaxed.stand_routes(node, end, missing)
                left = sorted(set(missing) - set(again))
                if left:
                    unexplained[key] = left
    return {"ends": ends, "routes": routes, "unsafe": unsafe,
            "unusable_exits": {end: sorted(items) for end, items in sorted(unusable.items())},
            "misses": dict(sorted(misses.items())), "unexplained": unexplained, "seconds": round(elapsed, 2)}


def run_airport(icao: str) -> dict:
    """Load an airport the way a session does (World projection) and run both coverages."""
    from atc.aviation_data import AirportDatabase
    from atc.config import hubs
    from atc.surface.surface import load_surface
    from atc.world import build_world
    hub = next(h for h in hubs() if h["icao"] == icao)
    world = build_world(AirportDatabase(), hub)
    surface = load_surface(icao, world.project)
    return {"icao": icao, "layout_version": surface.layout_version, "status": surface.status,
            "departures": departure_coverage(surface), "exits": exit_coverage(surface)}


def baseline_view(result: dict) -> dict:
    """The parts of a coverage result that are committed as the reviewed baseline."""
    return {"layout_version": result["layout_version"],
            "departure_unroutable": result["departures"]["unroutable"],
            "unusable_exits": result["exits"]["unusable_exits"],
            "exit_misses": result["exits"]["misses"]}


_CACHE: dict = {}


def _surface(icao: str):
    if icao not in _CACHE:
        from atc.aviation_data import AirportDatabase
        from atc.config import hubs
        from atc.surface.surface import load_surface
        from atc.world import build_world
        from atc.session import apply_operational_blocks
        hub = next(h for h in hubs() if h["icao"] == icao)
        project = build_world(AirportDatabase(), hub).project
        surface = load_surface(icao, project)
        apply_operational_blocks(surface, icao, project)       # the routes the game can actually use
        _CACHE[icao] = surface
    return _CACHE[icao]


def plan_tasks(icaos: list[str], chunk: int = 40) -> list[tuple]:
    """Split coverage into similarly sized tasks so all cores are used (big airports dominate)."""
    tasks = []
    for icao in icaos:
        surface = _surface(icao)
        stands = sorted(s.id for s in surface.operational_stands())
        tasks += [("departures", icao, tuple(stands[i:i + chunk])) for i in range(0, len(stands), chunk)]
        tasks += [("exits", icao, end) for end, cap in sorted(surface.capabilities.items()) if cap["arrival"]]
    return tasks


def run_task(task: tuple) -> tuple:
    kind, icao, arg = task
    surface = _surface(icao)
    if kind == "departures":
        return kind, icao, departure_coverage(surface, list(arg))
    one = _single_end_exit_coverage(surface, arg)
    return kind, icao, one


def _single_end_exit_coverage(surface, end: str) -> dict:
    keep = dict(surface.capabilities)
    surface.capabilities = {k: v for k, v in keep.items() if k == end}
    try:
        return exit_coverage(surface)
    finally:
        surface.capabilities = keep


def merge(results: list[tuple]) -> dict:
    """Combine task results into one result per airport in the shape of run_airport."""
    airports = {}
    for kind, icao, part in results:
        entry = airports.setdefault(icao, {
            "icao": icao, "layout_version": _surface(icao).layout_version, "status": _surface(icao).status,
            "departures": {"ends": [], "stands": 0, "routes": 0, "unsafe": [], "unroutable": {}, "unexplained": {},
                           "seconds": 0.0},
            "exits": {"ends": [], "routes": 0, "unsafe": [], "unusable_exits": {}, "misses": {}, "unexplained": {},
                      "seconds": 0.0}})
        target = entry[kind]
        target["routes"] += part["routes"]
        target["unsafe"] += part["unsafe"]
        target["seconds"] = round(target["seconds"] + part["seconds"], 2)
        target["ends"] = sorted(set(target["ends"]) | set(part["ends"]))
        if kind == "departures":
            target["stands"] += part["stands"]
            for key in ("unroutable", "unexplained"):
                for end, items in part[key].items():
                    target[key][end] = sorted(set(target[key].get(end, [])) | set(items))
        else:
            for key in ("unusable_exits", "misses", "unexplained"):
                target[key].update(part[key])
    for entry in airports.values():
        for kind in ("departures", "exits"):
            for key in ("unroutable", "unexplained", "unusable_exits", "misses"):
                if key in entry[kind]:
                    entry[kind][key] = dict(sorted(entry[kind][key].items()))
    return airports
