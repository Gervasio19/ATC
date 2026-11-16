"""Read-only access to bundled airport/runway data and airport compatibility checks."""
from __future__ import annotations

import math
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def database_path() -> Path:
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    return root / "data" / "aviation.sqlite3"


class AirportDatabase:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else database_path()

    def lookup(self, identifier: str) -> dict | None:
        key = identifier.strip().upper()
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM airport WHERE ident=? OR icao=? OR iata=? ORDER BY (ident=?) DESC LIMIT 1",
                             (key, key, key, key)).fetchone()
            if row is None:
                return None
            airport = dict(row)
            airport["runways"] = [dict(r) for r in db.execute(
                "SELECT * FROM runway WHERE airport_ident=? AND closed=0 ORDER BY length_ft DESC", (airport["ident"],))]
            return airport

    def metadata(self) -> dict[str, str]:
        with closing(sqlite3.connect(self.path)) as db:
            return dict(db.execute("SELECT key,value FROM metadata"))


def great_circle_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radians = math.radians
    a = math.sin(radians(lat2 - lat1) / 2) ** 2 + math.cos(radians(lat1)) * math.cos(radians(lat2)) * math.sin(radians(lon2 - lon1) / 2) ** 2
    return 3440.065 * 2 * math.asin(math.sqrt(min(1.0, a)))


def initial_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial great-circle bearing from the low end to the high end of a runway."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    delta_lon = math.radians(lon2 - lon1)
    y = math.sin(delta_lon) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(delta_lon)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def runway_end_headings(runways: list[dict]) -> dict[str, float]:
    """Return geographic headings for runway ends with valid surveyed endpoints."""
    ends = {}
    for runway in runways:
        required = ("le_ident", "he_ident", "le_latitude", "le_longitude", "he_latitude", "he_longitude")
        if any(runway.get(key) is None for key in required):
            continue
        low_to_high = initial_bearing_deg(runway["le_latitude"], runway["le_longitude"],
                                          runway["he_latitude"], runway["he_longitude"])
        ends[runway["le_ident"]] = low_to_high
        ends[runway["he_ident"]] = (low_to_high + 180) % 360
    return ends


def check_compatibility(variant: dict, airport: dict) -> tuple[bool, str]:
    """Conservative screening only; actual performance depends on weight/weather/configuration."""
    available = [runway for runway in airport.get("runways", []) if runway.get("length_ft") and runway.get("width_ft")]
    if not available:
        return False, "No open runway with usable dimensions in the bundled dataset."
    required_length = variant.get("minimum_runway_length_ft")
    required_width = variant.get("minimum_runway_width_ft")
    surface = set(variant.get("allowed_surfaces", ["ASP", "CON", "PEM"]))
    for runway in available:
        runway_surface = (runway.get("surface") or "").upper()
        if runway["length_ft"] >= required_length and runway["width_ft"] >= required_width and runway_surface in surface:
            return True, f"Passes approximate runway screen on {runway.get('le_ident') or runway['id']} ({runway['length_ft']} ft)."
    return False, "No runway passes the approximate length, width and surface screen."
