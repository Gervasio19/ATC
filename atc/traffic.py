"""Route-network traffic model: which flights can plausibly appear at a hub, and with which aircraft.

Inputs are the airline list, fleet assignments, explicit sourced route records and the
estimated airline networks. Selection is constrained by route date validity, aircraft range,
runway capability at both airports, very-large-aircraft handling and a stage-length
suitability heuristic. Random choices are made by the caller's seeded generator.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import random

from atc.aviation_data import destination_point, great_circle_nm, initial_bearing_deg, normalize_surface
from atc.config import load_data

EARTH_RADIUS_NM = 3440.065
RANGE_MARGIN = 1.1


@dataclass(frozen=True)
class RouteOption:
    kind: str                 # "arrival", "departure" or "overflight"
    operator: str
    origin: str
    destination: str
    distance_nm: float
    weight: float
    cargo: bool
    bearing: float = 0.0      # hub -> other airport (arrival/departure)
    entry: tuple[float, float] | None = None   # overflight entry lat/lon
    exit: tuple[float, float] | None = None    # overflight exit lat/lon
    explicit: bool = False
    allowed_variants: tuple[str, ...] | None = None


def stage_suitability(variant: dict, distance_nm: float) -> float:
    """Heuristic share of a type on a stage length (1 = natural fit, 0 = not used). Gameplay estimate."""
    category, wake = variant["category"], variant["wake"]
    if category == "very_large":
        return 0.0 if distance_nm < 900 else 0.25 if distance_nm < 2500 else 1.0
    if category in ("turboprop", "regional_turboprop", "general_aviation"):
        return 1.0 if distance_nm <= 500 else 0.2
    if category in ("regional_jet", "business_jet"):
        return 1.0 if distance_nm <= 1200 else 0.4
    if wake == "H":   # widebody passenger and heavy freighters
        if category == "cargo":
            return 0.5 if distance_nm < 400 else 1.0
        return 0.15 if distance_nm < 400 else 0.45 if distance_nm < 1200 else 0.8 if distance_nm < 2500 else 1.0
    return 1.0 if distance_nm <= 2600 else 0.5


def default_frequency(distance_nm: float) -> float:
    return 4.0 if distance_nm < 500 else 3.0 if distance_nm < 1500 else 2.0 if distance_nm < 3000 else 1.0


class TrafficModel:
    def __init__(self, simulation, world, rules: dict, want_overflights: bool) -> None:
        self.sim = simulation
        self.world = world
        self.rules = rules
        network_data = load_data("airline_networks.json")
        self.a380_airports = set(network_data["a380_capable_airports"])
        self.trunk = {frozenset(row["pair"]): float(row["weight"]) for row in network_data["trunk_weights"]}
        self._airport_cache: dict[str, dict | None] = {}
        self._fleet_cache: dict[tuple, list[dict]] = {}
        self.pairs = self._collect_pairs(network_data["networks"])
        self.arrivals: list[RouteOption] = []
        self.departures: list[RouteOption] = []
        self.overflights: list[RouteOption] = []
        self._build_hub_routes()
        if want_overflights:
            self._build_overflights()

    # ------------------------------------------------------------------ data assembly
    def airport(self, code: str) -> dict | None:
        if code not in self._airport_cache:
            self._airport_cache[code] = self.sim.airport_database.lookup(code)
        return self._airport_cache[code]

    def _collect_pairs(self, networks: dict) -> dict[tuple[str, frozenset], dict]:
        """Unordered operator/airport pairs, with any explicit directed records attached."""
        pairs: dict[tuple[str, frozenset], dict] = {}
        for operator, bases in networks.items():
            if operator not in self.sim.airlines:
                continue
            for base, destinations in bases.items():
                for destination in destinations:
                    if destination != base:
                        pairs.setdefault((operator, frozenset((base, destination))), {})
        for record in self.sim.operator_routes:
            key = (record["operator"], frozenset((record["origin"], record["destination"])))
            pairs.setdefault(key, {})[(record["origin"], record["destination"])] = record
        return pairs

    def _weight(self, operator: str, a: str, b: str, distance: float, record: dict | None) -> float:
        if record and record.get("frequency_per_day"):
            return float(record["frequency_per_day"])
        return self.trunk.get(frozenset((a, b)), default_frequency(distance))

    def _is_cargo(self, operator: str) -> bool:
        return self.sim.airlines[operator]["business_model"].startswith("cargo")

    def _build_hub_routes(self) -> None:
        hub = self.world.icao
        hub_airport = self.airport(hub)
        for (operator, pair), explicit in self.pairs.items():
            if hub not in pair:
                continue
            other = next(iter(pair - {hub}))
            other_airport = self.airport(other)
            if other_airport is None or other_airport["ident"] == hub_airport["ident"]:
                continue
            distance = great_circle_nm(hub_airport["latitude"], hub_airport["longitude"],
                                       other_airport["latitude"], other_airport["longitude"])
            bearing = self.world.bearing_to(other_airport["latitude"], other_airport["longitude"])
            for kind, origin, destination in (("arrival", other, hub), ("departure", hub, other)):
                record = explicit.get((origin, destination))
                if explicit and record is None:
                    continue     # sourced data covers this pair but not this direction
                if record and not self.sim._valid_on_date(record, self.sim.operational_date):
                    continue
                allowed = tuple(record["allowed_variant_ids"]) if record and record.get("allowed_variant_ids") else None
                option = RouteOption(kind, operator, origin, destination, distance,
                                     self._weight(operator, origin, destination, distance, record),
                                     self._is_cargo(operator), bearing=bearing, explicit=record is not None,
                                     allowed_variants=allowed)
                if self.fleet(option):
                    (self.arrivals if kind == "arrival" else self.departures).append(option)

    def _build_overflights(self) -> None:
        hub = self.airport(self.world.icao)
        radius = self.world.enroute_radius_nm
        lat0, lon0 = hub["latitude"], hub["longitude"]
        for (operator, pair), explicit in self.pairs.items():
            if self.world.icao in pair or len(pair) != 2:
                continue
            a_code, b_code = sorted(pair)
            a, b = self.airport(a_code), self.airport(b_code)
            if a is None or b is None:
                continue
            chord = crossing_chord(a["latitude"], a["longitude"], b["latitude"], b["longitude"], lat0, lon0, radius)
            if chord is None:
                continue
            first, second, distance = chord
            for origin, destination, entry, exit_point in ((a_code, b_code, first, second), (b_code, a_code, second, first)):
                record = explicit.get((origin, destination))
                if explicit and record is None:
                    continue
                if record and not self.sim._valid_on_date(record, self.sim.operational_date):
                    continue
                allowed = tuple(record["allowed_variant_ids"]) if record and record.get("allowed_variant_ids") else None
                option = RouteOption("overflight", operator, origin, destination, distance,
                                     self._weight(operator, origin, destination, distance, record),
                                     self._is_cargo(operator), entry=entry, exit=exit_point,
                                     explicit=record is not None, allowed_variants=allowed)
                if self.fleet(option):
                    self.overflights.append(option)

    # ------------------------------------------------------------------ aircraft eligibility
    def airport_accepts(self, variant: dict, code: str, distance_nm: float | None = None) -> bool:
        airport = self.airport(code)
        if airport is None:
            return False
        if variant["category"] == "very_large":
            # Very large aircraft are gated by an (estimated) list of airports that handle them,
            # plus runway length; the generic width screen is too coarse for these types.
            if (airport.get("icao") or airport["ident"]) not in self.a380_airports and code not in self.a380_airports:
                return False
            return any((runway.get("length_ft") or 0) >= variant["minimum_runway_length_ft"]
                       for runway in airport.get("runways", []))
        return runway_screen(variant, airport, distance_nm)

    def fleet(self, option: RouteOption) -> list[dict]:
        """Eligible fleet rows for a route with their selection weight (count x stage suitability)."""
        key = (option.operator, option.origin, option.destination)
        if key in self._fleet_cache:
            return self._fleet_cache[key]
        candidates = []
        for row in self.sim.fleet_assignments:
            if row["airline_icao"] != option.operator or not row["eligible_for_generation"] or not row.get("count"):
                continue
            if not self.sim._valid_on_date(row, self.sim.operational_date):
                continue
            if option.allowed_variants is not None and row["variant_id"] not in option.allowed_variants:
                continue
            variant = self.sim.aircraft_variants[row["variant_id"]]
            if variant["range_nm"] < option.distance_nm * RANGE_MARGIN:
                continue
            suitability = 1.0 if option.allowed_variants is not None else stage_suitability(variant, option.distance_nm)
            if suitability <= 0:
                continue
            if (not self.airport_accepts(variant, option.origin, option.distance_nm)
                    or not self.airport_accepts(variant, option.destination, option.distance_nm)):
                continue
            candidates.append({"variant": variant, "weight": row["count"] * suitability, "row": row})
        self._fleet_cache[key] = candidates
        return candidates

    # ------------------------------------------------------------------ selection
    def options(self, kind: str) -> list[RouteOption]:
        return {"arrival": self.arrivals, "departure": self.departures, "overflight": self.overflights}[kind]

    def choose(self, rng: random.Random, kind: str, fits=None) -> tuple[RouteOption, dict] | None:
        """One flight of `kind`. `fits(variant, option)`, when given, keeps only aircraft that can use a runway
        currently in use for that operation; with nothing excluded the draws are exactly as without it."""
        options = self.options(kind)
        if fits is not None:
            options = [option for option in options if any(fits(item["variant"], option) for item in self.fleet(option))]
        if not options:
            return None
        weights = [option.weight * (self.rules["cargo_factor"] if option.cargo else self.rules["passenger_factor"])
                   for option in options]
        option = rng.choices(options, weights=weights, k=1)[0]
        fleet = self.fleet(option)
        if fits is not None:
            fleet = [item for item in fleet if fits(item["variant"], option)]
        # Airlines with both passenger aircraft and freighters fly more of the freighters at night.
        fleet_weights = [item["weight"] * (self.rules["cargo_factor"] if item["variant"]["category"] == "cargo"
                                           and not option.cargo else 1.0) for item in fleet]
        variant = rng.choices(fleet, weights=fleet_weights, k=1)[0]["variant"]
        return option, variant


def runway_screen(variant: dict, airport: dict, distance_nm: float | None = None) -> bool:
    """Approximate runway suitability for a sector of a given length.

    The profile's minimum runway length is a heavy-weight planning estimate. Short sectors are flown
    well below maximum weight, so the requirement is relaxed for them (gameplay heuristic). Width is
    accepted within 20 ft of the estimate because surveyed widths of 45 m runways are often recorded
    a few feet under the nominal figure.
    """
    factor = 1.0 if distance_nm is None else 0.85 if distance_nm < 800 else 0.92 if distance_nm < 1500 else 1.0
    surfaces = set(variant.get("allowed_surfaces", ["ASP", "CON", "PEM"]))
    for runway in airport.get("runways", []):
        if not runway.get("length_ft") or not runway.get("width_ft"):
            continue
        if (runway["length_ft"] >= variant["minimum_runway_length_ft"] * factor
                and runway["width_ft"] >= variant["minimum_runway_width_ft"] - 20
                and normalize_surface(runway.get("surface")) in surfaces):
            return True
    return False


def crossing_chord(lat1: float, lon1: float, lat2: float, lon2: float, lat0: float, lon0: float,
                   radius_nm: float) -> tuple[tuple[float, float], tuple[float, float], float] | None:
    """Where the great circle from airport 1 to airport 2 crosses a circle around a centre point.

    Returns (entry lat/lon, exit lat/lon, route length) when the route passes through the circle with
    both airports well outside it, otherwise None.
    """
    total = great_circle_nm(lat1, lon1, lat2, lon2)
    to_centre = great_circle_nm(lat1, lon1, lat0, lon0)
    if total < 2 * radius_nm or to_centre < radius_nm + 60 or great_circle_nm(lat2, lon2, lat0, lon0) < radius_nm + 60:
        return None
    course = initial_bearing_deg(lat1, lon1, lat2, lon2)
    to_centre_bearing = initial_bearing_deg(lat1, lon1, lat0, lon0)
    d13 = to_centre / EARTH_RADIUS_NM
    delta = math.radians(to_centre_bearing - course)
    cross = math.asin(max(-1.0, min(1.0, math.sin(d13) * math.sin(delta))))
    cross_nm = abs(cross) * EARTH_RADIUS_NM
    if cross_nm > radius_nm * 0.85 or math.cos(delta) <= 0:
        return None
    along = math.acos(max(-1.0, min(1.0, math.cos(d13) / max(1e-9, math.cos(cross))))) * EARTH_RADIUS_NM
    half = math.sqrt(max(0.0, radius_nm ** 2 - cross_nm ** 2))
    if along - half <= 0 or along + half >= total:
        return None
    return (destination_point(lat1, lon1, course, along - half),
            destination_point(lat1, lon1, course, along + half), total)
