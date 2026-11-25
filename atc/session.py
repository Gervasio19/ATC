"""Position sessions: Tower, Approach/Departure and En-route play on any hub.

A session is the shared simulation core configured by a SessionConfig. The selected
position decides which traffic is generated, which aircraft the player owns, which
commands apply, how transfers work and how the session is scored.
"""
from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from functools import lru_cache

from atc.airportdata.schema import layout_path
from atc.config import SessionConfig, load_data, profiles
from atc import ils, navigation
from atc import runway_config as rc
from atc.navigation import Waypoint, bearing_to
from atc.simulation import Aircraft, Conflict, Simulation
from atc.surface.capabilities import (AirportCapabilities, capabilities_from_validation, envelope_half_width_m,
                                      operational_blocks)
from atc.surface.ground import GROUND_PHASES, KT_MS, GroundControl, GroundState, TaxiPerformance
from atc.surface.routing import TaxiRouter
from atc.surface.safety import check_route
from atc.surface.separation import SeparationRules, fallback_footprint
from atc.surface.surface import INCOMPATIBLE, NM_M, SurfaceUnavailable, load_surface
from atc.traffic import TrafficModel
from atc.traffic_management import _SPACING_NM, ArrivalSlot
from atc.world import OCTANT_SPOKEN, OCTANTS, TAXI_SPEED_KT, TMA_RADIUS_NM, build_world, octant_for, unit

GLIDE_FT_PER_NM = 318.0
STAT_KEYS = ("handled", "landings", "departures", "handoffs", "separation_lost", "conflict_warning", "go_around",
             "late_acceptance", "missed_handoff", "wrong_exit", "spacing", "request_ignored", "readback_missed",
             "lost_aircraft", "wake", "emergencies_handled")
REQUEST_TEXT = {
    "TAXI": "Requests taxi", "TAKEOFF": "Ready for departure", "LANDING": "Needs landing clearance",
    "TAXI_IN": "Vacated, requests taxi to stand", "CLIMB": "Requests higher", "VECTORS": "Requests approach clearance",
    "CROSS": "Holding short, requests to cross the runway",
}
LAYOUT_MODES = ("real", "schematic")
CROSSING_CLEARANCE_NM = 0.4
STAND_CHOICES = 20               # stands offered to ATC after landing: the nearest by taxi route      # a crossing clearance is given when the holding point is this close (or reached)


