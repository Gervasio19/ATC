"""Qt-free radar display rules: scope zoom limits, scale bands (level of detail), layer visibility and
track ownership classes.

Everything here is presentation policy. It never changes who may be instructed: command authority stays
with the session's ownership rules (`PositionSession._owned`). Visible is not controllable.
"""
from __future__ import annotations

from dataclasses import dataclass

from atc.config import profiles

# ---------------------------------------------------------------------- scale bands
# Upper range limit (NM, inclusive) of each band, closest first.
BANDS = (("airport", 15.0), ("terminal", 80.0), ("area", 400.0), ("regional", float("inf")))
BAND_NAMES = tuple(name for name, _ in BANDS)


def band_for(range_nm: float) -> str:
    for name, upper in BANDS:
        if range_nm <= upper:
            return name
    return BANDS[-1][0]


# Which map layers are drawn in each band. Aircraft are always drawn; their labels follow label_detail().
LAYERS = ("land", "land_detail", "lakes", "borders", "fir_controlling", "fir_neighbours", "fir_labels",
          "neighbour_fir_labels", "control_area", "gameplay_fixes", "airports", "airport_labels")
_VISIBLE = {
    "airport":  {"land", "land_detail", "borders", "fir_controlling", "fir_neighbours", "control_area",
                 "gameplay_fixes"},
    "terminal": {"land", "land_detail", "lakes", "borders", "fir_controlling", "fir_neighbours", "fir_labels",
                 "control_area", "gameplay_fixes", "airports", "airport_labels"},
    "area":     {"land", "land_detail", "lakes", "borders", "fir_controlling", "fir_neighbours", "fir_labels",
                 "neighbour_fir_labels", "control_area", "gameplay_fixes", "airports", "airport_labels"},
    "regional": {"land", "lakes", "borders", "fir_controlling", "fir_neighbours", "fir_labels",
                 "neighbour_fir_labels", "control_area", "airports"},
}
DETAIL_COAST_MAX_NM = 300.0     # beyond this range the 1:10m coastline gives way to the 1:50m one


def layer_visible(layer: str, range_nm: float) -> bool:
    if layer not in LAYERS:
        raise ValueError(f"Unknown radar layer: {layer}.")
    if layer == "land_detail" and range_nm > DETAIL_COAST_MAX_NM:
        return False
    return layer in _VISIBLE[band_for(range_nm)]


def simplify_level(range_nm: float, view_px: float) -> int:
    """Level of detail (index into atc.basemap.SIMPLIFY_NM) whose tolerance stays below ~1.5 px."""
    from atc.basemap import SIMPLIFY_NM
    nm_per_px = range_nm / max(1.0, view_px * 0.46)
    level = 0
    for index, tolerance in enumerate(SIMPLIFY_NM):
        if tolerance <= nm_per_px * 1.5:
            level = index
    return level


# ---------------------------------------------------------------------- zoom limits
@dataclass(frozen=True)
class ZoomLimits:
    minimum_nm: int
    maximum_nm: int
    default_nm: int
    basis: str            # how the maximum was derived, for the report and tooltips


def zoom_limits(position: str | None, default_nm: float, area_radius_nm: float | None = None,
                fir_extent_nm: float | None = None, minimum_nm: int = 2) -> ZoomLimits:
    """Closest and widest range for a scope, from `gameplay_profiles.json` `radar_view`.

    maximum = clamp(extent x factor, floor, cap), where the extent is the scope's own area (Tower 14 NM,
    Approach 40 NM terminal area, En-route the control area or, if larger, the controlling FIR's extent from
    the hub). Sessions without a position (legacy scenarios) keep the previous ladder (default x 3)."""
    default = max(minimum_nm, int(round(default_nm)))
    config = profiles().get("radar_view", {}).get(position or "", None)
    if config is None or area_radius_nm is None:
        return ZoomLimits(max(minimum_nm, default // 8), default * 3, default, "default x 3 (legacy)")
    extent, basis = float(area_radius_nm), "control area"
    if config.get("use_fir_extent") and fir_extent_nm and fir_extent_nm > extent:
        extent, basis = float(fir_extent_nm), "controlling FIR"
    maximum = int(round(min(config["max_cap_nm"], max(config["max_floor_nm"], extent * config["max_factor"]))))
    lowest = max(minimum_nm, int(config.get("min_nm", minimum_nm)))
    return ZoomLimits(lowest, max(maximum, default), default,
                      f"{basis} {extent:.0f} NM x {config['max_factor']} (floor {config['max_floor_nm']}, "
                      f"cap {config['max_cap_nm']})")


def fir_extent_nm(polygons_nm) -> float:
    """Farthest boundary point of a projected FIR from the hub (NM)."""
    return max((x * x + y * y) ** 0.5 for rings in polygons_nm for ring in rings for x, y in ring)


# ---------------------------------------------------------------------- track ownership
CONTROLLED, INBOUND, TRANSFERRED, OUTSIDE = "controlled", "inbound", "transferred", "outside"
OWNERSHIP_TAGS = {CONTROLLED: "", INBOUND: "HO", TRANSFERRED: "XFR", OUTSIDE: "OUT"}
OWNERSHIP_TEXT = {
    CONTROLLED: "Under your control",
    INBOUND: "Inbound: handoff offered, not yet on your frequency",
    TRANSFERRED: "Transferred: on the next unit's frequency, leaving your airspace",
    OUTSIDE: "Outside your airspace: shown for awareness only",
}


def ownership(control: str, distance_nm: float, area_radius_nm: float) -> str:
    """Display class of a track. OWNED is the only class that accepts instructions; PENDING tracks accept
    only the handoff acceptance (both exactly as the session already enforces)."""
    if control == "OWNED":
        return CONTROLLED
    if control == "PENDING":
        return INBOUND
    return OUTSIDE if distance_nm > area_radius_nm else TRANSFERRED


LABEL_DETAILS = ("full", "short", "callsign", "none")


def label_detail(band: str, ownership_class: str, selected: bool) -> str:
    """'full' (data block), 'short' (callsign + level), 'callsign' or 'none' (symbol only). Fewer lines for
    traffic that is not the player's as the view widens, so the controlled picture stays readable; in the
    regional overview only the player's own traffic keeps a callsign. The selected aircraft always keeps
    its full block."""
    if selected:
        return "full"
    if band == "regional":
        return "callsign" if ownership_class in (CONTROLLED, INBOUND) else "none"
    if ownership_class == CONTROLLED:
        return "full"
    if ownership_class == INBOUND:
        return "short" if band == "area" else "full"
    return "short"
