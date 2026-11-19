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
