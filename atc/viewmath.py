"""Qt-free view helpers: zoom ladder, zoom labels and colour contrast."""
from __future__ import annotations

import math

# Radar range steps in whole nautical miles. Every wheel notch moves exactly one step, so the
# displayed value is always the true range and never needs rounding.
RANGE_STEPS = (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 60, 80, 100, 120, 150, 170, 200, 250, 300, 400, 500,
               600, 800, 1000, 1200, 1500)


def zoom_ladder(default_range_nm: float, minimum: int = 2, maximum: int | None = None,
                lowest: int | None = None) -> list[int]:
    """Whole-NM ranges available around a position's default range.

    Without `maximum` / `lowest` the ladder runs from an eighth to three times the default (the original
    behaviour). Position sessions pass limits derived from their scope (atc.radarmodel.zoom_limits).
    `minimum` lowers the closest step (1 NM when a real airport layout is shown in Tower)."""
    default = max(minimum, int(round(default_range_nm)))
    low = max(minimum, default // 8) if lowest is None else max(minimum, min(int(lowest), default))
    if maximum is None:
        high = default * 3
    else:   # the widest ladder step not beyond the derived maximum, never below the default
        high = max([default] + [step for step in RANGE_STEPS if step <= maximum])
    steps = set(RANGE_STEPS) | ({1} if minimum <= 1 else set())
    return sorted({step for step in steps if low <= step <= high} | {default})


def step_range(current_nm: float, steps: int, ladder: list[int]) -> int:
    """Move `steps` notches along the ladder (positive = zoom in = smaller range)."""
    nearest = min(range(len(ladder)), key=lambda index: abs(ladder[index] - current_nm))
    return ladder[max(0, min(len(ladder) - 1, nearest - steps))]


def zoom_percent(default_range_nm: float, range_nm: float) -> int:
    return int(round(default_range_nm / range_nm * 100))


def zoom_label(default_range_nm: float, range_nm: float) -> str:
    """Readable zoom indicator such as 'RANGE 40 NM · 100%': integers only."""
    return f"RANGE {int(round(range_nm))} NM · {zoom_percent(default_range_nm, range_nm)}%"


def ring_step(range_nm: float) -> int:
    """Range-ring spacing giving roughly three to six rings on screen."""
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200):
        if range_nm / step <= 6:
            return step
    return 200


def _channel(value: int) -> float:
    scaled = value / 255.0
    return scaled / 12.92 if scaled <= 0.03928 else ((scaled + 0.055) / 1.055) ** 2.4


def rgb(colour: str) -> tuple[int, int, int]:
    colour = colour.lstrip("#")
    return int(colour[0:2], 16), int(colour[2:4], 16), int(colour[4:6], 16)


def contrast_ratio(first: str, second: str) -> float:
    """WCAG relative-luminance contrast ratio between two #rrggbb colours."""
    def luminance(colour: str) -> float:
        red, green, blue = rgb(colour)
        return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)

    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def colour_distance(first: str, second: str) -> float:
    """Simple perceptual-ish distance (0-765 scale, weighted RGB) used to keep track colours distinct."""
    r1, g1, b1 = rgb(first)
    r2, g2, b2 = rgb(second)
    mean = (r1 + r2) / 2
    return (((2 + mean / 256) * (r1 - r2) ** 2 + 4 * (g1 - g2) ** 2 + (2 + (255 - mean) / 256) * (b1 - b2) ** 2) ** 0.5)


HEADING_VECTOR_MIN_PX = 70.0        # never shorter than this on screen, so the direction is always legible
HEADING_VECTOR_MAX_FRACTION = 0.4   # never longer than this share of the smaller radar dimension


def heading_vector(x: float, y: float, heading_deg: float, speed_kt: float, minutes: float,
                   scale_px_per_nm: float, view_px: float) -> tuple[float, float, float]:
    """End point (NM east, NM north) and length (NM) of an assigned-heading projection.

    The nominal length is the distance flown in `minutes` at the current ground speed, clamped to a
    readable on-screen length so the line works at every zoom level. The direction is exactly the
    heading: 0 is north, 90 east (screen y grows downward, the caller flips it).
    """
    scale = max(1e-6, scale_px_per_nm)
    nominal_px = max(0.0, speed_kt) / 60.0 * max(0.0, minutes) * scale
    upper = max(HEADING_VECTOR_MIN_PX, view_px * HEADING_VECTOR_MAX_FRACTION)
    length_nm = min(max(nominal_px, HEADING_VECTOR_MIN_PX), upper) / scale
    angle = math.radians(heading_deg % 360.0)
    return x + math.sin(angle) * length_nm, y + math.cos(angle) * length_nm, length_nm
