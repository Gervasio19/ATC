"""Deterministic, UI-independent single-airport radar simulation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
import json
import math
from pathlib import Path
import random
import sys

from atc.aviation_data import AirportDatabase, check_compatibility, great_circle_nm, runway_end_headings
from atc.navigation import Waypoint, bearing_to, distance_nm, turn_delta, turn_direction
from atc.traffic_management import ArrivalSlot, sequence_arrivals


@dataclass
class Aircraft:
    callsign: str
    airline: str
    aircraft_type: str
    origin: str
    destination: str
    x: float  # local nautical miles east of field reference
    y: float  # local nautical miles north of field reference
    heading: float
    speed: float
    altitude: int
    assigned_altitude: int
    assigned_heading: float
    phase: str
    arrival: bool
    route: str
    airline_icao: str = ""
    radiotelephony: str = ""
    registration: str = ""
    assigned_speed: float | None = None
    selected: bool = False
    history: list[tuple[float, float]] = field(default_factory=list)
    flight_plan: list[Waypoint] = field(default_factory=list)
    route_index: int = 0
    navigation_mode: str = "VECTOR"
    movement_domain: str = "AIR"
    surface_destination_phase: str = "PARKED"
    landing_cleared: bool = False
    surface_runway: str = "07L"
    sector_owner: str = ""
    handoff_to: str | None = None
    aircraft_variant_id: str = ""
    # Position-session state (unused by the legacy authored scenarios).
    control: str = "OWNED"          # PENDING (offered to the player), OWNED, RELEASED (transferred away)
    unit_from: str = ""
    unit_to: str = ""
    flow: str = ""                  # ARR, DEP or OVF relative to the played position
    exit_fix: str = ""
    exit_altitude: int = 0
    cruise_altitude: int = 0
    approach_runway: str = ""
    established: bool = False
    request: str = ""               # pending pilot request code, e.g. TAXI, TAKEOFF, LANDING, ALT:36000
    request_since: int = 0
    emergency: str = ""
    pending_error: str = ""         # uncorrected readback error, e.g. HDG:210
    entered_at: int = 0
    wake: str = "M"

    @property
    def spoken_callsign(self) -> str:
        flight_number = self.callsign[len(self.airline_icao):] if self.airline_icao and self.callsign.startswith(self.airline_icao) else self.callsign
        return f"{self.radiotelephony} {flight_number}".strip()

    def velocity(self) -> tuple[float, float]:
        angle = math.radians(self.heading)
        return math.sin(angle) * self.speed / 60.0, math.cos(angle) * self.speed / 60.0


@dataclass(frozen=True)
class Conflict:
    first: str
    second: str
    distance_nm: float
    vertical_ft: int
    minutes: float
    severity: str


# Aircraft fields added for position sessions: name -> (type, default). Shared with the save loader.
SESSION_AIRCRAFT_FIELDS = {
    "control": (str, "OWNED"), "unit_from": (str, ""), "unit_to": (str, ""), "flow": (str, ""),
    "exit_fix": (str, ""), "exit_altitude": (int, 0), "cruise_altitude": (int, 0), "approach_runway": (str, ""),
    "established": (bool, False), "request": (str, ""), "request_since": (int, 0), "emergency": (str, ""),
    "pending_error": (str, ""), "entered_at": (int, 0), "wake": (str, "M"),
}


class Simulation:
    """Fixed-step simulation; one step advances one simulated second."""

    STEP_SECONDS = 1
    RADAR_RANGE_NM = 40.0
    DIFFICULTY_PRESETS = {
        "Arcade": {"horizontal_separation_nm": 3.0, "vertical_separation_ft": 500, "prediction_horizon_min": 8.0},
        "Standard": {"horizontal_separation_nm": 5.0, "vertical_separation_ft": 1000, "prediction_horizon_min": 12.0},
        "Realistic": {"horizontal_separation_nm": 5.0, "vertical_separation_ft": 1000, "prediction_horizon_min": 15.0},
    }

    POSITION_BY_MODE = {"airport": "tower", "arrdep": "approach", "fir": "enroute"}
    START_SECONDS = 8 * 3600
    CLOCK_SUFFIX = "Z"

    def __init__(self, seed: int = 24, game_mode_id: str = "arrdep",
                 simulation_date: str | date | None = None) -> None:
        self.seed = int(seed)
        self.events: list[dict] = []
        self.start_seconds = self.START_SECONDS
        self.clock_suffix = self.CLOCK_SUFFIX
        self.finished = False
        self.airlines = {row["icao"]: row for row in self._load_json("airlines.json")}
        aircraft_data = self._load_json("aircraft_profiles.json")
        self.aircraft_variants = {row["id"]: row for row in aircraft_data["variants"]}
        self.aircraft_profiles = {}
        for variant in self.aircraft_variants.values():
            profile = self.aircraft_profiles.setdefault(variant["icao_type"], {
                "turn_rate_deg_s": 2.0, "vertical_rate_ft_s": variant["climb_ft_min"] / 60.0,
                "approach_speed_kt": variant["approach_speed_kt"], "cruise_speed_kt": variant["cruise_speed_kt"]})
            profile["vertical_rate_ft_s"] = min(profile["vertical_rate_ft_s"], variant["climb_ft_min"] / 60.0)
        self.fleet_assignments = self._load_json("airline_fleets.json")["assignments"]
        self.operator_routes = self._load_json("airline_routes.json")["routes"]
        self.airport_database = AirportDatabase()
        self.navigation_points = {row["identifier"]: Waypoint(**row) for row in self._load_json("navigation_points.json")}
        self.game_modes = {row["id"]: row for row in self._load_json("game_modes.json")}
        self.airports = self._load_json("airports.json")
        self.airspace = self._load_json("airspace_fir.json")
        self.traffic_schedule = self._load_json("traffic_schedule.json")
        defaults = self._load_json("simulation_defaults.json")
        if simulation_date is None:
            simulation_date = defaults["reference_date"]
        try:
            self.simulation_date = (simulation_date if isinstance(simulation_date, date)
                                    else date.fromisoformat(simulation_date)).isoformat()
        except (TypeError, ValueError) as error:
            raise ValueError("Simulation date must use the ISO format YYYY-MM-DD.") from error
        self.pending_runways: list[str] | None = None
        self._load_airport()
        self._configure_mode(game_mode_id)
        self.difficulty = "Standard"
        self.set_difficulty("Standard")
        self.elapsed_seconds = 0
        self.speed_multiplier = 1
        self.paused = False
        self.aircraft = self._scenario()
        self.runway_occupied_by: str | None = None
        self.communication_log: list[dict] = []
        self.pending_readbacks: list[dict] = []
        self._reset_weather()
        self._assign_initial_sectors()
        self._reset_traffic_generation()

    def _load_airport(self) -> None:
        """Load the authored VVTS airport used by the legacy scenarios."""
        self.airport = self._load_json("airport_vvts.json")
        airport_record = self.airport_database.lookup(self.airport["icao"])
        surveyed_headings = runway_end_headings((airport_record or {}).get("runways", []))
        self.runway_headings = {end: surveyed_headings.get(end, (self.airport["runway_heading_deg"] + (180 if end == "25R" else 0)) % 360)
                                for end in ("07L", "25R")}
        self.active_runways = ["07L", "25R"]

    # ------------------------------------------------------------------ position interface used by the UI
    @property
    def position(self) -> str:
        return self.POSITION_BY_MODE[self.game_mode_id]

    @property
    def station_name(self) -> str:
        return self.mode_config["station"]

    @property
    def is_position_session(self) -> bool:
        return False

    def controllable(self, plane: Aircraft) -> bool:
        return plane.control == "OWNED"

    def commands_for(self, plane: Aircraft) -> list[str]:
        """Command identifiers that currently apply to an aircraft at this position."""
        commands: list[str] = []
        if plane.movement_domain == "AIR":
            commands += ["heading", "altitude", "speed", "direct"]
            if plane.flight_plan:
                commands.append("resume_route")
        if self.game_mode_id == "airport":
            if plane.movement_domain == "SURFACE" and plane.phase in ("PARKED", "AT GATE", "HOLD SHORT", "LANDED"):
                commands.append("taxi")
            if plane.movement_domain == "SURFACE" and plane.phase == "HOLD SHORT":
                commands.append("takeoff")
            if plane.movement_domain == "AIR" and plane.phase == "ARRIVAL":
                commands.append("land")
        if self.game_mode_id == "fir" and plane.handoff_to:
            commands.append("accept")
        return commands

    def taxi_options(self, plane: Aircraft) -> list[str]:
        return list(self.airport["taxi_routes"])

    def altitude_options(self) -> list[int]:
        return [3000, 5000, 7000, 8000, 10000, 12000, 15000]

    def speed_limits(self, plane: Aircraft) -> tuple[int, int]:
        return 140, 320

    def direct_options(self, plane: Aircraft) -> list[str]:
        return sorted(self.navigation_points)

    def attention(self) -> list[tuple[str, str]]:
        """(callsign, reason) pairs that need the controller; the legacy scenarios only flag handoffs."""
        return [(plane.callsign, f"Handoff to {plane.handoff_to}") for plane in self.aircraft if plane.handoff_to]

    def summary(self) -> dict:
        return {"score": 0, "stats": {}, "elapsed_seconds": self.elapsed_seconds, "grade": "", "lines": []}

    def emit(self, category: str, text: str, callsign: str = "", *, speak: bool = False, action: bool = False) -> None:
        """Queue a transient UI/audio event. Events are not part of saved state."""
        self.events.append({"category": category, "callsign": callsign, "text": text, "speak": speak,
                            "action": action, "time": self.clock})
        del self.events[:-200]

    def drain_events(self) -> list[dict]:
        events, self.events = self.events, []
        return events

    def log(self, speaker: str, callsign: str, text: str, category: str = "radio", action: bool = False) -> None:
        entry = {"time": self.clock, "speaker": speaker, "callsign": callsign, "text": text[:300]}
        if category != "radio":
            entry["category"] = category
        if action:
            entry["action"] = True
        self.communication_log.append(entry)
        self.communication_log = self.communication_log[-100:]

    def set_difficulty(self, preset: str, *, horizontal_nm: float | None = None,
                       vertical_ft: int | None = None, horizon_min: float | None = None) -> None:
        """Set a named assistance preset or an explicitly customized alert profile."""
        if preset not in (*self.DIFFICULTY_PRESETS, "Custom"):
            raise ValueError(f"Unknown difficulty preset: {preset}.")
        base = self.DIFFICULTY_PRESETS.get(preset, self.DIFFICULTY_PRESETS["Standard"])
        values = {
            "horizontal_separation_nm": base["horizontal_separation_nm"] if horizontal_nm is None else horizontal_nm,
            "vertical_separation_ft": base["vertical_separation_ft"] if vertical_ft is None else vertical_ft,
            "prediction_horizon_min": base["prediction_horizon_min"] if horizon_min is None else horizon_min,
        }
        if not (1.0 <= values["horizontal_separation_nm"] <= 20.0
                and type(values["vertical_separation_ft"]) is int and 100 <= values["vertical_separation_ft"] <= 10000
                and 1.0 <= values["prediction_horizon_min"] <= 60.0):
            raise ValueError("Custom separation and prediction settings are outside supported limits.")
        self.difficulty = preset
        self.settings = values

    def _configure_mode(self, game_mode_id: str) -> None:
        if game_mode_id not in self.game_modes:
            raise ValueError(f"Unknown operational scope: {game_mode_id}.")
        self.game_mode_id = game_mode_id
        self.mode_config = self.game_modes[game_mode_id]
        self.scenario = self._load_json(self.mode_config["scenario"])
        self.radar_range_nm = float(self.mode_config["radar_range_nm"])

    def _reset_weather(self) -> None:
        presets = self.weather_presets()
        preset_id = self.airport.get("default_weather_preset", "default")
        weather = presets.get(preset_id, self.airport["weather"])
        self._apply_weather_state(preset_id, weather)

    def weather_presets(self) -> dict[str, dict]:
        return self.airport.get("weather_presets", {"default": self.airport["weather"]})

    def _apply_weather_state(self, preset_id: str, weather: dict) -> None:
        self.weather_preset_id = preset_id
        self.weather_state = dict(weather)
        self.weather = {"wind": f"{weather['wind_direction_deg']:03d}° / {weather['wind_speed_kt']:02d} kt",
                        "visibility": f"{weather['visibility_km']} km", "conditions": weather["conditions"]}
        self._request_weather_runway()

    def set_weather(self, preset_id: str) -> None:
        weather = self.weather_presets().get(preset_id)
        if weather is None:
            raise ValueError(f"Unknown weather preset: {preset_id}.")
        self._apply_weather_state(preset_id, weather)

    def _request_weather_runway(self) -> None:
        wind_from = math.radians(self.weather_state["wind_direction_deg"])
        best = max(self.runway_headings,
                   key=lambda end: math.cos(math.radians(self.runway_headings[end]) - wind_from))
        if self.runway_occupied_by:
            self.pending_runways = [best]
        else:
            self.active_runways = [best]
            self.pending_runways = None

    def _apply_pending_runways(self) -> None:
        if self.runway_occupied_by is None and self.pending_runways is not None:
            self.active_runways = self.pending_runways
            self.pending_runways = None

    @property
    def weather_capacity_factor(self) -> float:
        visibility = float(self.weather_state["visibility_km"])
        return 0.65 if visibility < 2 else 0.82 if visibility < 5 else 0.92 if self.weather_state.get("precipitation") else 1.0
    def change_game_mode(self, game_mode_id: str) -> None:
        """Start a new scenario for an operational scope with different traffic and range."""
        self._configure_mode(game_mode_id)
        self.elapsed_seconds = 0
        self.speed_multiplier = 1
        self.paused = False
        self.aircraft = self._scenario()
        self.runway_occupied_by = None
        self.communication_log = []
        self.pending_readbacks = []
        self._reset_weather()
        self._assign_initial_sectors()
        self._reset_traffic_generation()

    def _restore_game_mode(self, game_mode_id: str) -> None:
        """Select static scope metadata after a fully validated save has been read."""
        self._configure_mode(game_mode_id)

    @staticmethod
    def _load_json(filename: str):
        if getattr(sys, "frozen", False):
            root = Path(sys._MEIPASS) / "data"
        else:
            root = Path(__file__).resolve().parent.parent / "data"
        return json.loads((root / filename).read_text(encoding="utf-8"))

    def _scenario(self) -> list[Aircraft]:
        aircraft = []
        for row in self.scenario["traffic"]:
            airline = self.airlines[row["airline_icao"]]
            variant_id = self._scenario_variant(row["airline_icao"], row["type"])
            aircraft.append(Aircraft(
                callsign=row["callsign"], airline=airline["name"], aircraft_type=row["type"],
                origin=row["origin"], destination=row["destination"], x=row["position_nm"][0], y=row["position_nm"][1],
                heading=row["heading"], speed=row["speed_kt"], altitude=row["altitude_ft"],
                assigned_altitude=row["cleared_altitude_ft"], assigned_heading=row["cleared_heading"],
                phase=row["phase"], arrival=row["phase"] == "ARRIVAL", route=row["route"],
                airline_icao=row["airline_icao"], radiotelephony=airline["radiotelephony"], registration=row["registration"],
                flight_plan=[self.navigation_points[fix] for fix in row["route"].split(" · ") if fix in self.navigation_points],
                movement_domain=row.get("movement_domain", "AIR"), aircraft_variant_id=variant_id,
            ))
        return aircraft

    def _aircraft_from_row(self, row: dict) -> Aircraft:
        airline = self.airlines[row["airline_icao"]]
        return Aircraft(
            callsign=row["callsign"], airline=airline["name"], aircraft_type=row["type"],
            origin=row["origin"], destination=row["destination"], x=row["position_nm"][0], y=row["position_nm"][1],
            heading=row["heading"], speed=row["speed_kt"], altitude=row["altitude_ft"],
            assigned_altitude=row["cleared_altitude_ft"], assigned_heading=row["cleared_heading"],
            phase=row["phase"], arrival=row["phase"] == "ARRIVAL", route=row["route"],
            airline_icao=row["airline_icao"], radiotelephony=airline["radiotelephony"], registration=row["registration"],
                flight_plan=self._route_waypoints(row["route"]),
            movement_domain=row.get("movement_domain", "AIR"),
            aircraft_variant_id=row.get("aircraft_variant_id", self._scenario_variant(row["airline_icao"], row["type"])),
        )

    def _route_waypoints(self, route: str) -> list[Waypoint]:
        return [self.navigation_points[fix.strip()] for fix in route.split("·")
                if fix.strip() in self.navigation_points]

    def _scenario_variant(self, airline: str, aircraft_type: str) -> str:
        candidates = [row["variant_id"] for row in self.fleet_assignments
                      if row["airline_icao"] == airline and row["eligible_for_generation"]
                      and self.aircraft_variants[row["variant_id"]]["icao_type"] == aircraft_type]
        return candidates[0] if len(candidates) == 1 else ""

    @lru_cache(maxsize=256)
    def _airport_for_compatibility(self, code: str) -> dict | None:
        return self.airport_database.lookup(code)

    def _fleet_for_route(self, route: dict) -> list[dict]:
        if not self._valid_on_date(route, self.operational_date):
            return []
        origin = self._airport_for_compatibility(route["origin"])
        destination = self._airport_for_compatibility(route["destination"])
        if not origin or not destination:
            return []
        distance = great_circle_nm(origin["latitude"], origin["longitude"],
                                   destination["latitude"], destination["longitude"])
        candidates = []
        for assignment in self.fleet_assignments:
            if assignment["airline_icao"] != route["operator"] or not assignment["eligible_for_generation"]:
                continue
            if not self._valid_on_date(assignment, self.operational_date):
                continue
            allowed_variants = route.get("allowed_variant_ids")
            if allowed_variants is not None and assignment["variant_id"] not in allowed_variants:
                continue
            variant = self.aircraft_variants[assignment["variant_id"]]
            if variant["range_nm"] < distance * 1.1:
                continue
            if not check_compatibility(variant, origin)[0] or not check_compatibility(variant, destination)[0]:
                continue
            candidates.append({**assignment, "variant": variant})
        return candidates

    @staticmethod
    def _valid_on_date(record: dict, operational_date: date) -> bool:
        """Apply explicit validity windows; snapshot dates alone are not inferred as lifetimes."""
        try:
            valid_from = date.fromisoformat(record["valid_from"]) if record.get("valid_from") else None
            valid_to = date.fromisoformat(record["valid_to"]) if record.get("valid_to") else None
            effective_from = date.fromisoformat(record["service_effective_from"]) if record.get("service_effective_from") else None
            effective_to = date.fromisoformat(record["service_effective_to"]) if record.get("service_effective_to") else None
        except (TypeError, ValueError):
            return False
        return not ((valid_from and operational_date < valid_from) or (valid_to and operational_date > valid_to)
                    or (effective_from and operational_date < effective_from)
                    or (effective_to and operational_date > effective_to))

    @property
    def operational_date(self) -> date:
        """Calendar date advanced by whole simulated days from the saved scenario date."""
        return date.fromisoformat(self.simulation_date) + timedelta(days=self.elapsed_seconds // 86400)

    def _reset_traffic_generation(self) -> None:
        self.scheduled_flights = self.traffic_schedule[self.game_mode_id]
        self.schedule_index = 0
        self.next_supplemental_seconds = 180
        self.supplemental_index = 0

    def _generate_traffic(self) -> None:
        while (self.schedule_index < len(self.scheduled_flights)
               and self.scheduled_flights[self.schedule_index]["at_seconds"] <= self.elapsed_seconds
               and len(self.aircraft) < self.mode_config["traffic_maximum"]):
            row = self.scheduled_flights[self.schedule_index]
            if self.get(row["callsign"]) is None:
                plane = self._aircraft_from_row(row)
                if self.game_mode_id == "fir":
                    plane.sector_owner = self._sector_for(plane.x, plane.y) or "CENTRAL"
                self.aircraft.append(plane)
            self.schedule_index += 1
        if self.elapsed_seconds < self.next_supplemental_seconds:
            return
        target = max(1, int(self.mode_config["traffic_target"] * self.weather_capacity_factor))
        deficit = target - len(self.aircraft)
        if deficit > 0 and len(self.aircraft) < self.mode_config["traffic_maximum"]:
            self.spawn()
            base = 150 + min(180, max(0, deficit - 1) * 45)
            jitter = (self.supplemental_index * 73 + self.elapsed_seconds * 17) % 91
            self.next_supplemental_seconds = self.elapsed_seconds + base + jitter
        else:
            self.next_supplemental_seconds = self.elapsed_seconds + 90

    def _sector_for(self, x: float, y: float) -> str | None:
        for sector in self.airspace["sectors"]:
            if sector["min_x"] <= x < sector["max_x"] and sector["min_y"] <= y <= sector["max_y"]:
                return sector["id"]
        return None

    def _assign_initial_sectors(self) -> None:
        for plane in self.aircraft:
            plane.sector_owner = (self._sector_for(plane.x, plane.y) or "CENTRAL") if self.game_mode_id == "fir" else ""
            plane.handoff_to = None

    def _monitor_sector_transfers(self) -> None:
        if self.game_mode_id != "fir":
            return
        for plane in self.aircraft:
            next_sector = self._sector_for(plane.x, plane.y)
            if next_sector and next_sector != plane.sector_owner and plane.handoff_to is None:
                plane.handoff_to = next_sector

    def accept_handoff(self, callsign: str) -> str:
        if self.game_mode_id != "fir":
            raise ValueError("Sector handoffs are available in Entire FIR mode.")
        plane = self._required(callsign)
        if not plane.handoff_to:
            raise ValueError(f"{callsign} has no pending sector handoff.")
        previous = plane.sector_owner
        plane.sector_owner = plane.handoff_to
        plane.handoff_to = None
        return f"{plane.callsign} transferred {previous} to {plane.sector_owner}."

    @property
    def clock(self) -> str:
        total = (self.start_seconds + self.elapsed_seconds) % (24 * 3600)
        return f"{total // 3600:02d}:{(total // 60) % 60:02d}:{total % 60:02d}{self.clock_suffix}"

    def tick(self, seconds: int = 1) -> None:
        if self.paused:
            return
        for _ in range(seconds * self.speed_multiplier):
            self.elapsed_seconds += self.STEP_SECONDS
            for plane in self.aircraft:
                self._move(plane)
            self._process_readbacks()
            self._monitor_sector_transfers()
            self._generate_traffic()

    def transmit_clearance(self, callsign: str, text: str) -> None:
        """Log a clearance and schedule a deterministic AI pilot readback."""
        plane = self._required(callsign)
        self.communication_log.append({"time": self.clock, "speaker": "ATC", "callsign": callsign, "text": text})
        # The clearance phrase is echoed after a short deterministic radio delay.
        readback = text[len(plane.spoken_callsign):].lstrip(", ")
        delay = 2 + sum(ord(char) for char in callsign) % 4
        self.pending_readbacks.append({"due_seconds": self.elapsed_seconds + delay,
                                       "callsign": callsign, "text": readback})
        self.communication_log = self.communication_log[-100:]

    def _process_readbacks(self) -> None:
        remaining = []
        for item in self.pending_readbacks:
            if item["due_seconds"] > self.elapsed_seconds:
                remaining.append(item)
                continue
            plane = self.get(item["callsign"])
            if plane is None:
                continue
            text = f"{plane.spoken_callsign}, {item['text']}"
            entry = {"time": self.clock, "speaker": "PILOT", "callsign": item["callsign"], "text": text}
            category = item.get("category", "readback")
            action = bool(item.get("action"))
            if category != "readback":
                entry["category"] = category
            if action:
                entry["action"] = True
            self.communication_log.append(entry)
            self.emit(category, text, item["callsign"], speak=True, action=action)
        self.pending_readbacks = remaining
        self.communication_log = self.communication_log[-100:]

    def _move(self, plane: Aircraft) -> None:
        route_completed = self._navigate(plane)
        if plane.movement_domain == "SURFACE" and plane.phase != "TAXIING":
            return
        self._integrate(plane)
        if route_completed and plane.movement_domain == "SURFACE":
            plane.speed = 0
            plane.assigned_speed = 0
            plane.phase = plane.surface_destination_phase
        self._legacy_runway_state(plane)
        self._record_history(plane)

    def _integrate(self, plane: Aircraft) -> None:
        """Advance heading, speed, position and altitude by one fixed step."""
        profile = self._profile_for(plane)
        turn_rate = profile["turn_rate_deg_s"]
        turn = turn_delta(plane.heading, plane.assigned_heading)
        plane.heading = (plane.heading + max(-turn_rate, min(turn_rate, turn))) % 360
        speed_delta = max(-1.2, min(1.2, (plane.assigned_speed if plane.assigned_speed is not None else plane.speed) - plane.speed))
        plane.speed += speed_delta
        x_speed, y_speed = plane.velocity()
        plane.x += x_speed * self.STEP_SECONDS / 60.0
        plane.y += y_speed * self.STEP_SECONDS / 60.0
        if plane.movement_domain == "AIR":
            altitude_delta = plane.assigned_altitude - plane.altitude
            vertical_rate = (profile["climb_ft_min"] if altitude_delta > 0 else profile["descent_ft_min"]) / 60.0
            plane.altitude += max(-vertical_rate, min(vertical_rate, altitude_delta))
        else:
            plane.altitude = 0

    def _legacy_runway_state(self, plane: Aircraft) -> None:
        if self.runway_occupied_by == plane.callsign:
            distance = math.hypot(plane.x, plane.y)
            if (plane.movement_domain == "AIR" and not plane.landing_cleared
                    and distance > self.airport["runway_length_nm"] / 2 + 0.2 and plane.speed >= 80):
                self.runway_occupied_by = None
                self._apply_pending_runways()
            elif plane.movement_domain == "SURFACE" and plane.phase == "TAXIING" and distance > 1.2:
                self.runway_occupied_by = None
                self._apply_pending_runways()
        if plane.landing_cleared and plane.altitude <= 50 and math.hypot(plane.x, plane.y) <= 0.25:
            plane.x, plane.y = 0.0, 0.0
            plane.altitude = 0
            plane.speed = 0
            plane.assigned_speed = 0
            plane.movement_domain = "SURFACE"
            plane.phase = "LANDED"
            plane.navigation_mode = "VECTOR"
            plane.flight_plan = []
            plane.route_index = 0
            plane.surface_destination_phase = "AT GATE"
            plane.landing_cleared = False
            self.runway_occupied_by = plane.callsign

    def _record_history(self, plane: Aircraft) -> None:
        if self.elapsed_seconds % 5 == 0:
            plane.history.append((plane.x, plane.y))
            plane.history = plane.history[-12:]

    def _profile_for(self, plane: Aircraft) -> dict:
        variant = self.aircraft_variants.get(plane.aircraft_variant_id)
        if variant:
            rates = {"very_large": 1.4, "widebody": 1.7, "narrowbody": 2.0,
                     "regional_jet": 2.4, "regional_turboprop": 2.5, "turboprop": 2.5,
                     "business_jet": 2.4, "general_aviation": 3.0, "cargo": 1.7}
            return {**variant, "turn_rate_deg_s": rates.get(variant["category"], 2.0)}
        fallback = self.aircraft_profiles.get(plane.aircraft_type, {})
        rate = fallback.get("vertical_rate_ft_s", 30.0) * 60.0
        return {"turn_rate_deg_s": fallback.get("turn_rate_deg_s", 2.0),
                "climb_ft_min": rate, "descent_ft_min": rate}

    @staticmethod
    def _navigate(plane: Aircraft) -> bool:
        if plane.navigation_mode != "ROUTE" or plane.route_index >= len(plane.flight_plan):
            return False
        target = plane.flight_plan[plane.route_index]
        if distance_nm(plane.x, plane.y, target.x, target.y) <= 0.35:
            plane.route_index += 1
            if plane.route_index >= len(plane.flight_plan):
                plane.navigation_mode = "VECTOR"
                return True
            target = plane.flight_plan[plane.route_index]
        plane.assigned_heading = bearing_to(plane.x, plane.y, target.x, target.y)
        return False

    def select(self, callsign: str | None) -> None:
        for plane in self.aircraft:
            plane.selected = plane.callsign == callsign

    def get(self, callsign: str) -> Aircraft | None:
        return next((a for a in self.aircraft if a.callsign == callsign), None)

    def issue_heading(self, callsign: str, heading: int) -> str:
        plane = self._required(callsign)
        plane.assigned_heading = heading % 360
        plane.navigation_mode = "VECTOR"
        return f"{plane.spoken_callsign}, turn {turn_direction(plane.heading, plane.assigned_heading)} heading {plane.assigned_heading:03d}."

    def issue_altitude(self, callsign: str, altitude: int) -> str:
        plane = self._required(callsign)
        plane.assigned_altitude = altitude
        direction = "climb and maintain" if altitude > plane.altitude else "descend and maintain"
        return f"{plane.spoken_callsign}, {direction} {self.altitude_phrase(altitude)}."

    @staticmethod
    def altitude_phrase(altitude: int) -> str:
        """Readable level: flight levels at and above 15,000 ft, otherwise feet."""
        return f"flight level {altitude // 100:03d}" if altitude >= 15000 else f"{altitude:,} feet"

    def issue_speed(self, callsign: str, speed: int) -> str:
        plane = self._required(callsign)
        plane.assigned_speed = speed
        verb = "reduce" if speed < plane.speed else "increase"
        return f"{plane.spoken_callsign}, {verb} speed {speed} knots."

    def follow_route(self, callsign: str) -> str:
        plane = self._required(callsign)
        if not plane.flight_plan:
            raise ValueError(f"{plane.callsign} has no loaded route fixes.")
        plane.route_index = 0
        plane.navigation_mode = "ROUTE"
        target = plane.flight_plan[0]
        return f"{plane.spoken_callsign}, resume own navigation direct {target.identifier}."

    def direct_to(self, callsign: str, waypoint_id: str) -> str:
        plane = self._required(callsign)
        target = self.navigation_points.get(waypoint_id)
        if target is None:
            raise ValueError(f"Unknown navigation fix: {waypoint_id}.")
        plane.flight_plan = [target]
        plane.route_index = 0
        plane.navigation_mode = "ROUTE"
        return f"{plane.spoken_callsign}, proceed direct {target.identifier}."

    def issue_taxi(self, callsign: str, route_id: str) -> str:
        plane = self._required(callsign)
        if self.game_mode_id != "airport" or plane.movement_domain != "SURFACE":
            raise ValueError("Taxi clearance is available for surface traffic in Single Airport mode.")
        if plane.phase not in ("PARKED", "AT GATE", "HOLD SHORT", "LANDED"):
            raise ValueError(f"{plane.callsign} is not in a taxi-clearance state.")
        route = self.airport["taxi_routes"].get(route_id)
        if route is None:
            raise ValueError(f"Unknown taxi route: {route_id}.")
        origin = self.navigation_points[route["origin"]]
        if distance_nm(plane.x, plane.y, origin.x, origin.y) > 1.0:
            raise ValueError(f"{plane.callsign} is not at the origin for taxi route {route_id}.")
        runway = next((name for name in self.active_runways if name in route_id), None)
        if runway is None:
            raise ValueError(f"Taxi route {route_id} leads to a runway that is not active in current weather.")
        plane.flight_plan = [self.navigation_points[name] for name in route["waypoints"]]
        plane.route_index = 0
        plane.navigation_mode = "ROUTE"
        plane.movement_domain = "SURFACE"
        plane.surface_destination_phase = route["destination_phase"]
        plane.surface_runway = runway
        plane.phase = "TAXIING"
        plane.assigned_speed = self.airport["taxi_speed_kt"]
        return f"{plane.spoken_callsign}, taxi via {' then '.join(route['waypoints'])}, {route['destination_phase'].lower()}."

    def clear_takeoff(self, callsign: str) -> str:
        plane = self._required(callsign)
        if self.game_mode_id != "airport" or plane.movement_domain != "SURFACE" or plane.phase != "HOLD SHORT":
            raise ValueError("Takeoff clearance requires a surface aircraft holding short in Single Airport mode.")
        if self.runway_occupied_by:
            raise ValueError(f"Runway occupied by {self.runway_occupied_by}.")
        if plane.surface_runway not in self.active_runways:
            raise ValueError(f"Runway {plane.surface_runway} is not active in current weather.")
        plane.movement_domain = "AIR"
        plane.phase = "DEPARTURE"
        plane.arrival = False
        plane.assigned_heading = self.runway_headings[plane.surface_runway]
        plane.assigned_altitude = 6000
        plane.assigned_speed = 150
        plane.navigation_mode = "VECTOR"
        self.runway_occupied_by = plane.callsign
        return f"{plane.spoken_callsign}, runway {plane.surface_runway}, cleared for take-off."

    def clear_landing(self, callsign: str) -> str:
        plane = self._required(callsign)
        if self.game_mode_id != "airport" or plane.movement_domain != "AIR" or plane.phase != "ARRIVAL":
            raise ValueError("Landing clearance requires an inbound aircraft in Single Airport mode.")
        if math.hypot(plane.x, plane.y) > 1.5 or plane.altitude > 1000:
            raise ValueError("Aircraft is not established close enough to the runway for landing clearance.")
        if self.runway_occupied_by:
            raise ValueError(f"Runway occupied by {self.runway_occupied_by}.")
        if not self.active_runways:
            raise ValueError("No runway is available for landing.")
        runway = self.active_runways[0]
        plane.surface_runway = runway
        plane.landing_cleared = True
        plane.phase = "FINAL"
        plane.assigned_heading = self.runway_headings[runway]
        plane.assigned_altitude = 0
        plane.assigned_speed = min(plane.speed, 140)
        plane.navigation_mode = "VECTOR"
        self.runway_occupied_by = plane.callsign
        return f"{plane.spoken_callsign}, runway {runway}, cleared to land."

    def _required(self, callsign: str) -> Aircraft:
        plane = self.get(callsign)
        if plane is None:
            raise KeyError(callsign)
        return plane

    def snapshot(self) -> dict:
        """Return JSON-compatible simulation state, excluding immutable source data."""
        return {
            "seed": self.seed,
            "simulation_date": self.simulation_date,
            "game_mode_id": self.game_mode_id,
            "difficulty": self.difficulty,
            "settings": dict(self.settings),
            "schedule_index": self.schedule_index,
            "next_supplemental_seconds": self.next_supplemental_seconds,
            "supplemental_index": self.supplemental_index,
            "communication_log": [dict(item) for item in self.communication_log],
            "pending_readbacks": [dict(item) for item in self.pending_readbacks],
            "elapsed_seconds": self.elapsed_seconds,
            "speed_multiplier": self.speed_multiplier,
            "paused": self.paused,
            "runway_occupied_by": self.runway_occupied_by,
            "weather": dict(self.weather),
            "weather_preset_id": self.weather_preset_id, "active_runways": list(self.active_runways),
            "pending_runways": list(self.pending_runways) if self.pending_runways is not None else None,
            "aircraft": [
                {
                    "callsign": plane.callsign, "airline": plane.airline, "aircraft_type": plane.aircraft_type,
                    "origin": plane.origin, "destination": plane.destination, "x": plane.x, "y": plane.y,
                    "heading": plane.heading, "speed": plane.speed, "altitude": plane.altitude,
                    "assigned_altitude": plane.assigned_altitude, "assigned_heading": plane.assigned_heading,
                    "phase": plane.phase, "arrival": plane.arrival, "route": plane.route,
                    "airline_icao": plane.airline_icao, "radiotelephony": plane.radiotelephony,
                    "registration": plane.registration, "assigned_speed": plane.assigned_speed,
                    "selected": plane.selected, "history": [list(pos) for pos in plane.history],
                    "flight_plan": [waypoint.to_dict() for waypoint in plane.flight_plan],
                    "route_index": plane.route_index, "navigation_mode": plane.navigation_mode,
                    "movement_domain": plane.movement_domain,
                    "surface_destination_phase": plane.surface_destination_phase,
                    "landing_cleared": plane.landing_cleared,
                    "surface_runway": plane.surface_runway,
                    "sector_owner": plane.sector_owner, "handoff_to": plane.handoff_to,
                    "aircraft_variant_id": plane.aircraft_variant_id,
                    **{name: getattr(plane, name) for name in SESSION_AIRCRAFT_FIELDS},
                }
                for plane in self.aircraft
            ],
        }

    def conflicts(self) -> list[Conflict]:
        found: list[Conflict] = []
        aircraft = [plane for plane in self.aircraft if plane.movement_domain == "AIR"]
        for i, a in enumerate(aircraft):
            avx, avy = a.velocity()
            for b in aircraft[i + 1:]:
                bvx, bvy = b.velocity()
                conflict = self._predict_pair(a, b, (avx, avy), (bvx, bvy))
                if conflict:
                    found.append(conflict)
        return found

    def arrival_sequence(self) -> list[ArrivalSlot]:
        """Return the current VVTS arrival order and approximate spacing slots."""
        return sequence_arrivals(self.aircraft, self.aircraft_variants,
                                 visibility_km=float(self.weather_state["visibility_km"]),
                                 runway_occupied_by=self.runway_occupied_by)

    def _predict_pair(self, a: Aircraft, b: Aircraft, av: tuple[float, float], bv: tuple[float, float]) -> Conflict | None:
        """Sample both horizontal tracks and vertical profiles at the same future instants."""
        horizon_min = self.settings["prediction_horizon_min"]
        sample_min = 0.25
        a_profile = self._profile_for(a)
        b_profile = self._profile_for(b)
        steps = int(horizon_min / sample_min)
        for step in range(steps + 1):
            minutes = step * sample_min
            ax, ay = a.x + av[0] * minutes, a.y + av[1] * minutes
            bx, by = b.x + bv[0] * minutes, b.y + bv[1] * minutes
            horizontal = math.hypot(bx - ax, by - ay)
            a_target_delta = a.assigned_altitude - a.altitude
            b_target_delta = b.assigned_altitude - b.altitude
            a_rate = a_profile["climb_ft_min"] if a_target_delta > 0 else a_profile["descent_ft_min"]
            b_rate = b_profile["climb_ft_min"] if b_target_delta > 0 else b_profile["descent_ft_min"]
            a_delta = max(-a_rate * minutes, min(a_rate * minutes, a_target_delta))
            b_delta = max(-b_rate * minutes, min(b_rate * minutes, b_target_delta))
            vertical = int(abs((a.altitude + a_delta) - (b.altitude + b_delta)))
            if horizontal < self.settings["horizontal_separation_nm"] and vertical < self.settings["vertical_separation_ft"]:
                return Conflict(a.callsign, b.callsign, horizontal, vertical, minutes,
                                "LOSS" if minutes < 1.5 or horizontal < self.settings["horizontal_separation_nm"] * 0.6
                                and vertical < self.settings["vertical_separation_ft"] * 0.5 else "WARNING")
        return None

    def spawn(self) -> Aircraft:
        self.supplemental_index += 1
        index = self.supplemental_index
        inbound = index % 2 == 1
        rng = random.Random(f"{self.seed}:{self.game_mode_id}:{index}")
        routes = [route for route in self.operator_routes
                  if (route["destination"] == "VVTS" if inbound else route["origin"] == "VVTS")
                  and self._fleet_for_route(route)]
        if not routes:
            raise RuntimeError(f"No fleet- and airport-compatible published route for {self.game_mode_id} traffic.")
        # Use reported per-day route frequencies when available. Unknown frequencies
        # receive a neutral single-unit scenario weight instead of invented counts.
        route = self._weighted_route_choice(rng, routes)
        airline = self.airlines[route["operator"]]
        fleet = self._fleet_for_route(route)
        pick = rng.uniform(0, sum(item["count"] for item in fleet))
        selected = fleet[-1]
        for item in fleet:
            pick -= item["count"]
            if pick <= 0:
                selected = item
                break
        variant = selected["variant"]
        callsign = f"{airline['icao']}{900 + index}"
        if self.game_mode_id == "fir":
            ring = 82 + (index % 5) * 7
            x, y, heading, altitude, assigned_altitude, speed = ((-ring, 35 + (index % 4) * 9, 145, 36000, 32000, 440)
                                                                  if inbound else (ring * .45, -ring, 20, 12000, 30000, 250))
        elif self.game_mode_id == "airport":
            x, y, heading, altitude, assigned_altitude, speed = ((-10 - index % 3, 5 + index % 4, 125, 2500, 1500, 165)
                                                                  if inbound else (1 + index % 3, -6 - index % 4, 10, 1500, 6000, 145))
        else:
            offset = index % 6
            x, y, heading, altitude, assigned_altitude, speed = ((-32 - offset * 2, 23 + offset, 150, 9000, 7000, 230)
                                                                  if inbound else (offset * 2, -38 - offset * 2, 10, 5000, 11000, 200))
        plane = Aircraft(callsign, airline["name"], variant["icao_type"], route["origin"], route["destination"],
                         x, y, heading, speed, altitude, assigned_altitude,
                         210 if inbound else 10, "ARRIVAL" if inbound else "DEPARTURE", inbound, "BMT · VVTS" if inbound else "VVTS · BMT",
                         airline["icao"], airline["radiotelephony"], f"SIM{index:04d}")
        plane.route = f"{route['origin']} · {route['destination']}"
        plane.aircraft_variant_id = variant["id"]
        if self.game_mode_id == "fir":
            plane.sector_owner = self._sector_for(x, y) or "CENTRAL"
        self.aircraft.append(plane)
        return plane

    @staticmethod
    def _weighted_route_choice(rng: random.Random, routes: list[dict]) -> dict:
        weights = [float(route.get("frequency_per_day", 1)) for route in routes]
        if not routes or any(not math.isfinite(weight) or weight <= 0 for weight in weights):
            raise ValueError("Route frequency weights must be finite positive values.")
        pick = rng.random() * sum(weights)
        for route, weight in zip(routes, weights):
            pick -= weight
            if pick <= 0:
                return route
        return routes[-1]
