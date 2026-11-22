"""Operational capabilities of an airport layout, per mode and per runway (Qt-free, read only).

The importer's classification (`validation.status`, `validation.tower_playable`) is the data-quality
verdict on the whole layout and is never changed here. This module derives from the same validation
record (and the layout's runway records) three separate things:

1. Runway geometry verification status, per runway:
   * `passed`            - every comparison with the reference passed;
   * `failed_reference`  - at least one comparison failed;
   * `not_in_layout`     - the runway is in the reference but not mapped.

2. Individual runway operational availability, per runway:
   * take-off and landing: only on runways whose geometry passed (and only on ends the validator found
     usable for both arrivals and departures);
   * crossing and occupancy (taxi routes cross it, runway occupancy is tracked on it): only when the
     runway's physical position is reliable enough to model where it is and what it occupies:
       - `confirmed`: geometry passed;
       - `position_confirmed_extent_disputed`: the comparison failed, but every reference end lies
         within half the mapped runway width of the mapped centreline (laterally) and within the
         mapped runway's length (+10 m) (longitudinally). So the mapped runway covers the reference
         runway, and treating the mapped area as the runway is conservative. The largest lateral
         discrepancy is carried as a position uncertainty and added to the runway's separation
         envelope;
       - `unreliable`: anything else, including reference ends that are not available. The runway
         never takes part in crossings or occupancy: taxi routes never enter it;
       - `not_in_layout`: a reference runway that is not mapped. It cannot be crossed in the simulation,
         so every taxi edge that comes within its separation envelope (taken from the reference
         geometry) is closed to taxi routes.

3. Mode availability:
   * ground movement - every taxi-network check passed (no critical finding other than the runway-local
     `runway_geometry` / `runway_missing`);
   * runway operations - at least one runway end usable for take-off and landing;
   * tower - `available` (no critical finding); `restricted` (only runway-local findings, ground
     available, a usable end, and every excluded runway either crossable or closed off); `unavailable`
     otherwise, including when a mapped runway's position is `unreliable`: the taxi network around a
     runway whose real position is unknown cannot be trusted;
   * approach - real runways where one passed, otherwise `schematic`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

# Critical findings that concern one runway only (see atc/airportdata/validate.py).
RUNWAY_LOCAL_FINDINGS = ("runway_geometry", "runway_missing")

AVAILABLE, RESTRICTED, UNAVAILABLE, SCHEMATIC = "available", "restricted", "unavailable", "schematic"
VERIFIED_REAL, UNVERIFIED_REAL = "verified_real", "unverified_real"
PASSED, FAILED_REFERENCE, NOT_IN_LAYOUT = "passed", "failed_reference", "not_in_layout"
CONFIRMED, EXTENT_DISPUTED, UNRELIABLE = "confirmed", "position_confirmed_extent_disputed", "unreliable"

EXTENT_SLACK_M = 10.0              # a reference end may lie this far beyond the mapped runway end
DEFAULT_WIDTH_M = 45.0             # mapped width when the layout gives none
EARTH_M = 6371008.8


@dataclass(frozen=True)
class Capability:
    state: str                       # available | restricted | unavailable | schematic
    reason: str = ""

    @property
    def usable(self) -> bool:
        return self.state in (AVAILABLE, RESTRICTED)


@dataclass(frozen=True)
class RunwayCapability:
    runway: str
    geometry: str                    # passed | failed_reference | not_in_layout
    position: str                    # confirmed | position_confirmed_extent_disputed | unreliable | not_in_layout
    takeoff_landing: bool
    crossing_occupancy: bool
    position_uncertainty_m: float    # largest lateral reference discrepancy (0 when confirmed)
    reason: str = ""


@dataclass(frozen=True)
class AirportCapabilities:
    icao: str
    classification: str              # the importer's status, unchanged
    geometry: str                    # verified_real | unverified_real | schematic
    runways: dict = field(default_factory=dict)            # runway id -> RunwayCapability
    missing_runways: tuple = ()      # in the reference, not in the layout
    excluded_runways: dict = field(default_factory=dict)   # runway id -> reason (never used for take-off/landing)
    usable_ends: tuple = ()          # ends of passing runways usable for both arrivals and departures
    ground: Capability = Capability(UNAVAILABLE)
    runway_operations: Capability = Capability(UNAVAILABLE)
    tower: Capability = Capability(UNAVAILABLE)
    approach: Capability = Capability(SCHEMATIC)

    @property
    def runway_status(self) -> dict:
        """runway id -> geometry verification status (mapped runways)."""
        return {rid: rc.geometry for rid, rc in self.runways.items() if rc.geometry != NOT_IN_LAYOUT}

    def notices(self) -> list[str]:
        """Plain statements about what is restricted and why (setup screen, briefing, radar)."""
        notes = []
        if self.geometry == UNVERIFIED_REAL:
            notes.append(f"{self.icao}: airport layout from OpenStreetMap, not checked against an official publication.")
        for runway in self.missing_runways:
            notes.append(f"Runway {runway} is not in the airport layout (it exists in the reference data): it is "
                         "not drawn or used, and taxiways leading onto it are closed.")
        for runway, reason in sorted(self.excluded_runways.items()):
            rc = self.runways.get(runway)
            tail = ("It is still a runway: crossing it needs a clearance." if rc and rc.crossing_occupancy
                    else "Its position is not reliable: it is never crossed.")
            notes.append(f"Runway {runway} is not used for take-off or landing: {reason}. {tail}")
        return notes


def _xy(lat: float, lon: float, lat0: float, lon0: float) -> tuple[float, float]:
    """Metres east/north of (lat0, lon0) (local equirectangular plane; runway-sized distances)."""
    return (math.radians(lon - lon0) * EARTH_M * math.cos(math.radians(lat0)), math.radians(lat - lat0) * EARTH_M)


def runway_position(runway: dict, comparisons: list[dict]) -> tuple[str, float, str]:
    """(position status, lateral uncertainty m, reason) of a mapped runway whose comparison failed, from
    its mapped ends and the reference end positions recorded in the comparisons."""
    lo, hi = runway["designators"]
    ends = runway["ends"]
    lat0, lon0 = ends[lo]["lat"], ends[lo]["lon"]
    a, b = _xy(ends[lo]["lat"], ends[lo]["lon"], lat0, lon0), _xy(ends[hi]["lat"], ends[hi]["lon"], lat0, lon0)
    length = math.dist(a, b)
    if length < 1.0:
        return UNRELIABLE, math.inf, "the mapped runway has no length"
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    half_width = float(runway.get("width_m") or DEFAULT_WIDTH_M) / 2.0
    seen, worst = set(), 0.0
    for item in comparisons:
        if not item["check"].startswith("end ") or not item["check"].endswith(" position"):
            continue
        reference = item.get("reference")
        if reference is None:
            return UNRELIABLE, math.inf, "the reference end positions are not available"
        x, y = _xy(reference[0], reference[1], lat0, lon0)
        along = (x - a[0]) * ux + (y - a[1]) * uy
        lateral = abs(-(x - a[0]) * uy + (y - a[1]) * ux)
        if lateral > half_width:
            return UNRELIABLE, lateral, (f"a reference end lies {lateral:.0f} m from the mapped centreline "
                                         f"(more than half the runway width)")
        if not -EXTENT_SLACK_M <= along <= length + EXTENT_SLACK_M:
            return UNRELIABLE, lateral, "the reference runway extends beyond the mapped runway"
        worst = max(worst, lateral)
        seen.add(item["check"])
    if len(seen) < 2:
        return UNRELIABLE, math.inf, "the reference does not give both end positions"
    return EXTENT_DISPUTED, worst, ""


def capabilities_from_validation(icao: str, validation: dict | None, problem: str = "",
                                 runways: list | None = None) -> AirportCapabilities:
    """`runways` are the layout's runway records (`document["runways"]`); without them a failing runway's
    position cannot be assessed and is treated as unreliable."""
    if validation is None:
        reason = problem or f"{icao}: no airport layout is shipped."
        return AirportCapabilities(icao, "missing", "schematic",
                                   ground=Capability(UNAVAILABLE, reason), runway_operations=Capability(UNAVAILABLE, reason),
                                   tower=Capability(UNAVAILABLE, f"Tower is not available at {icao}: {reason}"),
                                   approach=Capability(SCHEMATIC, reason))
    status = validation.get("status", "")
    critical = list(validation.get("critical", []))
    comparisons = validation.get("runway_comparisons", [])
    geometry_status: dict[str, str] = {}
    for item in comparisons:
        ok = bool(item.get("pass")) and geometry_status.get(item["runway"], PASSED) == PASSED
        geometry_status[item["runway"]] = PASSED if ok else FAILED_REFERENCE
    layout_runways = {runway["id"]: runway for runway in (runways or [])}
    missing = tuple(sorted(item.get("runway", "") for item in critical if item.get("code") == "runway_missing"))
    end_capabilities = validation.get("inventory", {}).get("runway_end_capabilities", {})
    usable = tuple(sorted(end for end, record in end_capabilities.items()
                          if geometry_status.get(record.get("runway")) == PASSED
                          and record.get("arrival") and record.get("departure")))
    usable_runways = {end_capabilities[end]["runway"] for end in usable}

    runway_caps: dict[str, RunwayCapability] = {}
    excluded: dict[str, str] = {}
    for runway_id, result in sorted(geometry_status.items()):
        if result == PASSED:
            runway_caps[runway_id] = RunwayCapability(runway_id, PASSED, CONFIRMED, runway_id in usable_runways,
                                                      True, 0.0)
            continue
        excluded[runway_id] = "its geometry does not match the reference (validation)"
        mine = [item for item in comparisons if item["runway"] == runway_id]
        if runway_id in layout_runways:
            position, uncertainty, why = runway_position(layout_runways[runway_id], mine)
        else:
            position, uncertainty, why = UNRELIABLE, math.inf, "the layout's runway record was not supplied"
        crossable = position == EXTENT_DISPUTED
        reason = ("geometry failed the reference comparison; its position agrees with the reference and the mapped "
                  "runway covers the reference runway, so it is crossed and occupied as mapped"
                  if crossable else f"geometry failed the reference comparison and its position is unreliable: {why}")
        runway_caps[runway_id] = RunwayCapability(runway_id, FAILED_REFERENCE, position, False, crossable,
                                                  uncertainty if crossable else math.inf, reason)
    for runway_id in missing:
        runway_caps[runway_id] = RunwayCapability(runway_id, NOT_IN_LAYOUT, NOT_IN_LAYOUT, False, False, math.inf,
                                                  "in the reference but not in the layout; taxi edges within its "
                                                  "separation envelope are closed")
    official = any((item.get("reference_source") or {}).get("tier") == "official" for item in comparisons)
    geometry = VERIFIED_REAL if status == "verified" and official else UNVERIFIED_REAL

    blocking = [item for item in critical if item.get("code") not in RUNWAY_LOCAL_FINDINGS]
    if blocking:
        text = "; ".join(sorted({item.get("message", item.get("code", "")) for item in blocking}))
        ground = Capability(UNAVAILABLE, f"the taxi network failed validation: {text}")
    else:
        ground = Capability(AVAILABLE)
    if usable:
        runway_operations = Capability(RESTRICTED if excluded or missing else AVAILABLE)
    else:
        runway_operations = Capability(UNAVAILABLE, "no runway passed every geometry check against the reference "
                                                    "with an end usable for both arrivals and departures")
    unreliable = sorted(rid for rid, rc in runway_caps.items() if rc.position == UNRELIABLE)
    if validation.get("tower_playable") and not critical:
        tower = Capability(AVAILABLE)
    elif not ground.usable:
        tower = Capability(UNAVAILABLE, f"Tower is not available at {icao}: {ground.reason}. "
                                        "Approach and En-route remain available.")
    elif not runway_operations.usable:
        detail = "; ".join(item.get("message", "") for item in critical)
        tower = Capability(UNAVAILABLE, f"Tower is not available at {icao}: {runway_operations.reason} ({detail}). "
                                        "Approach and En-route remain available.")
    elif unreliable:
        tower = Capability(UNAVAILABLE, f"Tower is not available at {icao}: the position of runway "
                                        f"{', '.join(unreliable)} is not reliable, so crossings, occupancy and taxiing "
                                        "near it cannot be modelled safely. Approach and En-route remain available.")
    else:
        parts = []
        if excluded:
            parts.append(f"{', '.join(sorted(excluded))} failed the runway geometry check and "
                         f"{'is' if len(excluded) == 1 else 'are'} not used for take-off or landing (position "
                         "confirmed: still a runway for crossings)")
        if missing:
            parts.append(f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} not in the airport layout "
                         "(taxiways leading onto it are closed)")
        used = ", ".join(sorted(usable_runways))
        tower = Capability(RESTRICTED, f"Tower at {icao} uses runway{'s' if ',' in used else ''} {used} only: "
                                       f"{'; '.join(parts)}.")
    if any(geometry_status.get(record.get("runway")) == PASSED and record.get("arrival")
           for record in end_capabilities.values()):
        approach = Capability(RESTRICTED if excluded or missing else AVAILABLE)
    else:
        approach = Capability(SCHEMATIC, f"No runway of {icao} passed the runway geometry checks, so its real runway "
                                         "geometry is not used: the Approach scope shows the schematic runway "
                                         "(position unverified).")
    return AirportCapabilities(icao, status, geometry, runway_caps, missing, excluded, usable,
                               ground, runway_operations, tower, approach)


# ---------------------------------------------------------------------------------------------- blocks
@dataclass(frozen=True)
class OperationalBlocks:
    """What the taxi router and ground control must keep aircraft out of, derived from the capabilities."""
    runways: frozenset = frozenset()          # mapped runways never entered by a taxi route
    edges: frozenset = frozenset()            # taxi edges closed to routes (within a missing runway's envelope)
    uncertainty_m: dict = field(default_factory=dict)   # runway id -> extra envelope margin (m)
    notes: tuple = ()


def envelope_half_width_m(width_m: float, baseline_m: float, buffer_m: float, largest_half_span_m: float) -> float:
    """Distance from a runway centreline within which a taxiing aircraft would be inside the runway's
    separation envelope: the 60 m baseline, or half the runway width + the largest half wingspan + the
    clearance buffer when larger."""
    return max(baseline_m, width_m / 2.0 + largest_half_span_m + buffer_m)


def operational_blocks(capabilities: AirportCapabilities, surface, project, reference_runways: list,
                       half_width_m) -> OperationalBlocks:
    """Blocks for one airport. `reference_runways` are the reference records (designators, ends lat/lon,
    width_m) used to place runways that are not in the layout; `half_width_m(width_m)` gives the envelope
    half-width (see envelope_half_width_m). `surface` is the AirportSurface in world NM, `project` its
    projection."""
    nm_m = 1852.0
    runways = frozenset(rid for rid, rc in capabilities.runways.items()
                        if rc.geometry != NOT_IN_LAYOUT and not rc.crossing_occupancy)
    uncertainty = {rid: rc.position_uncertainty_m for rid, rc in capabilities.runways.items()
                   if rc.crossing_occupancy and rc.position_uncertainty_m > 0}
    closed, notes = set(), []
    for runway_id in capabilities.missing_runways:
        record = next((r for r in reference_runways if "/".join(sorted(r["designators"])) == "/".join(
            sorted(runway_id.split("/")))), None)
        if record is None or len(record.get("ends", {})) != 2:
            notes.append(f"Runway {runway_id} is missing from the layout and the reference gives no end positions: "
                         "it cannot be placed.")
            continue
        (a, b) = (project(*record["ends"][d]) for d in record["designators"])
        limit = half_width_m(float(record.get("width_m") or DEFAULT_WIDTH_M)) / nm_m
        dx, dy = b[0] - a[0], b[1] - a[1]
        length2 = dx * dx + dy * dy or 1e-18

        def distance(p):
            t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2))
            return math.hypot(p[0] - (a[0] + dx * t), p[1] - (a[1] + dy * t))
        names = set()
        for edge in surface.edges.values():
            if edge.kind not in ("taxiway", "taxilane", "stand"):
                continue
            for p, q in zip(edge.points, edge.points[1:]):
                steps = max(1, int(math.hypot(q[0] - p[0], q[1] - p[1]) * nm_m / 5.0))
                if any(distance((p[0] + (q[0] - p[0]) * i / steps, p[1] + (q[1] - p[1]) * i / steps)) < limit
                       for i in range(steps + 1)):
                    closed.add(edge.id)
                    names.add(edge.ref or "unnamed")
                    break
        if names:
            notes.append(f"Taxiways {', '.join(sorted(names))} are closed: they lead within the separation envelope of "
                         f"runway {runway_id}, which is not in the airport layout.")
    return OperationalBlocks(runways, frozenset(closed), uncertainty, tuple(notes))
