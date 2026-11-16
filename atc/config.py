"""Session configuration: the choices made in the setup screen, resolved into simulation rules."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from functools import lru_cache
import json
from pathlib import Path
import sys


def data_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "data"
    return Path(__file__).resolve().parent.parent / "data"


@lru_cache(maxsize=None)
def load_data(filename: str):
    return json.loads((data_root() / filename).read_text(encoding="utf-8"))


def profiles() -> dict:
    return load_data("gameplay_profiles.json")


def hubs() -> list[dict]:
    return load_data("hubs.json")["hubs"]


POSITIONS = ("tower", "approach", "enroute")
MODES = ("arcade", "standard", "realistic")
DIFFICULTIES = ("easy", "normal", "hard", "expert")
DENSITIES = ("low", "medium", "high", "very_high")
WEATHER = ("fair", "rain", "fog")
TIMES = ("morning", "midday", "evening", "night")
DURATIONS = (0, 15, 30, 45, 60)

# Advanced overrides the setup screen may supply: name -> (type, minimum, maximum).
OVERRIDES = {
    "traffic_rate": (float, 0.4, 2.0),
    "horizontal_separation_nm": (float, 1.0, 20.0),
    "vertical_separation_ft": (int, 100, 10000),
    "prediction_horizon_min": (float, 1.0, 60.0),
    "auto_accept_handoff": (bool, None, None),
    "auto_transfer": (bool, None, None),
    "readback_errors": (bool, None, None),
    "pilot_requests": (bool, None, None),
    "emergencies": (bool, None, None),
    "weather_shift": (bool, None, None),
}


@dataclass
class SessionConfig:
    position: str = "approach"
    airport: str = "VVTS"
    mode: str = "standard"
    difficulty: str = "normal"
    density: str = "medium"
    seed: int = 24
    weather: str = "fair"
    time_of_day: str = "morning"
    duration_min: int = 0
    simulation_date: str | None = None
    overrides: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.airport = str(self.airport).upper()
        known = {row["icao"] for row in hubs()}
        checks = ((self.position, POSITIONS, "position"), (self.mode, MODES, "game mode"),
                  (self.difficulty, DIFFICULTIES, "difficulty"), (self.density, DENSITIES, "traffic density"),
                  (self.weather, WEATHER, "weather"), (self.time_of_day, TIMES, "time of day"),
                  (self.airport, known, "airport"))
        for value, allowed, label in checks:
            if value not in allowed:
                raise ValueError(f"Unknown {label}: {value}.")
        if type(self.seed) is not int or not 0 <= self.seed < 2**31:
            raise ValueError("Seed must be a non-negative integer.")
        if type(self.duration_min) is not int or not 0 <= self.duration_min <= 600:
            raise ValueError("Session duration is outside supported limits.")
        if not isinstance(self.overrides, dict):
            raise ValueError("Advanced settings must be an object.")
        clean = {}
        for key, value in self.overrides.items():
            if key not in OVERRIDES:
                raise ValueError(f"Unknown advanced setting: {key}.")
            kind, low, high = OVERRIDES[key]
            if kind is bool:
                if type(value) is not bool:
                    raise ValueError(f"Advanced setting {key} must be on or off.")
            else:
                if type(value) not in (int, float) or isinstance(value, bool) or not low <= value <= high:
                    raise ValueError(f"Advanced setting {key} is outside {low}-{high}.")
                value = kind(value)
            clean[key] = value
        self.overrides = clean

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "SessionConfig":
        if not isinstance(raw, dict):
            raise ValueError("Session configuration must be an object.")
        allowed = set(cls.__dataclass_fields__)
        unknown = set(raw) - allowed
        if unknown:
            raise ValueError(f"Unknown session configuration field: {sorted(unknown)[0]}.")
        return cls(**raw)

    @property
    def hub(self) -> dict:
        return next(row for row in hubs() if row["icao"] == self.airport)

    @property
    def station_name(self) -> str:
        hub = self.hub
        return {"tower": hub["tower_name"], "approach": hub["approach_name"], "enroute": hub["control_name"]}[self.position]

    def rules(self) -> dict:
        """Merge mode, difficulty, density and advanced overrides into one flat rule set."""
        data = profiles()
        mode = data["modes"][self.mode]
        difficulty = data["difficulties"][self.difficulty]
        density = data["densities"][self.density]
        time = data["time_of_day"][self.time_of_day]
        horizontal, vertical = mode["separation"][self.position]
        target, per_hour = density[self.position]
        rules = {
            "auto_accept_handoff": mode["auto_accept_handoff"], "auto_transfer": mode["auto_transfer"],
            "auto_departure_route": mode["auto_departure_route"],
            "readback_errors": mode["readback_errors"] and difficulty["readback_error_rate"] > 0,
            "readback_error_rate": difficulty["readback_error_rate"],
            "pilot_requests": mode["pilot_requests"], "requests_per_hour": difficulty["requests_per_hour"],
            "emergencies": mode["emergencies"] and difficulty["emergencies_per_hour"] > 0,
            "emergencies_per_hour": difficulty["emergencies_per_hour"],
            "wake_rules": mode["wake_rules"],
            "show_predictions": mode["show_predictions"] and difficulty["show_predictions"],
            "show_sequence": mode["show_sequence"],
            "horizontal_separation_nm": float(horizontal), "vertical_separation_ft": int(vertical),
            "prediction_horizon_min": max(1.0, round(mode["horizon_min"] * difficulty["horizon_factor"], 1)),
            "traffic_rate": difficulty["traffic_rate"], "penalty_factor": difficulty["penalty_factor"],
            "weather_shift": difficulty["weather_shift"], "level_pool": difficulty["level_pool"],
            "arrival_spacing_s": difficulty["arrival_spacing_s"],
            "traffic_target": int(target), "flights_per_hour": float(per_hour),
            "start_hour": time["start_hour"], "passenger_factor": time["passenger_factor"],
            "cargo_factor": time["cargo_factor"],
        }
        rules.update(self.overrides)
        if "emergencies" in self.overrides and self.overrides["emergencies"] and rules["emergencies_per_hour"] <= 0:
            rules["emergencies_per_hour"] = 1.0
        if "readback_errors" in self.overrides and self.overrides["readback_errors"] and rules["readback_error_rate"] <= 0:
            rules["readback_error_rate"] = 0.05
        return rules

    def describe(self) -> str:
        data = profiles()
        return (f"{self.station_name} · {data['modes'][self.mode]['label']} · "
                f"{data['difficulties'][self.difficulty]['label']} · {data['densities'][self.density]['label']} traffic")
