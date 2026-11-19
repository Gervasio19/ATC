"""AirportSurface: a shipped layout document projected into world coordinates.

Positions are in NM east/north of the airport reference point, using the caller's projection (the
session World's azimuthal projection), so the surface lines up exactly with everything else on the
radar. Lengths are in NM; widths and along-runway distances stay in metres as in the layout file.

Nothing is reinterpreted: status, tower_playable, approximate flags, inference types and OSM ids are
carried over as they are in the file. Values the runtime derives itself (the stand wingspan limit and
the operational-stand set) record how they were derived.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from atc.airportdata.schema import check_document, layout_path

NM_M = 1852.0

# Stand wingspan heuristic (approximate by construction).
STAND_CLEARANCE_M = 7.5          # ICAO wingtip clearance for code D-F stands; the largest, so the limit is conservative
STAND_OVERLAP_M = 20.0           # closer than this: overlapping or duplicated stand positions, spacing says nothing
STAND_ISOLATED_M = 150.0         # no neighbour this close: spacing says nothing
MAX_WINGSPAN_M = 80.0            # A380-class upper bound


class SurfaceUnavailable(Exception):
    """The airport has no usable layout (missing or malformed file)."""


@dataclass(frozen=True)
class Node:
    id: str
    x: float
    y: float
    runways: frozenset
    inferred: bool


@dataclass(frozen=True)
class Edge:
    id: str
    a: str
    b: str
    kind: str                     # runway, taxiway, taxilane, stand
    ref: str
    length_nm: float
    points: tuple                 # ((x, y), ...) from a to b
    approximate: bool
    inference: str
    osm: str
    runway: str

    def other(self, node: str) -> str:
        return self.b if node == self.a else self.a

    def points_from(self, node: str) -> tuple:
        """Geometry oriented away from `node`."""
        return self.points if node == self.a else tuple(reversed(self.points))


@dataclass(frozen=True)
class RunwayEnd:
    designator: str
    x: float
    y: float
    true_heading: float
    node: str | None


@dataclass(frozen=True)
class Runway:
    id: str
    designators: tuple
    ends: dict
    width_m: float
    length_nm: float
    centreline_source: str
    intersects: frozenset

    @property
    def approximate(self) -> bool:
        return self.centreline_source != "osm_centreline"


@dataclass(frozen=True)
class Hold:
    id: str
    node: str
    ref: str
    type: str
    protects: frozenset
    source: str
    approximate: bool


@dataclass(frozen=True)
class RunwayAccess:
    node: str
    runway: str
    along_m: dict
    sides: dict                   # "L"/"R" (of the low-to-high direction) -> tuple of edge ids
    crossing: bool


COMPATIBLE_APPROXIMATE = "compatible_approximate"
INCOMPATIBLE = "incompatible"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class StandSize:
    """Derived wingspan limit. `max_wingspan_m is None` means unknown, never unlimited."""
    max_wingspan_m: float | None
    basis: str                    # spacing_heuristic, overlapping_positions, isolated, not_connected
    neighbour: str | None
    spacing_m: float | None
    approximate: bool = True      # always: nothing here is published stand data

    def accepts(self, wingspan_m: float) -> str:
        if self.max_wingspan_m is None:
            return UNKNOWN
        return COMPATIBLE_APPROXIMATE if wingspan_m <= self.max_wingspan_m else INCOMPATIBLE


@dataclass(frozen=True)
class Stand:
    id: str
    ref: str
    x: float
    y: float
    node: str | None
    connection: str
    approximate: bool
    gate: str
    osm: str
    operational: bool
    size: StandSize


@dataclass
class AirportSurface:
    icao: str
    name: str
    layout_version: str
    status: str
    tower_playable: bool
    licence: dict
    provenance: dict
    nodes: dict = field(default_factory=dict)
    edges: dict = field(default_factory=dict)
    adjacency: dict = field(default_factory=dict)      # node -> tuple of edge ids (sorted)
    runways: dict = field(default_factory=dict)
    holds: dict = field(default_factory=dict)          # node -> Hold
    access: dict = field(default_factory=dict)         # node -> tuple of RunwayAccess (one per runway)
    stands: dict = field(default_factory=dict)
    capabilities: dict = field(default_factory=dict)   # runway end -> validation capability record
    polygons: dict = field(default_factory=dict)       # "aprons"/"terminals" -> list of point tuples
    gates: list = field(default_factory=list)
    operational_basis: str = ""
    # (node, edge) pairs whose runway side the layout file did not list and the runtime derived from
    # geometry (known importer export defect: branches split by a synthesised hold lose their side).
    sides_from_geometry: list = field(default_factory=list)

    # ------------------------------------------------------------------ status
    @property
    def approximate(self) -> bool:
        return self.status != "verified"

    @property
    def attribution(self) -> str:
        return self.licence.get("attribution", "")

    # ------------------------------------------------------------------ runway queries
    def runway_of_end(self, designator: str) -> Runway:
        for runway in self.runways.values():
            if designator in runway.designators:
                return runway
        raise KeyError(f"{self.icao} has no runway end {designator}")

    def runway_ends(self) -> list[str]:
        return [end for runway in sorted(self.runways.values(), key=lambda r: r.id) for end in runway.designators]

    def _access_for(self, runway_id: str) -> list[RunwayAccess]:
        return [item for items in self.access.values() for item in items if item.runway == runway_id]

    def departure_entries(self, designator: str) -> list[RunwayAccess]:
        """Accesses within max(400 m, 15 % of the length) of the threshold, nearest first (validator's rule)."""
        runway = self.runway_of_end(designator)
        limit = max(400.0, 0.15 * runway.length_nm * NM_M)
        entries = [a for a in self._access_for(runway.id) if a.along_m[designator] <= limit]
        return sorted(entries, key=lambda a: (a.along_m[designator], a.node))

    def exits(self, designator: str, min_fraction: float = 0.35) -> list[RunwayAccess]:
        """Accesses beyond `min_fraction` of the runway for an aircraft landing on `designator`."""
        runway = self.runway_of_end(designator)
        length_m = runway.length_nm * NM_M
        found = [a for a in self._access_for(runway.id) if min_fraction * length_m <= a.along_m[designator] <= length_m]
        return sorted(found, key=lambda a: (a.along_m[designator], a.node))

    def side_of(self, node: str, edge: str) -> str | None:
        for access in self.access.get(node, ()):
            for side, edges in access.sides.items():
                if edge in edges:
                    return side
        return None

    def holds_protecting(self, runway_id: str) -> list[Hold]:
        return [hold for hold in self.holds.values() if runway_id in hold.protects]

    def operational_stands(self) -> list[Stand]:
        return [stand for stand in self.stands.values() if stand.operational]


def _wingspan(stand_xy, stand_id, others) -> StandSize:
    nearest = None
    for other_id, xy in others:
        if other_id == stand_id:
            continue
        d = math.hypot(xy[0] - stand_xy[0], xy[1] - stand_xy[1]) * NM_M
        if nearest is None or d < nearest[1]:
            nearest = (other_id, d)
    if nearest is None or nearest[1] > STAND_ISOLATED_M:
        return StandSize(None, "isolated", nearest[0] if nearest else None, round(nearest[1], 1) if nearest else None)
    if nearest[1] < STAND_OVERLAP_M:
        return StandSize(None, "overlapping_positions", nearest[0], round(nearest[1], 1))
    limit = min(MAX_WINGSPAN_M, nearest[1] - STAND_CLEARANCE_M)
    return StandSize(round(limit, 1), "spacing_heuristic", nearest[0], round(nearest[1], 1))


def load_surface(icao: str, project: Callable[[float, float], tuple[float, float]],
                 path: Path | None = None) -> AirportSurface:
    path = path or layout_path(icao)
    if not path.exists():
        raise SurfaceUnavailable(f"{icao.upper()}: no airport layout is shipped.")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise SurfaceUnavailable(f"{icao.upper()}: layout file is not valid JSON ({error}).") from error
    problems = check_document(document)
    if problems:
        raise SurfaceUnavailable(f"{icao.upper()}: layout file is malformed: {'; '.join(problems[:3])}")
    return build_surface(document, project)


def build_surface(document: dict, project) -> AirportSurface:
    validation = document["validation"]
    surface = AirportSurface(icao=document["icao"], name=document.get("name", ""),
                             layout_version=document["layout_version"], status=validation["status"],
                             tower_playable=bool(validation["tower_playable"]), licence=dict(document["licence"]),
                             provenance=dict(document["provenance"]))
    for raw in document["nodes"]:
        x, y = project(raw["lat"], raw["lon"])
        surface.nodes[raw["id"]] = Node(raw["id"], x, y, frozenset(raw.get("runways", ())), bool(raw.get("inferred")))
    adjacency = defaultdict(list)
    for raw in document["edges"]:
        points = tuple(project(lat, lon) for lat, lon in raw["geometry"])
        # Endpoints are exactly the nodes, so geometry and graph can never disagree.
        a, b = surface.nodes[raw["a"]], surface.nodes[raw["b"]]
        points = ((a.x, a.y),) + points[1:-1] + ((b.x, b.y),)
        edge = Edge(raw["id"], raw["a"], raw["b"], raw["kind"], raw.get("ref", ""), raw["length_m"] / NM_M, points,
                    bool(raw["approximate"]), raw.get("inference", ""), raw.get("osm", ""), raw.get("runway", ""))
        surface.edges[edge.id] = edge
        adjacency[edge.a].append(edge.id)
        adjacency[edge.b].append(edge.id)
    surface.adjacency = {node: tuple(sorted(ids, key=lambda e: int(e[1:]))) for node, ids in adjacency.items()}
    intersections = defaultdict(set)
    for pair in validation["inventory"].get("runway_intersections", []):
        intersections[pair[0]].add(pair[1])
        intersections[pair[1]].add(pair[0])
    for raw in document["runways"]:
        ends = {}
        for designator in raw["designators"]:
            end = raw["ends"][designator]
            x, y = project(end["lat"], end["lon"])
            ends[designator] = RunwayEnd(designator, x, y, end["true_heading"], end.get("node"))
        surface.runways[raw["id"]] = Runway(raw["id"], tuple(raw["designators"]), ends, raw["width_m"],
                                            raw["length_m"] / NM_M, raw["centreline_source"],
                                            frozenset(intersections.get(raw["id"], ())))
    for raw in document["holding_points"]:
        surface.holds[raw["node"]] = Hold(raw["id"], raw["node"], raw.get("ref", ""), raw["type"],
                                          frozenset(raw.get("protects", ())), raw["source"], bool(raw["approximate"]))
    access = defaultdict(list)
    for raw in document["runway_access"]:
        sides = {side: tuple(branch["edge"] for branch in branches if branch["edge"])
                 for side, branches in raw["sides"].items()}
        access[raw["node"]].append(RunwayAccess(raw["node"], raw["runway"], dict(raw["along_m"]), sides,
                                                bool(raw["crossing"])))
    surface.access = {node: tuple(_complete_sides(surface, item) for item in items) for node, items in access.items()}
    surface.capabilities = dict(validation["inventory"].get("runway_end_capabilities", {}))
    surface.polygons = {kind: [tuple(project(lat, lon) for lat, lon in polygon["outline"]) for polygon in document[kind]]
                        for kind in ("aprons", "terminals")}
    surface.gates = [{"ref": gate["ref"], "xy": project(gate["lat"], gate["lon"])} for gate in document["gates"]]
    _build_stands(surface, document, project)
    return surface


SIDE_SAMPLE_M = 25.0          # the importer's convention for classifying a branch's side


def geometric_side(surface: AirportSurface, runway_id: str, node: str, edge_id: str) -> str | None:
    """Side (L/R of the low-to-high direction) of an edge leaving a runway node, from geometry."""
    runway = surface.runways.get(runway_id)
    if runway is None:
        return None
    low, high = runway.designators
    a, b = runway.ends[low], runway.ends[high]
    points = surface.edges[edge_id].points_from(node)
    remaining = SIDE_SAMPLE_M / NM_M
    sample = points[-1]
    for p, q in zip(points, points[1:]):
        length = math.hypot(q[0] - p[0], q[1] - p[1])
        if length >= remaining and length > 0:
            sample = (p[0] + (q[0] - p[0]) * remaining / length, p[1] + (q[1] - p[1]) * remaining / length)
            break
        remaining -= length
    dx, dy = b.x - a.x, b.y - a.y
    offset = ((sample[0] - a.x) * dy - (sample[1] - a.y) * dx) / (math.hypot(dx, dy) or 1.0)
    if abs(offset) * NM_M < 0.5:
        return None
    return "R" if offset > 0 else "L"


def _complete_sides(surface: AirportSurface, access: RunwayAccess) -> RunwayAccess:
    listed = {edge for edges in access.sides.values() for edge in edges}
    missing = [edge_id for edge_id in surface.adjacency.get(access.node, ())
               if surface.edges[edge_id].kind in ("taxiway", "taxilane") and edge_id not in listed]
    if not missing:
        return access
    sides = {side: list(edges) for side, edges in access.sides.items()}
    for edge_id in missing:
        side = geometric_side(surface, access.runway, access.node, edge_id)
        if side is not None:
            sides.setdefault(side, []).append(edge_id)
            surface.sides_from_geometry.append((access.node, edge_id))
    sides = {side: tuple(edges) for side, edges in sides.items()}
    return RunwayAccess(access.node, access.runway, access.along_m, sides, len([v for v in sides.values() if v]) == 2)


def _build_stands(surface: AirportSurface, document: dict, project) -> None:
    """Stands, with the operational set computed as the validator does: connected stands in the
    network component that holds most stands."""
    positions = [(raw["id"], project(raw["lat"], raw["lon"])) for raw in document["stands"]]
    stand_nodes = {raw["node"] for raw in document["stands"] if raw["node"]}
    seen, best = set(), set()
    for start in sorted(stand_nodes):
        if start in seen:
            continue
        component, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node in component:
                continue
            component.add(node)
            for edge_id in surface.adjacency.get(node, ()):
                edge = surface.edges[edge_id]
                if edge.kind != "runway":
                    stack.append(edge.other(node))
        seen |= component
        if len(component & stand_nodes) > len(best & stand_nodes):
            best = component
    surface.operational_basis = "connected and in the taxi-network component holding most stands"
    for raw, (_, xy) in zip(document["stands"], positions):
        operational = bool(raw["node"]) and raw["node"] in best
        size = _wingspan(xy, raw["id"], positions) if raw["node"] else StandSize(None, "not_connected", None, None)
        surface.stands[raw["id"]] = Stand(raw["id"], raw.get("ref", ""), xy[0], xy[1], raw["node"], raw["connection"],
                                          bool(raw["approximate"]), raw.get("gate", ""), raw.get("osm", ""),
                                          operational, size)

