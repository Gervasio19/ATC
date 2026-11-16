"""Deterministic arrival sequencing assistance for the prototype traffic picture.

Spacing values are configurable gameplay advisories built from coarse wake
categories. They are not regulatory separation minima or real-world ATC advice.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class ArrivalSlot:
    callsign: str
    raw_eta_min: float
    sequence_eta_min: float
    delay_min: float
    wake: str
    required_spacing_nm: float


_SPACING_NM = {
    "J": {"J": 5.0, "H": 5.0, "M": 6.0, "L": 6.0},
    "H": {"J": 4.0, "H": 4.0, "M": 5.0, "L": 5.0},
    "M": {"J": 3.0, "H": 3.0, "M": 3.0, "L": 4.0},
    "L": {"J": 3.0, "H": 3.0, "M": 3.0, "L": 3.0},
}


def sequence_arrivals(aircraft: Iterable, variants: dict[str, dict], *,
                      visibility_km: float = 10.0, runway_occupied_by: str | None = None,
                      limit: int = 6, destinations: tuple[str, ...] = ("VVTS", "SGN"),
                      phases: tuple[str, ...] = ("ARRIVAL", "FINAL")) -> list[ArrivalSlot]:
    """Estimate runway-arrival order and minimum wake/visibility spacing.

    ETA is a straight-line, constant-ground-speed estimate with a 2 NM final
    segment allowance. A coarse wake matrix and reduced-visibility multiplier
    provide useful controller-facing ordering without claiming procedure-grade
    separation or trajectory prediction.
    """
    candidates = []
    for plane in aircraft:
        if (plane.movement_domain != "AIR" or plane.phase not in phases
                or plane.destination not in destinations or plane.callsign == runway_occupied_by):
            continue
        speed = max(90.0, float(plane.speed))
        eta = max(0.0, ((plane.x * plane.x + plane.y * plane.y) ** 0.5 - 2.0) / speed * 60.0)
        variant = variants.get(plane.aircraft_variant_id, {})
        wake = variant.get("wake", "M")
        candidates.append((eta, plane.callsign, wake, speed))
    candidates.sort(key=lambda row: (row[0], row[1]))

    visibility_factor = 1.0 if visibility_km >= 5.0 else 1.25 if visibility_km >= 2.0 else 1.5
    slots: list[ArrivalSlot] = []
    previous_eta: float | None = None
    previous_wake = "M"
    for index, (raw_eta, callsign, wake, speed) in enumerate(candidates[:limit]):
        spacing = 0.0
        sequence_eta = raw_eta
        if index:
            spacing = _SPACING_NM.get(previous_wake, _SPACING_NM["M"]).get(wake, 4.0) * visibility_factor
            interval_min = spacing / speed * 60.0
            sequence_eta = max(raw_eta, (previous_eta or 0.0) + interval_min)
        elif runway_occupied_by:
            # A departure or another non-sequenced movement currently holds the runway.
            sequence_eta += 1.5
        slots.append(ArrivalSlot(callsign, raw_eta, sequence_eta,
                                 max(0.0, sequence_eta - raw_eta), wake, spacing))
        previous_eta = sequence_eta
        previous_wake = wake
    return slots
