"""Small deterministic navigation primitives used by the prototype."""

from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Waypoint:
    identifier: str
    x: float
    y: float

    def to_dict(self) -> dict:
        return {"identifier": self.identifier, "x": self.x, "y": self.y}


def distance_nm(x1: float, y1: float, x2: float, y2: float) -> float:
    return math.hypot(x2 - x1, y2 - y1)


def bearing_to(x1: float, y1: float, x2: float, y2: float) -> float:
    """Return local-grid bearing in degrees clockwise from north."""
    return math.degrees(math.atan2(x2 - x1, y2 - y1)) % 360.0


def turn_delta(current: float, target: float) -> float:
    """Signed shortest turn from `current` to `target` in degrees: negative is left, positive right.

    An exact reversal (180 degrees) resolves to a left turn. Flight dynamics, clearance phrasing and
    the radar's heading vector all use this one rule so they can never disagree.
    """
    return (target - current + 180.0) % 360.0 - 180.0


def turn_direction(current: float, target: float) -> str:
    return "left" if turn_delta(current, target) < 0 else "right"


@dataclass(frozen=True)
class IlsRecord:
    """ILS parameters for one runway end, exactly as given by a navigation data source (a REAL ILS).

    Nothing here is ever derived from runway geometry: frequency, localizer course and glide-slope
    values must come from the source. `glide_slope_deg` / `threshold_crossing_height_ft` may be absent
    (localizer only); then no glide path is shown. Records are validated by atc.ils.validate_real; an
    invalid record makes ILS unavailable for its runway end (it never falls back to a simulated ILS).
    Simulated ILS (atc/ils.py) is a separate provider and never produces an IlsRecord.
    """
    icao: str
    runway_end: str
    frequency_mhz: float
    localizer_course_deg: float          # true course
    glide_slope_deg: float | None = None
    threshold_crossing_height_ft: float | None = None
    source: str = ""
    provenance: str = ""                 # publication / data cycle the values were taken from, when known


def bundled_ils_records(icao: str) -> list[IlsRecord]:
    """ILS records in the bundled navigation data for `icao`.

    The bundled navigation data (data/navigation_points.json and the OurAirports airport and runway
    snapshot in data/aviation.sqlite3) contains no ILS, localizer or glide-slope records, so this returns
    an empty list for every airport. It is the single place a future, sourced ILS dataset plugs in.
    """
    return []
