"""Departure and arrival runway configuration: eligibility, automatic allocation and validation.

Qt-free and pure: the session supplies a description of each runway end it may use (`EndInfo`, built only
from ends that already passed the airport capability model: geometry verified, take-off/landing permitted,
the end usable for arrivals and departures), plus wind, visibility, closures and demand. Nothing here can
make a runway usable that the capability model excluded.

Rules (settings in gameplay_profiles.json `runway_configuration`):

* A physical runway is used in one direction at a time, whatever its roles.
* Runways used together must not point in opposite directions (heading difference over
  `max_flow_divergence_deg`): opposite-direction operations are not modelled.
* Two physical runways relate in one of three ways (`relation`), from their validated centreline geometry,
  never from their designators:
  - *independent*: no closer than `min_independent_spacing_m` (centreline segments);
  - *close parallel*: parallel (within `max_parallel_divergence_deg`), not intersecting, at least
    `min_close_parallel_spacing_m` but under `min_independent_spacing_m` apart. They may be used together
    only *segregated*: one serves departures, the other arrivals, never the same role on both. Take-off from
    one waits while an arrival to the other is on short final (the session's dependent-departure rule);
  - *dependent*: intersecting (crossing runways), converging, or too close. Never active together: the
    simulation has no procedures for them.
* Automatic mode: each runway takes its into-wind end (largest headwind, the existing rule and tie-breaks);
  ends beyond the tailwind limit, and arrival ends without an approach in low visibility, are avoided while a
  suitable alternative exists. Runways are ranked by the same key as the existing wind proposal, a set of
  mutually independent runways is chosen greedily, capped by the traffic density, and split between arrivals
  and departures by demand (never a fixed ratio). One runway: both roles on it.
  A close parallel joins a lone runway as a segregated pair (departures on the longer runway).
* Manual mode: any non-empty set of eligible, open ends, one direction per runway, no dependent pair, close
  parallels segregated; weather guidelines produce warnings, not refusals.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math

DEPARTURE, ARRIVAL = "departure", "arrival"
ROLES = (DEPARTURE, ARRIVAL)
ROLE_LABELS = {DEPARTURE: "DEP", ARRIVAL: "ARR"}

DEFAULT_SETTINGS = {
    "max_tailwind_kt": 5.0,
    "max_crosswind_kt": 25.0,
    "low_visibility_km": 1.5,
    "min_independent_spacing_m": 760.0,
    "min_close_parallel_spacing_m": 210.0,
    "max_parallel_divergence_deg": 5.0,
    "close_parallel_departure_hold_nm": 2.5,
    "max_flow_divergence_deg": 120.0,
    "runways_by_density": {"low": 2, "medium": 2, "high": 3, "very_high": 4},
    "demand_review_s": 600,
    "demand_hysteresis": 0.1,
}
NM_M = 1852.0


@dataclass(frozen=True)
class EndInfo:
    end: str
    runway: str                              # physical runway id
    heading: float                           # true heading of operations from this end
    length_m: float
    threshold: tuple[float, float]           # NM, radar plane
    far_end: tuple[float, float]             # the opposite threshold
    departure: bool = True                   # the capability model permits departures from this end
    arrival: bool = True
    approach_guidance: bool = True           # real or simulated ILS available (low-visibility arrivals)
    preferred: bool = False                  # tie-break used by the original wind rule


@dataclass(frozen=True)
class Configuration:
    departure: tuple[str, ...]
    arrival: tuple[str, ...]

    @property
    def ends(self) -> list[str]:
        """All ends in use, arrivals first (the order of the session's `active_runways` view)."""
        return list(self.arrival) + [end for end in self.departure if end not in self.arrival]

    def roles_of(self, end: str) -> tuple[str, ...]:
        return tuple(role for role in ROLES if end in getattr(self, role))

    def role(self, role: str) -> tuple[str, ...]:
        return getattr(self, role)


@dataclass
class Assessment:
    """Result of an automatic proposal or a manual validation."""
    configuration: Configuration | None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unavailable: dict[str, str] = field(default_factory=dict)      # end -> why it cannot be used now


# ---------------------------------------------------------------------- geometry and weather
def wind_components(heading: float, wind_from: float | None, wind_kt: float) -> tuple[float, float]:
    """(headwind, crosswind) in knots for operations on `heading`; negative headwind is tailwind."""
    if wind_from is None or wind_kt <= 0:
        return 0.0, 0.0
    angle = math.radians(wind_from - heading)
    return wind_kt * math.cos(angle), abs(wind_kt * math.sin(angle))


def _segment_distance(a, b, c, d) -> float:
    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    d1, d2, d3, d4 = cross(c, d, a), cross(c, d, b), cross(a, b, c), cross(a, b, d)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and 0 not in (d1, d2, d3, d4):
        return 0.0

    def point_segment(p, s, t):
        dx, dy = t[0] - s[0], t[1] - s[1]
        length2 = dx * dx + dy * dy
        u = 0.0 if length2 == 0 else max(0.0, min(1.0, ((p[0] - s[0]) * dx + (p[1] - s[1]) * dy) / length2))
        return math.hypot(p[0] - (s[0] + u * dx), p[1] - (s[1] + u * dy))
    return min(point_segment(a, c, d), point_segment(b, c, d), point_segment(c, a, b), point_segment(d, a, b))


def runway_spacing_m(first: EndInfo, second: EndInfo) -> float:
    """Closest distance between two runway centrelines (0 when they intersect), metres."""
    return _segment_distance(first.threshold, first.far_end, second.threshold, second.far_end) * NM_M


INDEPENDENT, CLOSE_PARALLEL, DEPENDENT, SAME_RUNWAY = "independent", "close_parallel", "dependent", "same_runway"


def parallel(first: EndInfo, second: EndInfo, settings: dict) -> bool:
    """The two centrelines are parallel within `max_parallel_divergence_deg` (whatever the direction)."""
    settings = {**DEFAULT_SETTINGS, **settings}
    difference = abs((first.heading - second.heading + 90.0) % 180.0 - 90.0)
    return difference <= settings["max_parallel_divergence_deg"]


def relation(first: EndInfo, second: EndInfo, settings: dict) -> str:
    """How two physical runways may be used together, from their validated geometry (see the module notes)."""
    settings = {**DEFAULT_SETTINGS, **settings}
    if first.runway == second.runway:
        return SAME_RUNWAY
    spacing = runway_spacing_m(first, second)
    if spacing >= settings["min_independent_spacing_m"]:
        return INDEPENDENT
    if spacing >= max(1.0, settings["min_close_parallel_spacing_m"]) and parallel(first, second, settings):
        return CLOSE_PARALLEL
    return DEPENDENT


def dependent(first: EndInfo, second: EndInfo, settings: dict) -> bool:
    """Intersecting, converging or too close: never in use together (close parallels are not dependent)."""
    return relation(first, second, settings) == DEPENDENT


def close_parallel(first: EndInfo, second: EndInfo, settings: dict) -> bool:
    """Close parallel runways: usable together only segregated (one departures, the other arrivals)."""
    return relation(first, second, settings) == CLOSE_PARALLEL


def segregation_problem(first: EndInfo, first_roles, second: EndInfo, second_roles, settings: dict) -> str:
    """Why two close parallel runways cannot carry these roles together ('' when they can): a role on both."""
    settings = {**DEFAULT_SETTINGS, **settings}
    shared = [role for role in ROLES if role in first_roles and role in second_roles]
    if not shared:
        return ""
    what = " and ".join(ROLE_LABELS[role] for role in shared)
    return (f"Runways {first.end} and {second.end} are close parallel runways "
            f"({runway_spacing_m(first, second):.0f} m apart, under {settings['min_independent_spacing_m']:.0f} m): "
            f"they can be used together only segregated, one for departures and the other for arrivals; {what} on "
            "both is not modelled (no simultaneous dependent procedures).")


def opposed(first: EndInfo, second: EndInfo, settings: dict) -> bool:
    """Operations in (nearly) opposite directions on two runways: head-on flows, not modelled."""
    difference = abs((first.heading - second.heading + 180.0) % 360.0 - 180.0)
    return first.runway != second.runway and difference > settings["max_flow_divergence_deg"]


# ---------------------------------------------------------------------- eligibility
def end_problems(info: EndInfo, role: str, closed: dict[str, str]) -> str:
    """Why `info` can never serve `role` right now ('' when it can). Hard restrictions only."""
    if info.runway in closed:
        return f"runway {info.runway} is closed ({closed[info.runway]})"
    if role == DEPARTURE and not info.departure:
        return "the airport layout gives this end no departure access"
    if role == ARRIVAL and not info.arrival:
        return "the airport layout gives this end no arrival access"
    return ""


def weather_problems(info: EndInfo, role: str, wind_from: float | None, wind_kt: float, visibility_km: float,
                     settings: dict) -> list[str]:
    """Weather guidelines this end exceeds for `role` (soft: avoided automatically, warned when chosen)."""
    problems = []
    head, cross = wind_components(info.heading, wind_from, wind_kt)
    if -head > settings["max_tailwind_kt"]:
        problems.append(f"tailwind {-head:.0f} kt exceeds the {settings['max_tailwind_kt']:.0f} kt guideline")
    if cross > settings["max_crosswind_kt"]:
        problems.append(f"crosswind {cross:.0f} kt exceeds the {settings['max_crosswind_kt']:.0f} kt guideline")
    if role == ARRIVAL and visibility_km < settings["low_visibility_km"] and not info.approach_guidance:
        problems.append(f"visibility {visibility_km:.1f} km needs an instrument approach, which this end lacks")
    return problems


# ---------------------------------------------------------------------- automatic proposal
def _rank_key(info: EndInfo, wind_from: float | None):
    """The original wind rule's key: headwind fraction to two decimals (so parallel runways tie), then the
    runway the schematic world used, then the longest runway, then the designator."""
    score = 0.0 if wind_from is None else math.cos(math.radians(info.heading - wind_from))
    return (-round(score, 2), 0 if info.preferred else 1, -info.length_m, info.end)


def runway_count(available: int, density: str, settings: dict) -> int:
    cap = int(settings["runways_by_density"].get(density, 2))
    return max(1, min(available, cap))


def arrival_count(total: int, arrival_share: float, current: int | None, settings: dict) -> int:
    """Arrival runways out of `total` (at least one of each role when total > 1). With `current` given, the
    count only moves when demand has shifted beyond the hysteresis band."""
    if total <= 1:
        return total
    share = min(1.0, max(0.0, arrival_share))
    wanted = min(total - 1, max(1, int(math.floor(total * share + 0.5))))
    if current is None or not 1 <= current <= total - 1 or wanted == current:
        return wanted
    band = settings["demand_hysteresis"]
    boundary = (current + (0.5 if wanted > current else -0.5)) / total
    moved = share >= boundary + band if wanted > current else share <= boundary - band
    return wanted if moved else current


def propose(ends: list[EndInfo], *, wind_from: float | None, wind_kt: float, visibility_km: float,
            closed: dict[str, str], density: str, arrival_share: float, settings: dict | None = None,
            current_arrivals: int | None = None) -> Assessment:
    """Automatic departure and arrival configuration. Deterministic for identical inputs."""
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    result = Assessment(None)
    open_ends = []
    for info in ends:
        if info.runway in closed:
            result.unavailable[info.end] = f"runway {info.runway} is closed ({closed[info.runway]})"
            continue
        open_ends.append(info)
    if not open_ends:
        result.errors.append("No runway is available for take-off or landing.")
        return result
    # One direction per runway: the best-ranked end that meets the weather guidelines for some role,
    # else the best-ranked end (all directions outside the guidelines).
    by_runway: dict[str, list[EndInfo]] = {}
    for info in sorted(open_ends, key=lambda item: _rank_key(item, wind_from)):
        by_runway.setdefault(info.runway, []).append(info)
    chosen: list[EndInfo] = []
    for runway, options in by_runway.items():
        fine = [o for o in options if not weather_problems(o, DEPARTURE, wind_from, wind_kt, visibility_km, settings)]
        chosen.append((fine or options)[0])
    chosen.sort(key=lambda item: _rank_key(item, wind_from))
    suitable = [c for c in chosen if not weather_problems(c, DEPARTURE, wind_from, wind_kt, visibility_km, settings)]
    pool = suitable or chosen[:1]
    if not suitable:
        result.warnings.append(f"Every runway direction is outside the wind guidelines; runway {chosen[0].end} "
                               f"is used ({'; '.join(weather_problems(chosen[0], DEPARTURE, wind_from, wind_kt, visibility_km, settings))}).")
    independent: list[EndInfo] = []
    for info in pool:
        if any(relation(info, other, settings) != INDEPENDENT or opposed(info, other, settings)
               for other in independent):
            continue
        independent.append(info)
    total = runway_count(len(independent), density, settings)
    selected = independent[:total]
    if len(selected) == 1 and runway_count(len(pool), density, settings) >= 2:
        # Only one independent runway: a close parallel in the same direction may join it segregated.
        only = selected[0]
        partner = next((info for info in pool if close_parallel(only, info, settings)
                        and not opposed(only, info, settings)
                        and ((only.departure and info.arrival) or (only.arrival and info.departure))), None)
        if partner is not None:
            selected = [only, partner]
    if len(selected) == 1:
        only = selected[0]
        arrivals = [only] if only.arrival else []
        departures = [only] if only.departure else []
        result.configuration = Configuration(tuple(e.end for e in departures), tuple(e.end for e in arrivals))
        _finish(result, ends, wind_from, wind_kt, visibility_km, settings)
        return result
    count = arrival_count(len(selected), arrival_share, current_arrivals, settings)
    rank = {info.end: index for index, info in enumerate(selected)}
    # Departures take the longest runways (take-off is the more length-demanding operation), keeping a runway
    # with an instrument approach for arrivals in low visibility; arrivals take the rest in ranking order.
    low_visibility = visibility_km < settings["low_visibility_km"]
    departures: list[EndInfo] = []
    for info in sorted((i for i in selected if i.departure), key=lambda i: (-i.length_m, rank[i.end])):
        if len(departures) == len(selected) - count:
            break
        left = [i for i in selected if i not in departures and i is not info and i.arrival]
        if low_visibility and any(i.approach_guidance for i in selected if i.arrival) and \
                not any(i.approach_guidance for i in left):
            continue
        departures.append(info)
    arrivals = [i for i in selected if i not in departures and i.arrival][:count]
    if not departures:                  # nothing left that permits departures: share the first arrival runway
        departures = [next((i for i in arrivals if i.departure), arrivals[0])]
    if not arrivals:
        arrivals = [next(i for i in selected if i.arrival)]
    result.configuration = Configuration(tuple(sorted((e.end for e in departures), key=lambda e: rank[e])),
                                         tuple(sorted((e.end for e in arrivals), key=lambda e: rank[e])))
    _finish(result, ends, wind_from, wind_kt, visibility_km, settings)
    return result


# ---------------------------------------------------------------------- manual validation
def validate(ends: list[EndInfo], departure: list[str], arrival: list[str], *, wind_from: float | None,
             wind_kt: float, visibility_km: float, closed: dict[str, str], settings: dict | None = None) -> Assessment:
    """Check a requested configuration. Hard problems are errors (the configuration is refused); weather
    guidelines are warnings."""
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    by_end = {info.end: info for info in ends}
    result = Assessment(None)
    for role, chosen in ((DEPARTURE, departure), (ARRIVAL, arrival)):
        if not chosen:
            result.errors.append(f"At least one {ROLE_LABELS[role]} runway is needed.")
        for end in chosen:
            info = by_end.get(end)
            if info is None:
                result.errors.append(f"Runway {end} cannot be used for {role}s: it is not an eligible runway end "
                                     "of this airport layout.")
                continue
            problem = end_problems(info, role, closed)
            if problem:
                result.errors.append(f"Runway {end} cannot be used for {role}s: {problem}.")
    infos = [by_end[end] for end in dict.fromkeys([*arrival, *departure]) if end in by_end]
    directions: dict[str, str] = {}
    for info in infos:
        other = directions.setdefault(info.runway, info.end)
        if other != info.end:
            result.errors.append(f"Runway {info.runway} cannot be used in both directions ({other} and {info.end}) "
                                 "at the same time.")
    roles = {info.end: {role for role, chosen in ((DEPARTURE, departure), (ARRIVAL, arrival)) if info.end in chosen}
             for info in infos}
    for index, first in enumerate(infos):
        for second in infos[index + 1:]:
            if opposed(first, second, settings):
                result.errors.append(
                    f"Runways {first.end} and {second.end} point in opposite directions: opposite-direction "
                    "operations are not modelled.")
            elif dependent(first, second, settings):
                spacing = runway_spacing_m(first, second)
                how = "intersect" if spacing < 1.0 else (
                    f"are only {spacing:.0f} m apart" + ("" if parallel(first, second, settings) else " and converge"))
                result.errors.append(
                    f"Runways {first.end} and {second.end} {how}: closer than "
                    f"{settings['min_independent_spacing_m']:.0f} m, they cannot be used at the same time "
                    "(no dependent-runway procedures are modelled).")
            elif close_parallel(first, second, settings):
                problem = segregation_problem(first, roles[first.end], second, roles[second.end], settings)
                if problem:
                    result.errors.append(problem)
    if not result.errors:
        result.configuration = Configuration(tuple(dict.fromkeys(departure)), tuple(dict.fromkeys(arrival)))
        _finish(result, ends, wind_from, wind_kt, visibility_km, settings)
    return result


def _finish(result: Assessment, ends, wind_from, wind_kt, visibility_km, settings) -> None:
    """Weather warnings for the chosen ends; reasons for ends that cannot be selected."""
    config = result.configuration
    by_end = {info.end: info for info in ends}
    for role in ROLES:
        for end in config.role(role):
            for problem in weather_problems(by_end[end], role, wind_from, wind_kt, visibility_km, settings):
                result.warnings.append(f"{ROLE_LABELS[role]} runway {end}: {problem}.")
    in_use = [by_end[end] for end in config.ends]
    for info in ends:
        if info.end in result.unavailable or info.end in config.ends:
            continue
        clash = next((other for other in in_use if other.runway == info.runway), None)
        if clash is not None:
            result.unavailable[info.end] = f"runway {info.runway} is in use from {clash.end}"
            continue
        near = next((other for other in in_use if dependent(info, other, settings)), None)
        if near is not None:
            result.unavailable[info.end] = (f"dependent on runway {near.end} in use "
                                            f"({runway_spacing_m(info, near):.0f} m)")
            continue
        mixed = next((other for other in in_use if close_parallel(info, other, settings)
                      and len(config.roles_of(other.end)) == 2), None)
        if mixed is not None:
            result.unavailable[info.end] = (f"close parallel to runway {mixed.end}, which serves DEP and ARR "
                                            f"({runway_spacing_m(info, mixed):.0f} m)")
            continue
        against = next((other for other in in_use if opposed(info, other, settings)), None)
        if against is not None:
            result.unavailable[info.end] = f"opposite direction to runway {against.end} in use"
