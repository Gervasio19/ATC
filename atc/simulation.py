"""Deterministic, UI-independent single-airport radar simulation."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import sys

from atc.navigation import Waypoint, bearing_to, distance_nm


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


class Simulation:
    """Fixed-step simulation; one step advances one simulated second."""

    STEP_SECONDS = 1
    RADAR_RANGE_NM = 40.0
    DIFFICULTY_PRESETS = {
        "Arcade": {"horizontal_separation_nm": 3.0, "vertical_separation_ft": 500, "prediction_horizon_min": 8.0},
        "Standard": {"horizontal_separation_nm": 5.0, "vertical_separation_ft": 1000, "prediction_horizon_min": 12.0},
        "Realistic": {"horizontal_separation_nm": 5.0, "vertical_separation_ft": 1000, "prediction_horizon_min": 15.0},
    }

    def __init__(self, seed: int = 24, game_mode_id: str = "arrdep") -> None:
        del seed  # Scenario state is authored and deterministic; supplemental traffic is sequenced.
        self.airlines = {row["icao"]: row for row in self._load_json("airlines.json")}
        self.aircraft_profiles = self._load_json("aircraft_profiles.json")
        self.navigation_points = {row["identifier"]: Waypoint(**row) for row in self._load_json("navigation_points.json")}
        self.game_modes = {row["id"]: row for row in self._load_json("game_modes.json")}
        self.airports = self._load_json("airports.json")
        self.airspace = self._load_json("airspace_fir.json")
        self.airport = self._load_json("airport_vvts.json")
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
        weather = self.airport["weather"]
        self.weather = {"wind": f"{weather['wind_direction_deg']:03d}° / {weather['wind_speed_kt']:02d} kt",
                        "visibility": f"{weather['visibility_km']} km", "conditions": weather["conditions"]}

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
            aircraft.append(Aircraft(
                callsign=row["callsign"], airline=airline["name"], aircraft_type=row["type"],
                origin=row["origin"], destination=row["destination"], x=row["position_nm"][0], y=row["position_nm"][1],
                heading=row["heading"], speed=row["speed_kt"], altitude=row["altitude_ft"],
                assigned_altitude=row["cleared_altitude_ft"], assigned_heading=row["cleared_heading"],
                phase=row["phase"], arrival=row["phase"] == "ARRIVAL", route=row["route"],
                airline_icao=row["airline_icao"], radiotelephony=airline["radiotelephony"], registration=row["registration"],
                flight_plan=[self.navigation_points[fix] for fix in row["route"].split(" · ") if fix in self.navigation_points],
                movement_domain=row.get("movement_domain", "AIR"),
            ))
        return aircraft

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
        total = (8 * 3600 + self.elapsed_seconds) % (24 * 3600)
        return f"{total // 3600:02d}:{(total // 60) % 60:02d}:{total % 60:02d}Z"

    def tick(self, seconds: int = 1) -> None:
        if self.paused:
            return
        for _ in range(seconds * self.speed_multiplier):
            self.elapsed_seconds += self.STEP_SECONDS
            for plane in self.aircraft:
                self._move(plane)
            self._process_readbacks()
            self._monitor_sector_transfers()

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
            self.communication_log.append({"time": self.clock, "speaker": "PILOT",
                                           "callsign": item["callsign"],
                                           "text": f"{plane.spoken_callsign}, {item['text']}"})
        self.pending_readbacks = remaining
        self.communication_log = self.communication_log[-100:]

    def _move(self, plane: Aircraft) -> None:
        route_completed = self._navigate(plane)
        if plane.movement_domain == "SURFACE" and plane.phase != "TAXIING":
            return
        profile = self.aircraft_profiles.get(plane.aircraft_type, {})
        turn_rate = profile.get("turn_rate_deg_s", 2.0)
        vertical_rate = profile.get("vertical_rate_ft_s", 30)
        turn = (plane.assigned_heading - plane.heading + 180) % 360 - 180
        plane.heading = (plane.heading + max(-turn_rate, min(turn_rate, turn))) % 360
        speed_delta = max(-1.2, min(1.2, (plane.assigned_speed if plane.assigned_speed is not None else plane.speed) - plane.speed))
        plane.speed += speed_delta
        x_speed, y_speed = plane.velocity()
        plane.x += x_speed * self.STEP_SECONDS / 60.0
        plane.y += y_speed * self.STEP_SECONDS / 60.0
        if plane.movement_domain == "AIR":
            altitude_delta = plane.assigned_altitude - plane.altitude
            plane.altitude += max(-vertical_rate, min(vertical_rate, altitude_delta))
        else:
            plane.altitude = 0
        if route_completed and plane.movement_domain == "SURFACE":
            plane.speed = 0
            plane.assigned_speed = 0
            plane.phase = plane.surface_destination_phase
        if self.runway_occupied_by == plane.callsign:
            distance = math.hypot(plane.x, plane.y)
            if (plane.movement_domain == "AIR" and not plane.landing_cleared
                    and distance > self.airport["runway_length_nm"] / 2 + 0.2 and plane.speed >= 80):
                self.runway_occupied_by = None
            elif plane.movement_domain == "SURFACE" and plane.phase == "TAXIING" and distance > 1.2:
                self.runway_occupied_by = None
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
        if self.elapsed_seconds % 5 == 0:
            plane.history.append((plane.x, plane.y))
            plane.history = plane.history[-12:]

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
        return f"{plane.spoken_callsign}, turn {'left' if (heading - plane.heading) % 360 > 180 else 'right'} heading {plane.assigned_heading:03d}."

    def issue_altitude(self, callsign: str, altitude: int) -> str:
        plane = self._required(callsign)
        plane.assigned_altitude = altitude
        direction = "climb and maintain" if altitude > plane.altitude else "descend and maintain"
        return f"{plane.spoken_callsign}, {direction} {altitude // 100} thousand feet."

    def issue_speed(self, callsign: str, speed: int) -> str:
        plane = self._required(callsign)
        plane.assigned_speed = speed
        return f"{plane.spoken_callsign}, reduce speed {speed} knots."

    def follow_route(self, callsign: str) -> str:
        plane = self._required(callsign)
        if not plane.flight_plan:
            raise ValueError(f"{plane.callsign} has no loaded route fixes.")
        plane.route_index = 0
        plane.navigation_mode = "ROUTE"
        target = plane.flight_plan[0]
        return f"{plane.spoken_callsign}, resume own navigation, {target.identifier} departure."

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
        plane.flight_plan = [self.navigation_points[name] for name in route["waypoints"]]
        plane.route_index = 0
        plane.navigation_mode = "ROUTE"
        plane.movement_domain = "SURFACE"
        plane.surface_destination_phase = route["destination_phase"]
        runway = next((name for name in self.airport["runways_in_use"] if name in route_id), self.airport["runways_in_use"][0])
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
        plane.movement_domain = "AIR"
        plane.phase = "DEPARTURE"
        plane.arrival = False
        runway_heading = self.airport["runway_heading_deg"]
        if plane.surface_runway.endswith("25R"):
            runway_heading = (runway_heading + 180) % 360
        plane.assigned_heading = runway_heading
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
        plane.landing_cleared = True
        plane.phase = "FINAL"
        plane.assigned_heading = self.airport["runway_heading_deg"]
        plane.assigned_altitude = 0
        plane.assigned_speed = min(plane.speed, 140)
        plane.navigation_mode = "VECTOR"
        self.runway_occupied_by = plane.callsign
        return f"{plane.spoken_callsign}, runway 07L, cleared to land."

    def _required(self, callsign: str) -> Aircraft:
        plane = self.get(callsign)
        if plane is None:
            raise KeyError(callsign)
        return plane

    def snapshot(self) -> dict:
        """Return JSON-compatible simulation state, excluding immutable source data."""
        return {
            "game_mode_id": self.game_mode_id,
            "difficulty": self.difficulty,
            "settings": dict(self.settings),
            "communication_log": [dict(item) for item in self.communication_log],
            "pending_readbacks": [dict(item) for item in self.pending_readbacks],
            "elapsed_seconds": self.elapsed_seconds,
            "speed_multiplier": self.speed_multiplier,
            "paused": self.paused,
            "runway_occupied_by": self.runway_occupied_by,
            "weather": dict(self.weather),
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

    def _predict_pair(self, a: Aircraft, b: Aircraft, av: tuple[float, float], bv: tuple[float, float]) -> Conflict | None:
        """Sample both horizontal tracks and vertical profiles at the same future instants."""
        horizon_min = self.settings["prediction_horizon_min"]
        sample_min = 0.25
        a_rate = self.aircraft_profiles.get(a.aircraft_type, {}).get("vertical_rate_ft_s", 30) * 60.0
        b_rate = self.aircraft_profiles.get(b.aircraft_type, {}).get("vertical_rate_ft_s", 30) * 60.0
        steps = int(horizon_min / sample_min)
        for step in range(steps + 1):
            minutes = step * sample_min
            ax, ay = a.x + av[0] * minutes, a.y + av[1] * minutes
            bx, by = b.x + bv[0] * minutes, b.y + bv[1] * minutes
            horizontal = math.hypot(bx - ax, by - ay)
            a_delta = max(-a_rate * minutes, min(a_rate * minutes, a.assigned_altitude - a.altitude))
            b_delta = max(-b_rate * minutes, min(b_rate * minutes, b.assigned_altitude - b.altitude))
            vertical = int(abs((a.altitude + a_delta) - (b.altitude + b_delta)))
            if horizontal < self.settings["horizontal_separation_nm"] and vertical < self.settings["vertical_separation_ft"]:
                return Conflict(a.callsign, b.callsign, horizontal, vertical, minutes,
                                "LOSS" if minutes < 1.5 or horizontal < self.settings["horizontal_separation_nm"] * 0.6
                                and vertical < self.settings["vertical_separation_ft"] * 0.5 else "WARNING")
        return None

    def spawn(self) -> Aircraft:
        index = sum(1 for a in self.aircraft if a.callsign.startswith("ATC")) + 1
        inbound = index % 2 == 1
        callsign = f"ATC{index:02d}"
        airline = self.airlines["VJC"]
        if self.game_mode_id == "fir":
            x, y, heading, altitude, assigned_altitude, speed = (-100, 75, 145, 36000, 32000, 440) if inbound else (0, -105, 20, 12000, 30000, 250)
        elif self.game_mode_id == "airport":
            x, y, heading, altitude, assigned_altitude, speed = (-11, 7, 125, 2200, 1500, 160) if inbound else (1, -6, 10, 1200, 6000, 140)
        else:
            x, y, heading, altitude, assigned_altitude, speed = (-32, 23, 150, 9000, 7000, 230) if inbound else (0, -38, 10, 5000, 11000, 200)
        plane = Aircraft(callsign, airline["name"], "A320", "HAN" if inbound else "VVTS", "VVTS" if inbound else "HAN",
                         x, y, heading, speed, altitude, assigned_altitude,
                         210 if inbound else 10, "ARRIVAL" if inbound else "DEPARTURE", inbound, "BMT · VVTS" if inbound else "VVTS · BMT",
                         airline["icao"], airline["radiotelephony"], "VN-A701")
        if self.game_mode_id == "fir":
            plane.sector_owner = self._sector_for(x, y) or "CENTRAL"
        self.aircraft.append(plane)
        return plane
