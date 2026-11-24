"""Flight Information Region (FIR) model: identities, boundaries, adjacency and point lookup.

Two separate data layers are combined here and never merged into one file:

* `data/airspace/fir_registry.json` (authored, MIT): the identity of each FIR the game knows: ICAO
  identifier, name, kind (FIR, or ARTCC for US domestic centres), how well the name is verified, and
  which boundary record (if any) draws it. It also states which FIR each playable hub lies in.
* `data/airspace/fir_boundaries.json.gz` (derived from the VATSIM VAT-Spy data project, CC BY-SA 4.0):
  boundary polygons for registry FIRs only, the adjacency computed from them, and validation results.
  Community-maintained for a flight-simulation network: approximate, not official AIP ENR 2.1 data.

A FIR whose boundary is unavailable keeps its identity and is reported, never drawn from a guess.
UIRs, TMAs, CTRs and ATC sectors are different concepts and are not represented by this module.
Qt-free; coordinates are WGS84 (lon, lat) degrees.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import gzip
import json
import math
from pathlib import Path

from atc.config import data_root

REGISTRY_PATH = data_root() / "airspace" / "fir_registry.json"
BOUNDARIES_PATH = data_root() / "airspace" / "fir_boundaries.json.gz"
KINDS = ("FIR", "ARTCC")
NAME_STATUSES = ("cross_checked", "unverified")
NM_PER_DEG = 60.0


# ---------------------------------------------------------------------- planar helpers (degrees)
def point_in_ring(lon: float, lat: float, ring) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def point_in_polygons(lon: float, lat: float, polygons) -> bool:
    """`polygons`: list of polygons, each a list of rings (outer first, then holes)."""
    for rings in polygons:
        if rings and point_in_ring(lon, lat, rings[0]) and not any(point_in_ring(lon, lat, hole) for hole in rings[1:]):
            return True
    return False


def ring_area_deg2(ring) -> float:
    return 0.5 * sum(ring[i][0] * ring[i + 1][1] - ring[i + 1][0] * ring[i][1] for i in range(len(ring) - 1))


def bbox(polygons) -> tuple[float, float, float, float]:
    xs = [p[0] for rings in polygons for ring in rings for p in ring]
    ys = [p[1] for rings in polygons for ring in rings for p in ring]
    return min(xs), min(ys), max(xs), max(ys)


def _nm(a, b, lat0: float) -> float:
    k = math.cos(math.radians(lat0))
    return math.hypot((b[0] - a[0]) * k, b[1] - a[1]) * NM_PER_DEG


def _point_segment_nm(p, a, b) -> float:
    k = math.cos(math.radians(p[1]))
    px, py = p[0] * k, p[1]
    ax, ay, bx, by = a[0] * k, a[1], b[0] * k, b[1]
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy)) * NM_PER_DEG


class _SegmentGrid:
    """Boundary segments of one polygon set, bucketed on a coarse lon/lat grid for proximity queries."""

    def __init__(self, polygons, cell: float = 1.0) -> None:
        self.cell = cell
        self.buckets: dict[tuple[int, int], list] = {}
        for rings in polygons:
            for ring in rings:
                for a, b in zip(ring, ring[1:]):
                    for key in self._keys(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])):
                        self.buckets.setdefault(key, []).append((a, b))

    def _keys(self, x0, y0, x1, y1):
        c = self.cell
        for i in range(math.floor(x0 / c), math.floor(x1 / c) + 1):
            for j in range(math.floor(y0 / c), math.floor(y1 / c) + 1):
                yield i, j

    def distance_nm(self, p, limit_nm: float) -> float:
        best = math.inf
        pad = limit_nm / NM_PER_DEG / max(0.2, math.cos(math.radians(p[1])))
        for key in self._keys(p[0] - pad, p[1] - pad, p[0] + pad, p[1] + pad):
            for a, b in self.buckets.get(key, ()):
                best = min(best, _point_segment_nm(p, a, b))
        return best


def shared_boundary_nm(first, second, tolerance_nm: float = 2.0) -> float:
    """Length (NM) of `first`'s boundary lying within `tolerance_nm` of `second`'s boundary: the shared
    border of two adjacent regions. Polygons are lists of rings in (lon, lat)."""
    ax0, ay0, ax1, ay1 = bbox(first)
    bx0, by0, bx1, by1 = bbox(second)
    pad = tolerance_nm / 30.0
    if ax0 > bx1 + pad or bx0 > ax1 + pad or ay0 > by1 + pad or by0 > ay1 + pad:
        return 0.0
    grid = _SegmentGrid(second)
    total = 0.0
    for rings in first:
        for ring in rings:
            near = [grid.distance_nm(p, tolerance_nm) <= tolerance_nm for p in ring]
            for index in range(len(ring) - 1):
                if near[index] and near[index + 1]:
                    middle = ((ring[index][0] + ring[index + 1][0]) / 2, (ring[index][1] + ring[index + 1][1]) / 2)
                    if grid.distance_nm(middle, tolerance_nm) <= tolerance_nm:
                        total += _nm(ring[index], ring[index + 1], ring[index][1])
    return total


def interior_overlap_fraction(first, second, tolerance_nm: float = 2.0) -> float:
    """Share of `first`'s boundary vertices lying strictly inside `second` (further than the tolerance
    from its boundary). Adjacent regions give ~0; overlapping regions give a clearly positive value."""
    grid = _SegmentGrid(second)
    count = inside = 0
    for rings in first:
        for ring in rings:
            for p in ring[:-1]:
                count += 1
                if point_in_polygons(p[0], p[1], second) and grid.distance_nm(p, tolerance_nm) > tolerance_nm:
                    inside += 1
    return inside / count if count else 0.0


def validate_polygons(polygons) -> list[str]:
    """Structural problems of a boundary: unclosed or degenerate rings, out-of-range coordinates."""
    problems = []
    if not polygons:
        return ["no polygons"]
    for index, rings in enumerate(polygons):
        if not rings:
            problems.append(f"polygon {index}: no rings")
            continue
        for number, ring in enumerate(rings):
            if len(ring) < 4:
                problems.append(f"polygon {index} ring {number}: fewer than 4 points")
                continue
            if tuple(ring[0]) != tuple(ring[-1]):
                problems.append(f"polygon {index} ring {number}: not closed")
            if any(not (-180.0 <= p[0] <= 180.0 and -90.0 <= p[1] <= 90.0) for p in ring):
                problems.append(f"polygon {index} ring {number}: coordinate out of range")
            if abs(ring_area_deg2(ring)) < 1e-9:
                problems.append(f"polygon {index} ring {number}: zero area")
    return problems


# ---------------------------------------------------------------------- model
@dataclass(frozen=True)
class FirRecord:
    id: str
    name: str
    kind: str
    name_status: str
    name_source: str
    boundary: str | None
    boundary_note: str = ""

    @property
    def label(self) -> str:
        """Display name such as 'Ho Chi Minh FIR (VVHM)' (US centres: 'New York ARTCC (KZNY)')."""
        return f"{self.name} ({self.id})"


@dataclass
class HubAirspace:
    icao: str
    fir: str | None
    note: str = ""


@dataclass
class AirspaceData:
    """Registry plus boundaries. Missing or invalid boundary data leaves `polygons` without that FIR and
    records the reason in `problems`; it never raises for data content, only for an unreadable registry."""
    firs: dict[str, FirRecord]
    hubs: dict[str, HubAirspace]
    polygons: dict[str, list] = field(default_factory=dict)
    adjacency: dict[str, list[str]] = field(default_factory=dict)
    provenance: dict = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def fir_for_hub(self, icao: str) -> FirRecord | None:
        hub = self.hubs.get(icao)
        return self.firs.get(hub.fir) if hub and hub.fir else None

    def boundary(self, fir_id: str):
        return self.polygons.get(fir_id)

    def neighbours(self, fir_id: str) -> list[FirRecord]:
        """FIRs sharing a boundary with `fir_id` according to the boundary data (data-driven, sorted)."""
        return [self.firs[other] for other in self.adjacency.get(fir_id, []) if other in self.firs]

    def fir_at(self, latitude: float, longitude: float) -> FirRecord | None:
        """The registry FIR whose boundary contains the point, or None (unknown, or boundary unavailable)."""
        for fir_id, polygons in sorted(self.polygons.items()):
            if point_in_polygons(longitude, latitude, polygons):
                return self.firs.get(fir_id)
        return None


def load_registry(path: Path = REGISTRY_PATH) -> tuple[dict[str, FirRecord], dict[str, HubAirspace]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    firs = {}
    for fir_id, row in raw["firs"].items():
        if row["kind"] not in KINDS:
            raise ValueError(f"{fir_id}: unknown airspace kind {row['kind']!r}.")
        if row["name_status"] not in NAME_STATUSES:
            raise ValueError(f"{fir_id}: unknown name status {row['name_status']!r}.")
        firs[fir_id] = FirRecord(fir_id, row["name"], row["kind"], row["name_status"], row.get("name_source", ""),
                                 row.get("boundary"), row.get("boundary_note", ""))
    hubs = {icao: HubAirspace(icao, row.get("fir"), row.get("note", "")) for icao, row in raw["hubs"].items()}
    for hub in hubs.values():
        if hub.fir is not None and hub.fir not in firs:
            raise ValueError(f"Hub {hub.icao} refers to unknown FIR {hub.fir}.")
    return firs, hubs


def load_airspace(registry_path: Path = REGISTRY_PATH, boundaries_path: Path = BOUNDARIES_PATH) -> AirspaceData:
    firs, hubs = load_registry(registry_path)
    data = AirspaceData(firs, hubs)
    try:
        with gzip.open(boundaries_path, "rt", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError) as error:
        data.problems.append(f"FIR boundaries unavailable: {error}")
        return data
    data.provenance = raw.get("provenance", {})
    for fir_id, record in firs.items():
        if record.boundary is None:
            continue
        polygons = raw.get("boundaries", {}).get(record.boundary)
        if polygons is None:
            data.problems.append(f"{fir_id}: boundary record {record.boundary} missing from the boundary file")
            continue
        problems = validate_polygons(polygons)
        if problems:
            data.problems.append(f"{fir_id}: boundary rejected ({'; '.join(problems[:3])})")
            continue
        data.polygons[fir_id] = polygons
    for fir_id, others in raw.get("adjacency", {}).items():
        if fir_id in data.polygons:
            data.adjacency[fir_id] = sorted(other for other in others if other in data.polygons)
    return data


_CACHE: AirspaceData | None = None


def airspace() -> AirspaceData:
    """Process-wide cached airspace data (read-only)."""
    global _CACHE
    if _CACHE is None:
        _CACHE = load_airspace()
    return _CACHE