def angle_difference(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


@lru_cache(maxsize=None)
def _layout_validation(icao: str) -> tuple[dict | None, str]:
    """The `validation` block of the shipped layout file (None and a reason when unreadable)."""
    path = layout_path(icao)
    if not path.exists():
        return None, f"{icao}: no airport layout is shipped."
    try:
        return json.loads(path.read_text(encoding="utf-8"))["validation"], ""
    except (OSError, ValueError, KeyError) as error:
        return None, f"{icao}: the airport layout cannot be read ({error})."


@lru_cache(maxsize=None)
def _layout_runways(icao: str) -> list:
    """The runway records of the shipped layout file ([] when unreadable)."""
    try:
        return list(json.loads(layout_path(icao).read_text(encoding="utf-8"))["runways"])
    except (OSError, ValueError, KeyError):
        return []


@lru_cache(maxsize=None)
def runway_geometry_checks(icao: str) -> dict[str, bool]:
    """runway id -> True when every geometry comparison of that runway against the reference passed
    (the validator's `runway_comparisons`; existing data-quality classification, read only)."""
    validation, _ = _layout_validation(icao)
    result: dict[str, bool] = {}
    for item in (validation or {}).get("runway_comparisons", []):
        result[item["runway"]] = result.get(item["runway"], True) and bool(item.get("pass"))
    return result


@lru_cache(maxsize=None)
def airport_capabilities(icao: str) -> AirportCapabilities:
    """Per-mode capabilities derived from the shipped layout's validation record (read only; the
    importer's classification is not changed). See atc/surface/capabilities.py."""
    validation, problem = _layout_validation(icao)
    return capabilities_from_validation(icao, validation, problem, _layout_runways(icao))


def apply_operational_blocks(surface, icao: str, project) -> None:
    """Set the airport's operational blocks on its surface (before any router is built for it): runways
    whose position is not reliable are never entered; taxi edges within the separation envelope of a
    reference runway missing from the layout are closed; runways whose mapped position differs from
    the reference laterally carry that difference as extra envelope margin."""
    capabilities = airport_capabilities(icao)
    reference = []
    if capabilities.missing_runways:
        from atc.airportdata.references import load_reference
        reference = load_reference(icao)["runways"]
    rules = separation_rules()
    blocks = operational_blocks(capabilities, surface, project, reference,
                                lambda width: envelope_half_width_m(width, rules.baseline_m, rules.clearance_buffer_m,
                                                                    rules.fallback.half_span))
    surface.blocked_runways, surface.blocked_edges = blocks.runways, blocks.edges
    surface.runway_uncertainty_m, surface.block_notes = dict(blocks.uncertainty_m), blocks.notes


@lru_cache(maxsize=None)
def approach_layout_status(icao: str) -> tuple[bool, str]:
    """(Approach can use the real runway geometry, reason when not): at least one runway passed every
    geometry check and has an end the validator found usable for arrivals."""
    validation, reason = _layout_validation(icao)
    if validation is None:
        return False, reason
    capability = airport_capabilities(icao).approach
    return capability.usable, capability.reason


@lru_cache(maxsize=None)
def tower_layout_status(icao: str) -> tuple[bool, str, str]:
    """(Tower playable on the real layout, validation status, reason or restriction) from the shipped
    layout file. Tower is "restricted" where the only critical findings are runway-local: the runways
    concerned are excluded from take-off and landing and every taxi-network check still applies.

    Reads the importer's classification as it is; nothing here changes it.
    """
    validation, problem = _layout_validation(icao)
    if validation is None:
        return False, "missing" if "no airport layout" in problem else "malformed", problem
    tower = airport_capabilities(icao).tower
    return tower.usable, validation.get("status", ""), tower.reason


_SURFACES: dict = {}


def surface_for(icao: str, world) -> tuple:
    """Shared, read-only AirportSurface and TaxiRouter per airport (same projection as the radar world)."""
    key = (icao, round(world.latitude, 9), round(world.longitude, 9))
    if key not in _SURFACES:
        surface = load_surface(icao, world.project)
        apply_operational_blocks(surface, icao, world.project)
        _SURFACES[key] = (surface, TaxiRouter(surface), {})
    return _SURFACES[key]


@lru_cache(maxsize=1)
def ils_config() -> ils.SimulatedIlsConfig:
    """Simulated-ILS and ILS-capture settings (simulation settings, data/gameplay_profiles.json)."""
    return ils.SimulatedIlsConfig.from_profile(profiles()["simulated_ils"])


@lru_cache(maxsize=1)
def taxi_performance() -> TaxiPerformance:
    return TaxiPerformance.from_profile(profiles()["surface_movement"])


@lru_cache(maxsize=1)
def separation_rules() -> SeparationRules:
    """Ground separation rules; aircraft without dimensions get the largest dimensions in the dataset."""
    fallback = fallback_footprint(load_data("aircraft_profiles.json")["variants"])
    return SeparationRules.from_profile(profiles()["surface_movement"], fallback)


@dataclass
class ParkedFlight:
    """An aircraft of the initial parked traffic: a real Aircraft instance waiting at `stand`, outside the ATC
    lifecycle (not in `aircraft`, so never a radar target, strip or conflict participant) until a scheduled
    departure activates it. `distance_nm` is its route length (runway-length relaxation, as for spawns)."""
    plane: Aircraft
    stand: str
    distance_nm: float


class PositionSession(Simulation):
    def __init__(self, config: SessionConfig, layout: str | None = None) -> None:
        """`layout` is "real" (the AirportSurface: new Tower sessions) or "schematic" (the original
        constructed layout: Approach and En-route, and Tower sessions restored from schema-13 saves).
        Left as None it is chosen for a new session; Tower is refused where the layout failed validation."""
        self.config = config
        if layout is None:
            layout = "schematic"
            if config.position == "tower":
                playable, _, reason = tower_layout_status(config.airport)
                if not playable:
                    raise ValueError(reason)
                layout = "real"
            elif config.position == "approach" and approach_layout_status(config.airport)[0]:
                layout = "real"
        if layout not in LAYOUT_MODES:
            raise ValueError(f"Unknown airport layout mode: {layout}.")
        if layout == "real" and config.position == "enroute":
            raise ValueError("Real airport layouts are used by Tower and Approach sessions.")
        if layout == "real" and config.position == "tower" and not tower_layout_status(config.airport)[0]:
            raise ValueError(tower_layout_status(config.airport)[2])
        if layout == "real" and config.position == "approach" and not approach_layout_status(config.airport)[0]:
            raise ValueError(approach_layout_status(config.airport)[1])
        self.layout_mode = layout
        self.rules = config.rules()
        data = profiles()
        self.profile = data["positions"][config.position]
        self.scoring = data["scoring"]
        self.hub = config.hub
        self.score = 0
        self.stats = {key: 0 for key in STAT_KEYS}
        self._conflict_state: dict[str, list] = {}
        self._error_readbacks: dict[str, tuple[str, str]] = {}
        self.last_arrival_spawn = -10_000
        self.last_departure_spawn = -10_000
        self.last_departure_wake = ["M", -10_000]
        self.emergency_at = -1
        self.weather_shift_at = -1
        super().__init__(seed=config.seed, game_mode_id=self.profile["legacy_mode"],
                         simulation_date=config.simulation_date)
        self.start_seconds = int(self.rules["start_hour"]) * 3600
        self.clock_suffix = " LT"
        self.set_difficulty("Custom", horizontal_nm=float(self.rules["horizontal_separation_nm"]),
                            vertical_ft=int(self.rules["vertical_separation_ft"]),
                            horizon_min=float(self.rules["prediction_horizon_min"]))
        preset = {"fair": "fair_a" if config.seed % 2 == 0 else "fair_b", "rain": "rain", "fog": "fog"}[config.weather]
        self.set_weather(preset)
        self.traffic = TrafficModel(self, self.world, self.rules, want_overflights=config.position == "enroute")
        rng = random.Random(f"{self.seed}:events:{config.airport}")
        if self.rules["emergencies"] and self.rules["emergencies_per_hour"] > 0:
            self.emergency_at = int(240 + rng.expovariate(self.rules["emergencies_per_hour"] / 3600.0))
        if self.rules["weather_shift"] and config.weather == "fair" and config.position != "enroute":
            self.weather_shift_at = rng.randint(480, 1200)
        self.next_supplemental_seconds = 20
        self._prefill()
        self._populate_parked_traffic()
        self.log("SYSTEM", "", f"{self.station_name}: position open. {self.runway_text()}", "system")

    # ------------------------------------------------------------------ construction hooks
    def _load_airport(self) -> None:
        self.world = build_world(self.airport_database, self.hub)
        self.airport = self.world.airport_dict()
        self.navigation_points = dict(self.world.points)
        self.surface = self.router = self.ground = None
        self.parked_aircraft: list[ParkedFlight] = []
        self._stand_release: dict[str, str] = {}             # waiting arrival -> parked aircraft released for it
        self._taxi_cache: dict = {}
        self.runway_override: str | None = None
        # Departure / arrival runway roles (atc/runway_config.py). `active_runways` is their union.
        self.runway_manual: dict[str, list[str] | None] = {rc.DEPARTURE: None, rc.ARRIVAL: None}
        self.closed_runways: dict[str, str] = {}
        self.runway_warnings: list[str] = []
        self.pending_configuration: rc.Configuration | None = None
        self._end_info_cache: list | None = None
        self._next_demand_review = int(self._runway_settings()["demand_review_s"])
        self.usable_ends: list[str] = []
        self.excluded_runways: dict[str, str] = {}
        self.ils: dict = {}
        self.ils_rejected: dict[str, str] = {}
        self.ils_selections: dict[str, ils.IlsSelection] = {}   # runway end -> provider selection
        self.ils_tracks: dict[str, ils.IlsTrack] = {}            # callsign -> ILS guidance / auto-follow state
        if self.layout_mode == "real":
            try:
                self.surface, self.router, self._exit_cache = surface_for(self.hub["icao"], self.world)
            except SurfaceUnavailable as error:
                raise ValueError(str(error)) from error
            if self.config.position == "tower":
                self.ground = GroundControl(self.surface, self.router, taxi_performance(), separation_rules(),
                                            self._footprint)
            self.runway_headings = {end: self.surface.end_heading(end) for end in self.surface.runway_ends()}
            self._classify_runways()
            self.active_runways = [self._wind_runway(None)]      # until the weather is set (then automatic)
        else:
            self.runway_headings = dict(self.world.headings)
            self.active_runways = [self.world.runway_ends[0]]

    def _classify_runways(self) -> None:
        """Which runway ends may be used, from the existing data-quality records; ILS from navigation data."""
        checks = runway_geometry_checks(self.hub["icao"])
        for runway in self.surface.runways.values():
            if not checks.get(runway.id):
                self.excluded_runways[runway.id] = "runway geometry failed validation against the reference"
        ends = [end for end in self.surface.runway_ends() if self.runway_id(end) not in self.excluded_runways]
        both = [end for end in ends if self.surface.end_capability(end).get("arrival")
                and self.surface.end_capability(end).get("departure")]
        arrival = [end for end in ends if self.surface.end_capability(end).get("arrival")]
        self.usable_ends = both or arrival
        for end in ends:
            if end not in self.usable_ends:
                self.excluded_runways.setdefault(f"end {end}", "the layout has no usable arrival and departure "
                                                               "access for this direction")
        # Approach fixes on the real extended centreline (gameplay fixes at 6 and 12 NM, as before).
        for end in self.usable_ends:
            for label, distance in (("FAF", 6.0), ("IF", 12.0)):
                x, y = self.surface.final_point(end, distance)
                self.navigation_points[f"{label}_{end}"] = Waypoint(f"{label}_{end}", round(x, 3), round(y, 3))
        for record in navigation.bundled_ils_records(self.hub["icao"]):
            end = record.runway_end
            if end not in self.runway_headings:
                self.ils_rejected[end] = "ILS record for a runway end that is not in the airport layout"
            elif angle_difference(record.localizer_course_deg, self.runway_headings[end]) > 5.0:
                self.ils_rejected[end] = (f"ILS localizer course {record.localizer_course_deg:.0f}° does not match "
                                          f"the runway heading {self.runway_headings[end]:.0f}°")
            elif end not in self.usable_ends:
                self.ils_rejected[end] = "ILS for a runway that is not usable on this layout"
            else:
                self.ils[end] = record
        # Hybrid ILS guidance: a provider per runway end (atc/ils.py). Real only from a valid record (an
        # invalid one makes ILS unavailable there); otherwise simulated from the validated runway geometry.
        records = {}
        for record in navigation.bundled_ils_records(self.hub["icao"]):
            records.setdefault(record.runway_end, record)
        for end in self.surface.runway_ends():
            opposite = self.opposite_end(end)
            self.ils_selections[end] = ils.select_provider(
                end, records.get(end), runway_heading=self.runway_headings.get(end), usable=end in self.usable_ends,
                threshold=self.surface.threshold_xy(end), opposite=self.surface.threshold_xy(opposite),
                length_nm=self.runway_length_nm(end), config=ils_config(), geometry_available=True)

    # ------------------------------------------------------------------ runway geometry (one source per layout)
    @property
    def real_layout(self) -> bool:
        """Tower ground movement on the AirportSurface."""
        return self.ground is not None

    @property
    def real_runways(self) -> bool:
        """Runway geometry comes from the AirportSurface (real-layout Tower and Approach)."""
        return self.surface is not None

    @property
    def radar_surface(self):
        """The AirportSurface the radar draws (real-layout sessions only)."""
        return self.surface if self.real_layout else None

    def final_geometry(self, end: str, x: float, y: float) -> tuple[float, float]:
        return (self.surface if self.real_runways else self.world).final_geometry(end, x, y)

    def final_point(self, end: str, distance_nm: float, offset_nm: float = 0.0) -> tuple[float, float]:
        return (self.surface if self.real_runways else self.world).final_point(end, distance_nm, offset_nm)

    def threshold_point(self, end: str) -> tuple[float, float]:
        if self.real_runways:
            return self.surface.threshold_xy(end)
        point = self.world.threshold(end)
        return point.x, point.y

    def runway_length_nm(self, end: str) -> float:
        return self.surface.runway_of_end(end).length_nm if self.real_runways else self.world.runway_length_nm

    def runway_id(self, end: str) -> str:
        return self.surface.runway_of_end(end).id if self.real_runways else "RWY"

    def touchdown_point(self, end: str) -> tuple[float, float, float]:
        """(x, y, distance from the threshold in m) of the touchdown reference: the standard aiming-point
        distance for the runway length (ICAO Annex 14 rule: <800 m 150 m, <1200 m 250 m, <2400 m 300 m,
        else 400 m) from the mapped runway end. Not surveyed markings; displaced thresholds are unknown."""
        length_m = self.runway_length_nm(end) * NM_M
        aim = 150.0 if length_m < 800 else 250.0 if length_m < 1200 else 300.0 if length_m < 2400 else 400.0
        x, y = self.final_point(end, -aim / NM_M)
        return x, y, aim

    def opposite_end(self, end: str) -> str:
        if self.real_runways:
            return next(other for other in self.surface.runway_of_end(end).designators if other != end)
        return self.world.opposite(end)

    def runway_name(self, runway_id: str) -> str:
        """How a runway is named on the radio: its end in use, else its first designator."""
        if not self.real_runways:
            return self.active_runways[0]
        runway = self.surface.runways[runway_id]
        return next((end for end in self.active_runways if end in runway.designators), runway.designators[0])

    # ------------------------------------------------------------------ runway in use (real layout)
    def _wind_runway(self, wind_from_deg: float | None) -> str:
        """Runway end for the wind, with the existing rule (largest headwind component) over the ends the
        validated layout can use for both departures and arrivals. Ties (parallel runways) go to the
        runway the schematic world used, then the longest runway, then the designator."""
        candidates = self.usable_ends or self.surface.runway_ends()

        def key(end):
            # Headwind fraction to two decimals: parallel runways (true headings a few tenths of a degree
            # apart) tie and the tie-break decides, instead of survey noise.
            score = 0.0 if wind_from_deg is None else math.cos(math.radians(self.runway_headings[end] - wind_from_deg))
            return (-round(score, 2), 0 if end in self.world.runway_ends else 1,
                    -self.surface.runway_of_end(end).length_nm, end)
        return min(candidates, key=key)

    def proposed_runway(self) -> str:
        """The runway end the wind proposes (existing rule) over the usable ends of the real layout. It leads
        the automatic configuration (the first-ranked runway)."""
        return self._wind_runway(self.weather_state["wind_direction_deg"])

    def runway_choices(self) -> list[str]:
        return list(self.usable_ends) if self.real_runways else []

    # ------------------------------------------------------------------ departure / arrival runway roles
    @property
    def active_runways(self) -> list[str]:
        """Every runway end in use, arrival runways first (compatibility view of the two roles: index 0 is
        the primary arrival runway). Assigning a list puts both roles on those ends (mixed mode)."""
        config = getattr(self, "_roles", None)
        return config.ends if config is not None else []

    @active_runways.setter
    def active_runways(self, ends) -> None:
        ends = tuple(dict.fromkeys(ends))
        self._roles = rc.Configuration(ends, ends)

    @property
    def departure_runways(self) -> list[str]:
        return list(self._roles.departure)

    @property
    def arrival_runways(self) -> list[str]:
        return list(self._roles.arrival)

    def runway_configuration(self) -> rc.Configuration:
        return self._roles

    def runway_mode(self, role: str) -> str:
        """"manual" while the controller's selection for that role stands, else "automatic"."""
        return "manual" if self.runway_manual.get(role) is not None else "automatic"

    def _runway_settings(self) -> dict:
        return {**rc.DEFAULT_SETTINGS, **profiles().get("runway_configuration", {})}

    def runway_end_infos(self) -> list[rc.EndInfo]:
        """The ends the configuration may use: exactly `usable_ends` (geometry verified, take-off and
        landing permitted by the capability model, end usable for arrivals and departures). Excluded
        runways never appear here, so no role can be given to them."""
        if self._end_info_cache is None:
            infos = []
            for end in self.usable_ends:
                capability = self.surface.end_capability(end)
                infos.append(rc.EndInfo(
                    end=end, runway=self.runway_id(end), heading=self.runway_headings[end],
                    length_m=self.runway_length_nm(end) * NM_M, threshold=self.surface.threshold_xy(end),
                    far_end=self.surface.threshold_xy(self.opposite_end(end)),
                    departure=bool(capability.get("departure")), arrival=bool(capability.get("arrival")),
                    approach_guidance=self.ils_selection(end).kind in (ils.REAL, ils.SIMULATED),
                    preferred=end in self.world.runway_ends))
            self._end_info_cache = infos
        return self._end_info_cache

    def _weather_inputs(self) -> dict:
        state = self.weather_state
        return {"wind_from": float(state["wind_direction_deg"]), "wind_kt": float(state["wind_speed_kt"]),
                "visibility_km": float(state["visibility_km"])}

    def arrival_demand_share(self) -> float:
        """Share of arrivals in current demand: arrivals airborne on or offered to this position against
        departures not yet airborne (Tower) or departing (Approach). Few aircraft: the traffic mix weights."""
        arrivals = departures = 0
        for plane in self.aircraft:
            if plane.control == "RELEASED":
                continue
            if plane.flow == "ARR" and plane.movement_domain == "AIR":
                arrivals += 1
            elif plane.flow == "DEP" and (self.position != "tower" or plane.movement_domain == "SURFACE"):
                departures += 1
        if arrivals + departures < 4:
            return 0.55                        # the arrival weight of the traffic mix (_kind_weights)
        return arrivals / (arrivals + departures)

    def automatic_configuration(self, current_arrivals: int | None = None) -> rc.Assessment:
        return rc.propose(self.runway_end_infos(), closed=self.closed_runways, density=self.config.density,
                          arrival_share=self.arrival_demand_share(), settings=self._runway_settings(),
                          current_arrivals=current_arrivals, **self._weather_inputs())

    def _desired_configuration(self, current_arrivals: int | None = None) -> tuple[rc.Configuration, list[str]]:
        """Manual roles as chosen; automatic roles from the proposal, fitted around a manual role so the
        combination stays valid (one direction per runway, no dependent runways)."""
        auto = self.automatic_configuration(current_arrivals)
        warnings = list(auto.warnings)
        manual = {role: self.runway_manual[role] for role in rc.ROLES if self.runway_manual[role] is not None}
        if auto.configuration is None:
            return self._roles, warnings + auto.errors
        if not manual:
            return auto.configuration, warnings
        if len(manual) == 2:
            check = self._validate_roles(manual[rc.DEPARTURE], manual[rc.ARRIVAL])
            return check.configuration or self._roles, check.warnings
        fixed_role = next(iter(manual))
        free_role = rc.ARRIVAL if fixed_role == rc.DEPARTURE else rc.DEPARTURE
        fixed = manual[fixed_role]
        chosen: list[str] = []
        infos = {info.end: info for info in self.runway_end_infos()}
        # As many runways as the automatic proposal gives that role; runways the controller did not take
        # first (segregated operations), in the proposal's order, then every other eligible end by rank.
        wanted = len(auto.configuration.role(free_role))
        ranked = list(dict.fromkeys(list(auto.configuration.role(free_role)) + auto.configuration.ends
                                    + [info.end for info in self.runway_end_infos()]))
        ranked = [end for end in ranked if end not in fixed]
        for end in ranked:
            if len(chosen) >= wanted:
                break
            if not getattr(infos[end], free_role):
                continue
            trial = chosen + [end]
            roles = {fixed_role: fixed, free_role: trial}
            if self._validate_roles(roles[rc.DEPARTURE], roles[rc.ARRIVAL]).configuration is not None:
                chosen = trial
        if not chosen:                         # share the controller's runways (mixed operations)
            chosen = [end for end in fixed if getattr(infos[end], free_role)]
        roles = {fixed_role: fixed, free_role: chosen}
        check = self._validate_roles(roles[rc.DEPARTURE], roles[rc.ARRIVAL])
        return check.configuration or self._roles, warnings + check.warnings

    def _validate_roles(self, departure, arrival) -> rc.Assessment:
        return rc.validate(self.runway_end_infos(), list(departure), list(arrival), closed=self.closed_runways,
                           settings=self._runway_settings(), **self._weather_inputs())

    def runway_status(self) -> list[dict]:
        """One row per usable runway end for the configuration panel: roles, mode, why it cannot be chosen."""
        config = self._roles
        rows = []
        for info in self.runway_end_infos():
            reasons = {}
            for role in rc.ROLES:
                problem = rc.end_problems(info, role, self.closed_runways)
                if not problem and info.end not in config.role(role):
                    # Why adding this end to the role in use would be refused (the same rules as a manual
                    # selection), so the reason matches what Apply would say.
                    roles = {r: list(config.role(r)) for r in rc.ROLES}
                    roles[role].append(info.end)
                    trial = self._validate_roles(roles[rc.DEPARTURE], roles[rc.ARRIVAL])
                    problem = trial.errors[0] if trial.errors else ""
                reasons[role] = problem
            rows.append({"end": info.end, "runway": info.runway, "departure": info.end in config.departure,
                         "arrival": info.end in config.arrival, "closed": info.runway in self.closed_runways,
                         "reasons": reasons})
        excluded = [{"end": key, "reason": reason} for key, reason in sorted(self.excluded_runways.items())]
        return rows + [{"end": item["end"], "runway": item["end"], "departure": False, "arrival": False,
                        "closed": False, "excluded": item["reason"],
                        "reasons": {role: item["reason"] for role in rc.ROLES}} for item in excluded]

    def configuration_text(self, config: rc.Configuration | None = None) -> str:
        config = config or self._roles
        if config.departure == config.arrival and len(config.ends) == 1:
            return f"Runway {config.ends[0]} for departures and arrivals"
        return f"DEP {' '.join(config.departure)} · ARR {' '.join(config.arrival)}"

    def _check_selectable(self, ends) -> list[str]:
        ends = list(dict.fromkeys(ends))
        if not ends:
            raise ValueError("Select at least one runway, or choose automatic.")
        for end in ends:
            if end not in self.usable_ends:
                reason = self.excluded_runways.get(self.runway_id(end)) if end in self.runway_headings else None
                reason = reason or self.excluded_runways.get(f"end {end}") or "it is not a runway end of this airport"
                raise ValueError(f"Runway {end} cannot be selected: {reason}.")
        return ends

    def set_runway_configuration(self, departure: list[str] | None, arrival: list[str] | None) -> str:
        """ATC runway configuration, each role independent: a list is the controller's selection for that
        role (manual), None leaves it automatic. Refused, with the reasons, when the result would not be valid;
        nothing changes then. The change waits while a runway leaving use (or reversing) is occupied."""
        if not self.real_runways or self.position == "enroute":
            raise ValueError("Runway selection needs the real airport layout (Tower or Approach).")
        requested = {rc.DEPARTURE: None if departure is None else self._check_selectable(departure),
                     rc.ARRIVAL: None if arrival is None else self._check_selectable(arrival)}
        manual = {role: ends for role, ends in requested.items() if ends is not None}
        if len(manual) == 2:
            check = self._validate_roles(manual[rc.DEPARTURE], manual[rc.ARRIVAL])
        elif manual:
            only = next(iter(manual.values()))
            check = self._validate_roles(only, only)         # the selection must be consistent in itself
            role = next(iter(manual))
            check.errors = [error.replace("arrivals", f"{role}s").replace("departures", f"{role}s")
                            for error in check.errors]
        else:
            check = None
        if check is not None and check.configuration is None:
            raise ValueError(" ".join(dict.fromkeys(check.errors)))
        previous = dict(self.runway_manual)
        self.runway_manual = requested
        desired, warnings = self._desired_configuration()
        for role, ends in manual.items():
            if not set(ends) <= set(desired.role(role)):
                self.runway_manual = previous
                raise ValueError(f"{rc.ROLE_LABELS[role]} runways {' '.join(ends)} cannot be combined with the "
                                 "other runways in use.")
        self.runway_override = (departure[0] if departure and departure == arrival and len(departure) == 1 else None)
        self._apply_configuration(desired, warnings, announce=False)
        target = self.pending_configuration or self._roles
        modes = ", ".join(f"{rc.ROLE_LABELS[role]} {self.runway_mode(role)}" for role in rc.ROLES)
        waiting = " once the runway leaving use is vacated" if self.pending_configuration else ""
        text = f"Runway configuration {self.configuration_text(target)} ({modes}){waiting}."
        self._system(text, "system")
        return text

    def set_runway_roles(self, role: str, ends: list[str] | None) -> str:
        """Change one role (`ends`, or None for automatic) and keep the other role as it is."""
        if role not in rc.ROLES:
            raise ValueError(f"Unknown runway role: {role}.")
        other = rc.ARRIVAL if role == rc.DEPARTURE else rc.DEPARTURE
        values = {role: ends, other: self.runway_manual[other]}
        return self.set_runway_configuration(values[rc.DEPARTURE], values[rc.ARRIVAL])

    def set_runway(self, end: str | None) -> str:
        """ATC runway selection (single-runway form): `end` puts departures and arrivals on that one runway
        end (mixed operations, both roles manual); None returns both roles to automatic.

        The change waits while a runway leaving use is occupied (as wind changes always have)."""
        if not self.real_runways or self.position == "enroute":
            raise ValueError("Runway selection needs the real airport layout (Tower or Approach).")
        if end is not None and end not in self.usable_ends:
            reason = self.excluded_runways.get(self.runway_id(end)) if end in self.runway_headings else None
            reason = reason or self.excluded_runways.get(f"end {end}") or "it is not a runway end of this airport"
            raise ValueError(f"Runway {end} cannot be selected: {reason}.")
        if end is not None and self.runway_id(end) in self.closed_runways:
            raise ValueError(f"Runway {end} cannot be selected: runway {self.runway_id(end)} is closed.")
        self.runway_override = end
        self.runway_manual = {rc.DEPARTURE: [end], rc.ARRIVAL: [end]} if end else {rc.DEPARTURE: None, rc.ARRIVAL: None}
        desired, warnings = self._desired_configuration()
        self._apply_configuration(desired, warnings, announce=False)
        target = self.pending_configuration or self._roles
        how = "selected by ATC" if end else "by wind (automatic)"
        waiting = " once the runway in use is vacated" if self.pending_configuration else ""
        lead = target.ends[0] if end else self.configuration_text(target)
        text = f"Runway {lead} {how}{waiting}. Wind proposes {self.proposed_runway()}."
        self._system(text, "system")
        return text

    def close_runway(self, runway_id: str, reason: str = "closed by ATC") -> str:
        """Close a runway to take-off and landing (it stays a runway for crossings, with clearances, as the
        capability model allows). Refused while it is occupied or reserved by a clearance. Manual selections that used it lose it; a
        role left empty returns to automatic. Arrivals not yet cleared to land on it are re-cleared to an
        arrival runway (Approach) or sent around (Tower)."""
        if not self.real_runways or self.position == "enroute":
            raise ValueError("Runway closures need the real airport layout (Tower or Approach).")
        if runway_id not in {info.runway for info in self.runway_end_infos()}:
            raise ValueError(f"Runway {runway_id} is not used for take-off or landing at this airport.")
        if runway_id in self.closed_runways:
            raise ValueError(f"Runway {runway_id} is already closed.")
        busy = self._runway_busy(runway_id)
        if busy:
            kind, callsign = busy
            what = "occupied by" if kind == "occupied" else "reserved for"
            raise ValueError(f"Runway {runway_id} is {what} {callsign}; close it once it is vacated.")
        open_runways = {info.runway for info in self.runway_end_infos()} - set(self.closed_runways) - {runway_id}
        if not open_runways:
            raise ValueError(f"Runway {runway_id} is the last runway open for take-off and landing; closing the "
                             "airport is not modelled.")
        saved = (dict(self.closed_runways), dict(self.runway_manual), self.runway_override)
        self.closed_runways[runway_id] = reason
        notes = []
        for role in rc.ROLES:
            chosen = self.runway_manual[role]
            if chosen is None:
                continue
            kept = [end for end in chosen if self.runway_id(end) not in self.closed_runways]
            if kept != chosen:
                self.runway_manual[role] = kept or None
                notes.append(f"{rc.ROLE_LABELS[role]} selection lost runway {runway_id}"
                             + ("" if kept else "; that role is automatic again"))
        if self.runway_manual[rc.DEPARTURE] is None or self.runway_manual[rc.ARRIVAL] is None:
            self.runway_override = None
        desired, warnings = self._desired_configuration()
        current = self._roles
        if self._blocked_runways(current, desired):
            # Other runways in use would lose a role while busy: take only the closed runway out now (its ends
            # leave both roles) and keep the full change pending until they are free. If that would leave a
            # role without a runway, the closure is refused for now: never a closed runway in use, never an
            # aircraft stranded on a runway that lost its role.
            interim = rc.Configuration(tuple(e for e in current.departure if self.runway_id(e) != runway_id),
                                       tuple(e for e in current.arrival if self.runway_id(e) != runway_id))
            if not (interim.departure and interim.arrival):
                self.closed_runways, self.runway_manual, self.runway_override = saved
                busy = ", ".join(sorted(self._blocked_runways(current, desired)))
                raise ValueError(f"Runway {runway_id} cannot be closed now: runway {busy} is in use by an aircraft "
                                 "and would lose its role. Close it once that runway is vacated.")
            self._roles = interim
            self._sync_occupancy()
            self._after_configuration_change(current, announce=False)
            self._apply_configuration(desired, warnings, announce=False)
        else:
            self._apply_configuration(desired, warnings, announce=False, force=True)
        self._divert_from_closed(runway_id)
        text = (f"Runway {runway_id} closed ({reason}). {'; '.join(notes) + '. ' if notes else ''}"
                f"Configuration: {self.configuration_text()}.")
        self._system(text, "alert")
        return text

    def reopen_runway(self, runway_id: str) -> str:
        if runway_id not in self.closed_runways:
            raise ValueError(f"Runway {runway_id} is not closed.")
        del self.closed_runways[runway_id]
        desired, warnings = self._desired_configuration()
        self._apply_configuration(desired, warnings, announce=False)
        text = f"Runway {runway_id} reopened. Configuration: {self.configuration_text(self.pending_configuration or self._roles)}."
        self._system(text, "system")
        return text

    def _divert_from_closed(self, runway_id: str) -> None:
        for plane in list(self.aircraft):
            if plane.movement_domain != "AIR" or plane.flow != "ARR" or not plane.approach_runway:
                continue
            if self.runway_id(plane.approach_runway) != runway_id or plane.control == "RELEASED":
                continue
            if self.position == "tower":
                self._go_around(plane, f"runway {runway_id} closed", penalise=False)
            else:
                target = self.arrival_runway_for(plane)
                plane.approach_runway, plane.established = target, False
                self.ils_tracks.pop(plane.callsign, None)
                self._system(f"{plane.callsign}: runway {runway_id} closed, approach re-cleared to runway {target}.",
                             "alert", plane.callsign)

    def _runway_occupant(self, runway_id: str) -> str | None:
        if self.ground is not None:
            return self.ground.occupant(runway_id)
        return self.runway_occupied_by

    def _runway_busy(self, runway_id: str) -> tuple[str, str] | None:
        """("occupied" | "reserved", callsign) when an aircraft is on the runway or holds a crossing, line-up
        or take-off clearance onto it (the check every runway clearance uses), else None."""
        if self.ground is not None:
            return self._runway_user(runway_id)
        return ("occupied", self.runway_occupied_by) if self.runway_occupied_by else None

    def _blocked_runways(self, current: rc.Configuration, desired: rc.Configuration) -> set[str]:
        """Runways in use that `desired` would take out of use, turn round or strip of a role while they are
        busy. A role added to a busy runway is harmless (its users keep every role they had)."""
        blocked = set()
        for end in current.ends:
            lost = [role for role in current.roles_of(end) if end not in desired.role(role)]
            if lost:
                runway = self.runway_id(end)
                if self._runway_busy(runway):
                    blocked.add(runway)
        return blocked

    def _apply_configuration(self, desired: rc.Configuration, warnings: list[str], *, announce: bool,
                             force: bool = False) -> None:
        """Put `desired` in use, or hold it pending while a runway in use that would leave use, change direction
        or lose a role is busy (occupied, or reserved by a crossing, line-up or take-off clearance). Aircraft already committed (established on final, lined up, rolling) keep their runway;
        others are told or re-cleared (see _after_configuration_change)."""
        self.runway_warnings = list(dict.fromkeys(warnings))
        current = self._roles
        if desired == current:
            self.pending_configuration = None
            self.pending_runways = None
            self._sync_occupancy()
            return
        if not force and self._blocked_runways(current, desired):
            self.pending_configuration = desired
            self.pending_runways = desired.ends
            self._sync_occupancy()
            return
        self._roles = desired
        self.pending_configuration = None
        self.pending_runways = None
        self._sync_occupancy()
        self._after_configuration_change(current, announce)

    def _after_configuration_change(self, previous: rc.Configuration, announce: bool) -> None:
        if announce:
            self._system(f"Runway configuration: {self.configuration_text()}.", "system")
        waiting = [plane.callsign for plane in self.aircraft
                   if plane.flow == "DEP" and plane.movement_domain == "SURFACE"
                   and plane.phase in ("TAXIING", "HOLD SHORT") and plane.surface_runway
                   and plane.surface_runway not in self._roles.departure]
        if waiting and previous.departure != self._roles.departure:
            self._system(f"{', '.join(waiting)} {'is' if len(waiting) == 1 else 'are'} taxiing to a runway no longer "
                         f"used for departures: re-taxi to {' / '.join(self._roles.departure)}.", "alert", waiting[0])
        if self.position == "approach":
            for plane in self.aircraft:
                if (plane.flow == "ARR" and plane.movement_domain == "AIR" and plane.control == "OWNED"
                        and plane.approach_runway and not plane.established
                        and plane.approach_runway not in self._roles.arrival):
                    target = self.arrival_runway_for(plane)
                    old, plane.approach_runway = plane.approach_runway, target
                    self.ils_tracks.pop(plane.callsign, None)
                    self._system(f"{plane.callsign}: runway {old} no longer used for arrivals, approach re-cleared "
                                 f"to runway {target}.", "system", plane.callsign)

    def _reconfigure(self, announce: bool = True, review: bool = False) -> None:
        """Re-evaluate the configuration (weather change, demand review). Manual roles stay as chosen; an
        automatic change is applied only when the outcome actually differs."""
        current = None
        if review and all(self.runway_manual[role] is None for role in rc.ROLES) and \
                len(self._roles.ends) > 1 and set(self._roles.departure).isdisjoint(self._roles.arrival):
            current = len(self._roles.arrival)
        desired, warnings = self._desired_configuration(current)
        target = self.pending_configuration or self._roles
        if desired == target:
            self.runway_warnings = list(dict.fromkeys(warnings))
            return
        self._apply_configuration(desired, warnings, announce=announce)

    def arrival_runway_for(self, plane: Aircraft) -> str:
        """Arrival runway for an aircraft: the active arrival runway with the fewest arrivals assigned to it
        among those long enough for the type (then the configuration order)."""
        options = self._compatible(plane.aircraft_variant_id, self._roles.arrival) or list(self._roles.arrival)
        load = {end: sum(1 for other in self.aircraft if other.approach_runway == end and other is not plane)
                for end in options}
        return min(options, key=lambda end: (load[end], options.index(end)))

    def _compatible(self, variant_id: str, ends, distance_nm: float | None = None) -> list[str]:
        """Ends long enough for the aircraft type: its minimum runway length (estimated planning value),
        relaxed for short sectors exactly as the traffic model's airport screen does (traffic.runway_screen)."""
        return self._fitting(self.aircraft_variants.get(variant_id, {}), ends, distance_nm)

    def _fitting(self, variant: dict, ends, distance_nm: float | None = None) -> list[str]:
        factor = 1.0 if distance_nm is None else 0.85 if distance_nm < 800 else 0.92 if distance_nm < 1500 else 1.0
        need_ft = float(variant.get("minimum_runway_length_ft") or 0) * factor
        return [end for end in ends if self.runway_length_nm(end) * NM_M / 0.3048 >= need_ft]

    def _runway_fit(self, kind: str):
        """Traffic-choice filter: only types that can use a runway in use for that operation (real runway
        geometry, Tower and Approach). None where no runway role applies."""
        if not self.real_runways or self.position == "enroute" or kind not in ("arrival", "departure"):
            return None
        ends = self.arrival_runways if kind == "arrival" else self.departure_runways
        return lambda variant, option: bool(self._fitting(variant, ends, option.distance_nm))

    def _request_weather_runway(self) -> None:
        if not self.real_runways:
            super()._request_weather_runway()
            return
        self._reconfigure(announce=False)

    def _apply_pending_runways(self) -> None:
        if not self.real_runways:
            super()._apply_pending_runways()
            return
        if self.pending_configuration is not None:
            self._apply_configuration(self.pending_configuration, self.runway_warnings, announce=True)
        self._sync_occupancy()

    def _review_runway_demand(self) -> None:
        if not self.real_runways or self.position == "enroute":
            return
        if self.elapsed_seconds < self._next_demand_review:
            return
        self._next_demand_review = self.elapsed_seconds + int(self._runway_settings()["demand_review_s"])
        if all(self.runway_manual[role] is not None for role in rc.ROLES):
            return
        self._reconfigure(announce=True, review=True)

    def _active_runway_occupant(self) -> str | None:
        if self.ground is None:
            return self.runway_occupied_by
        return self.ground.occupant(self.runway_id(self.active_runways[0])) if self.active_runways else None

    def _sync_occupancy(self) -> None:
        """`runway_occupied_by` (shown by the interface and saved for compatibility) is the occupant of
        the runway in use; the per-runway state lives in GroundControl.runway_occupancy."""
        if self.real_layout:
            self.runway_occupied_by = self._active_runway_occupant()

    def runway_occupancy(self) -> dict[str, str]:
        if self.real_layout:
            return dict(self.ground.runway_occupancy)
        return {"RWY": self.runway_occupied_by} if self.runway_occupied_by else {}

    def _runway_user(self, runway_id: str, exclude: str = "") -> tuple[str, str] | None:
        """Who has the runway: ("occupied", callsign) or ("reserved", callsign) by an outstanding
        crossing, line-up or take-off clearance. Used by every runway clearance check."""
        occupant = self.ground.occupant(runway_id)
        if occupant and occupant != exclude:
            return "occupied", occupant
        holder = self.ground.cleared_crossing_holder(runway_id, exclude)
        if holder:
            return "reserved", holder
        for plane in self.aircraft:
            state = self.ground.states.get(plane.callsign)
            if (plane.callsign != exclude and state and state.route and state.route.purpose == "departure"
                    and state.clearance in ("lineup", "takeoff") and self.runway_id(state.route.runway_end) == runway_id):
                return "reserved", plane.callsign
        return None

    def runway_intruder(self, end: str, plane: Aircraft) -> tuple[str, float] | None:
        """(callsign, margin in m) of an aircraft standing or taxiing within the ground separation envelope
        of the runway path of `end` (centreline from that threshold to the far end) for `plane`'s
        footprint, or None. Runway clearances are refused and arrivals go around while one is there: an
        aircraft on a take-off or landing roll cannot stop for it. Aircraft at their stands and aircraft
        already on that runway (occupancy rules) are not counted."""
        if not self.real_layout:
            return None
        ground, rules = self.ground, self.ground.separation
        runway = self.surface.runway_of_end(end)
        mine = self._footprint(plane)
        others = []
        for other in self.aircraft:
            if other is plane or other.movement_domain != "SURFACE" or other.phase in ("PARKED", "AT GATE", "TAKEOFF ROLL"):
                continue
            state = ground.states.get(other.callsign)
            if ground._at_stand(other, state) or ground.inside_runway_area(other.callsign) == runway.id:
                continue
            others.append((other, ground.pose_of(other), self._footprint(other)))
        if not others:
            return None
        heading = self.runway_headings[end]
        length = runway.length_nm
        worst = None
        steps = max(1, int(length * NM_M / 20.0))
        for i in range(steps + 1):
            x, y = self.final_point(end, -length * i / steps)
            pose = ground._pose_straight(x, y, heading)
            for other, other_pose, other_fp in others:
                reach = rules.reach_nm(mine, other_fp)
                if abs(other_pose.x - x) > reach or abs(other_pose.y - y) > reach:
                    continue
                margin = rules.margin_m(pose, mine, other_pose, other_fp)
                if margin < 0 and (worst is None or margin < worst[1]):
                    worst = (other.callsign, margin)
        return worst

    def _runway_user_text(self, runway_id: str, user: tuple[str, str]) -> str:
        kind, callsign = user
        if kind == "occupied":
            return f"Runway occupied by {callsign}."
        return f"Runway {self.runway_name(runway_id)} is reserved for {callsign}, who holds a clearance onto it."

    def _configure_mode(self, game_mode_id: str) -> None:
        if game_mode_id != self.profile["legacy_mode"]:
            raise ValueError("A position session cannot change its operational position.")
        self.game_mode_id = game_mode_id
        self.radar_range_nm = float(self.world.enroute_radius_nm + 20 if self.config.position == "enroute"
                                    else self.profile["radar_range_nm"])
        self.mode_config = {"id": game_mode_id, "name": self.profile["label"], "station": self.config.station_name.upper(),
                            "scenario": None, "radar_range_nm": self.radar_range_nm,
                            "traffic_target": self.rules["traffic_target"],
                            "traffic_maximum": self.rules["traffic_target"] + 6,
                            "responsibility": self.profile["label"].upper()}
        self.scenario = {"traffic": []}

    def change_game_mode(self, game_mode_id: str) -> None:
        raise ValueError("Start a new session from the main menu to change position.")

    def _monitor_sector_transfers(self) -> None:
        return

    @property
    def is_position_session(self) -> bool:
        return True

    @property
    def position(self) -> str:
        return self.config.position

    @property
    def station_name(self) -> str:
        return self.config.station_name

    @property
    def area_radius(self) -> float:
        return {"tower": 14.0, "approach": TMA_RADIUS_NM, "enroute": self.world.enroute_radius_nm}[self.position]

    @property
    def controlling_fir(self):
        """Registry FIR (atc.airspace.FirRecord) the hub lies in, or None where it is not confirmed."""
        from atc.airspace import airspace
        return airspace().fir_for_hub(self.hub["icao"])

    @property
    def neighbour_firs(self) -> list:
        """FIRs adjacent to the controlling FIR according to the boundary data (data-driven; empty when the
        controlling FIR's boundary is unavailable). Reserved for inter-FIR coordination; display only today."""
        from atc.airspace import airspace
        fir = self.controlling_fir
        return airspace().neighbours(fir.id) if fir else []

    def wind_phrase(self) -> str:
        return f"{self.weather_state['wind_direction_deg']:03d} degrees {self.weather_state['wind_speed_kt']} knots"

    def runway_text(self) -> str:
        if self.position == "enroute":
            return self.hub["fir_label"]
        if self.real_runways:
            return f"{self.configuration_text()}, wind {self.weather['wind']}."
        return f"Runway {self.active_runways[0]} in use, wind {self.weather['wind']}."

    def layout_text(self) -> str:
        """One line on the airport layout in use, for the briefing and the status bar."""
        if self.real_layout:
            status = self.surface.status.replace("_", " ")
            tower = airport_capabilities(self.hub["icao"]).tower
            restricted = f" Tower restricted: {tower.reason}" if tower.state == "restricted" else ""
            return (f"Airport layout {self.surface.layout_version} (OpenStreetMap, {status}); "
                    f"{len(self.surface.runways)} runways, {len(self.surface.operational_stands())} operational stands."
                    f"{restricted}")
        if self.real_runways:
            return (f"Runway geometry from airport layout {self.surface.layout_version} "
                    f"(OpenStreetMap, {self.surface.status.replace('_', ' ')}).")
        if self.position == "tower":
            return "Schematic airport layout (legacy session)."
        if self.position == "approach":
            return "Schematic runway (one runway placed at the airport reference point; position unverified)."
        return ""

    def approach_kind(self, end: str) -> str:
        """"ILS" only where navigation data provides an ILS for that end; otherwise a straight-in approach
        flown on the runway centreline. Schematic sessions keep their original wording."""
        if not self.real_runways or end in self.ils:
            return "ILS"
        return "straight-in"

    def approach_label(self, end: str) -> str:
        """How the interface names the approach to a runway end (presentation only; the radio phraseology
        of approach_kind is unchanged so that saved sessions continue exactly): a straight-in approach on
        real geometry, REAL ILS where a validated record exists, and on a schematic (legacy) runway
        ILS UNVERIFIED (LEGACY)."""
        if not self.real_runways:
            return ils.LABELS[ils.LEGACY]
        if end in self.ils and self.ils_selection(end).kind == ils.REAL:
            return ils.LABELS[ils.REAL]
        return "straight-in"

    def _established_text(self, runway: str) -> str:
        if not self.real_runways or runway in self.ils:
            return f"established ILS runway {runway}"
        return f"established on final runway {runway}"

    def approach_notices(self) -> list[str]:
        """Warnings about missing or unreliable runway and navigation data (shown on the radar)."""
        if self.position == "enroute":
            return []
        if not self.real_runways:
            if self.position == "approach" and self.layout_mode == "schematic":
                reason = approach_layout_status(self.hub["icao"])[1]
                return [reason or "Schematic runway: position unverified (session uses the original layout).",
                        f"{ils.LABELS[ils.LEGACY]}: the approach wording \"ILS\" comes from the original "
                        "gameplay layout; no ILS data verifies it."]
            return []
        notes = []
        if self.surface.status != "verified":
            notes.append(f"Runway geometry from OpenStreetMap, {self.surface.status.replace('_', ' ')}: "
                         "not checked against an official publication.")
        for runway, reason in sorted(self.excluded_runways.items()):
            notes.append(f"Runway {runway} not available: {reason}.")
        for runway in airport_capabilities(self.hub["icao"]).missing_runways:
            notes.append(f"Runway {runway} is not in the airport layout (it is in the reference data): "
                         "not drawn and not available.")
        notes += list(self.surface.block_notes)
        missing = [end for end in self.usable_ends if end not in self.ils]
        if missing:
            notes.append("No real ILS data for runway " + ", ".join(missing) + ": approach clearances are "
                         "runway-aligned straight-in approaches; no real glide path is shown.")
        simulated = [end for end in self.usable_ends if self.ils_selection(end).kind == ils.SIMULATED]
        if simulated:
            notes.append(f"SIMULATED ILS on runway {', '.join(simulated)}: generated from the runway geometry "
                         f"({ils_config().glide_slope_deg:.1f}° simulated glide path); not real navigation data, "
                         "no frequency.")
        for end, reason in sorted(self.ils_rejected.items()):
            notes.append(f"ILS data for {end} not used: {reason}.")
        return notes

    def glide_path(self, plane: Aircraft) -> dict | None:
        """Glide path of the aircraft's approach from ILS data (angle and threshold crossing height from
        the navigation source, never assumed): reference height and deviation at its position. None when
        the data needed is missing."""
        record = self.ils.get(plane.approach_runway) if self.real_runways else None
        if record is None or record.glide_slope_deg is None or record.threshold_crossing_height_ft is None:
            return None
        along, offset = self.final_geometry(plane.approach_runway, plane.x, plane.y)
        if along <= 0:
            return None
        height = record.threshold_crossing_height_ft + math.tan(math.radians(record.glide_slope_deg)) * along * NM_M / 0.3048
        return {"angle_deg": record.glide_slope_deg, "path_ft": height, "deviation_ft": plane.altitude - height,
                "distance_nm": along, "offset_nm": offset, "source": record.source}

    # ------------------------------------------------------------------ hybrid ILS guidance (atc/ils.py)
    def ils_selection(self, end: str) -> ils.IlsSelection:
        """The ILS provider for a runway end: REAL, SIMULATED or UNAVAILABLE, with the reason."""
        if not self.real_runways:
            return ils.IlsSelection(end, ils.LEGACY, None, "schematic runway from the original gameplay layout: "
                                    "its ILS is not backed by navigation data")
        return self.ils_selections.get(end) or ils.IlsSelection(end, ils.UNAVAILABLE, None,
                                                                "not a runway end of this airport layout")

    def _ils_runway(self, plane: Aircraft) -> str:
        track = self.ils_tracks.get(plane.callsign)
        if track is not None and track.mode == "auto":
            return track.runway
        return plane.approach_runway or (self.arrival_runways[0] if self.arrival_runways else "")

    def ils_guidance(self, plane: Aircraft) -> dict | None:
        """ILS guidance for an airborne arrival: its approach runway (or the runway in use) with the
        provider, the deviations and the guidance state. Display only: guidance never moves an aircraft
        unless auto-follow is engaged. None for aircraft it does not apply to."""
        if plane.movement_domain != "AIR" or plane.flow != "ARR" or self.position == "enroute":
            return None
        runway = self._ils_runway(plane)
        if not runway:
            return None
        selection = self.ils_selection(runway)
        track = self.ils_tracks.get(plane.callsign) or ils.IlsTrack(runway)
        result = {"runway": runway, "provider": selection.kind, "label": selection.label, "reason": selection.reason,
                  "mode": track.mode, "state": track.state(selection), "deviations": None, "guidance": selection.guidance}
        if selection.guidance is not None:
            along, offset = self.final_geometry(runway, plane.x, plane.y)
            result["deviations"] = selection.guidance.deviations(along, offset, plane.altitude, ils_config())
        return result

    def ils_auto_available(self, plane: Aircraft) -> str:
        """"" when ILS auto-follow can be engaged for the aircraft, otherwise why not."""
        if self.position != "approach" or plane.flow != "ARR" or plane.movement_domain != "AIR":
            return "ILS auto-follow applies to arrivals under Approach control."
        track = self.ils_tracks.get(plane.callsign)
        if track is not None and track.mode == "auto":
            return f"{plane.callsign} already has ILS auto-follow engaged."
        if plane.established:
            return f"{plane.callsign} is already established on final."
        runway = plane.approach_runway or self.arrival_runway_for(plane)
        selection = self.ils_selection(runway)
        if selection.guidance is None:
            return f"No ILS for runway {runway}: {selection.reason}."
        if not selection.guidance.has_glide_path:
            return f"Runway {runway} has localizer guidance only: auto-follow needs a localizer and a glide path."
        return ""

    def engage_ils_auto(self, callsign: str, runway: str | None = None) -> str:
        """ATC explicitly engages ILS auto-follow: an approach clearance on which the aircraft arms the
        localizer and glide path and follows each once captured (not an autoland). Until capture ATC keeps
        heading and altitude control."""
        plane = self._owned(callsign)
        if runway and runway != plane.approach_runway:
            if self.real_runways and runway not in self.usable_ends:
                raise ValueError(f"No approach to runway {runway}: it is not usable on this airport layout.")
            if runway not in self.arrival_runways:
                raise ValueError(f"Runway {runway} is not an arrival runway in use "
                                 f"(ARR {' '.join(self.arrival_runways)}).")
            plane.approach_runway = runway
        reason = self.ils_auto_available(plane)
        if reason:
            raise ValueError(reason)
        runway = plane.approach_runway or self.arrival_runway_for(plane)
        plane.approach_runway, plane.established = runway, False
        self.ils_tracks[callsign] = ils.IlsTrack(runway, mode="auto")
        self._resolve(plane, "VECTORS")
        label = self.ils_selection(runway).label.lower()
        return f"{plane.spoken_callsign}, cleared {label} approach runway {runway}, report established."

    def disengage_ils(self, callsign: str, reason: str = "") -> str:
        """End ILS auto-follow: the aircraft maintains its present heading and altitude and ATC resumes
        normal control (the approach clearance is cancelled)."""
        plane = self._owned(callsign)
        track = self.ils_tracks.get(callsign)
        if track is None or track.mode != "auto":
            raise ValueError(f"{callsign} has no ILS auto-follow engaged.")
        self._end_auto_follow(plane, track, reason or "disengaged by ATC")
        heading = int(round(plane.heading)) % 360 or 360
        return (f"{plane.spoken_callsign}, cancel approach clearance, fly heading {heading:03d}, "
                f"maintain {self.altitude_phrase(int(plane.assigned_altitude))}.")

    def _end_auto_follow(self, plane: Aircraft, track: ils.IlsTrack, reason: str) -> None:
        track.mode, track.loc, track.gs, track.reason, track.outside_s = "disengaged", False, False, reason, 0
        plane.assigned_heading = plane.heading
        plane.assigned_altitude = int(round(plane.altitude / 100.0) * 100)
        plane.approach_runway, plane.established = "", False
        if plane.phase == "APPROACH":
            plane.phase = "ARRIVAL"
        plane.navigation_mode = "VECTOR"

    def _fly_ils(self, plane: Aircraft, track: ils.IlsTrack) -> bool:
        """One second of ILS auto-follow. Capture (localizer and glide path evaluated independently), then
        lateral and vertical following of what is captured; loss of valid guidance ends auto-follow. True
        when the aircraft is established (both captured): the caller then applies the approach's speed,
        transfer and landing logic, unchanged."""
        config = ils_config()
        selection = self.ils_selection(track.runway)
        guidance = selection.guidance
        if guidance is None or not guidance.has_glide_path:
            self._end_auto_follow(plane, track, f"lost: {selection.reason or 'no glide path'}")
            self._pilot(plane, f"ILS guidance runway {track.runway} lost, maintaining heading "
                               f"{int(round(plane.heading)) % 360 or 360:03d}.", "radio")
            return False
        along, offset = self.final_geometry(track.runway, plane.x, plane.y)
        dev = guidance.deviations(along, offset, plane.altitude, config)
        height = plane.altitude
        if (track.loc and not dev["in_localizer"]) or (track.gs and not dev["in_glide_path"] and height > config.decision_height_ft):
            track.outside_s += 1
            if track.outside_s >= config.lost_after_s:
                self._end_auto_follow(plane, track, "lost: aircraft outside the localizer or glide-path coverage")
                self._pilot(plane, f"ILS guidance runway {track.runway} lost, maintaining heading "
                                   f"{int(round(plane.heading)) % 360 or 360:03d}.", "radio")
                return False
        else:
            track.outside_s = 0
        if not track.loc and ils.localizer_capture_ok(plane.heading, plane.speed, guidance, dev, config):
            track.loc = True
        trend = (plane.assigned_altitude - plane.altitude) if plane.assigned_altitude is not None else 0
        if not track.gs and ils.glide_path_capture_ok(plane.heading, trend, guidance, dev, config):
            track.gs = True
        above_minimums = height > config.decision_height_ft
        if track.loc and above_minimums:
            plane.navigation_mode = "VECTOR"
            plane.assigned_heading = (guidance.course_deg - max(-30.0, min(30.0, offset * 25.0))) % 360
        if track.gs and above_minimums and dev["glide_path_ft"] is not None:
            plane.assigned_altitude = int(max(0.0, dev["glide_path_ft"]))
        if track.loc and track.gs and not plane.established:
            plane.established, plane.phase = True, "APPROACH"
            self._pilot(plane, f"established {guidance.label.lower()} runway {track.runway}.", "radio")
        return plane.established

    # ------------------------------------------------------------------ messaging and scoring
    def _pilot(self, plane: Aircraft, text: str, category: str = "radio", *, action: bool = False, delay: int = 0) -> None:
        if delay > 0:
            self.pending_readbacks.append({"due_seconds": self.elapsed_seconds + min(delay, 55),
                                           "callsign": plane.callsign, "text": text, "category": category,
                                           "action": action})
            return
        full = f"{plane.spoken_callsign}, {text}"
        self.log("PILOT", plane.callsign, full, category, action)
        self.emit(category, full, plane.callsign, speak=True, action=action)

    def _coordination(self, plane: Aircraft, text: str, category: str, *, action: bool = False) -> None:
        self.log("COORD", plane.callsign, text, category, action)
        self.emit(category, text, plane.callsign, action=action)

    def _system(self, text: str, category: str = "system", callsign: str = "") -> None:
        self.log("SYSTEM", callsign, text, category)
        self.emit(category, text, callsign)

    def _atc(self, plane: Aircraft, text: str) -> None:
        self.log("ATC", plane.callsign, f"{plane.spoken_callsign}, {text}")

    def _award(self, key: str, callsign: str = "", note: str = "") -> None:
        delta = self.scoring[key]
        if delta < 0:
            delta = round(delta * self.rules["penalty_factor"])
        self.score += delta
        if key in self.stats:
            self.stats[key] += 1
        if delta < 0 and note:
            self._system(f"{note} ({delta})", "penalty", callsign)

    def _handled(self, plane: Aircraft, kind: str) -> None:
        self.stats[kind] += 1
        self._award("handled", plane.callsign)
        if plane.emergency:
            self.stats["emergencies_handled"] += 1
            self.score += self.scoring["emergency_bonus"]

    # ------------------------------------------------------------------ main loop
    def tick(self, seconds: int = 1) -> None:
        if self.paused or self.finished:
            return
        for _ in range(seconds * self.speed_multiplier):
            self.elapsed_seconds += self.STEP_SECONDS
            if self.real_layout:
                self._ground_step()
            for plane in list(self.aircraft):
                self._move(plane)
            self._process_readbacks()
            self._coordinate()
            self._pilot_initiative()
            if self.elapsed_seconds % 2 == 0:
                self._monitor_conflicts()
            self._environment()
            if self.pending_configuration is not None:
                self._apply_pending_runways()          # applies as soon as no affected runway is busy
            self._review_runway_demand()
            self._generate_traffic()
            self._free_stands_for_waiting_arrivals()
            self._cleanup()
            if self.config.duration_min and self.elapsed_seconds >= self.config.duration_min * 60:
                self.finished = True
                self._system("Session time complete. Open the debrief to review your shift.", "system")
                break

    def _profile_for(self, plane: Aircraft) -> dict:
        """Aircraft descend faster in the upper airspace than the low-level planning figure."""
        profile = super()._profile_for(plane)
        if plane.altitude > 12000:
            profile = {**profile, "descent_ft_min": profile["descent_ft_min"] * 1.5}
        return profile

    def _move(self, plane: Aircraft) -> None:
        if plane.movement_domain == "SURFACE":
            if plane.phase == "TAKEOFF ROLL":
                self._takeoff_roll(plane)
            elif self.real_layout:
                pass                    # moved along its taxi route by _ground_step
            elif plane.phase == "ROLLOUT":
                self._rollout(plane)
            elif plane.phase == "TAXIING":
                completed = self._navigate(plane)
                plane.heading = plane.assigned_heading
                self._integrate(plane)
                if completed:
                    self._taxi_complete(plane)
            self._record_history(plane)
            return
        if plane.approach_runway:
            self._fly_approach(plane)
        if plane.movement_domain != "AIR":
            self._record_history(plane)
            return
        self._navigate(plane)
        self._integrate(plane)
        if plane.phase == "DEPARTURE" and self._holds_runway(plane):
            along, _ = self.final_geometry(plane.surface_runway, plane.x, plane.y)
            if plane.altitude >= 300 or -along > self.runway_length_nm(plane.surface_runway):
                self._release_runway(plane)
        self._record_history(plane)

    # ------------------------------------------------------------------ approach and runway flying
    def _fly_approach(self, plane: Aircraft) -> None:
        runway = plane.approach_runway
        course = self.runway_headings[runway]
        along, offset = self.final_geometry(runway, plane.x, plane.y)
        glide = max(0.0, along * GLIDE_FT_PER_NM)
        variant = self.aircraft_variants.get(plane.aircraft_variant_id, {})
        approach_speed = variant.get("approach_speed_kt", 140)
        track = self.ils_tracks.get(plane.callsign)
        if track is not None and track.mode == "auto":
            # ILS auto-follow: capture and following by atc/ils.py rules instead of the gameplay capture.
            if not self._fly_ils(plane, track):
                return
            if plane.altitude <= ils_config().decision_height_ft:
                # Below minimums auto-follow gives no more guidance: the approach is completed as every
                # established approach is (no flare, touchdown or rollout automation is added here).
                plane.assigned_heading = (course - max(-30.0, min(30.0, offset * 25.0))) % 360
        elif not plane.established:
            if (2.5 <= along <= 24 and abs(offset) <= 1.0 and angle_difference(plane.heading, course) <= 60
                    and plane.altitude <= glide + 2500):
                plane.established = True
                plane.phase = "APPROACH"
                plane.navigation_mode = "VECTOR"
                self._pilot(plane, f"{self._established_text(runway)}.", "radio")
            return
        else:
            plane.assigned_heading = (course - max(-30.0, min(30.0, offset * 25.0))) % 360
            if plane.altitude > glide:
                plane.assigned_altitude = int(glide)
        if along < 3:
            plane.assigned_speed = approach_speed
        elif along < 7:
            plane.assigned_speed = min(plane.assigned_speed or plane.speed, approach_speed + 20)
        elif along < 12:
            plane.assigned_speed = min(plane.assigned_speed or plane.speed, 190)
        if self.position != "tower":
            if along <= 0.1:
                self._remove(plane)
            return
        if plane.control != "OWNED":
            return
        if along <= 0.45:
            intruder = None
            if self.real_layout:
                blocked = self._runway_user(self.runway_id(runway), plane.callsign) is not None
                intruder = None if blocked else self.runway_intruder(runway, plane)
                blocked = blocked or intruder is not None
            else:
                blocked = self.runway_occupied_by not in (None, plane.callsign)
            if not plane.landing_cleared or blocked:
                reason = (f"{intruder[0]} too close to the runway" if intruder else
                          "runway occupied" if blocked else "no landing clearance")
                self._go_around(plane, reason, penalise=True)
                return
        if along <= 0.06 and self.real_layout:
            if not self._touchdown(plane, runway, along):
                self._go_around(plane, "no usable runway exit", penalise=False)
            return
        if along <= 0.06:
            threshold = self.world.threshold(runway)
            plane.x, plane.y, plane.altitude = threshold.x, threshold.y, 0
            plane.heading = plane.assigned_heading = course
            plane.movement_domain, plane.phase = "SURFACE", "ROLLOUT"
            plane.navigation_mode, plane.flight_plan, plane.route_index = "VECTOR", [], 0
            plane.landing_cleared = False
            plane.surface_runway, plane.approach_runway, plane.established = runway, "", False
            plane.assigned_altitude = 0
            self.runway_occupied_by = plane.callsign

    def _go_around(self, plane: Aircraft, reason: str, *, penalise: bool) -> None:
        course = self.runway_headings[plane.approach_runway or plane.surface_runway]
        plane.approach_runway, plane.established, plane.landing_cleared = "", False, False
        plane.phase, plane.request = "GO AROUND", ""
        plane.assigned_heading, plane.assigned_altitude, plane.assigned_speed = course, 3000, 200
        plane.navigation_mode = "VECTOR"
        self._pilot(plane, f"going around, {reason}.", "go_around")
        if penalise:
            self._award("go_around", plane.callsign, f"{plane.callsign} went around: {reason}")
        else:
            self.stats["go_around"] += 1

    def _rollout(self, plane: Aircraft) -> None:
        runway = plane.surface_runway
        plane.speed = max(60.0, plane.speed - 3.0)
        ux, uy = unit(self.runway_headings[runway])
        plane.x += ux * plane.speed / 3600.0
        plane.y += uy * plane.speed / 3600.0
        along, _ = self.world.final_geometry(runway, plane.x, plane.y)
        if -along >= self.world.runway_length_nm * 0.675:
            exit_point = self.navigation_points[f"EXIT_{runway}"]
            plane.x, plane.y, plane.speed, plane.assigned_speed = exit_point.x, exit_point.y, 0, 0
            plane.phase, plane.request, plane.request_since = "VACATED", "TAXI_IN", self.elapsed_seconds
            self._release_runway()
            self._handled(plane, "landings")
            self._pilot(plane, f"runway {runway} vacated, request taxi to stand.", "request", action=True)

    def _takeoff_roll(self, plane: Aircraft) -> None:
        variant = self.aircraft_variants.get(plane.aircraft_variant_id, {})
        plane.speed += 3.0 if plane.wake in ("H", "J") else 4.0
        ux, uy = unit(self.runway_headings[plane.surface_runway])
        plane.x += ux * plane.speed / 3600.0
        plane.y += uy * plane.speed / 3600.0
        if plane.speed >= variant.get("approach_speed_kt", 140) + 15:
            plane.movement_domain, plane.phase, plane.arrival = "AIR", "DEPARTURE", False
            plane.assigned_altitude, plane.assigned_speed = 5000, 220
            plane.assigned_heading = self.runway_headings[plane.surface_runway]

    # ------------------------------------------------------------------ real layout: landing and exits
    def _footprint(self, plane: Aircraft):
        """Separation footprint from the aircraft profile (explicit dataset-maximum fallback)."""
        return separation_rules().footprint(self.aircraft_variants.get(plane.aircraft_variant_id))

    def _wingspan(self, plane: Aircraft) -> float:
        return float(self.aircraft_variants.get(plane.aircraft_variant_id, {}).get("wingspan_m", 80.0))

    def _category(self, plane: Aircraft) -> str:
        return self.aircraft_variants.get(plane.aircraft_variant_id, {}).get("category", "")

    def _ordered_exits(self, end: str, touchdown_m: float, speed_kt: float) -> list:
        """Exits for a landing on `end`: those the aircraft reaches at the nominal rollout deceleration
        first (nearest first), then nearer ones from the farthest back (harder braking)."""
        perf = self.ground.perf
        decel = perf.rollout_decel_kt_s * KT_MS
        v0, ve = speed_kt * KT_MS, perf.speed_kt["runway_exit"] * KT_MS
        need = touchdown_m + max(0.0, v0 * v0 - ve * ve) / (2 * decel)
        exits = [access for access in self.surface.exits(end) if access.along_m[end] > touchdown_m + 50]
        far = [access for access in exits if access.along_m[end] >= need]
        near = [access for access in exits if access.along_m[end] < need][::-1]
        return far + near

    def _exit_available(self, end: str) -> bool:
        """At least one exit of this landing direction leads off the runway past its holding point."""
        if end not in self._exit_cache:
            self._exit_cache[end] = any(self.router.vacate_route(access.node, end) is not None
                                        for access in self.surface.exits(end))
        return self._exit_cache[end]

    def _exit_plan(self, plane: Aircraft, end: str, touchdown_m: float):
        """Route off the runway: to the nearest compatible free stand (proposed, not yet assigned) through
        the first suitable exit, or, when no compatible stand can be reached, just past the vacating
        holding point. Incompatible stands are never proposed."""
        compatible, _ = self.ground.stand_options(self._wingspan(plane), exclude=plane.callsign)
        exits = self._ordered_exits(end, touchdown_m, plane.speed)
        # Prefer an exit whose way off the runway is not blocked by other traffic, so the arrival can
        # always clear the runway; if every exit is blocked, the first usable one is taken and ATC must act.
        first = None
        if compatible:
            for access in exits:
                routes = self.router.stand_routes(access.node, end, stands=compatible, nearest=1)
                if routes:
                    route = min(routes.values(), key=lambda item: (round(item.length_nm, 9), item.stand))
                    if not self._exit_blocked(plane, route, end):
                        return route
                    first = first or route
        if first is not None:
            return first
        for access in exits:
            route = self.router.vacate_route(access.node, end)
            if route is not None:
                if not self._exit_blocked(plane, route, end):
                    return route
                first = first or route
        return first

    def _exit_blocked(self, plane: Aircraft, route, end: str) -> bool:
        """The way off the runway (to where an arrival waits for its stand) passes within the required
        separation of an aircraft standing or taxiing there now (60 m or more for the two footprints)."""
        info = self.ground._build(route, end)
        if info.vacate_s is None:
            return False
        perf, rules, ground = self.ground.perf, self.ground.separation, self.ground
        upto = min(info.path.length, info.vacate_s + perf.vacate_stop_m / NM_M)
        mine = self._footprint(plane)
        others = []
        for other in self.aircraft:
            if other is plane or other.movement_domain != "SURFACE" or other.phase in ("PARKED", "AT GATE"):
                continue
            if ground._at_stand(other, ground.states.get(other.callsign)):
                continue
            others.append((ground.pose_of(other), self._footprint(other)))
        s = info.prefix
        while s <= upto + 1e-12 and others:
            pose = ground._pose_on(info, s, mine, self.runway_headings[end])
            for other_pose, other_fp in others:
                reach = rules.reach_nm(mine, other_fp)
                if abs(other_pose.x - pose.x) > reach or abs(other_pose.y - pose.y) > reach:
                    continue
                if rules.margin_m(pose, mine, other_pose, other_fp) < 0:
                    return True
            s += 10.0 / NM_M
        return False

    def _touchdown(self, plane: Aircraft, runway: str, along: float) -> bool:
        runway_id = self.runway_id(runway)
        if self.ground.occupant(runway_id) not in (None, plane.callsign):
            return False
        touchdown_nm = max(0.0, -along)
        route = self._exit_plan(plane, runway, touchdown_nm * NM_M)
        if route is None:
            return False
        course = self.runway_headings[runway]
        self.ground.assign(plane.callsign, route, progress=touchdown_nm, rollout_end=runway, clearance="")
        state = self.ground.states[plane.callsign]
        state.stand, state.stand_assigned = route.stand, False
        plane.x, plane.y = self.ground.position(plane.callsign)
        plane.altitude, plane.heading, plane.assigned_heading = 0, course, course
        plane.movement_domain, plane.phase = "SURFACE", "ROLLOUT"
        plane.navigation_mode, plane.flight_plan, plane.route_index = "VECTOR", [], 0
        plane.landing_cleared = False
        plane.surface_runway, plane.approach_runway, plane.established = runway, "", False
        plane.assigned_altitude = 0
        self.ground.occupy(runway_id, plane.callsign)
        self._sync_occupancy()
        return True

    def _taxi_cap(self, plane: Aircraft, kind: str) -> float:
        return self.ground.perf.base_speed(kind, self._category(plane))

    def _ground_step(self) -> None:
        for kind, callsign, value in self.ground.step(self.aircraft, self._taxi_cap):
            if kind in ("gridlock", "head_on"):
                self._ground_alert(kind, callsign.split("|"), value)
                continue
            plane = self.get(callsign)
            if plane is None:
                continue
            if kind == "vacated":
                self._apply_pending_runways()
                if plane.phase == "ROLLOUT":
                    state = self.ground.states[callsign]
                    plane.phase = "TAXIING" if state.stand_assigned else "VACATED"
                    plane.request, plane.request_since = "TAXI_IN", self.elapsed_seconds
                    self._handled(plane, "landings")
                    self._pilot(plane, f"runway {self.runway_name(value)} vacated, request taxi to stand.", "request",
                                action=True)
                    if state.route.purpose == "vacate":
                        self._system(f"{callsign}: no compatible free stand could be reached from its exit; "
                                     "it waits clear of the runway.", "system", callsign)
            elif kind == "enter_runway":
                self._sync_occupancy()
            elif kind == "path_end":
                state = self.ground.states.get(callsign)
                if value == "departure" and state and state.clearance == "takeoff":
                    self._begin_takeoff_roll(plane)
            elif kind == "stopped":
                self._ground_stopped(plane, value)
            elif kind == "rerouted":
                self._taxi_cache = {}
                self._system(value, "system", callsign)
        self._sync_occupancy()

    def _ground_alert(self, kind: str, members: list[str], where: str) -> None:
        """No automatic recovery exists: the aircraft stay stopped and ATC is asked to intervene."""
        names = " and ".join(members)
        if kind == "head_on":
            text = (f"{names} are taxiing towards each other ({where}) and cannot pass; no alternative route was "
                    "found. Hold or re-route one of them.")
        else:
            text = (f"Ground gridlock: {names} are waiting for each other ({where}); no safe automatic re-route "
                    "exists. ATC intervention needed: re-route one of them.")
        self._system(text, "conflict", members[0])

    def _ground_stopped(self, plane: Aircraft, reason: str) -> None:
        state = self.ground.states[plane.callsign]
        if reason == "holding_point":
            plane.phase, plane.request_since = "HOLD SHORT", self.elapsed_seconds
            plane.request = "TAKEOFF"
            self._pilot(plane, f"holding short runway {plane.surface_runway}, ready for departure.", "request", action=True)
        elif reason == "end" and state.route.purpose == "departure":
            plane.phase = "LINED UP"
        elif reason == "stand":
            plane.phase, plane.request, plane.request_since = "AT GATE", "", self.elapsed_seconds
        elif reason.startswith("crossing:"):
            runway = reason.split(":", 1)[1]
            plane.request, plane.request_since = "CROSS", self.elapsed_seconds
            self._pilot(plane, f"holding short runway {self.runway_name(runway)}, request crossing.", "request",
                        action=True)
        elif reason.startswith(("traffic:", "intersection:")):
            other = reason.split(":", 1)[1]
            where = "at the intersection " if reason.startswith("intersection:") else ""
            self._system(f"{plane.callsign} holding position {where}for traffic {other}.", "system", plane.callsign)
        elif reason.startswith("reservation:"):
            what = self.ground.reservation_text(plane.callsign) or f"traffic {reason.split(':', 1)[1]}"
            self._system(f"{plane.callsign} holding position: {what}.", "system", plane.callsign)
        elif reason.startswith("runway_occupied:"):
            runway = reason.split(":", 1)[1]
            self._system(f"{plane.callsign} holding short: runway {self.runway_name(runway)} is occupied by "
                         f"{self.ground.occupant(runway)}.", "system", plane.callsign)

    def _begin_takeoff_roll(self, plane: Aircraft) -> None:
        runway = plane.surface_runway
        course = self.runway_headings[runway]
        plane.phase, plane.request = "TAKEOFF ROLL", ""
        plane.heading = plane.assigned_heading = course
        plane.navigation_mode, plane.flight_plan, plane.route_index = "VECTOR", [], 0
        if self.ground.occupant(self.runway_id(runway)) != plane.callsign:
            self.ground.occupy(self.runway_id(runway), plane.callsign)
        self.ground.forget(plane.callsign)
        self._sync_occupancy()

    def _holds_runway(self, plane: Aircraft) -> bool:
        if self.real_layout:
            return self.ground.occupant(self.runway_id(plane.surface_runway)) == plane.callsign
        return self.runway_occupied_by == plane.callsign

    def _taxi_complete(self, plane: Aircraft) -> None:
        plane.speed, plane.assigned_speed = 0, 0
        plane.phase = plane.surface_destination_phase
        plane.request_since = self.elapsed_seconds
        if plane.phase == "HOLD SHORT":
            plane.request = "TAKEOFF"
            self._pilot(plane, f"holding short runway {plane.surface_runway}, ready for departure.", "request", action=True)

    def _release_runway(self, plane: Aircraft | None = None) -> None:
        if self.real_layout:
            if plane is not None:
                self.ground.release_all(plane.callsign)
        else:
            self.runway_occupied_by = None
        self._apply_pending_runways()

    def _on_short_final(self, runway: str, within_nm: float) -> Aircraft | None:
        ends = self.surface.runway_of_end(runway).designators if self.real_runways else (runway,)
        for plane in self.aircraft:
            if plane.movement_domain == "AIR" and plane.established and plane.approach_runway in ends:
                along, _ = self.final_geometry(plane.approach_runway, plane.x, plane.y)
                if along <= within_nm:
                    return plane
        return None

    # ------------------------------------------------------------------ coordination: offers and transfers
    def _distance(self, plane: Aircraft) -> float:
        return math.hypot(plane.x, plane.y)

    @staticmethod
    def _outbound(plane: Aircraft) -> bool:
        vx, vy = plane.velocity()
        return plane.x * vx + plane.y * vy > 0

    def _coordinate(self) -> None:
        radius = self.area_radius
        for plane in list(self.aircraft):
            distance = self._distance(plane)
            if plane.control == "PENDING":
                if self.rules["auto_accept_handoff"]:
                    if self.elapsed_seconds - plane.entered_at >= 4:
                        self._accept(plane)
                    continue
                inside = (distance >= TMA_RADIUS_NM + 14 if self.position == "enroute" and plane.flow == "DEP"
                          else distance <= radius - 3)
                if inside:
                    self._accept(plane)
                    self._award("late_acceptance", plane.callsign,
                                f"{plane.callsign} entered your airspace before you accepted the handoff")
                continue
            if plane.control != "OWNED" or plane.movement_domain != "AIR":
                continue
            if self.position == "tower":
                if plane.phase == "DEPARTURE" and plane.altitude >= 2500:
                    self._transfer(plane, self.hub["departure_name"], kind="departures")
                elif plane.phase == "GO AROUND" and plane.altitude >= 2000:
                    self._transfer(plane, self.hub["approach_name"], kind=None)
                continue
            if self.position == "approach":
                if plane.flow == "ARR":
                    if plane.established:
                        along, _ = self.final_geometry(plane.approach_runway, plane.x, plane.y)
                        if along <= 8:
                            self._check_spacing(plane, along)
                            self._transfer(plane, self.hub["tower_name"], kind="handoffs")
                    continue
                if distance >= radius + 4:
                    self._transfer(plane, plane.unit_to, kind="handoffs", missed=not self.rules["auto_transfer"])
                elif self.rules["auto_transfer"] and distance >= radius - 2:
                    self._transfer(plane, plane.unit_to, kind="handoffs")
                continue
            # en-route
            if plane.flow == "ARR":
                if distance <= TMA_RADIUS_NM - 4:
                    self._transfer(plane, plane.unit_to, kind="handoffs", missed=not self.rules["auto_transfer"])
                elif self.rules["auto_transfer"] and distance <= TMA_RADIUS_NM + 2:
                    self._transfer(plane, plane.unit_to, kind="handoffs")
            elif not self._outbound(plane):
                continue        # still flying into the area from its entry point
            elif distance >= radius + 4:
                self._transfer(plane, plane.unit_to, kind="handoffs", missed=not self.rules["auto_transfer"])
            elif self.rules["auto_transfer"] and distance >= radius - 8:
                self._transfer(plane, plane.unit_to, kind="handoffs")

    def _accept(self, plane: Aircraft) -> None:
        plane.control = "OWNED"
        level = self.altitude_phrase(int(round(plane.altitude / 100.0) * 100))
        if plane.flow == "DEP" and self.position == "enroute":
            text = (f"{self.station_name}, passing {level} climbing {self.altitude_phrase(plane.assigned_altitude)}, "
                    f"request {self.altitude_phrase(plane.cruise_altitude)}.")
            plane.request, plane.request_since = f"ALT:{plane.cruise_altitude}", self.elapsed_seconds + 6
            self._pilot(plane, text, "initial_contact", action=True, delay=3 + len(plane.callsign) % 3)
            return
        if abs(plane.assigned_altitude - plane.altitude) > 300:
            verb = "descending" if plane.assigned_altitude < plane.altitude else "climbing"
            state = f"passing {level} {verb} {self.altitude_phrase(plane.assigned_altitude)}"
        else:
            state = f"maintaining {level}"
        self._pilot(plane, f"{self.station_name}, {state}.", "initial_contact", delay=3 + len(plane.callsign) % 3)

    def _exit_quality(self, plane: Aircraft) -> str:
        """Return a problem description if the aircraft is being handed over in the wrong state."""
        if self.position == "approach" and plane.flow == "DEP":
            gate = self.navigation_points.get(plane.exit_fix)
            if gate and angle_difference(bearing_to(0, 0, plane.x, plane.y), bearing_to(0, 0, gate.x, gate.y)) > 25:
                return f"left the terminal area away from exit gate {plane.exit_fix}"
            if plane.altitude < plane.exit_altitude - 1000:
                return f"left the terminal area below {plane.exit_altitude:,} ft"
        if self.position == "enroute":
            if plane.flow == "ARR":
                if plane.altitude > plane.exit_altitude + 2000:
                    return "reached the terminal boundary too high"
            elif plane.exit_fix.startswith("X") and plane.exit_fix[1:].isdigit():
                ux, uy = unit(float(plane.exit_fix[1:]))
                radius = self.world.enroute_radius_nm
                if math.hypot(plane.x - ux * radius, plane.y - uy * radius) > 30:
                    return f"left the area away from its exit point {plane.exit_fix}"
        return ""

    def _transfer(self, plane: Aircraft, unit_name: str, *, kind: str | None, missed: bool = False,
                  manual: bool = False) -> None:
        plane.control, plane.request, plane.pending_error = "RELEASED", "", ""
        plane.unit_to = unit_name or plane.unit_to
        if missed:
            self._award("missed_handoff", plane.callsign, f"{plane.callsign} left your airspace without a handoff")
        problem = self._exit_quality(plane)
        if problem:
            self._award("wrong_exit", plane.callsign, f"{plane.callsign} {problem}")
        if kind:
            self._handled(plane, kind)
        if not manual:
            self._atc(plane, f"contact {plane.unit_to}.")
            self._pilot(plane, f"contact {plane.unit_to}, good day.", "readback", delay=2)
        # Give released aircraft a sensible onward profile so the picture stays coherent.
        if self.position == "tower" and plane.phase == "DEPARTURE":
            plane.assigned_heading = float(plane.exit_fix or plane.assigned_heading)
            plane.assigned_altitude, plane.assigned_speed = 10000, 250
        elif self.position == "approach" and plane.flow == "DEP":
            plane.assigned_altitude = max(plane.assigned_altitude, min(plane.cruise_altitude or 15000, 15000))
            self._resume_plan(plane)
        elif self.position == "enroute" and plane.flow == "ARR":
            plane.assigned_altitude = min(plane.assigned_altitude, 10000)
            self._resume_plan(plane)

    def _check_spacing(self, plane: Aircraft, along: float) -> None:
        ahead = None
        for other in self.aircraft:
            if other is plane or other.approach_runway != plane.approach_runway or not other.established:
                continue
            other_along, _ = self.final_geometry(other.approach_runway, other.x, other.y)
            if other_along < along and (ahead is None or other_along > ahead[1]):
                ahead = (other, other_along)
        if ahead is None:
            return
        required = self.rules["horizontal_separation_nm"]
        if self.rules["wake_rules"]:
            required = max(required, _SPACING_NM.get(ahead[0].wake, _SPACING_NM["M"]).get(plane.wake, 3.0))
        gap = along - ahead[1]
        if gap < required - 0.2:
            self._award("spacing", plane.callsign,
                        f"{plane.callsign} handed to Tower {gap:.1f} NM behind {ahead[0].callsign} (needs {required:.1f} NM)")

    # ------------------------------------------------------------------ pilot-initiated calls
    def _pilot_initiative(self) -> None:
        now = self.elapsed_seconds
        for plane in self.aircraft:
            if plane.control != "OWNED":
                continue
            if plane.pending_error and now - plane.request_since >= 90:
                self._award("readback_missed", plane.callsign,
                            f"{plane.callsign} flew an incorrect readback that was not corrected")
                plane.pending_error = ""
            if plane.request and plane.request != "LANDING" and now - plane.request_since >= 150:
                plane.request_since = now
                self._award("request_ignored", plane.callsign, f"{plane.callsign} is still waiting for a reply")
                self._pilot(plane, f"{self.station_name}, still waiting, {self._request_phrase(plane)}.", "request", action=True)
            if plane.request or not self.rules["pilot_requests"] or plane.movement_domain != "AIR" or now % 5:
                continue
            distance = self._distance(plane)
            if self.position == "approach":
                if (plane.flow == "DEP" and plane.altitude < plane.exit_altitude - 500
                        and abs(plane.altitude - plane.assigned_altitude) < 100 and now - plane.entered_at > 60):
                    self._request(plane, "CLIMB", "request higher.")
                elif (plane.flow == "ARR" and not plane.approach_runway and distance < 14
                      and now - plane.entered_at > 60 and plane.phase == "ARRIVAL"):
                    self._request(plane, "VECTORS", "request approach clearance.")
            elif self.position == "enroute" and plane.flow == "ARR":
                to_boundary = distance - TMA_RADIUS_NM
                rate = self._profile_for(plane)["descent_ft_min"]
                needed = max(0.0, plane.altitude - plane.exit_altitude) / rate * plane.speed / 60.0 + 15
                if plane.assigned_altitude > plane.exit_altitude + 2000 and 0 < to_boundary <= needed:
                    self._request(plane, f"ALT:{plane.exit_altitude}", "request descent.")
        if (self.position == "enroute" and self.rules["pilot_requests"] and now % 30 == 0
                and self.rules["requests_per_hour"] > 0):
            rng = random.Random(f"{self.seed}:request:{now}")
            if rng.random() < self.rules["requests_per_hour"] / 120.0:
                candidates = [plane for plane in self.aircraft
                              if plane.control == "OWNED" and plane.flow == "OVF" and not plane.request
                              and abs(plane.altitude - plane.assigned_altitude) < 200
                              and self._distance(plane) < self.area_radius - 40]
                if candidates:
                    plane = rng.choice(candidates)
                    ceiling = self.aircraft_variants[plane.aircraft_variant_id]["service_ceiling_ft"]
                    target = plane.assigned_altitude + (2000 if plane.assigned_altitude + 2000 <= ceiling else -2000)
                    reason = rng.choice(("for a smoother ride", "due to turbulence", "for fuel"))
                    self._request(plane, f"ALT:{target}", f"request {self.altitude_phrase(target)} {reason}.")

    def _request(self, plane: Aircraft, code: str, text: str) -> None:
        plane.request, plane.request_since = code, self.elapsed_seconds
        self._pilot(plane, text, "request", action=True)

    def _request_phrase(self, plane: Aircraft) -> str:
        if plane.request.startswith("ALT:"):
            return f"request {self.altitude_phrase(int(plane.request[4:]))}"
        return REQUEST_TEXT.get(plane.request, "request").lower()

    def request_text(self, plane: Aircraft) -> str:
        if plane.request.startswith("ALT:"):
            return f"Requests {self.altitude_phrase(int(plane.request[4:]))}"
        return REQUEST_TEXT.get(plane.request, "")

    # ------------------------------------------------------------------ environment events
    def _environment(self) -> None:
        now = self.elapsed_seconds
        if now == self.weather_shift_at:
            preset = "fair_b" if self.weather_preset_id == "fair_a" else "fair_a"
            self.set_weather(preset)
            if self.real_runways:
                target = self.configuration_text(self.pending_configuration or self._roles)
                self._system(f"Wind shift to {self.weather['wind']}. Runway configuration: {target}.", "system")
            else:
                target = (self.pending_runways or self.active_runways)[0]
                self._system(f"Wind shift to {self.weather['wind']}. Runway {target} becomes the runway in use.",
                             "system")
        if self.emergency_at >= 0 and now >= self.emergency_at:
            rng = random.Random(f"{self.seed}:emergency:{now}")
            self.emergency_at = now + int(300 + rng.expovariate(self.rules["emergencies_per_hour"] / 3600.0))
            candidates = [plane for plane in self.aircraft
                          if plane.control == "OWNED" and plane.movement_domain == "AIR" and not plane.emergency
                          and plane.phase not in ("GO AROUND", "FINAL")]
            if not candidates or any(plane.emergency for plane in self.aircraft):
                return
            plane = rng.choice(candidates)
            kind, call, problem = rng.choice((("MAYDAY", "MAYDAY MAYDAY MAYDAY", "engine failure"),
                                              ("PAN", "PAN PAN, PAN PAN, PAN PAN", "medical emergency on board"),
                                              ("PAN", "PAN PAN, PAN PAN, PAN PAN", "low fuel")))
            plane.emergency = kind
            if self.position == "enroute":
                target = max(10000, min(plane.assigned_altitude, 20000))
                plane.request, plane.request_since = f"ALT:{target}", now
                want = f"request immediate descent {self.altitude_phrase(target)}"
            elif plane.flow == "DEP":
                want = "request priority handling"
            else:
                want = "request priority for landing"
            text = f"{call}, {plane.spoken_callsign}, {problem}, {want}."
            self.log("PILOT", plane.callsign, text, "emergency", True)
            self.emit("emergency", text, plane.callsign, speak=True, action=True)

    def _monitor_conflicts(self) -> None:
        now = self.elapsed_seconds
        for conflict in self.conflicts():
            key = "|".join(sorted((conflict.first, conflict.second)))
            actual = conflict.minutes <= 0
            state = self._conflict_state.get(key)
            if state is None:
                self._conflict_state[key] = ["LOSS" if actual else "WARNING", now]
                if actual:
                    self._award("separation_lost", "", f"Separation lost between {conflict.first} and {conflict.second}")
                    self.emit("loss", f"Separation lost: {conflict.first} and {conflict.second}", conflict.first)
                else:
                    self._award("conflict_warning")
                    self.emit("conflict", f"Conflict alert: {conflict.first} and {conflict.second} "
                                          f"in {conflict.minutes:.1f} minutes", conflict.first)
            else:
                if actual and state[0] != "LOSS":
                    state[0] = "LOSS"
                    self._award("separation_lost", "", f"Separation lost between {conflict.first} and {conflict.second}")
                    self.emit("loss", f"Separation lost: {conflict.first} and {conflict.second}", conflict.first)
                state[1] = now
        for key in [key for key, state in self._conflict_state.items() if now - state[1] > 120]:
            del self._conflict_state[key]

    def conflicts(self) -> list[Conflict]:
        """Predicted and current conflicts among traffic that concerns this position."""
        planes = [plane for plane in self.separation_traffic()
                  if plane.movement_domain == "AIR" and plane.altitude >= 700]
        found: list[Conflict] = []
        horizontal_limit = self.settings["horizontal_separation_nm"]
        vertical_limit = self.settings["vertical_separation_ft"]
        for index, first in enumerate(planes):
            first_velocity = first.velocity()
            for second in planes[index + 1:]:
                if first.control != "OWNED" and second.control != "OWNED":
                    continue
                if abs(first.x - second.x) > 80 or abs(first.y - second.y) > 80:
                    continue
                in_trail = (first.established and second.established
                            and first.approach_runway == second.approach_runway)
                if in_trail or "GO AROUND" in (first.phase, second.phase):
                    horizontal = math.hypot(first.x - second.x, first.y - second.y)
                    vertical = int(abs(first.altitude - second.altitude))
                    if horizontal < horizontal_limit * (0.8 if in_trail else 1.0) and vertical < vertical_limit:
                        found.append(Conflict(first.callsign, second.callsign, horizontal, vertical, 0.0, "LOSS"))
                    continue
                conflict = self._predict_pair(first, second, first_velocity, second.velocity())
                if conflict:
                    found.append(conflict)
        return found

    # ------------------------------------------------------------------ traffic generation
    def _spawn_rng(self) -> random.Random:
        self.supplemental_index += 1
        return random.Random(f"{self.seed}:{self.position}:{self.config.airport}:{self.supplemental_index}")

    def _generate_traffic(self) -> None:
        if self.elapsed_seconds < self.next_supplemental_seconds:
            return
        rate = self.rules["flights_per_hour"] * self.rules["traffic_rate"] * self.weather_capacity_factor
        active = sum(1 for plane in self.aircraft if plane.control != "RELEASED")
        if active >= self.mode_config["traffic_maximum"]:
            self.next_supplemental_seconds = self.elapsed_seconds + 30
            return
        plane = self.spawn()
        jitter = random.Random(f"{self.seed}:gap:{self.supplemental_index}").uniform(0.6, 1.4)
        gap = 3600.0 / max(1.0, rate) * jitter
        if active < self.rules["traffic_target"] * 0.5:
            gap *= 0.6      # refill quickly after a quiet spell
        elif active >= self.rules["traffic_target"]:
            gap *= 1.6      # above the density target: thin the flow
        self.next_supplemental_seconds = self.elapsed_seconds + int(max(15, gap if plane else 20))

    def _kind_weights(self) -> dict[str, float]:
        if self.position == "enroute":
            weights = {"overflight": 0.45, "arrival": 0.3, "departure": 0.25}
        else:
            weights = {"arrival": 0.55, "departure": 0.45}
        # A flow backed by only a handful of routes is thinned so those few flights do not dominate.
        return {kind: weight * min(1.0, len(self.traffic.options(kind)) / 40.0)
                for kind, weight in weights.items() if self.traffic.options(kind)}

    def spawn(self, kind: str | None = None, prefill: float | None = None) -> Aircraft | None:
        """Create one flight for this position. `prefill` (0-1) places it part-way through the area."""
        rng = self._spawn_rng()
        weights = self._kind_weights()
        if not weights:
            raise RuntimeError(f"No eligible route data for {self.config.airport}.")
        automatic = kind is None
        if automatic:
            kind = rng.choices(list(weights), weights=list(weights.values()), k=1)[0]
        if self.position == "tower" and prefill is None and automatic:
            # One runway: keep arrivals apart and only add a departure when a stand is free.
            if kind == "arrival" and self.elapsed_seconds - self.last_arrival_spawn < self.rules["arrival_spacing_s"]:
                kind = "departure"
            if kind == "departure" and self._free_stand() is None and not self.parked_aircraft:
                kind = "arrival"
                if self.elapsed_seconds - self.last_arrival_spawn < self.rules["arrival_spacing_s"]:
                    return None
        if self.position == "approach" and kind == "departure" and prefill is None and automatic:
            if self.elapsed_seconds - self.last_departure_spawn < 80:
                kind = "arrival"
        if self.position == "tower" and kind == "departure" and self.parked_aircraft:
            plane = self._activate_parked(rng)
            if plane is not None:
                self.aircraft.append(plane)
                return plane
        choice = self.traffic.choose(rng, kind, self._runway_fit(kind))
        if choice is None:
            return None
        option, variant = choice
        builder = getattr(self, f"_spawn_{self.position}_{kind}")
        plane = builder(rng, option, variant, prefill)
        if plane is None:
            return None
        self.aircraft.append(plane)
        if plane.control == "PENDING":
            self._coordination(plane, f"{plane.unit_from} offers {plane.callsign}, {plane.aircraft_type}, "
                                      f"{plane.origin} to {plane.destination}.", "handoff_request", action=True)
        return plane

    # ------------------------------------------------------------------ initial parked traffic
    def _parked_settings(self) -> dict:
        return {"occupancy_min": 0.5, "occupancy_max": 0.8, **profiles().get("parked_traffic", {})}

    def parking_capacity(self) -> list[str]:
        """Stands the initial parked traffic may use: operational stands of the airport layout that accept the
        smallest wingspan among this airport's departure fleet, or whose size is unknown (no data to exclude
        them). Only Tower on the real layout has stands; nothing is invented elsewhere."""
        if self.ground is None:
            return []
        spans = [float(item["variant"].get("wingspan_m", 80.0)) for option in self.traffic.options("departure")
                 for item in self.traffic.fleet(option)]
        if not spans:
            return []
        smallest = min(spans)
        return sorted(stand.id for stand in self.surface.operational_stands()
                      if stand.size.accepts(smallest) != INCOMPATIBLE)

    def parked_occupancy(self) -> tuple[int, int]:
        """(stands of the parking capacity occupied by any aircraft, parking capacity)."""
        capacity = set(self.parking_capacity())
        return len(capacity & set(self.ground.stand_status())) if self.ground else 0, len(capacity)

    def _populate_parked_traffic(self) -> None:
        """Fill 50-80 % (random per session, `parked_traffic` profile) of the parking capacity with parked
        aircraft, counting stands already taken by the initial active traffic. Each aircraft gets a stand that
        fits its wingspan where the layout gives a size, and an airline, type and route from the departure
        traffic model (so it can later depart from a runway in use). Deterministic for a given seed."""
        self.parked_aircraft = []
        if self.ground is None:
            return
        self.ground.parked_stands = {}
        capacity = self.parking_capacity()
        if not capacity:
            return
        settings = self._parked_settings()
        low, high = float(settings["occupancy_min"]), float(settings["occupancy_max"])
        rng = random.Random(f"{self.seed}:parked:{self.config.airport}")
        target = int(round(len(capacity) * rng.uniform(low, high)))
        target = max(math.ceil(len(capacity) * low), min(math.floor(len(capacity) * high), target))
        taken = set(self.ground.stand_status())
        free = [stand for stand in capacity if stand not in taken]
        rng.shuffle(free)
        need = target - (len(capacity) - len(free))
        runway_fit = self._runway_fit("departure")
        # Large stands are scarce (SBGR has one stand for a 60 m wingspan): for every stand size, keep at least
        # `large_stand_reserve` of the stands that can take aircraft that big (and at least one) free, so arriving
        # aircraft of every size still find a stand.
        share = float(settings.get("large_stand_reserve", 0.2))
        sizes = {stand: self.surface.stands[stand].size.max_wingspan_m for stand in capacity}
        thresholds = sorted({size for size in sizes.values() if size is not None})
        total_ge = {limit: sum(1 for size in sizes.values() if size is not None and size >= limit) for limit in thresholds}
        free_ge = {limit: sum(1 for stand in free if sizes[stand] is not None and sizes[stand] >= limit)
                   for limit in thresholds}
        reserve = {limit: max(1, math.ceil(share * total_ge[limit])) for limit in thresholds}
        for stand_id in free:
            if len(self.parked_aircraft) >= need:
                break
            limit_s = sizes[stand_id]
            if limit_s is not None and any(free_ge[limit] - 1 < reserve[limit] for limit in thresholds if limit <= limit_s):
                continue
            size = self.surface.stands[stand_id].size

            def fits(variant, option, size=size):
                return (size.accepts(float(variant.get("wingspan_m", 80.0))) != INCOMPATIBLE
                        and (runway_fit is None or runway_fit(variant, option)))
            choice = self.traffic.choose(rng, "departure", fits)
            if choice is not None:
                self._park(rng, choice[0], choice[1], stand_id)
                for limit in thresholds:
                    if limit_s is not None and limit <= limit_s:
                        free_ge[limit] -= 1

    def _park(self, rng: random.Random, option, variant: dict, stand_id: str) -> Aircraft:
        """One parked aircraft at `stand_id`, built by the same identity code as every flight (callsign unique
        among active and parked aircraft). Its registration has its own series (SIMP0001...), so the flight
        counter that seeds the scheduled traffic is not advanced: scheduled traffic draws stay as they were."""
        node = self.surface.nodes[self.surface.stands[stand_id].node]
        runway = (self.departure_runways or self.active_runways)[0]
        plane = self._aircraft(rng, option, variant, x=node.x, y=node.y, heading=self._stand_heading(stand_id, runway),
                               speed=0, altitude=0, assigned_altitude=0, phase="PARKED", arrival=False, flow="DEP",
                               movement_domain="SURFACE", assigned_speed=0, request="",
                               exit_fix=str(round(option.bearing) % 360), unit_to=self.hub["departure_name"])
        plane.registration = f"SIMP{len(self.parked_aircraft) + 1:04d}"
        self.parked_aircraft.append(ParkedFlight(plane, stand_id, float(option.distance_nm)))
        self.ground.parked_stands[stand_id] = plane.callsign
        return plane

    def _free_stands_for_waiting_arrivals(self) -> None:
        """An arrival that has waited `stand_wait_s` after vacating with no free stand it can reach: the parked
        aircraft on a stand that fits it and that it can reach becomes a departure (requests taxi through the
        normal workflow), so the gate is freed when it pushes back. One such departure per waiting arrival."""
        if self.ground is None or not self.parked_aircraft or self.elapsed_seconds % 10:
            return
        wait = int(self._parked_settings().get("stand_wait_s", 30))
        releasing = {arrival: departure for arrival, departure in self._stand_release.items()
                     if (plane := self.get(departure)) is not None and plane.movement_domain == "SURFACE"
                     and plane.phase == "PARKED"}
        self._stand_release = releasing
        for plane in self.aircraft:
            if (plane.flow != "ARR" or plane.phase != "VACATED" or plane.request != "TAXI_IN"
                    or self.elapsed_seconds - plane.request_since < wait or plane.callsign in releasing):
                continue
            if self._taxi_options_real(plane):
                continue
            span = self._wingspan(plane)
            fitting = {flight.stand: flight for flight in self.parked_aircraft
                       if self.surface.stands[flight.stand].size.accepts(span) != INCOMPATIBLE}
            reachable = self._route_candidates(plane, sorted(fitting))
            nearest = sorted(reachable, key=lambda stand: (round(reachable[stand][0].length_nm, 9), stand))
            rng = random.Random(f"{self.seed}:release:{self.elapsed_seconds}:{plane.callsign}")
            departure = self._activate_parked(rng, [fitting[stand] for stand in nearest], shuffle=False)
            if departure is not None:
                self.aircraft.append(departure)
                self._stand_release[plane.callsign] = departure.callsign
                self._system(f"{plane.callsign} is waiting for a stand: {departure.callsign} at stand "
                             f"{self.stand_label(self.ground.states[departure.callsign].stand)} is ready to leave.",
                             "system", plane.callsign)

    def _activate_parked(self, rng: random.Random, flights: list | None = None,
                         shuffle: bool = True) -> Aircraft | None:
        """A Tower departure from the parked traffic: the parked aircraft itself (same instance, callsign,
        registration, type and stand) joins the ATC lifecycle and requests taxi. Only one that can use a
        departure runway in use, has a taxi route to it and stands clear of moving traffic; None when no parked
        aircraft can go. `flights` restricts and orders the candidates."""
        candidates = list(self.parked_aircraft if flights is None else flights)
        if shuffle:
            rng.shuffle(candidates)
        for flight in candidates[:12]:
            plane = flight.plane
            runways = self._compatible(plane.aircraft_variant_id, self.departure_runways, flight.distance_nm)
            load = {end: sum(1 for o in self.aircraft if o.flow == "DEP" and o.movement_domain == "SURFACE"
                             and o.surface_runway == end) for end in runways}
            runways.sort(key=lambda end: (load[end], self.departure_runways.index(end)))
            variant = self.aircraft_variants.get(plane.aircraft_variant_id, {})
            if not self._stand_clear_of_traffic(flight.stand, variant, plane.heading):
                continue
            runway = next((end for end in runways if self.router.to_departure(flight.stand, end) is not None), None)
            if runway is None:
                continue
            self.parked_aircraft.remove(flight)
            self.ground.parked_stands.pop(flight.stand, None)
            plane.surface_runway, plane.request = runway, "TAXI"
            plane.request_since = plane.entered_at = self.elapsed_seconds
            self.ground.states[plane.callsign] = GroundState(stand=flight.stand)
            self._pilot(plane, f"{self.station_name}, stand {self.stand_label(flight.stand)}, request taxi.", "request",
                        action=True, delay=2)
            return plane
        return None

    def _prefill(self) -> None:
        count = max(2, round(self.rules["traffic_target"] * 0.6))
        kinds = list(self._kind_weights())
        if not kinds:
            raise RuntimeError(f"No eligible route data for {self.config.airport}.")
        for index in range(count):
            self.spawn(kinds[index % len(kinds)], prefill=(index + 1) / (count + 1))

    def _callsign(self, rng: random.Random, operator: str) -> str:
        used = {plane.callsign for plane in self.aircraft}
        used |= {flight.plane.callsign for flight in getattr(self, "parked_aircraft", ())}
        for _ in range(50):
            number = rng.randint(100, 999) if rng.random() < 0.6 else rng.randint(1000, 8999)
            callsign = f"{operator}{number}"
            if callsign not in used:
                return callsign
        for offset in range(1000):                     # unique even when the random draws keep colliding
            callsign = f"{operator}{9000 + (self.supplemental_index + offset) % 1000}"
            if callsign not in used:
                return callsign
        return f"{operator}{self.supplemental_index}"

    def _aircraft(self, rng: random.Random, option, variant: dict, *, x: float, y: float, heading: float,
                  speed: float, altitude: float, assigned_altitude: int, phase: str, arrival: bool, flow: str,
                  **extra) -> Aircraft:
        airline = self.airlines[option.operator]
        plane = Aircraft(
            callsign=self._callsign(rng, option.operator), airline=airline["name"], aircraft_type=variant["icao_type"],
            origin=option.origin, destination=option.destination, x=x, y=y, heading=heading % 360, speed=speed,
            altitude=altitude, assigned_altitude=assigned_altitude, assigned_heading=heading % 360, phase=phase,
            arrival=arrival, route=f"{option.origin} · {option.destination}", airline_icao=option.operator,
            radiotelephony=airline["radiotelephony"], registration=f"SIM{self.supplemental_index:04d}",
            aircraft_variant_id=variant["id"], surface_runway=(self.departure_runways or self.active_runways)[0],
            flow=flow,
            wake=variant["wake"], entered_at=self.elapsed_seconds)
        for key, value in extra.items():
            setattr(plane, key, value)
        return plane

    # --- tower
    def _free_stand(self) -> str | None:
        if self.real_layout:
            compatible, unknown = self.ground.stand_options(0.0)
            return (compatible or unknown or [None])[0]
        for stand in self.world.stands:
            point = self.navigation_points[stand]
            if all(math.hypot(plane.x - point.x, plane.y - point.y) > 0.15 for plane in self.aircraft):
                return stand
        return None

    def _spawn_tower_arrival(self, rng, option, variant, prefill) -> Aircraft | None:
        distance = 9.5 if prefill is None else 4.0 + prefill * 6.0
        runway = None
        options = self._compatible(variant["id"], self.arrival_runways, option.distance_nm) if self.real_runways else self.arrival_runways
        for candidate in sorted(options, key=lambda end: (sum(1 for o in self.aircraft if o.approach_runway == end),
                                                          options.index(end))):
            if any(other.established and other.approach_runway == candidate
                   and abs(self.final_geometry(candidate, other.x, other.y)[0] - distance) < 4.0
                   for other in self.aircraft):
                continue
            if self.real_layout and not self._exit_available(candidate):
                continue
            runway = candidate
            break
        if runway is None:
            return None
        x, y = self.final_point(runway, distance)
        plane = self._aircraft(rng, option, variant, x=x, y=y, heading=self.runway_headings[runway], speed=180,
                               altitude=int(distance * GLIDE_FT_PER_NM), assigned_altitude=int(distance * GLIDE_FT_PER_NM),
                               phase="APPROACH", arrival=True, flow="ARR", approach_runway=runway, established=True,
                               assigned_speed=180, request="LANDING", request_since=self.elapsed_seconds,
                               unit_from=self.hub["approach_name"])
        self.last_arrival_spawn = self.elapsed_seconds
        self._pilot(plane, f"{self.station_name}, {self._established_text(runway)}, {distance:.0f} miles.",
                    "initial_contact", action=True, delay=0 if prefill is not None else 2)
        return plane

    def stand_label(self, stand_id: str) -> str:
        stand = self.surface.stands[stand_id]
        name = stand.ref or f"unnamed {stand.id.rsplit('-', 1)[-1][-6:]}"
        return f"{name} (gate {stand.gate})" if stand.gate else name

    def _parked_heading(self, stand_id: str) -> float | None:
        stand = self.surface.stands[stand_id]
        for edge_id in self.surface.adjacency.get(stand.node, ()):
            if self.surface.edges[edge_id].kind == "stand":
                return self.router.arrival_heading(edge_id, stand.node)
        return None

    def _stand_heading(self, stand_id: str, runway: str) -> float:
        heading = self._parked_heading(stand_id)
        return heading if heading is not None else (self.runway_headings[runway] + 270) % 360

    def _stand_clear_of_traffic(self, stand_id: str, variant: dict, heading: float) -> bool:
        """A new aircraft parked at `stand_id` would keep the ground separation minimum from every aircraft
        that is moving on the surface (taxiing, stopped on a taxiway, on a runway). Parked aircraft and aircraft
        still at their stand are not counted (the existing parked model). Without this check a departure could
        appear inside the envelope of an aircraft that had just left the neighbouring stand."""
        rules = self.ground.separation
        node = self.surface.nodes[self.surface.stands[stand_id].node]
        pose = self.ground._pose_straight(node.x, node.y, heading)
        mine = rules.footprint(variant)
        for other in self.aircraft:
            if other.movement_domain != "SURFACE" or other.phase in ("PARKED", "AT GATE"):
                continue
            state = self.ground.states.get(other.callsign)
            if self.ground._at_stand(other, state):
                continue
            theirs = self._footprint(other)
            reach = rules.reach_nm(mine, theirs)
            if abs(other.x - node.x) > reach or abs(other.y - node.y) > reach:
                continue
            if rules.margin_m(pose, mine, self.ground.pose_of(other), theirs) < 0:
                return False
        return True

    def _spawn_tower_departure_real(self, rng, option, variant, prefill) -> Aircraft | None:
        """Departure parked at a free stand compatible with its wingspan, with a taxi route to the runway."""
        compatible, _ = self.ground.stand_options(float(variant.get("wingspan_m", 80.0)))
        if not compatible:
            return None
        order = sorted(compatible)
        rng.shuffle(order)
        runways = self._compatible(variant["id"], self.departure_runways, option.distance_nm)
        load = {end: sum(1 for o in self.aircraft if o.flow == "DEP" and o.movement_domain == "SURFACE"
                         and o.surface_runway == end) for end in runways}
        runways.sort(key=lambda end: (load[end], self.departure_runways.index(end)))
        found = next(((stand, end) for stand in order[:8] for end in runways
                      if self.router.to_departure(stand, end) is not None
                      and self._stand_clear_of_traffic(stand, variant, self._stand_heading(stand, end))), None)
        if found is None:
            return None
        stand_id, runway = found
        node = self.surface.nodes[self.surface.stands[stand_id].node]
        heading = self._stand_heading(stand_id, runway)
        plane = self._aircraft(rng, option, variant, x=node.x, y=node.y, heading=heading, speed=0,
                               altitude=0, assigned_altitude=0, phase="PARKED", arrival=False, flow="DEP",
                               movement_domain="SURFACE", assigned_speed=0, request="TAXI",
                               request_since=self.elapsed_seconds, exit_fix=str(round(option.bearing) % 360),
                               unit_to=self.hub["departure_name"], surface_runway=runway)
        self.ground.states[plane.callsign] = GroundState(stand=stand_id)
        self._pilot(plane, f"{self.station_name}, stand {self.stand_label(stand_id)}, request taxi.", "request",
                    action=True, delay=0 if prefill is not None else 2)
        return plane

    def _spawn_tower_departure(self, rng, option, variant, prefill) -> Aircraft | None:
        if self.real_layout:
            return self._spawn_tower_departure_real(rng, option, variant, prefill)
        stand = self._free_stand()
        if stand is None:
            return None
        point = self.navigation_points[stand]
        plane = self._aircraft(rng, option, variant, x=point.x, y=point.y,
                               heading=(self.runway_headings[self.world.runway_ends[0]] + 270) % 360, speed=0,
                               altitude=0, assigned_altitude=0, phase="PARKED", arrival=False, flow="DEP",
                               movement_domain="SURFACE", assigned_speed=0, request="TAXI",
                               request_since=self.elapsed_seconds, exit_fix=str(round(option.bearing) % 360),
                               unit_to=self.hub["departure_name"])
        self._pilot(plane, f"{self.station_name}, stand {stand[1:]}, request taxi.", "request", action=True,
                    delay=0 if prefill is not None else 2)
        return plane

    # --- approach
    def _spawn_approach_arrival(self, rng, option, variant, prefill) -> Aircraft | None:
        bearing = (option.bearing + rng.uniform(-6, 6)) % 360
        gate = self.world.gate(bearing)
        hub_point = self.navigation_points[self.world.icao]
        if prefill is None:
            distance, altitude, assigned = TMA_RADIUS_NM + 6.0, rng.choice((11000, 12000, 13000)), 10000
            control, plan = "PENDING", [gate, hub_point]
        else:
            distance = 40.0 - prefill * 22.0
            altitude = assigned = int(round((10000 - prefill * 5000) / 1000.0) * 1000)
            control, plan = "OWNED", [hub_point]
        ux, uy = unit(bearing)
        x, y = ux * distance, uy * distance
        for other in self.separation_traffic():
            if math.hypot(other.x - x, other.y - y) < 7 and abs(other.altitude - altitude) < 1500:
                if prefill is not None:
                    return None
                altitude += 1000
        self.last_arrival_spawn = self.elapsed_seconds
        return self._aircraft(rng, option, variant, x=x, y=y, heading=bearing + 180, speed=250 if prefill else 270,
                              altitude=altitude, assigned_altitude=assigned, phase="ARRIVAL", arrival=True, flow="ARR",
                              assigned_speed=230 if prefill else 250, flight_plan=plan, navigation_mode="ROUTE",
                              control=control, unit_from=self.hub["control_name"], unit_to=self.hub["tower_name"],
                              exit_fix=gate.identifier)

    def _spawn_approach_departure(self, rng, option, variant, prefill) -> Aircraft | None:
        runways = (self._compatible(variant["id"], self.departure_runways, option.distance_nm) if self.real_runways
                   else self.departure_runways) or self.departure_runways
        runway = runways[self.supplemental_index % len(runways)]
        course = self.runway_headings[runway]
        gate = self.world.gate(option.bearing)
        cruise = self._cruise_level(option.bearing, variant, option.distance_nm, rng)
        if prefill is None:
            x, y = self.final_point(runway, -(self.runway_length_nm(runway) + 1.0))
            altitude, assigned, heading, speed = 1500, 5000, course, 190
        else:
            distance = 8.0 + prefill * 22.0
            ux, uy = unit(option.bearing)
            x, y, heading, speed = ux * distance, uy * distance, option.bearing, 250
            altitude = assigned = int(round(min(10000, 4000 + prefill * 8000) / 1000.0) * 1000)
        if any(math.hypot(other.x - x, other.y - y) < 5 and abs(other.altitude - altitude) < 1500
               for other in self.separation_traffic()):
            return None
        routed = prefill is not None or self.rules["auto_departure_route"]
        plane = self._aircraft(rng, option, variant, x=x, y=y, heading=heading, speed=speed, altitude=altitude,
                               assigned_altitude=assigned, phase="DEPARTURE", arrival=False, flow="DEP",
                               assigned_speed=250, flight_plan=[gate], navigation_mode="ROUTE" if routed else "VECTOR",
                               exit_fix=gate.identifier, exit_altitude=10000, cruise_altitude=cruise,
                               unit_from=self.hub["tower_name"], unit_to=self.hub["control_name"])
        self.last_departure_spawn = self.elapsed_seconds
        if prefill is None:
            self._pilot(plane, f"{self.station_name}, passing 1,500 feet climbing 5,000, runway heading.",
                        "initial_contact", delay=2)
        return plane

    # --- en-route
    def _cruise_level(self, track: float, variant: dict, distance_nm: float, rng: random.Random) -> int:
        ceiling = min(variant.get("service_ceiling_ft", 39000), variant["typical_altitude_ft"] + 2000)
        if distance_nm < 350:
            ceiling = min(ceiling, 28000)
        elif distance_nm < 700:
            ceiling = min(ceiling, 34000)
        eastbound = (track % 360) < 180
        levels = [level for level in range(17000 if eastbound else 18000, 42000, 2000) if level <= ceiling]
        if not levels:
            levels = [17000 if eastbound else 18000]
        pool = levels[-int(self.rules["level_pool"]):]
        return rng.choice(pool)

    def _sector_name(self, bearing: float) -> str:
        return f"{self.hub['control_name'].rsplit(' ', 1)[0]} {OCTANT_SPOKEN[octant_for(bearing)]} sector"

    def exit_waypoint(self, name: str) -> Waypoint | None:
        if name.startswith("X") and name[1:].isdigit():
            ux, uy = unit(float(name[1:]))
            radius = self.world.enroute_radius_nm + 14
            return Waypoint(name, round(ux * radius, 2), round(uy * radius, 2))
        return self.navigation_points.get(name)

    def _clear_of_traffic(self, x: float, y: float, altitude: float) -> bool:
        return all(math.hypot(other.x - x, other.y - y) > 12 or abs(other.altitude - altitude) >= 1500
                   for other in self.separation_traffic())

    def _spawn_enroute_overflight(self, rng, option, variant, prefill) -> Aircraft | None:
        ex, ey = self.world.project(*option.entry)
        xx, xy = self.world.project(*option.exit)
        track = bearing_to(ex, ey, xx, xy)
        exit_bearing = round(bearing_to(0, 0, xx, xy)) % 360
        target = self.exit_waypoint(f"X{exit_bearing:03d}")
        tx, ty = unit(track)
        if prefill is None:
            x, y, control = ex - tx * 16, ey - ty * 16, "PENDING"
        else:
            chord = math.hypot(xx - ex, xy - ey)
            x, y, control = ex + tx * chord * (0.15 + 0.6 * prefill), ey + ty * chord * (0.15 + 0.6 * prefill), "OWNED"
        level = self._cruise_level(track, variant, option.distance_nm, rng)
        if not self._clear_of_traffic(x, y, level):
            return None
        return self._aircraft(rng, option, variant, x=x, y=y, heading=bearing_to(x, y, target.x, target.y),
                              speed=variant["cruise_speed_kt"], altitude=level, assigned_altitude=level,
                              phase="ENROUTE", arrival=False, flow="OVF", flight_plan=[target], navigation_mode="ROUTE",
                              control=control, exit_fix=target.identifier, exit_altitude=level, cruise_altitude=level,
                              unit_from=self._sector_name(bearing_to(0, 0, ex, ey)),
                              unit_to=self._sector_name(exit_bearing))

    def _spawn_enroute_arrival(self, rng, option, variant, prefill) -> Aircraft | None:
        radius = self.world.enroute_radius_nm
        if option.distance_nm < radius + 60:
            return None
        bearing = option.bearing
        ux, uy = unit(bearing)
        level = self._cruise_level(bearing + 180, variant, option.distance_nm, rng)
        if prefill is None:
            distance, control = radius + 16, "PENDING"
        else:
            distance, control = TMA_RADIUS_NM + 25 + (radius - TMA_RADIUS_NM - 35) * (1 - prefill), "OWNED"
        x, y = ux * distance, uy * distance
        if not self._clear_of_traffic(x, y, level):
            return None
        plan = [self.navigation_points[f"T{octant_for(bearing)}"], self.navigation_points[self.world.icao]]
        return self._aircraft(rng, option, variant, x=x, y=y, heading=bearing + 180, speed=variant["cruise_speed_kt"],
                              altitude=level, assigned_altitude=level, phase="ARRIVAL", arrival=True, flow="ARR",
                              flight_plan=[plan[1]], navigation_mode="ROUTE", control=control,
                              exit_fix=plan[0].identifier, exit_altitude=15000, cruise_altitude=level,
                              unit_from=self._sector_name(bearing), unit_to=self.hub["approach_name"])

    def _spawn_enroute_departure(self, rng, option, variant, prefill) -> Aircraft | None:
        radius = self.world.enroute_radius_nm
        if option.distance_nm < radius + 60:
            return None
        bearing = option.bearing
        ux, uy = unit(bearing)
        cruise = self._cruise_level(bearing, variant, option.distance_nm, rng)
        target = self.exit_waypoint(f"X{round(bearing) % 360:03d}")
        if prefill is None:
            distance, altitude, assigned, control = TMA_RADIUS_NM + 1, 13000, 15000, "PENDING"
        else:
            distance = TMA_RADIUS_NM + 20 + (radius - TMA_RADIUS_NM - 40) * prefill
            altitude = assigned = cruise
            control = "OWNED"
        x, y = ux * distance, uy * distance
        if not self._clear_of_traffic(x, y, altitude):
            return None
        return self._aircraft(rng, option, variant, x=x, y=y, heading=bearing, speed=min(300, variant["cruise_speed_kt"]),
                              altitude=altitude, assigned_altitude=assigned, phase="DEPARTURE", arrival=False, flow="DEP",
                              assigned_speed=variant["cruise_speed_kt"], flight_plan=[target], navigation_mode="ROUTE",
                              control=control, exit_fix=target.identifier, exit_altitude=cruise, cruise_altitude=cruise,
                              unit_from=self.hub["approach_name"], unit_to=self._sector_name(bearing))

    # ------------------------------------------------------------------ removal
    def _remove(self, plane: Aircraft) -> None:
        if plane in self.aircraft:
            self.aircraft.remove(plane)
        self.ils_tracks.pop(plane.callsign, None)
        self.pending_readbacks = [item for item in self.pending_readbacks if item["callsign"] != plane.callsign]
        if self.real_layout:
            released = self.ground.release_all(plane.callsign)
            self.ground.forget(plane.callsign)
            if released:
                self._apply_pending_runways()
        elif self.runway_occupied_by == plane.callsign:
            self._release_runway()

    def _release_limit_passed(self, plane: Aircraft, distance: float) -> bool:
        """True once a transferred (RELEASED) aircraft is past the point where the position stops working it.
        Until 2026-11-24 the aircraft was removed here; it now stays on the display while it flies on, out to
        the position's radar coverage (see `display_only`)."""
        if self.position == "enroute":
            return distance > self.area_radius + 22 or (plane.flow == "ARR" and distance < TMA_RADIUS_NM - 14)
        if self.position == "approach" and plane.flow == "DEP":
            return distance > self.area_radius + 14
        if self.position == "tower":
            return distance > 16
        return distance > self.radar_range_nm * 1.35

    @property
    def radar_coverage_nm(self) -> float:
        """How far transferred aircraft stay on the display (gameplay_profiles.json radar_view)."""
        view = profiles().get("radar_view", {}).get(self.position, {})
        return float(view.get("coverage_nm", 0.0))

    def display_only(self, plane: Aircraft) -> bool:
        """A transferred aircraft outside the position's area and past its old removal point: drawn for
        situational awareness only. It flies on under the simulation as before, but no longer counts for
        conflict alerts, spawn spacing or scoring (as when it was removed), and accepts no instructions."""
        if plane.control != "RELEASED" or plane.movement_domain != "AIR":
            return False
        distance = self._distance(plane)
        return distance > self.area_radius and self._release_limit_passed(plane, distance)

    def separation_traffic(self) -> list[Aircraft]:
        """Aircraft that take part in conflict prediction and spawn spacing (everything but display-only)."""
        return [plane for plane in self.aircraft if not self.display_only(plane)]

    def _cleanup(self) -> None:
        if self.elapsed_seconds % 3:
            return
        limit = self.radar_range_nm * 1.35 if self.position != "tower" else 24.0
        coverage = self.radar_coverage_nm
        for plane in list(self.aircraft):
            distance = self._distance(plane)
            if plane.movement_domain == "SURFACE":
                if plane.phase == "AT GATE" and self.elapsed_seconds - plane.request_since > 25:
                    self._remove(plane)
                continue
            if plane.control == "RELEASED":
                if self._release_limit_passed(plane, distance):
                    # Keep it visible while it flies away from the area, out to the radar coverage.
                    lingering = (distance > self.area_radius and distance <= coverage and self._outbound(plane))
                    if not lingering:
                        self._remove(plane)
            elif distance > limit + 10:
                self._award("lost_aircraft", plane.callsign, f"{plane.callsign} left the area without control")
                self._remove(plane)

    # ------------------------------------------------------------------ commands
    def _owned(self, callsign: str) -> Aircraft:
        plane = self._required(callsign)
        if plane.control == "PENDING":
            raise ValueError(f"{callsign} is not on your frequency yet. Accept the handoff first.")
        if plane.control != "OWNED":
            raise ValueError(f"{callsign} has been transferred to {plane.unit_to}.")
        return plane

    def _resolve(self, plane: Aircraft, *prefixes: str) -> None:
        if plane.request and any(plane.request.startswith(prefix) for prefix in prefixes):
            plane.request = ""

    def _maybe_error(self, plane: Aircraft, kind: str, value: int) -> None:
        """Realistic mode: the pilot may read back and fly a wrong value until the instruction is repeated."""
        if plane.pending_error.startswith(kind):
            plane.pending_error = ""        # a repeated instruction is always taken correctly
            return
        if not self.rules["readback_errors"] or plane.emergency:
            return
        rng = random.Random(f"{self.seed}:error:{plane.callsign}:{self.elapsed_seconds}")
        if rng.random() >= self.rules["readback_error_rate"]:
            return
        if kind == "HDG":
            wrong = (value + rng.choice((-30, -20, 20, 30))) % 360
            plane.assigned_heading = wrong
            self._error_readbacks[plane.callsign] = (f"{value:03d}", f"{wrong:03d}")
        else:
            wrong = max(2000, value + rng.choice((-2000, -1000, 1000, 2000)))
            if wrong == value:
                return
            plane.assigned_altitude = wrong
            self._error_readbacks[plane.callsign] = (self.altitude_phrase(value), self.altitude_phrase(wrong))
        plane.pending_error = f"{kind}:{value}"
        plane.request_since = self.elapsed_seconds

    def transmit_clearance(self, callsign: str, text: str) -> None:
        super().transmit_clearance(callsign, text)
        swap = self._error_readbacks.pop(callsign, None)
        if "unable at this time" in text and self.pending_readbacks:
            self.pending_readbacks[-1]["text"] = "roger, maintaining present clearance."
        if swap and self.pending_readbacks:
            item = self.pending_readbacks[-1]
            item["text"] = item["text"].replace(swap[0], swap[1])
            item["category"], item["action"] = "readback_error", True

    def issue_heading(self, callsign: str, heading: int) -> str:
        plane = self._owned(callsign)
        if plane.movement_domain != "AIR":
            raise ValueError("Heading instructions apply to airborne aircraft.")
        if self.position == "tower":
            raise ValueError("Tower does not vector aircraft; hand them to Approach or Departure.")
        track = self.ils_tracks.get(callsign)
        captured = track is not None and track.mode == "auto" and track.loc
        if track is not None and track.mode == "auto":
            self._end_auto_follow(plane, track, "heading instruction")
        text = super().issue_heading(callsign, heading)
        if plane.approach_runway or captured:
            plane.approach_runway, plane.established, plane.phase = "", False, "ARRIVAL"
            text = text[:-1] + ", approach clearance cancelled."
        self._resolve(plane, "VECTORS")
        self._maybe_error(plane, "HDG", heading % 360)
        return text

    def issue_altitude(self, callsign: str, altitude: int) -> str:
        plane = self._owned(callsign)
        if plane.movement_domain != "AIR":
            raise ValueError("Altitude instructions apply to airborne aircraft.")
        ceiling = self.aircraft_variants.get(plane.aircraft_variant_id, {}).get("service_ceiling_ft", 45000)
        if altitude > ceiling:
            raise ValueError(f"{callsign} cannot accept {self.altitude_phrase(altitude)}: above its ceiling.")
        track = self.ils_tracks.get(callsign)
        if track is not None and track.mode == "auto" and track.gs:
            self._end_auto_follow(plane, track, "altitude instruction after glide-path capture")
        text = super().issue_altitude(callsign, altitude)
        self._resolve(plane, "ALT", "CLIMB")
        self._maybe_error(plane, "ALT", altitude)
        return text

    def issue_speed(self, callsign: str, speed: int) -> str:
        plane = self._owned(callsign)
        low, high = self.speed_limits(plane)
        if not low <= speed <= high:
            raise ValueError(f"{callsign} can fly {low}-{high} knots here.")
        return super().issue_speed(callsign, speed)

    def _planned_route(self, plane: Aircraft) -> list[Waypoint]:
        hub_point = self.navigation_points[self.world.icao]
        if self.position == "approach":
            gate = self.navigation_points.get(plane.exit_fix)
            return [point for point in ((gate, hub_point) if plane.flow == "ARR" else (gate,)) if point]
        if plane.flow == "ARR":
            return [hub_point]
        target = self.exit_waypoint(plane.exit_fix)
        return [target] if target else []

    def _resume_plan(self, plane: Aircraft) -> None:
        plan = self._planned_route(plane)
        if plan:
            plane.flight_plan, plane.route_index, plane.navigation_mode = plan, 0, "ROUTE"

    def follow_route(self, callsign: str) -> str:
        plane = self._owned(callsign)
        plan = self._planned_route(plane)
        if not plan or plane.movement_domain != "AIR":
            raise ValueError(f"{plane.callsign} has no route to resume.")
        if plane.flow == "ARR" and self.position == "approach":
            plan = plan[-1:]
        plane.flight_plan, plane.route_index, plane.navigation_mode = plan, 0, "ROUTE"
        self._maybe_cancel_approach(plane)
        return f"{plane.spoken_callsign}, resume own navigation direct {plan[0].identifier}."

    def _maybe_cancel_approach(self, plane: Aircraft) -> None:
        track = self.ils_tracks.get(plane.callsign)
        if track is not None and track.mode == "auto":
            self._end_auto_follow(plane, track, "approach clearance cancelled")
        if plane.approach_runway:
            plane.approach_runway, plane.established, plane.phase = "", False, "ARRIVAL"

    def direct_to(self, callsign: str, waypoint_id: str) -> str:
        plane = self._owned(callsign)
        if plane.movement_domain != "AIR" or self.position == "tower":
            raise ValueError("Direct routing applies to airborne aircraft under radar control.")
        target = self.exit_waypoint(waypoint_id)
        if target is None:
            raise ValueError(f"Unknown navigation fix: {waypoint_id}.")
        plane.flight_plan, plane.route_index, plane.navigation_mode = [target], 0, "ROUTE"
        self._maybe_cancel_approach(plane)
        return f"{plane.spoken_callsign}, proceed direct {target.identifier}."

    def direct_options(self, plane: Aircraft) -> list[str]:
        if self.position == "approach":
            runway = plane.approach_runway if plane.approach_runway in self.arrival_runways else self.arrival_runways[0]
            others = [f"{label}_{end}" for end in self.arrival_runways if end != runway for label in ("IF", "FAF")]
            options = [f"IF_{runway}", f"FAF_{runway}", *others, *OCTANTS, self.world.icao]
        else:
            options = [f"T{name}" for name in OCTANTS] + [self.world.icao]
        if plane.exit_fix and plane.exit_fix not in options:
            options.insert(0, plane.exit_fix)
        elif plane.exit_fix:
            options.remove(plane.exit_fix)
            options.insert(0, plane.exit_fix)
        return options

    def accept_handoff(self, callsign: str) -> str:
        plane = self._required(callsign)
        if plane.control != "PENDING":
            raise ValueError(f"{callsign} has no pending handoff.")
        self._accept(plane)
        return f"{plane.callsign} accepted from {plane.unit_from}."

    def handoff(self, callsign: str) -> str:
        """Transfer an aircraft to the next unit. Too-early transfers are refused."""
        plane = self._owned(callsign)
        distance = self._distance(plane)
        if self.position == "tower" or plane.movement_domain != "AIR":
            raise ValueError("Tower transfers happen automatically after departure.")
        if self.position == "approach":
            if plane.flow == "ARR":
                raise ValueError("Arrivals transfer to Tower automatically once established on final.")
            if distance < 22 or plane.altitude < 7000:
                raise ValueError(f"{callsign} is too early to hand off: needs 22 NM from the field and 7,000 ft.")
        elif plane.flow == "ARR":
            if distance > TMA_RADIUS_NM + 22:
                raise ValueError(f"{callsign} is too far from the terminal boundary to hand to Approach.")
        elif distance < self.area_radius - 35 or not self._outbound(plane):
            raise ValueError(f"{callsign} is too far from the boundary to hand off.")
        self._transfer(plane, plane.unit_to, kind="handoffs", manual=True)
        return f"{plane.spoken_callsign}, contact {plane.unit_to}, good day."

    def unable(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if not plane.request:
            raise ValueError(f"{callsign} has no open request.")
        plane.request = ""
        return f"{plane.spoken_callsign}, unable at this time, maintain present clearance."

    def clear_approach(self, callsign: str, runway: str | None = None) -> str:
        plane = self._owned(callsign)
        if self.position != "approach" or plane.flow != "ARR" or plane.movement_domain != "AIR":
            raise ValueError("Approach clearance applies to arrivals under Approach control.")
        runway = runway or self.arrival_runway_for(plane)
        if self.real_runways and runway not in self.usable_ends:
            raise ValueError(f"No approach to runway {runway}: it is not usable on this airport layout.")
        if not self.real_runways and runway != self.active_runways[0]:
            raise ValueError(f"Runway {runway} is not in use.")
        if runway not in self.arrival_runways:
            raise ValueError(f"Runway {runway} is not an arrival runway in use "
                             f"(ARR {' '.join(self.arrival_runways)}).")
        plane.approach_runway, plane.established = runway, False
        self.ils_tracks.pop(callsign, None)          # the straight-in clearance: ILS stays guidance only
        self._resolve(plane, "VECTORS")
        return f"{plane.spoken_callsign}, cleared {self.approach_kind(runway)} approach runway {runway}."

    def cancel_approach(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if not plane.approach_runway:
            raise ValueError(f"{callsign} has no approach clearance.")
        self._maybe_cancel_approach(plane)
        plane.assigned_altitude = max(plane.assigned_altitude, 3000)
        return f"{plane.spoken_callsign}, cancel approach clearance, maintain {plane.assigned_altitude:,} feet."

    # --- tower commands
    def _nearest_stand(self, plane: Aircraft) -> str:
        return min(self.world.stands, key=lambda name: math.hypot(plane.x - self.navigation_points[name].x,
                                                                    plane.y - self.navigation_points[name].y))

    # --- real-layout taxi instructions
    def _route_candidates(self, plane: Aircraft, stands: list[str]) -> dict:
        """Routes from where the aircraft can start a new route to each of `stands` (cached per position)."""
        state = self.ground.states.get(plane.callsign)
        if state is None:
            return {}
        if state.route is None:
            return {}
        starts = self.ground.reroute_start(plane.callsign, allow_turnaround=plane.speed == 0)
        key = (plane.callsign, id(state.route), round(state.progress_nm, 7), plane.speed == 0, tuple(stands))
        if key in self._taxi_cache:
            return self._taxi_cache[key]
        found = {}
        avoid = self.ground.edges_in_use(plane.callsign)
        # First around the edges where other aircraft stand, then (for stands still unreached) through them.
        for blocked in (avoid, frozenset()):
            for index, (node, heading, prefix_nodes, prefix_edges, progress) in enumerate(starts):
                wanted = [s for s in stands if s not in found]
                if not wanted:
                    break
                if blocked and index == 0 and set(prefix_edges) & blocked:
                    continue
                for stand, route in self.router.stands_from(node, heading, wanted, nearest=STAND_CHOICES,
                                                            avoid=blocked).items():
                    joined = self.router.join(prefix_nodes, prefix_edges, route)
                    if not check_route(self.surface, joined):
                        found[stand] = (joined, progress)
        if len(self._taxi_cache) > 64:
            self._taxi_cache.clear()
        self._taxi_cache[key] = found
        return found

    def _stand_choices(self, plane: Aircraft) -> list[str]:
        """Stand options for an arrival: the proposed stand first, then reachable compatible free stands by
        taxi distance, then reachable stands whose size is unknown. Incompatible stands are never offered."""
        state = self.ground.states[plane.callsign]
        compatible, unknown = self.ground.stand_options(self._wingspan(plane), exclude=plane.callsign)
        options = []
        if state.stand and state.route and state.route.purpose == "to_stand" and state.stand in compatible + unknown:
            options.append(f"STAND:{state.stand}")
        reachable = self._route_candidates(plane, [s for s in compatible + unknown if s != state.stand])
        ranked = sorted(reachable, key=lambda stand: (stand in unknown, round(reachable[stand][0].length_nm, 9), stand))
        options += [f"STAND:{stand}" for stand in ranked if stand in compatible][:15]
        options += [f"STAND:{stand}" for stand in ranked if stand in unknown][:5]
        return options

    def _departure_ends(self, plane: Aircraft | None = None) -> list[str]:
        """Runway ends a departure may taxi to: the active departure runways (all of them usable ends of
        runways that passed validation, with departure access), long enough for the type when known. The
        aircraft's assigned runway comes first."""
        ends = [end for end in self.departure_runways if self.surface.end_capability(end).get("departure")]
        if plane is not None:
            ends = self._compatible(plane.aircraft_variant_id, ends) or ends
            return sorted(ends, key=lambda end: (end != plane.surface_runway, self.departure_runways.index(end)))
        return ends

    def _taxi_options_real(self, plane: Aircraft) -> list[str]:
        state = self.ground.states.get(plane.callsign)
        if state is None or plane.movement_domain != "SURFACE":
            return []
        if plane.flow == "DEP":
            if plane.phase in ("PARKED", "TAXIING") or (plane.phase == "HOLD SHORT"):
                return [f"RWY:{end}" for end in self._departure_ends(plane)]
            return []
        if plane.phase in ("VACATED", "TAXIING"):
            return self._stand_choices(plane)
        return []

    def taxi_option_label(self, option: str) -> str:
        kind, _, target = option.partition(":")
        if kind == "RWY":
            return f"Runway {target}" + (" (DEP)" if target in self.departure_runways else "")
        if kind == "STAND" and self.real_layout:
            stand = self.surface.stands[target]
            size = stand.size.max_wingspan_m
            note = " · size unknown" if size is None else ""
            return f"Stand {self.stand_label(target)}{note}"
        return option

    def _issue_taxi_real(self, plane: Aircraft, option: str | None) -> str:
        options = self._taxi_options_real(plane)
        if not options:
            raise ValueError(f"{plane.callsign} is not waiting for a taxi clearance.")
        option = option or options[0]
        if option not in options:
            raise ValueError(f"{self.taxi_option_label(option)} is not available for {plane.callsign}.")
        kind, _, target = option.partition(":")
        state = self.ground.states[plane.callsign]
        if kind == "RWY" and plane.phase == "PARKED":
            route = self.router.to_departure(state.stand, target)
            if route is None:
                raise ValueError(f"No valid taxi route from stand {self.stand_label(state.stand)} to runway {target}.")
            progress = 0.0
        elif kind == "RWY":
            route, progress = self._reroute_departure(plane, target)
        elif target == state.stand and state.route and state.route.purpose == "to_stand" and not state.stand_assigned:
            route, progress = state.route, state.progress_nm          # the proposed stand: keep the route
        else:
            found = self._route_candidates(plane, [target]).get(target)
            if found is None:
                raise ValueError(f"No valid taxi route from here to stand {self.stand_label(target)}"
                                 f"{self._turnaround_note(plane)}.")
            route, progress = found
        if route is not state.route:
            stand, assigned = state.stand, state.stand_assigned
            self.ground.assign(plane.callsign, route, progress=progress)          # a new route has no rollout part
            state = self.ground.states[plane.callsign]
            state.stand, state.stand_assigned = stand, assigned
        state.clearance, state.atc_hold, state.crossings = "taxi", False, []
        plane.request, plane.pending_error = "", ""
        plane.navigation_mode = "VECTOR"
        if kind == "RWY":
            plane.surface_runway, plane.phase = target, "TAXIING"
            crossings = [self.runway_name(item[0]) for item in route.crossings]
            hold = "".join(f", hold short runway {name}" for name in crossings)
            via = f" via {route.phrase}" if route.phrase else ""
            return f"{plane.spoken_callsign}, taxi to holding point runway {target}{via}{hold}."
        state.stand, state.stand_assigned = target, True
        plane.phase = "TAXIING"
        route_now = self.ground.states[plane.callsign].route
        crossings = [self.runway_name(item[0]) for item in route_now.crossings]
        hold = "".join(f", hold short runway {name}" for name in crossings)
        via = f" via {route_now.phrase}" if route_now.phrase else ""
        return f"{plane.spoken_callsign}, taxi to stand {self.stand_label(target)}{via}{hold}."

    def _reroute_departure(self, plane: Aircraft, runway_end: str):
        starts = self.ground.reroute_start(plane.callsign, allow_turnaround=plane.speed == 0)
        if not starts:
            raise ValueError(f"{plane.callsign} cannot be re-routed while on or entering a runway.")
        avoid = self.ground.edges_in_use(plane.callsign)
        # Prefer a route around the edges where other aircraft are (this is how a controller resolves a
        # head-on meeting), forward first, then turning round; then the plain shortest route.
        for blocked in (avoid, frozenset()):
            for index, (node, heading, prefix_nodes, prefix_edges, progress) in enumerate(starts):
                if blocked and index == 0 and set(prefix_edges) & blocked:
                    continue                 # carrying on along an edge another aircraft is on
                route = self.router.departure_from(node, heading, runway_end, avoid=blocked)
                if route is None:
                    continue
                joined = self.router.join(prefix_nodes, prefix_edges, route)
                if not check_route(self.surface, joined):
                    return joined, progress
        raise ValueError(f"No valid taxi route from {plane.callsign}'s position to runway {runway_end}"
                         f"{self._turnaround_note(plane)}.")

    def _turnaround_note(self, plane: Aircraft) -> str:
        """Why a stopped aircraft was not turned round to find a route (asks ATC for another instruction)."""
        if plane.speed == 0 and not self.ground.turnaround_permitted(plane.callsign):
            return f" ahead of it; {self.ground.TURNAROUND_REFUSED}. Give another instruction"
        return ""

    def clear_crossing(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if not self.real_layout or plane.movement_domain != "SURFACE" or plane.phase != "TAXIING":
            raise ValueError("Crossing clearances apply to taxiing aircraft on the airport layout.")
        upcoming = self.ground.upcoming_crossing(callsign, CROSSING_CLEARANCE_NM)
        if upcoming is None:
            raise ValueError(f"{callsign} has no runway crossing close ahead.")
        runway = upcoming[0]
        user = self._runway_user(runway, callsign)
        if user is not None:
            raise ValueError(self._runway_user_text(runway, user))
        for end in self.surface.runways[runway].designators:
            traffic = self._on_short_final(end, 2.5)
            if traffic is not None:
                raise ValueError(f"Cannot clear the crossing: {traffic.callsign} is on short final runway {end}.")
        blocker = self.ground.crossing_way_out(callsign)
        if blocker:
            raise ValueError(f"Cannot clear the crossing: the taxiway beyond runway {self.runway_name(runway)} is in use "
                             f"by {blocker} in the opposite direction.")
        self.ground.states[callsign].crossings.append(runway)
        self._resolve(plane, "CROSS")
        return f"{plane.spoken_callsign}, cross runway {self.runway_name(runway)}."

    def hold_position(self, callsign: str) -> str:
        plane = self._owned(callsign)
        state = self.ground.states.get(callsign) if self.real_layout else None
        if state is None or plane.phase not in ("TAXIING", "VACATED") or state.atc_hold:
            raise ValueError("Hold position applies to an aircraft taxiing on the airport layout.")
        state.atc_hold = True
        state.atc_hold_nm = state.progress_nm + self.ground.perf.braking_nm(plane.speed)
        return f"{plane.spoken_callsign}, hold position."

    def continue_taxi(self, callsign: str) -> str:
        plane = self._owned(callsign)
        state = self.ground.states.get(callsign) if self.real_layout else None
        if state is None or not state.atc_hold:
            raise ValueError(f"{callsign} is not holding position on your instruction.")
        state.atc_hold = False
        return f"{plane.spoken_callsign}, continue taxi."

    def ground_status(self, plane: Aircraft) -> str:
        """What the aircraft is doing on the surface, for the selected-aircraft panel."""
        if not self.real_layout or plane.movement_domain != "SURFACE":
            return ""
        state = self.ground.states.get(plane.callsign)
        if state is None:
            return ""
        parts = []
        if state.stand:
            stand = self.stand_label(state.stand)
            if plane.phase in ("PARKED", "AT GATE"):
                parts.append(f"Stand {stand}")
            else:
                parts.append(f"Stand {stand} {'assigned' if state.stand_assigned else 'proposed'}")
        if state.route and plane.flow == "DEP":
            parts.append(f"Runway {state.route.runway_end}" + (f" via {state.route.phrase}" if state.route.phrase else ""))
        if state.crossings:
            parts.append("cleared to cross " + ", ".join(self.runway_name(r) for r in state.crossings))
        reason = state.hold_reason
        text = {"atc": "holding position (ATC)", "awaiting_taxi": "waiting for taxi clearance"}.get(reason, "")
        if reason.startswith("crossing:"):
            text = f"holding short runway {self.runway_name(reason.split(':', 1)[1])}"
        elif reason.startswith("traffic:"):
            text = f"holding for traffic {reason.split(':', 1)[1]}"
        elif reason.startswith("intersection:"):
            text = f"holding at intersection for {reason.split(':', 1)[1]}"
        elif reason.startswith("reservation:"):
            text = "holding: " + (self.ground.reservation_text(plane.callsign) or f"traffic {reason.split(':', 1)[1]}")
        elif reason.startswith("runway_occupied:"):
            text = f"holding: runway {self.runway_name(reason.split(':', 1)[1])} occupied"
        elif state.atc_hold:
            text = "holding position (ATC)"
        if text:
            parts.append(text)
        if any(plane.callsign in item["aircraft"] for item in self.ground.deadlocks):
            parts.append("gridlock: ATC intervention needed")
        return " · ".join(parts)

    def ground_route(self, plane: Aircraft) -> tuple[list, list]:
        """Points of the remaining taxi path: (within the clearance limit, beyond it), for the radar."""
        if not self.real_layout:
            return [], []
        state, info = self.ground.states.get(plane.callsign), self.ground.info(plane.callsign)
        if state is None or info is None:
            return [], []
        limit, _ = self.ground.limit(plane, state, info)
        path = info.path

        def section(a, b):
            if b <= a:
                return []
            inner = [point for point, s in zip(path.points, path.cum) if a < s < b]
            return [path.point_at(a), *inner, path.point_at(b)]
        return section(state.progress_nm, limit), section(limit, path.length)

    def taxi_options(self, plane: Aircraft) -> list[str]:
        if self.real_layout:
            return self._taxi_options_real(plane)
        runway = self.active_runways[0]
        if plane.phase == "PARKED":
            return [f"{self._nearest_stand(plane)}_TO_HS_{runway}"]
        if plane.phase == "VACATED":
            stand = self._free_stand() or self.world.stands[0]
            return [f"EXIT_{plane.surface_runway}_TO_{stand}"]
        if plane.phase == "HOLD SHORT" and plane.surface_runway != runway:
            return [f"HS_{plane.surface_runway}_TO_HS_{runway}"]
        return []

    def issue_taxi(self, callsign: str, route_id: str | None = None) -> str:
        plane = self._owned(callsign)
        if self.real_layout:
            return self._issue_taxi_real(plane, route_id)
        options = self.taxi_options(plane) if self.position == "tower" else []
        if not options:
            raise ValueError(f"{plane.callsign} is not waiting for a taxi clearance.")
        route_id = route_id or options[0]
        runway = self.active_runways[0]
        if route_id.startswith("HS_"):
            names = [f"TWY_{plane.surface_runway}", f"TWY_{runway}", f"HS_{runway}"]
            destination_phase = "HOLD SHORT"
        else:
            route = self.airport["taxi_routes"].get(route_id)
            if route is None:
                raise ValueError(f"Unknown taxi route: {route_id}.")
            names, destination_phase = route["waypoints"], route["destination_phase"]
        plane.flight_plan = [self.navigation_points[name] for name in names]
        plane.route_index, plane.navigation_mode = 0, "ROUTE"
        plane.surface_destination_phase, plane.phase = destination_phase, "TAXIING"
        plane.assigned_speed, plane.request = TAXI_SPEED_KT, ""
        if destination_phase == "HOLD SHORT":
            plane.surface_runway = runway
            return f"{plane.spoken_callsign}, taxi to holding point runway {runway}."
        return f"{plane.spoken_callsign}, taxi to stand {names[-1][1:]}."

    def _runway_checks(self, plane: Aircraft, action: str) -> str:
        runway = plane.surface_runway
        if runway not in self.departure_runways:
            raise ValueError(f"Runway {runway} is not a departure runway in use. Re-taxi {plane.callsign} to runway "
                             f"{' / '.join(self.departure_runways)}.")
        if self.real_layout:
            user = self._runway_user(self.runway_id(runway), plane.callsign)
            if user is not None:
                raise ValueError(self._runway_user_text(self.runway_id(runway), user))
            intruder = self.runway_intruder(runway, plane)
            if intruder is not None:
                raise ValueError(f"Cannot {action}: {intruder[0]} is within the ground separation minimum of "
                                 f"runway {runway} ({-intruder[1]:.0f} m too close to the runway path).")
        elif self.runway_occupied_by not in (None, plane.callsign):
            raise ValueError(f"Runway occupied by {self.runway_occupied_by}.")
        if plane.phase != "LINED UP":
            traffic = self._on_short_final(runway, 2.5)
            if traffic is not None:
                raise ValueError(f"Cannot {action}: {traffic.callsign} is on short final.")
        if action == "clear for take-off" and self.real_runways:
            # Dependent departures (close parallel runways, atc/runway_config.py): take-off waits while an
            # arrival to a close parallel runway is on short final, so a go-around never meets a departure
            # climbing out beside it.
            hold = float(self._runway_settings()["close_parallel_departure_hold_nm"])
            for end in self.close_parallel_ends(runway):
                traffic = self._on_short_final(end, hold)
                if traffic is not None:
                    raise ValueError(f"Cannot {action}: {traffic.callsign} is on short final for the close parallel "
                                     f"runway {traffic.approach_runway}; take-off after it has landed.")
        return runway

    def close_parallel_ends(self, end: str) -> list[str]:
        """Usable ends of the runways that are close parallels of `end`'s runway (segregated use only)."""
        if not self.real_runways:
            return []
        infos = {info.end: info for info in self.runway_end_infos()}
        mine = infos.get(end)
        if mine is None:
            return []
        settings = self._runway_settings()
        return [info.end for info in infos.values() if rc.close_parallel(mine, info, settings)]

    def line_up(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if self.position != "tower" or plane.phase != "HOLD SHORT":
            raise ValueError("Line-up requires an aircraft holding short of the runway.")
        runway = self._runway_checks(plane, "line up")
        if self.real_layout:
            # Occupancy starts when the aircraft physically passes the holding bar (GroundControl).
            self.ground.states[callsign].clearance = "lineup"
            plane.phase, plane.request = "LINING UP", ""
            return f"{plane.spoken_callsign}, runway {runway}, line up and wait."
        threshold = self.world.threshold(runway)
        plane.x, plane.y, plane.heading = threshold.x, threshold.y, self.runway_headings[runway]
        plane.assigned_heading, plane.phase, plane.request = plane.heading, "LINED UP", ""
        self.runway_occupied_by = plane.callsign
        return f"{plane.spoken_callsign}, runway {runway}, line up and wait."

    def clear_takeoff(self, callsign: str) -> str:
        plane = self._owned(callsign)
        allowed = ("HOLD SHORT", "LINED UP", "LINING UP") if self.real_layout else ("HOLD SHORT", "LINED UP")
        if self.position != "tower" or plane.phase not in allowed:
            raise ValueError("Take-off clearance requires an aircraft holding short or lined up.")
        if plane.phase == "LINING UP" and self.ground.states[callsign].clearance == "takeoff":
            raise ValueError(f"{callsign} is already cleared for take-off.")
        runway = self._runway_checks(plane, "clear for take-off")
        if self.rules["wake_rules"]:
            lead_wake, lead_time = self.last_departure_wake
            if lead_wake in ("H", "J") and plane.wake not in ("H", "J") and self.elapsed_seconds - lead_time < 120:
                self._award("wake", plane.callsign,
                            f"{plane.callsign} cleared for take-off less than 2 minutes behind a heavy departure")
        if self.real_layout:
            self.last_departure_wake = [plane.wake, self.elapsed_seconds]
            if plane.phase == "LINED UP":
                self._begin_takeoff_roll(plane)
            else:
                self.ground.states[callsign].clearance = "takeoff"
                plane.phase, plane.request = "LINING UP", ""
            return f"{plane.spoken_callsign}, wind {self.wind_phrase()}, runway {runway}, cleared for take-off."
        threshold = self.world.threshold(runway)
        plane.x, plane.y, plane.heading = threshold.x, threshold.y, self.runway_headings[runway]
        plane.assigned_heading, plane.phase, plane.request = plane.heading, "TAKEOFF ROLL", ""
        plane.navigation_mode, plane.flight_plan, plane.route_index = "VECTOR", [], 0
        self.runway_occupied_by = plane.callsign
        self.last_departure_wake = [plane.wake, self.elapsed_seconds]
        return f"{plane.spoken_callsign}, wind {self.wind_phrase()}, runway {runway}, cleared for take-off."

    def clear_landing(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if self.position != "tower" or plane.movement_domain != "AIR" or not plane.established:
            raise ValueError("Landing clearance requires an arrival established on final.")
        if plane.landing_cleared:
            raise ValueError(f"{callsign} is already cleared to land.")
        along, _ = self.final_geometry(plane.approach_runway, plane.x, plane.y)
        if self.real_runways and self.runway_id(plane.approach_runway) in self.closed_runways:
            raise ValueError(f"Runway {plane.approach_runway} is closed.")
        if self.real_layout:
            if not self._exit_available(plane.approach_runway):
                raise ValueError(f"Runway {plane.approach_runway} has no usable exit on this airport layout.")
            user = self._runway_user(self.runway_id(plane.approach_runway), plane.callsign)
            if user is not None and along < 2.0:
                raise ValueError(self._runway_user_text(self.runway_id(plane.approach_runway), user))
            intruder = self.runway_intruder(plane.approach_runway, plane) if along < 2.0 else None
            if intruder is not None:
                raise ValueError(f"{intruder[0]} is within the ground separation minimum of runway "
                                 f"{plane.approach_runway} ({-intruder[1]:.0f} m too close to the runway path).")
        elif self.runway_occupied_by not in (None, plane.callsign) and along < 2.0:
            raise ValueError(f"Runway occupied by {self.runway_occupied_by}.")
        plane.landing_cleared, plane.phase, plane.request = True, "FINAL", ""
        return f"{plane.spoken_callsign}, wind {self.wind_phrase()}, runway {plane.approach_runway}, cleared to land."

    def go_around(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if self.position != "tower" or plane.movement_domain != "AIR" or not plane.established:
            raise ValueError("Go-around applies to an arrival on final.")
        runway = plane.approach_runway
        self._go_around(plane, "instructed", penalise=False)
        return f"{plane.spoken_callsign}, go around, climb 3,000 feet, runway heading {runway}."

    # ------------------------------------------------------------------ UI-facing queries
    def controllable(self, plane: Aircraft) -> bool:
        return plane.control == "OWNED"

    def commands_for(self, plane: Aircraft) -> list[str]:
        if plane.control == "PENDING":
            return ["accept"]
        if plane.control != "OWNED":
            return []
        commands: list[str] = []
        if self.position == "tower" and self.real_layout and plane.movement_domain == "SURFACE":
            state = self.ground.states.get(plane.callsign)
            if plane.phase in ("PARKED", "VACATED"):
                commands.append("taxi")
            elif plane.phase == "TAXIING":
                commands.append("taxi")
                if self.ground.upcoming_crossing(plane.callsign, CROSSING_CLEARANCE_NM):
                    commands.append("cross")
            elif plane.phase == "HOLD SHORT":
                if plane.surface_runway not in self.departure_runways:
                    commands.append("taxi")
                commands += ["lineup", "takeoff"]
            elif plane.phase in ("LINED UP", "LINING UP"):
                if not (state and state.clearance == "takeoff"):
                    commands.append("takeoff")
            if plane.phase in ("TAXIING", "VACATED") and state is not None:
                commands.append("continue_taxi" if state.atc_hold else "hold_position")
            return commands
        if self.position == "tower":
            if plane.movement_domain == "SURFACE":
                if plane.phase in ("PARKED", "VACATED") or (plane.phase == "HOLD SHORT" and self.taxi_options(plane)):
                    commands.append("taxi")
                if plane.phase == "HOLD SHORT":
                    commands += ["lineup", "takeoff"]
                elif plane.phase == "LINED UP":
                    commands.append("takeoff")
            elif plane.established:
                if not plane.landing_cleared:
                    commands.append("land")
                commands.append("go_around")
            return commands
        if plane.movement_domain != "AIR":
            return commands
        commands += ["heading", "altitude", "speed", "direct"]
        if self.position == "approach":
            if plane.flow == "ARR":
                commands.append("cancel_approach" if plane.approach_runway else "approach")
                track = self.ils_tracks.get(plane.callsign)
                if track is not None and track.mode == "auto":
                    commands.append("ils_disengage")
                elif not self.ils_auto_available(plane):
                    commands.append("ils_auto")
            else:
                commands += ["resume_route", "handoff"]
        else:
            commands += ["resume_route", "handoff"]
        if plane.request:
            commands.append("unable")
        return commands

    def altitude_options(self) -> list[int]:
        if self.position == "tower":
            return [2000, 3000, 4000, 5000, 6000]
        if self.position == "approach":
            return [2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000, 10000, 11000, 12000, 13000, 15000]
        return list(range(10000, 42000, 1000))

    def speed_limits(self, plane: Aircraft) -> tuple[int, int]:
        variant = self.aircraft_variants.get(plane.aircraft_variant_id, {})
        low = int(variant.get("approach_speed_kt", 140)) + 5
        cruise = int(variant.get("cruise_speed_kt", 450))
        if self.position == "enroute":
            return min(low + 80, cruise - 60), cruise + 20
        return low, min(cruise, 250 if plane.altitude < 10000 else 320)

    def attention(self) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = []
        for plane in self.aircraft:
            if plane.emergency and plane.control != "RELEASED":
                items.append((plane.callsign, f"{plane.emergency} emergency"))
            if plane.control == "PENDING":
                items.append((plane.callsign, f"Handoff from {plane.unit_from}"))
            elif plane.control == "OWNED":
                if plane.pending_error:
                    items.append((plane.callsign, "Incorrect readback: repeat the instruction"))
                if plane.request:
                    items.append((plane.callsign, self.request_text(plane)))
        if self.real_layout:
            for item in self.ground.deadlocks:
                first = item["aircraft"][0]
                items.append((first, "Ground gridlock with " + ", ".join(item["aircraft"][1:]) + ": re-route one aircraft"))
        return items

    def arrival_sequence(self) -> list[ArrivalSlot]:
        """Arrivals ordered by estimated time to the runway (straight-line estimate)."""
        if self.position == "enroute":
            return []
        rows = []
        for plane in self.aircraft:
            if plane.movement_domain != "AIR" or plane.flow != "ARR" or plane.phase == "GO AROUND":
                continue
            tx, ty = self.threshold_point(plane.approach_runway or self.arrival_runways[0])
            distance = math.hypot(plane.x - tx, plane.y - ty)
            eta = distance / max(120.0, plane.speed) * 60.0
            rows.append((eta, plane))
        rows.sort(key=lambda row: row[0])
        slots, previous = [], None
        for eta, plane in rows[:8]:
            spacing = 0.0
            sequence_eta = eta
            if previous is not None:
                spacing = _SPACING_NM.get(previous[1].wake, _SPACING_NM["M"]).get(plane.wake, 3.0)
                sequence_eta = max(eta, previous[0] + spacing / max(120.0, plane.speed) * 60.0)
            slots.append(ArrivalSlot(plane.callsign, eta, sequence_eta, max(0.0, sequence_eta - eta), plane.wake, spacing))
            previous = (sequence_eta, plane)
        return slots

    def summary(self) -> dict:
        stats = dict(self.stats)
        handled = stats["handled"]
        if handled == 0:
            grade = "-"
        else:
            ratio = self.score / (100.0 * handled)
            grade = ("A" if ratio >= 0.9 and stats["separation_lost"] == 0 else "B" if ratio >= 0.75
                     else "C" if ratio >= 0.5 else "D" if ratio >= 0.25 else "E")
        if self.position == "tower":
            lines = [("Landings", stats["landings"]), ("Departures", stats["departures"]),
                     ("Go-arounds", stats["go_around"]), ("Wake spacing errors", stats["wake"])]
        elif self.position == "approach":
            lines = [("Arrivals and departures handed off", stats["handoffs"]),
                     ("Spacing errors on final", stats["spacing"]), ("Wrong exit gate or level", stats["wrong_exit"]),
                     ("Late handoff acceptances", stats["late_acceptance"])]
        else:
            lines = [("Aircraft handed to the next sector", stats["handoffs"]),
                     ("Missed handoffs", stats["missed_handoff"]), ("Wrong exit point or level", stats["wrong_exit"]),
                     ("Late handoff acceptances", stats["late_acceptance"])]
        lines += [("Separation losses", stats["separation_lost"]), ("Conflict alerts", stats["conflict_warning"]),
                  ("Requests left waiting", stats["request_ignored"]),
                  ("Uncorrected readbacks", stats["readback_missed"]), ("Aircraft lost", stats["lost_aircraft"]),
                  ("Emergencies handled", stats["emergencies_handled"])]
        return {"score": self.score, "stats": stats, "elapsed_seconds": self.elapsed_seconds, "grade": grade,
                "lines": lines, "handled": handled}

    # ------------------------------------------------------------------ persistence
    def snapshot(self) -> dict:
        state = super().snapshot()
        state["next_supplemental_seconds"] = max(self.elapsed_seconds, int(self.next_supplemental_seconds))
        state["session"] = {
            "config": self.config.to_dict(), "score": self.score, "stats": dict(self.stats),
            "conflict_state": {key: list(value) for key, value in self._conflict_state.items()},
            "last_arrival_spawn": self.last_arrival_spawn, "last_departure_spawn": self.last_departure_spawn,
            "last_departure_wake": list(self.last_departure_wake), "emergency_at": self.emergency_at,
            "weather_shift_at": self.weather_shift_at, "finished": self.finished,
            "airport_layout": self.layout_record(),
        }
        if self.real_runways:
            state["session"]["runway_override"] = self.runway_override
            pending = self.pending_configuration
            state["session"]["runway_roles"] = {
                "departure": list(self._roles.departure), "arrival": list(self._roles.arrival),
                "manual": {role: (list(ends) if ends is not None else None) for role, ends in self.runway_manual.items()},
                "closed": dict(self.closed_runways),
                "pending": None if pending is None else {"departure": list(pending.departure),
                                                         "arrival": list(pending.arrival)},
                "next_review": int(self._next_demand_review)}
            state["session"]["ils_guidance"] = {callsign: track.to_dict()
                                                for callsign, track in sorted(self.ils_tracks.items())}
        if self.real_layout:
            state["session"]["surface"] = self.ground.to_dict([plane.callsign for plane in self.aircraft])
        if self.ground is not None:
            state["session"]["parked_traffic"] = [
                {"callsign": f.plane.callsign, "registration": f.plane.registration, "operator": f.plane.airline_icao,
                 "variant": f.plane.aircraft_variant_id, "origin": f.plane.origin, "destination": f.plane.destination,
                 "stand": f.stand, "heading": f.plane.heading, "exit_fix": f.plane.exit_fix,
                 "distance_nm": f.distance_nm} for f in self.parked_aircraft]
        return state

    def _parse_parked_traffic(self, raw) -> list[dict]:
        """Validate saved parked traffic (absent in older saves: none, never invented)."""
        if raw is None:
            return []
        if self.ground is None:
            raise ValueError("This save carries parked traffic that this session does not use.")
        stands = {stand.id for stand in self.surface.operational_stands()}
        if not isinstance(raw, list) or len(raw) > len(stands):
            raise ValueError("Invalid saved parked traffic.")
        seen_stands, seen_callsigns, parsed = set(), set(), []
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("Invalid saved parked aircraft.")
            text = ("callsign", "registration", "operator", "variant", "origin", "destination", "stand", "exit_fix")
            if any(not isinstance(item.get(key), str) for key in text) or not item["callsign"]:
                raise ValueError("Invalid saved parked aircraft.")
            if any(type(item.get(key)) not in (int, float) for key in ("heading", "distance_nm")):
                raise ValueError("Invalid saved parked aircraft.")
            if item["operator"] not in self.airlines or item["variant"] not in self.aircraft_variants:
                raise ValueError(f"Saved parked aircraft {item['callsign']} has an unknown airline or type.")
            if item["stand"] not in stands or item["stand"] in seen_stands or item["callsign"] in seen_callsigns:
                raise ValueError(f"Saved parked aircraft {item['callsign']} has an invalid or duplicate stand or "
                                 "callsign.")
            seen_stands.add(item["stand"])
            seen_callsigns.add(item["callsign"])
            parsed.append(dict(item))
        return parsed

    def _restore_parked_traffic(self, records: list[dict]) -> None:
        """Replace every parked aircraft of this session with the saved ones (nothing kept from before)."""
        self.parked_aircraft = []
        if self.ground is None:
            return
        self.ground.parked_stands = {}
        for item in records:
            airline, variant = self.airlines[item["operator"]], self.aircraft_variants[item["variant"]]
            node = self.surface.nodes[self.surface.stands[item["stand"]].node]
            plane = Aircraft(callsign=item["callsign"], airline=airline["name"], aircraft_type=variant["icao_type"],
                             origin=item["origin"], destination=item["destination"], x=node.x, y=node.y,
                             heading=float(item["heading"]) % 360, speed=0, altitude=0, assigned_altitude=0,
                             assigned_heading=float(item["heading"]) % 360, phase="PARKED", arrival=False,
                             route=f"{item['origin']} · {item['destination']}", airline_icao=item["operator"],
                             radiotelephony=airline["radiotelephony"], registration=item["registration"],
                             aircraft_variant_id=item["variant"], surface_runway=(self.departure_runways or self.active_runways)[0],
                             flow="DEP", wake=variant["wake"], entered_at=self.elapsed_seconds)
            plane.movement_domain, plane.assigned_speed, plane.request = "SURFACE", 0, ""
            plane.exit_fix, plane.unit_to = item["exit_fix"], self.hub["departure_name"]
            self.parked_aircraft.append(ParkedFlight(plane, item["stand"], float(item["distance_nm"])))
            self.ground.parked_stands[item["stand"]] = plane.callsign

    def layout_record(self) -> dict:
        """Which airport layout the session plays on (schema 14). Geometry itself is never saved."""
        if self.real_runways:
            return {"mode": "real", "icao": self.surface.icao, "layout_version": self.surface.layout_version}
        return {"mode": "schematic"}

    def validate_session_state(self, raw) -> dict:
        """Check saved session extras without mutating anything; raise ValueError when unusable."""
        if not isinstance(raw, dict):
            raise ValueError("Save file has no position-session state.")
        if raw.get("config") != self.config.to_dict():
            raise ValueError("Saved session configuration does not match this session.")
        stats = raw.get("stats")
        if not isinstance(stats, dict) or any(type(stats.get(key)) is not int or stats[key] < 0 for key in STAT_KEYS):
            raise ValueError("Invalid session statistics.")
        if type(raw.get("score")) is not int or abs(raw["score"]) > 10**9:
            raise ValueError("Invalid session score.")
        conflicts = raw.get("conflict_state")
        if not isinstance(conflicts, dict) or len(conflicts) > 2000 or any(
                not isinstance(key, str) or not isinstance(value, list) or len(value) != 2
                or value[0] not in ("WARNING", "LOSS") or type(value[1]) is not int for key, value in conflicts.items()):
            raise ValueError("Invalid conflict history.")
        for key in ("last_arrival_spawn", "last_departure_spawn", "emergency_at", "weather_shift_at"):
            if type(raw.get(key)) is not int:
                raise ValueError("Invalid session timing state.")
        wake = raw.get("last_departure_wake")
        if (not isinstance(wake, list) or len(wake) != 2 or wake[0] not in ("L", "M", "H", "J")
                or type(wake[1]) is not int or type(raw.get("finished")) is not bool):
            raise ValueError("Invalid session runway state.")
        layout, expected = raw.get("airport_layout"), self.layout_record()
        if layout != expected:
            if (isinstance(layout, dict) and layout.get("mode") == "real" and expected["mode"] == "real"
                    and layout.get("icao") == expected["icao"]):
                raise ValueError(
                    f"This Tower save was made on airport layout {layout.get('layout_version')}; the installed "
                    f"layout of {expected['icao']} is {expected['layout_version']}. Aircraft positions are never "
                    "moved to a different layout, so this save cannot be opened.")
            if isinstance(layout, dict) and layout.get("mode") == "schematic" and expected["mode"] == "real":
                raise ValueError("This save uses the schematic airport layout; open it with open_session(), "
                                 "which restores it on that layout.")
            raise ValueError("The saved airport layout does not match this session.")
        override = raw.get("runway_override")
        if self.real_runways:
            if override is not None and override not in self.usable_ends:
                raise ValueError("The saved runway selection is not a usable runway of this airport layout.")
            raw = {**raw, "_roles": self._parse_runway_roles(raw.get("runway_roles"))}
        elif "runway_override" in raw or "runway_roles" in raw:
            raise ValueError("A schematic-layout save cannot carry a runway selection.")
        if self.real_runways:
            tracks = raw.get("ils_guidance", {})            # absent in saves written before hybrid ILS
            if not isinstance(tracks, dict):
                raise ValueError("Invalid saved ILS guidance state.")
            parsed_tracks = {}
            for callsign, item in tracks.items():
                track = ils.IlsTrack.from_dict(item)
                if not isinstance(callsign, str) or track.runway not in self.runway_headings:
                    raise ValueError("Saved ILS guidance refers to a runway end that is not in this layout.")
                parsed_tracks[callsign] = track
            raw = {**raw, "_ils": parsed_tracks}
        elif "ils_guidance" in raw:
            raise ValueError("A schematic-layout save cannot carry ILS guidance state.")
        raw = {**raw, "_parked": self._parse_parked_traffic(raw.get("parked_traffic"))}
        if self.real_layout:
            try:
                parsed = self.ground.parse(raw.get("surface"))
            except ValueError as error:
                raise ValueError(f"Saved airport surface state is unusable: {error}") from error
            return {**raw, "_ground": parsed}
        if "surface" in raw:
            raise ValueError("This save carries airport surface state that this session does not use.")
        return raw

    def validate_session_references(self, raw: dict, aircraft: list[Aircraft]) -> None:
        """Cross-check the surface block against the restored aircraft (nothing is changed)."""
        if not self.real_layout:
            return
        states, occupancy = raw["_ground"][:2]
        by_callsign = {plane.callsign: plane for plane in aircraft}
        active_stands = {state.stand for state in states.values() if state.stand}
        for item in raw.get("_parked", []):
            if item["callsign"] in by_callsign:
                raise ValueError(f"Parked aircraft {item['callsign']} is also an active aircraft.")
            if item["stand"] in active_stands:
                raise ValueError(f"Parked aircraft {item['callsign']} is on a stand used by active traffic.")
        for callsign in states:
            if callsign not in by_callsign:
                raise ValueError(f"Surface state refers to an unknown aircraft {callsign}.")
        for runway, callsign in occupancy.items():
            plane = by_callsign.get(callsign)
            if plane is None:
                raise ValueError(f"Runway {runway} is occupied by an unknown aircraft.")
        for plane in aircraft:
            state = states.get(plane.callsign)
            if plane.movement_domain != "SURFACE":
                if state is not None:
                    raise ValueError(f"{plane.callsign} is airborne but has surface state.")
                continue
            if plane.phase not in GROUND_PHASES:
                raise ValueError(f"{plane.callsign} has an unknown surface phase {plane.phase}.")
            if plane.phase == "TAKEOFF ROLL":
                if state is not None or occupancy.get(self.runway_id(plane.surface_runway)) != plane.callsign:
                    raise ValueError(f"{plane.callsign} is rolling without holding its runway.")
                continue
            if state is None:
                raise ValueError(f"{plane.callsign} is on the surface without surface state.")
            if plane.phase == "PARKED" and (state.route is not None or not state.stand):
                raise ValueError(f"{plane.callsign} is parked without a stand.")
            if plane.phase != "PARKED" and state.route is None:
                raise ValueError(f"{plane.callsign} is moving without a taxi route.")
            if plane.phase == "ROLLOUT" and not state.route.start_runway:
                raise ValueError(f"{plane.callsign} is rolling out without a landing runway.")
            if state.route is not None and state.route.purpose == "departure" and state.route.runway_end != plane.surface_runway:
                raise ValueError(f"{plane.callsign}: departure route and assigned runway disagree.")

    def _parse_runway_roles(self, raw) -> dict | None:
        """Validate the saved departure/arrival configuration (absent in saves written before 2026-11-24:
        None, and the saved single runway is kept, see _restore_runway_roles)."""
        if raw is None:
            return None
        ends = set(self.usable_ends)
        runways = {info.runway for info in self.runway_end_infos()}

        def end_list(value, allow_none=False):
            if value is None and allow_none:
                return None
            if not isinstance(value, list) or not value or any(item not in ends for item in value):
                raise ValueError("The saved runway configuration refers to a runway end that is not usable.")
            return list(value)
        if not isinstance(raw, dict) or not isinstance(raw.get("manual"), dict) or not isinstance(raw.get("closed"), dict):
            raise ValueError("Invalid saved runway configuration.")
        closed = raw["closed"]
        if any(key not in runways or not isinstance(value, str) for key, value in closed.items()):
            raise ValueError("The saved runway closures refer to an unknown runway.")
        parsed = {"departure": end_list(raw.get("departure")), "arrival": end_list(raw.get("arrival")),
                  "manual": {role: end_list(raw["manual"].get(role), allow_none=True) for role in rc.ROLES},
                  "closed": dict(closed), "pending": None}
        if type(raw.get("next_review")) is not int:
            raise ValueError("Invalid saved runway configuration.")
        parsed["next_review"] = raw["next_review"]
        checks = [(parsed["departure"], parsed["arrival"])]
        pending = raw.get("pending")
        if pending is not None:
            if not isinstance(pending, dict):
                raise ValueError("Invalid saved runway configuration.")
            parsed["pending"] = (end_list(pending.get("departure")), end_list(pending.get("arrival")))
            checks.append(parsed["pending"])
        for departure, arrival in checks:
            # Structural rules only (one direction per runway, no dependent pair, closures); weather
            # guidelines never invalidate a saved configuration.
            result = rc.validate(self.runway_end_infos(), departure, arrival, wind_from=None, wind_kt=0.0,
                                 visibility_km=99.0, closed=closed, settings=self._runway_settings())
            if result.configuration is None:
                raise ValueError("The saved runway configuration is not valid: " + " ".join(result.errors))
        return parsed

    def _restore_runway_roles(self, parsed: dict | None) -> None:
        if parsed is None:
            # Older save: the single saved runway serves both roles; the saved override stays manual.
            end = self.runway_override
            self.runway_manual = ({rc.DEPARTURE: [end], rc.ARRIVAL: [end]} if end
                                  else {rc.DEPARTURE: None, rc.ARRIVAL: None})
            self.closed_runways = {}
            self.pending_configuration = (rc.Configuration(tuple(self.pending_runways), tuple(self.pending_runways))
                                          if self.pending_runways else None)
            self._next_demand_review = self.elapsed_seconds + int(self._runway_settings()["demand_review_s"])
            return
        self._roles = rc.Configuration(tuple(parsed["departure"]), tuple(parsed["arrival"]))
        self.runway_manual = dict(parsed["manual"])
        self.closed_runways = dict(parsed["closed"])
        pending = parsed["pending"]
        self.pending_configuration = rc.Configuration(tuple(pending[0]), tuple(pending[1])) if pending else None
        self.pending_runways = self.pending_configuration.ends if pending else None
        self._next_demand_review = parsed["next_review"]
        self.runway_warnings = []

    def restore_session_state(self, raw: dict) -> None:
        self.score = raw["score"]
        self.stats = {key: raw["stats"][key] for key in STAT_KEYS}
        self._conflict_state = {key: list(value) for key, value in raw["conflict_state"].items()}
        self.last_arrival_spawn = raw["last_arrival_spawn"]
        self.last_departure_spawn = raw["last_departure_spawn"]
        self.last_departure_wake = list(raw["last_departure_wake"])
        self.emergency_at = raw["emergency_at"]
        self.weather_shift_at = raw["weather_shift_at"]
        self.finished = raw["finished"]
        if self.real_runways:
            self.runway_override = raw.get("runway_override")
            self.ils_tracks = dict(raw.get("_ils", {}))
            self._restore_runway_roles(raw.get("_roles"))
        if self.real_layout:
            self.ground.restore(*raw["_ground"])
            self._taxi_cache = {}
            self._sync_occupancy()
        self._restore_parked_traffic(raw.get("_parked", []))
        self.events = []
