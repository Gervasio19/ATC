"""Versioned, validated and atomic save/load for simulator sessions."""

from __future__ import annotations

import json
import math
import os
from datetime import date
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING

from atc.simulation import SESSION_AIRCRAFT_FIELDS, Aircraft
from atc.navigation import Waypoint

if TYPE_CHECKING:
    from atc.simulation import Simulation


SCHEMA_VERSION = 14
# Schema 14 adds the airport layout record of position sessions ("real": the AirportSurface, with its
# layout_version and the surface state; "schematic": the original constructed layout). Schema 1-13
# position saves are always restored on the schematic layout, exactly as they were played.
SCHEMATIC_LAYOUT = {"mode": "schematic"}
SUPPORTED_VERSIONS = tuple(range(1, SCHEMA_VERSION + 1))
MAX_SAVE_SIZE_BYTES = 25 * 1024 * 1024


class SaveFormatError(ValueError):
    """Raised when a session file cannot be safely restored."""


def save_session(simulation: Simulation, path: str | Path, view: dict | None = None) -> None:
    """Write a complete session atomically so interrupted writes do not corrupt saves."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": SCHEMA_VERSION, "simulation": simulation.snapshot(), "view": view or {}}
    view_state = payload["view"]
    if not isinstance(view_state, dict):
        raise ValueError("Session view state must be an object.")
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=target.parent,
                                         prefix=f".{target.name}.", suffix=".tmp", delete=False) as stream:
            temporary_path = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, target)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def load_session(simulation: Simulation, path: str | Path) -> dict:
    """Validate an entire file before replacing live state; return saved UI/view options."""
    try:
        source = Path(path)
        if source.stat().st_size > MAX_SAVE_SIZE_BYTES:
            raise SaveFormatError("Save file exceeds the 25 MB size limit.")
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SaveFormatError(f"Could not read session: {error}") from error
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload["schema_version"] not in SUPPORTED_VERSIONS:
        raise SaveFormatError("Unsupported or invalid save version.")
    save_version = payload["schema_version"]
    state = payload.get("simulation")
    if not isinstance(state, dict):
        raise SaveFormatError("Save file has no simulation state.")
    is_session_save = "session" in state
    if is_session_save != bool(getattr(simulation, "is_position_session", False)):
        raise SaveFormatError("This save belongs to a different kind of session; open it with open_session().")
    session_state = None
    if is_session_save:
        if save_version < 14 and isinstance(state["session"], dict):
            state["session"].setdefault("airport_layout", dict(SCHEMATIC_LAYOUT))
        try:
            session_state = simulation.validate_session_state(state["session"])
        except ValueError as error:
            raise SaveFormatError(str(error)) from error
    if save_version < 3:
        state.setdefault("game_mode_id", "arrdep")
    if save_version < 4:
        state.setdefault("runway_occupied_by", None)
        for row in state.get("aircraft", []) if isinstance(state.get("aircraft"), list) else []:
            if isinstance(row, dict):
                row.setdefault("movement_domain", "AIR")
                row.setdefault("surface_destination_phase", "PARKED")
                row.setdefault("landing_cleared", False)
    if save_version < 5:
        for row in state.get("aircraft", []) if isinstance(state.get("aircraft"), list) else []:
            if isinstance(row, dict):
                row.setdefault("surface_runway", "07L")
    if save_version < 6:
        state.setdefault("difficulty", "Standard")
        state.setdefault("settings", dict(simulation.DIFFICULTY_PRESETS["Standard"]))
    if save_version < 7:
        state.setdefault("communication_log", [])
        state.setdefault("pending_readbacks", [])
    if save_version < 8:
        for row in state.get("aircraft", []) if isinstance(state.get("aircraft"), list) else []:
            if isinstance(row, dict):
                row["sector_owner"] = ((simulation._sector_for(row.get("x", 0), row.get("y", 0)) or "CENTRAL")
                                        if state.get("game_mode_id") == "fir" else "")
                row["handoff_to"] = None
    if save_version < 9:
        old_callsigns = {row.get("callsign") for row in state.get("aircraft", []) if isinstance(row, dict)}
        mode_for_schedule = state.get("game_mode_id", "arrdep")
        schedule = simulation.traffic_schedule.get(mode_for_schedule, [])
        schedule_index = 0
        while schedule_index < len(schedule) and schedule[schedule_index]["callsign"] in old_callsigns:
            schedule_index += 1
        old_elapsed = state.get("elapsed_seconds", 0)
        state["schedule_index"] = schedule_index
        state["next_supplemental_seconds"] = (old_elapsed if type(old_elapsed) is int and old_elapsed >= 0 else 0) + 180
        state["supplemental_index"] = 0
    if save_version < 10:
        state.setdefault("seed", simulation.seed)
        for row in state.get("aircraft", []) if isinstance(state.get("aircraft"), list) else []:
            if isinstance(row, dict):
                row.setdefault("aircraft_variant_id", "")
    if save_version < 11:
        state.setdefault("weather_preset_id", simulation.airport.get("default_weather_preset", "default"))
        state.setdefault("active_runways", list(simulation.airport["runways_in_use"]))
        state.setdefault("pending_runways", None)
    if save_version < 12:
        state.setdefault("simulation_date", simulation.simulation_date)
    if save_version == 1:
        # Version 1 did not persist structured navigation state. Reconstruct known
        # fixes from its route label and retain vector control until re-engaged.
        old_aircraft = state.get("aircraft")
        for row in old_aircraft if isinstance(old_aircraft, list) else []:
            if isinstance(row, dict):
                row.setdefault("flight_plan", [
                    simulation.navigation_points[fix].to_dict()
                    for fix in row.get("route", "").split(" · ")
                    if fix in simulation.navigation_points
                ])
                row.setdefault("route_index", 0)
                row.setdefault("navigation_mode", "VECTOR")

    elapsed = state.get("elapsed_seconds")
    game_mode_id = state.get("game_mode_id")
    if not isinstance(game_mode_id, str) or game_mode_id not in simulation.game_modes:
        raise SaveFormatError("Unknown saved operational scope.")
    if type(elapsed) is not int or not 0 <= elapsed <= 10_000_000:
        raise SaveFormatError("Invalid simulation clock value.")
    seed = state.get("seed")
    if type(seed) is not int or not -(2**63) <= seed < 2**63:
        raise SaveFormatError("Invalid session seed.")
    simulation_date = state.get("simulation_date")
    try:
        parsed_simulation_date = date.fromisoformat(simulation_date) if isinstance(simulation_date, str) else None
    except ValueError:
        parsed_simulation_date = None
    if (parsed_simulation_date is None or parsed_simulation_date.isoformat() != simulation_date
            or not 1970 <= parsed_simulation_date.year <= 2100):
        raise SaveFormatError("Invalid simulation date.")
    schedule_index = state.get("schedule_index")
    next_supplemental_seconds = state.get("next_supplemental_seconds")
    supplemental_index = state.get("supplemental_index")
    if (type(schedule_index) is not int or not 0 <= schedule_index <= len(simulation.traffic_schedule[game_mode_id])
            or type(next_supplemental_seconds) is not int or next_supplemental_seconds < elapsed
            or type(supplemental_index) is not int or not 0 <= supplemental_index <= 100000):
        raise SaveFormatError("Invalid traffic-generation state.")
    difficulty = state.get("difficulty")
    settings = state.get("settings")
    if difficulty not in (*simulation.DIFFICULTY_PRESETS, "Custom") or not isinstance(settings, dict):
        raise SaveFormatError("Invalid difficulty settings.")
    horizontal_nm = settings.get("horizontal_separation_nm")
    vertical_ft = settings.get("vertical_separation_ft")
    horizon_min = settings.get("prediction_horizon_min")
    if (type(horizontal_nm) not in (int, float) or not math.isfinite(horizontal_nm) or not 1 <= horizontal_nm <= 20
            or type(vertical_ft) is not int or not 100 <= vertical_ft <= 10000
            or type(horizon_min) not in (int, float) or not math.isfinite(horizon_min) or not 1 <= horizon_min <= 60):
        raise SaveFormatError("Difficulty settings are outside supported limits.")
    communication_log = state.get("communication_log")
    pending_readbacks = state.get("pending_readbacks")
    if not isinstance(communication_log, list) or len(communication_log) > 100:
        raise SaveFormatError("Invalid communication history.")
    for item in communication_log:
        if (not isinstance(item, dict) or item.get("speaker") not in ("ATC", "PILOT", "COORD", "SYSTEM")
                or not isinstance(item.get("callsign"), str) or len(item["callsign"]) > 16
                or not isinstance(item.get("time"), str) or len(item["time"]) > 16
                or not isinstance(item.get("text"), str) or len(item["text"]) > 300):
            raise SaveFormatError("Invalid communication history entry.")
    if not isinstance(pending_readbacks, list) or len(pending_readbacks) > 500:
        raise SaveFormatError("Invalid pending readbacks.")
    for item in pending_readbacks:
        if (not isinstance(item, dict) or type(item.get("due_seconds")) is not int
                or not elapsed <= item["due_seconds"] <= elapsed + 60
                or not isinstance(item.get("callsign"), str) or not isinstance(item.get("text"), str)
                or len(item["text"]) > 300):
            raise SaveFormatError("Invalid pending readback state.")
    speed_multiplier = state.get("speed_multiplier")
    paused = state.get("paused")
    runway_occupied_by = state.get("runway_occupied_by")
    if type(elapsed) is not int or elapsed < 0:
        raise SaveFormatError("Invalid simulation clock value.")
    if type(speed_multiplier) is not int or speed_multiplier not in (1, 2, 4):
        raise SaveFormatError("Invalid simulation speed.")
    if type(paused) is not bool:
        raise SaveFormatError("Invalid pause state.")
    if runway_occupied_by is not None and not isinstance(runway_occupied_by, str):
        raise SaveFormatError("Invalid runway occupancy state.")
    weather = state.get("weather")
    if not isinstance(weather, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in weather.items()):
        raise SaveFormatError("Invalid weather state.")
    weather_preset_id = state.get("weather_preset_id")
    active_runways = state.get("active_runways")
    pending_runways = state.get("pending_runways")
    runway_ends = set(simulation.runway_headings)
    if (weather_preset_id not in simulation.weather_presets()
            or not isinstance(active_runways, list) or not active_runways
            or any(runway not in runway_ends for runway in active_runways)
            or pending_runways is not None and (not isinstance(pending_runways, list) or not pending_runways
                                                  or any(runway not in runway_ends for runway in pending_runways))):
        raise SaveFormatError("Invalid weather runway configuration.")
    raw_aircraft = state.get("aircraft")
    if not isinstance(raw_aircraft, list) or len(raw_aircraft) > 5000:
        raise SaveFormatError("Invalid aircraft list.")

    restored: list[Aircraft] = []
    callsigns: set[str] = set()
    required = {"callsign", "airline", "aircraft_type", "origin", "destination", "x", "y", "heading", "speed",
                "altitude", "assigned_altitude", "assigned_heading", "phase", "arrival", "route"}
    for row in raw_aircraft:
        if not isinstance(row, dict) or not required.issubset(row):
            raise SaveFormatError("An aircraft record is incomplete.")
        for key in ("callsign", "airline", "aircraft_type", "origin", "destination", "phase", "route"):
            if not isinstance(row[key], str) or not row[key] or len(row[key]) > 80:
                raise SaveFormatError(f"Invalid aircraft field: {key}.")
        callsign = row["callsign"]
        if callsign in callsigns:
            raise SaveFormatError("Aircraft callsigns must be unique.")
        callsigns.add(callsign)
        if type(row["arrival"]) is not bool:
            raise SaveFormatError("Invalid aircraft operation type.")
        numeric = ("x", "y", "heading", "speed", "altitude", "assigned_altitude", "assigned_heading")
        if any(type(row[key]) not in (int, float) or not math.isfinite(row[key]) for key in numeric):
            raise SaveFormatError("Aircraft state contains an invalid number.")
        if not (-10000 <= row["x"] <= 10000 and -10000 <= row["y"] <= 10000):
            raise SaveFormatError("Aircraft position is outside supported limits.")
        if not (0 <= row["heading"] < 360 and 0 <= row["assigned_heading"] < 360 and 0 <= row["speed"] <= 700):
            raise SaveFormatError("Aircraft speed or heading is outside supported limits.")
        if not (0 <= row["altitude"] <= 60000 and 0 <= row["assigned_altitude"] <= 60000):
            raise SaveFormatError("Aircraft altitude is outside supported limits.")
        assigned_speed = row.get("assigned_speed")
        if assigned_speed is not None and (type(assigned_speed) not in (int, float) or not math.isfinite(assigned_speed) or not 0 <= assigned_speed <= 700):
            raise SaveFormatError("Invalid assigned speed.")
        if type(row.get("selected", False)) is not bool:
            raise SaveFormatError("Invalid selected-aircraft state.")
        movement_domain = row.get("movement_domain", "AIR")
        surface_destination_phase = row.get("surface_destination_phase", "PARKED")
        landing_cleared = row.get("landing_cleared", False)
        surface_runway = row.get("surface_runway", "07L")
        sector_owner = row.get("sector_owner", "")
        handoff_to = row.get("handoff_to")
        extras = {}
        for name, (kind, default) in SESSION_AIRCRAFT_FIELDS.items():
            value = row.get(name, default)
            if type(value) is not kind or (kind is str and len(value) > 80) or (kind is int and abs(value) > 10**8):
                raise SaveFormatError(f"Invalid aircraft field: {name}.")
            extras[name] = value
        if extras["control"] not in ("PENDING", "OWNED", "RELEASED") or extras["wake"] not in ("L", "M", "H", "J"):
            raise SaveFormatError("Invalid aircraft control state.")
        if extras["approach_runway"] and extras["approach_runway"] not in runway_ends:
            raise SaveFormatError("Invalid approach runway.")
        if (movement_domain not in ("AIR", "SURFACE") or surface_destination_phase not in ("PARKED", "HOLD SHORT", "AT GATE", "LANDED")
                or type(landing_cleared) is not bool
                or surface_runway not in runway_ends):
            raise SaveFormatError("Invalid airport movement state.")
        valid_sectors = {sector["id"] for sector in simulation.airspace["sectors"]}
        if (sector_owner != "" and sector_owner not in valid_sectors
                or handoff_to is not None and (handoff_to not in valid_sectors or handoff_to == sector_owner)
                or game_mode_id != "fir" and (sector_owner or handoff_to)):
            raise SaveFormatError("Invalid sector ownership or handoff state.")
        if landing_cleared and movement_domain != "AIR":
            raise SaveFormatError("A surface aircraft cannot have landing clearance.")
        flight_plan = row.get("flight_plan", [])
        route_index = row.get("route_index", 0)
        navigation_mode = row.get("navigation_mode", "VECTOR")
        if (not isinstance(flight_plan, list) or len(flight_plan) > 1000
                or type(route_index) is not int or not 0 <= route_index <= len(flight_plan)
                or navigation_mode not in ("VECTOR", "ROUTE")):
            raise SaveFormatError("Invalid aircraft navigation state.")
        waypoints = []
        for point in flight_plan:
            if not isinstance(point, dict) or not isinstance(point.get("identifier"), str) or not point["identifier"]:
                raise SaveFormatError("Invalid flight plan waypoint.")
            if any(type(point.get(key)) not in (int, float) or not math.isfinite(point[key]) for key in ("x", "y")):
                raise SaveFormatError("Invalid waypoint coordinate.")
            waypoints.append(Waypoint(point["identifier"], float(point["x"]), float(point["y"])))
        if navigation_mode == "ROUTE" and route_index >= len(waypoints):
            raise SaveFormatError("Route navigation has no active waypoint.")
        history = row.get("history", [])
        if not isinstance(history, list) or len(history) > 1200:
            raise SaveFormatError("Invalid aircraft track history.")
        positions = []
        for position in history:
            if (not isinstance(position, list) or len(position) != 2
                    or any(type(value) not in (int, float) or not math.isfinite(value) for value in position)):
                raise SaveFormatError("Invalid aircraft track history point.")
            positions.append((float(position[0]), float(position[1])))
        optional_strings = ("airline_icao", "radiotelephony", "registration")
        if any(not isinstance(row.get(key, ""), str) for key in optional_strings):
            raise SaveFormatError("Invalid airline identity.")
        variant_id = row.get("aircraft_variant_id", "")
        if not isinstance(variant_id, str) or variant_id and variant_id not in simulation.aircraft_variants:
            raise SaveFormatError("Invalid aircraft variant identity.")
        restored.append(Aircraft(
            callsign=callsign, airline=row["airline"], aircraft_type=row["aircraft_type"], origin=row["origin"],
            destination=row["destination"], x=float(row["x"]), y=float(row["y"]), heading=float(row["heading"]),
            speed=float(row["speed"]), altitude=float(row["altitude"]), assigned_altitude=int(row["assigned_altitude"]),
            assigned_heading=float(row["assigned_heading"]), phase=row["phase"], arrival=row["arrival"], route=row["route"],
            airline_icao=row.get("airline_icao", ""), radiotelephony=row.get("radiotelephony", ""),
            registration=row.get("registration", ""), assigned_speed=assigned_speed,
            selected=bool(row.get("selected", False)), history=positions,
            flight_plan=waypoints, route_index=route_index, navigation_mode=navigation_mode,
            movement_domain=movement_domain, surface_destination_phase=surface_destination_phase,
            landing_cleared=landing_cleared, surface_runway=surface_runway,
            sector_owner=sector_owner, handoff_to=handoff_to,
            aircraft_variant_id=variant_id, **extras,
        ))

    if any(item["callsign"] not in callsigns for item in pending_readbacks):
        raise SaveFormatError("Pending readback references an unknown aircraft.")
    if runway_occupied_by is not None and runway_occupied_by not in callsigns:
        raise SaveFormatError("Runway occupancy references an unknown aircraft.")
    if session_state is not None and hasattr(simulation, "validate_session_references"):
        try:
            simulation.validate_session_references(session_state, restored)
        except ValueError as error:
            raise SaveFormatError(str(error)) from error

    # Commit state only after the whole payload has passed validation.
    simulation.elapsed_seconds = elapsed
    simulation.seed = seed
    simulation.simulation_date = simulation_date
    simulation._restore_game_mode(game_mode_id)
    simulation.scheduled_flights = simulation.traffic_schedule[game_mode_id]
    simulation.set_difficulty(difficulty, horizontal_nm=float(horizontal_nm), vertical_ft=vertical_ft,
                              horizon_min=float(horizon_min))
    simulation.speed_multiplier = speed_multiplier
    simulation.paused = paused
    simulation._apply_weather_state(weather_preset_id, simulation.weather_presets()[weather_preset_id])
    simulation.active_runways = list(active_runways)
    simulation.pending_runways = list(pending_runways) if pending_runways is not None else None
    simulation.aircraft = restored
    simulation.runway_occupied_by = runway_occupied_by
    simulation.communication_log = [dict(item) for item in communication_log]
    simulation.pending_readbacks = [dict(item) for item in pending_readbacks]
    simulation.schedule_index = schedule_index
    simulation.next_supplemental_seconds = next_supplemental_seconds
    simulation.supplemental_index = supplemental_index
    if session_state is not None:
        simulation.restore_session_state(session_state)
    view = payload.get("view", {})
    return view if isinstance(view, dict) else {}


def open_session(path: str | Path):
    """Create the right simulation for a save file and load it. Returns (simulation, view)."""
    from atc.config import SessionConfig
    from atc.session import PositionSession
    from atc.simulation import Simulation

    try:
        source = Path(path)
        if source.stat().st_size > MAX_SAVE_SIZE_BYTES:
            raise SaveFormatError("Save file exceeds the 25 MB size limit.")
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SaveFormatError(f"Could not read session: {error}") from error
    state = payload.get("simulation") if isinstance(payload, dict) else None
    session = state.get("session") if isinstance(state, dict) else None
    if isinstance(session, dict):
        version = payload.get("schema_version")
        layout = session.get("airport_layout") if type(version) is int and version >= 14 else SCHEMATIC_LAYOUT
        mode = layout.get("mode") if isinstance(layout, dict) else None
        if mode not in ("real", "schematic"):
            raise SaveFormatError("The save does not say which airport layout it uses.")
        try:
            simulation = PositionSession(SessionConfig.from_dict(session.get("config")), layout=mode)
        except (ValueError, TypeError, RuntimeError) as error:
            raise SaveFormatError(f"Invalid saved session configuration: {error}") from error
    else:
        simulation = Simulation()
    return simulation, load_session(simulation, path)
