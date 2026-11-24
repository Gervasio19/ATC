"""Radar geography: the basemap and FIR boundaries projected onto a hub's local radar plane.

Qt-free. The projection is the radar's own (`World.project`): azimuthal equidistant around the airport
reference point, x east and y north in NM, so map and traffic share one coordinate system. Source data are
clipped to a box around the hub before projection (the projection distorts strongly far away), and every
layer is kept at several simplification tolerances for level of detail.

Data: `data/geo/basemap.json.gz` (Natural Earth, public domain) and the FIR layer from `atc.airspace`.
A missing or unreadable file yields an empty layer and a recorded problem; nothing is substituted.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import gzip
import json
import math
from pathlib import Path

from atc.config import data_root

BASEMAP_PATH = data_root() / "geo" / "basemap.json.gz"
EARTH_RADIUS_NM = 3440.065
CLIP_HALF_DEG = 35.0                 # source data kept within this many degrees of latitude of the hub
SIMPLIFY_NM = (0.0, 1.0, 4.0, 12.0)  # level-of-detail tolerances (index = level)


class Projector:
    """Azimuthal-equidistant projection identical to World.project (NM east, NM north of the reference)."""

    def __init__(self, latitude: float, longitude: float) -> None:
        self.lat0, self.lon0 = latitude, longitude
        self._sin0, self._cos0 = math.sin(math.radians(latitude)), math.cos(math.radians(latitude))

    def __call__(self, longitude: float, latitude: float) -> tuple[float, float]:
        phi, dlon = math.radians(latitude), math.radians(longitude - self.lon0)
        sin_phi, cos_phi, cos_dl = math.sin(phi), math.cos(phi), math.cos(dlon)
        cos_c = max(-1.0, min(1.0, self._sin0 * sin_phi + self._cos0 * cos_phi * cos_dl))
        c = math.acos(cos_c)
        if c < 1e-12:
            return 0.0, 0.0
        k = EARTH_RADIUS_NM * c / math.sin(c)
        return k * cos_phi * math.sin(dlon), k * (self._cos0 * sin_phi - self._sin0 * cos_phi * cos_dl)


def clip_box(latitude: float, longitude: float, half_deg: float = CLIP_HALF_DEG) -> tuple[float, float, float, float]:
    dlon = min(180.0, half_deg / max(0.1, math.cos(math.radians(latitude))))
    return longitude - dlon, max(-89.9, latitude - half_deg), longitude + dlon, min(89.9, latitude + half_deg)


def clip_ring(ring, box):
    """Sutherland-Hodgman clip of a closed ring to an axis-aligned lon/lat box; closed ring or None."""
    x0, y0, x1, y1 = box
    edges = ((lambda p: p[0] >= x0, lambda a, b: (x0, a[1] + (b[1] - a[1]) * (x0 - a[0]) / (b[0] - a[0]))),
             (lambda p: p[0] <= x1, lambda a, b: (x1, a[1] + (b[1] - a[1]) * (x1 - a[0]) / (b[0] - a[0]))),
             (lambda p: p[1] >= y0, lambda a, b: (a[0] + (b[0] - a[0]) * (y0 - a[1]) / (b[1] - a[1]), y0)),
             (lambda p: p[1] <= y1, lambda a, b: (a[0] + (b[0] - a[0]) * (y1 - a[1]) / (b[1] - a[1]), y1)))
    points = [(p[0], p[1]) for p in ring[:-1]] if ring and tuple(ring[0]) == tuple(ring[-1]) else \
        [(p[0], p[1]) for p in ring]
    for inside, cross in edges:
        if not points:
            break
        result = []
        previous = points[-1]
        for current in points:
            if inside(current):
                if not inside(previous):
                    result.append(cross(previous, current))
                result.append(current)
            elif inside(previous):
                result.append(cross(previous, current))
            previous = current
        points = result
    if len(points) < 3:
        return None
    return points + [points[0]]


def clip_line(line, box):
    """Pieces of a polyline whose segments touch the box (whole segments kept, so no gaps at the edge)."""
    x0, y0, x1, y1 = box

    def inside(p):
        return x0 <= p[0] <= x1 and y0 <= p[1] <= y1

    pieces, current = [], []
    for a, b in zip(line, line[1:]):
        if inside(a) or inside(b):
            if not current:
                current = [a]
            current.append(b)
        elif current:
            pieces.append(current)
            current = []
    if current:
        pieces.append(current)
    return pieces


def simplify(points: list[tuple[float, float]], tolerance: float, closed: bool) -> list[tuple[float, float]]:
    """Radial-distance simplification: drop points closer than `tolerance` NM to the last kept point.
    Endpoints are kept; a closed ring keeps at least four points or is dropped (returns [])."""
    if tolerance <= 0 or len(points) <= 2:
        return points
    kept = [points[0]]
    limit = tolerance * tolerance
    for point in points[1:-1]:
        dx, dy = point[0] - kept[-1][0], point[1] - kept[-1][1]
        if dx * dx + dy * dy >= limit:
            kept.append(point)
    kept.append(points[-1])
    if closed and len(kept) < 4:
        return []
    return kept


@dataclass
class Shape:
    """One projected ring or polyline at every level of detail, with its bounding box (NM)."""
    levels: list[list[tuple[float, float]]]
    bbox: tuple[float, float, float, float]
    closed: bool

    def at(self, level: int) -> list[tuple[float, float]]:
        return self.levels[min(level, len(self.levels) - 1)]


def _shape(points, closed: bool) -> Shape | None:
    if len(points) < (4 if closed else 2):
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return Shape([simplify(points, tolerance, closed) for tolerance in SIMPLIFY_NM],
                 (min(xs), min(ys), max(xs), max(ys)), closed)


@dataclass
class FirShape:
    id: str
    label: str
    kind: str
    controlling: bool
    neighbour: bool
    rings: list[Shape]
    polygons_nm: list[list[list[tuple[float, float]]]]   # full-detail projected polygons, for label placement
    label_point: tuple[float, float]


@dataclass
class GeoScene:
    """Everything the radar needs to draw the geography of one hub, in local NM."""
    icao: str
    land: list[Shape] = field(default_factory=list)            # 1:50m land outlines (closed)
    land_detail: list[Shape] = field(default_factory=list)     # 1:10m land near the hub (closed)
    detail_box: tuple[float, float, float, float] | None = None  # NM extent covered by the 1:10m data
    lakes: list[Shape] = field(default_factory=list)
    borders: list[Shape] = field(default_factory=list)
    borders_detail: list[Shape] = field(default_factory=list)
    firs: list[FirShape] = field(default_factory=list)
    airports: list[dict] = field(default_factory=list)          # {"icao", "name", "x", "y"}
    controlling_fir: str | None = None
    fir_note: str = ""
    provenance: dict = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return bool(self.land)


def _project_rings(rings, project, box, closed: bool) -> list[Shape]:
    shapes = []
    for ring in rings:
        pieces = [clip_ring(ring, box)] if closed else clip_line(ring, box)
        for piece in pieces:
            if piece:
                shape = _shape([project(p[0], p[1]) for p in piece], closed)
                if shape is not None:
                    shapes.append(shape)
    return shapes


def label_point(polygons_nm) -> tuple[float, float]:
    """Area centroid of the largest outer ring (a stable label anchor; placement may move it into view)."""
    best, best_area = None, -1.0
    for rings in polygons_nm:
        ring = rings[0]
        area = cx = cy = 0.0
        for (x0, y0), (x1, y1) in zip(ring, ring[1:]):
            cross = x0 * y1 - x1 * y0
            area += cross
            cx += (x0 + x1) * cross
            cy += (y0 + y1) * cross
        if abs(area) > best_area and abs(area) > 1e-9:
            best_area, best = abs(area), (cx / (3 * area), cy / (3 * area))
    if best is None:
        ring = polygons_nm[0][0]
        best = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    return best


def load_basemap(path: Path = BASEMAP_PATH) -> tuple[dict | None, str]:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return json.load(handle), ""
    except (OSError, ValueError) as error:
        return None, f"Geographic basemap unavailable ({error})."


@lru_cache(maxsize=1)
def _basemap_cached():
    return load_basemap()


def build_scene(icao: str, latitude: float, longitude: float, airports: list[dict] | None = None,
                basemap: dict | None = None, airspace_data=None) -> GeoScene:
    """Project the basemap and FIR layer for one hub. `basemap` / `airspace_data` default to the bundled
    files (tests pass their own, including broken ones)."""
    from atc.airspace import airspace as bundled_airspace
    scene = GeoScene(icao)
    project = Projector(latitude, longitude)
    box = clip_box(latitude, longitude)
    if basemap is None:
        basemap, problem = _basemap_cached()
        if problem:
            scene.problems.append(problem)
    if basemap:
        scene.provenance["basemap"] = basemap.get("provenance", {})
        scene.land = _project_rings([rings[0] for rings in basemap.get("land", []) if rings], project, box, True)
        scene.lakes = _project_rings([rings[0] for rings in basemap.get("lakes", []) if rings], project, box, True)
        scene.borders = _project_rings(basemap.get("borders", []), project, box, False)
        regional = basemap.get("regional", {}).get(icao)
        if regional:
            rbox = regional["box"]
            scene.land_detail = _project_rings([rings[0] for rings in regional["land"] if rings], project, rbox, True)
            scene.borders_detail = _project_rings(regional["borders"], project, rbox, False)
            corners = [project(x, y) for x in (rbox[0], rbox[2]) for y in (rbox[1], rbox[3])]
            # Inner extent of the detailed box in NM (conservative: the nearest edge in each direction).
            scene.detail_box = (max(c[0] for c in corners if c[0] < 0), max(c[1] for c in corners if c[1] < 0),
                                min(c[0] for c in corners if c[0] > 0), min(c[1] for c in corners if c[1] > 0))
        elif "regional" in basemap:
            scene.problems.append(f"No detailed coastline data for {icao}; the 1:50m outline is used at every range.")
    data = airspace_data if airspace_data is not None else bundled_airspace()
    scene.problems.extend(data.problems)
    scene.provenance["firs"] = data.provenance
    hub = data.hubs.get(icao)
    controlling = data.fir_for_hub(icao)
    scene.controlling_fir = controlling.id if controlling else None
    if hub is None:
        scene.fir_note = f"{icao} is not in the FIR registry."
    elif controlling is None:
        scene.fir_note = hub.note or "FIR not confirmed."
    elif controlling.id not in data.polygons:
        scene.fir_note = f"{controlling.label}: boundary unavailable. {controlling.boundary_note}".strip()
    neighbours = {fir.id for fir in data.neighbours(controlling.id)} if controlling else set()
    for fir_id in sorted({scene.controlling_fir, *neighbours} - {None}):
        polygons = data.boundary(fir_id)
        if polygons is None:
            continue
        record = data.firs[fir_id]
        projected, shapes = [], []
        for rings in polygons:
            clipped = [clip_ring(ring, box) for ring in rings]
            if clipped[0] is None:
                continue
            nm_rings = [[project(p[0], p[1]) for p in ring] for ring in clipped if ring]
            projected.append(nm_rings)
            shapes.extend(shape for shape in (_shape(ring, True) for ring in nm_rings) if shape is not None)
        if shapes:
            scene.firs.append(FirShape(fir_id, record.label, record.kind, fir_id == scene.controlling_fir,
                                       fir_id in neighbours, shapes, projected, label_point(projected)))
    scene.airports = list(airports or [])
    return scene


def point_in_polygon_nm(x: float, y: float, polygons_nm) -> bool:
    from atc.airspace import point_in_polygons
    return point_in_polygons(x, y, polygons_nm)
