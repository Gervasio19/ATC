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
