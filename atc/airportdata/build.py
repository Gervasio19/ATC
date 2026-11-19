"""Turn raw OSM aerodrome data into an operational surface topology.

The builder is deliberately conservative. Anything it has to infer (a junction where two ways cross
without a shared node, a holding point snapped onto a taxiway, a stand connected to the nearest
taxilane, a holding point synthesised where none is mapped) is created through `_infer`, which marks
the element approximate and records what was done, where and from which OSM ways. Nothing inferred is
ever indistinguishable from mapped data.

Rules (see docs/AIRPORT_DATA.md for the rationale):
* Ways cross without a shared node: connected only if both are on the same level (no bridge/tunnel,
  equal layer). Taxiway x runway becomes an inferred runway crossing; runway x runway an inferred
  runway intersection. Grade-separated crossings are recorded and never connected.
* A taxiway end within SNAP_END_M of another taxiway segment is joined to it; ends near a runway are
  never joined to the runway.
* Free holding-position nodes are snapped only onto a taxi segment that leads to a runway access
  within HOLD_CONTEXT_PATH_M and lies at a plausible distance from that runway's centreline.
* Stands are connected through their mapped lead-in if it shares a node with the network; otherwise
  to the nearest taxilane/taxiway (never a runway) within STAND_LINK_MAX_M, provided the connector
  crosses no runway, terminal outline or other taxiway.
* Every runway access branch must be protected by a runway holding point. Missing ones are
  synthesised at the standard distance where geometry allows; otherwise the gap is reported.
"""
from __future__ import annotations

import heapq
import math
import re
from collections import defaultdict

from atc.airportdata.geo import (
    LocalPlane, SegmentGrid, angle_diff, bearing, dist, point_in_polygon, polyline_length,
    project_on_segment, segment_intersection, signed_offset,
)

BUILDER_VERSION = "1.0.1"
TAXI_KINDS = ("taxiway", "taxilane")
SNAP_END_M = 5.0
JUNCTION_REUSE_M = 0.5
HOLD_SNAP_M = 20.0
HOLD_CONTEXT_PATH_M = 400.0
HOLD_MIN_OFFSET_M = 25.0
HOLD_MAX_OFFSET_M = 250.0
HOLD_SEARCH_PATH_M = 320.0
STAND_LINK_MAX_M = 80.0
APRON_LINK_MAX_M = 250.0
APRON_EDGE_ALLOWANCE_M = 45.0
RUNWAY_LINK_MARGIN_M = 10.0
INTERSECTION_LINK_MARGIN_M = 20.0
SEGMENT_MERGE_LATERAL_M = 15.0
DESIGNATOR_TOLERANCE_DEG = 30.0
SEGMENT_MERGE_ANGLE_DEG = 2.0
SEGMENT_MERGE_GAP_M = 60.0
LIFECYCLE_KEYS = ("disused", "abandoned", "demolished", "razed", "proposed")
RUNWAY_REF = re.compile(r"^(\d{1,2})([LCR]?)$")


def _lifecycle(tags: dict) -> str:
    for key in LIFECYCLE_KEYS:
        if tags.get(key) not in (None, "no"):
            return key
    if tags.get("construction") not in (None, "no") or tags.get("aeroway") == "construction":
        return "construction"
    return ""


def _layer(tags: dict) -> tuple[int, bool]:
    try:
        layer = int(float(tags.get("layer", 0)))
    except ValueError:
        layer = 0
    separated = tags.get("bridge", "no") != "no" or tags.get("tunnel", "no") != "no"
    return layer, separated


def reciprocal(designator: str) -> str:
    match = RUNWAY_REF.match(designator)
    if not match:
        return ""
    number = (int(match.group(1)) + 18 - 1) % 36 + 1
    side = {"L": "R", "R": "L", "C": "C", "": ""}[match.group(2)]
    return f"{number:02d}{side}"


def normalise_runway_ref(ref: str) -> tuple[str, str] | None:
    parts = [part.strip().upper() for part in re.split(r"[/\-;]", ref or "") if part.strip()]
    parts = [part.zfill(len(part) + (1 if part[0].isdigit() and (len(part) == 1 or not part[1].isdigit()) else 0))
             for part in parts]
    if len(parts) == 1 and RUNWAY_REF.match(parts[0]):
        parts.append(reciprocal(parts[0]))
    if len(parts) != 2 or not all(RUNWAY_REF.match(part) for part in parts):
        return None
    low, high = sorted(parts, key=lambda part: int(RUNWAY_REF.match(part).group(1)))
    return low, high


def designator_heading(designator: str) -> float:
    return int(RUNWAY_REF.match(designator).group(1)) * 10.0 % 360


class Graph:
    """Straight-segment graph between OSM nodes; inferred nodes get synthetic ids."""

    def __init__(self) -> None:
        self.xy: dict[str, tuple[float, float]] = {}
        self.edges: dict[int, dict] = {}
        self.adj: dict[str, set[int]] = defaultdict(set)
        self._eid = 0
        self._nid = 0

    def node(self, nid: str, xy) -> str:
        self.xy.setdefault(nid, (float(xy[0]), float(xy[1])))
        return nid

    def new_node(self, xy, prefix: str = "x") -> str:
        self._nid += 1
        return self.node(f"{prefix}{self._nid}", xy)

    def add_edge(self, a: str, b: str, **attrs) -> int | None:
        if a == b:
            return None
        self._eid += 1
        self.edges[self._eid] = {"a": a, "b": b, **attrs}
        self.adj[a].add(self._eid)
        self.adj[b].add(self._eid)
        return self._eid

    def remove_edge(self, eid: int) -> dict:
        edge = self.edges.pop(eid)
        self.adj[edge["a"]].discard(eid)
        self.adj[edge["b"]].discard(eid)
        return edge

    def split(self, eid: int, nid: str) -> tuple[int, int]:
        edge = self.remove_edge(eid)
        attrs = {key: value for key, value in edge.items() if key not in ("a", "b")}
        return self.add_edge(edge["a"], nid, **attrs), self.add_edge(nid, edge["b"], **attrs)

    def other(self, eid: int, nid: str) -> str:
        edge = self.edges[eid]
        return edge["b"] if edge["a"] == nid else edge["a"]

    def seg(self, eid: int):
        edge = self.edges[eid]
        return self.xy[edge["a"]], self.xy[edge["b"]]

    def length(self, eid: int) -> float:
        return dist(*self.seg(eid))

    def kinds_at(self, nid: str) -> set[str]:
        return {self.edges[eid]["kind"] for eid in self.adj[nid]}


class LayoutBuilder:
    def __init__(self, raw: dict, airport: dict, reference_runways: list[dict]) -> None:
        self.raw = raw
        self.airport = airport
        self.reference_runways = reference_runways
        self.plane = LocalPlane(airport["latitude"], airport["longitude"])
        self.graph = Graph()
        self.inferred: list[dict] = []
        self.issues: list[dict] = []      # builder findings: {"severity", "code", "message", ...}
        self.runways: dict[str, dict] = {}
        self.runway_of_node: dict[str, set[str]] = defaultdict(set)
        self.holds: dict[str, dict] = {}
        self.stands: list[dict] = []
        self.polygons = {"apron": [], "terminal": []}
        self.gates: list[dict] = []
        self.counts = defaultdict(int)
        self._live_grids: list[SegmentGrid] = []

    # ------------------------------------------------------------------ bookkeeping
    def _issue(self, severity: str, code: str, message: str, **extra) -> None:
        self.issues.append({"severity": severity, "code": code, "message": message, **extra})

    def _infer(self, kind: str, xy, detail: str, **extra) -> dict:
        lat, lon = self.plane.to_latlon(*xy)
        record = {"type": kind, "lat": round(lat, 7), "lon": round(lon, 7), "detail": detail, **extra}
        self.inferred.append(record)
        return record

    # ------------------------------------------------------------------ parsing
    def parse(self) -> None:
        self.nodes, self.ways, self.relations = {}, {}, {}
        for element in self.raw["elements"]:
            kind = element["type"]
            if kind == "node":
                # The query returns tagged nodes, then every way's nodes again as untagged skeletons;
                # never let a skeleton overwrite the tagged copy.
                previous = self.nodes.get(element["id"])
                if previous is None or (element.get("tags") and not previous.get("tags")):
                    self.nodes[element["id"]] = element
            elif kind == "way":
                self.ways[element["id"]] = element
            elif kind == "relation":
                self.relations[element["id"]] = element
        self.aerodrome = next((element for element in self.raw["elements"]
                               if element.get("tags", {}).get("aeroway") == "aerodrome"), None)

    def _xy(self, node_id: int):
        node = self.nodes[node_id]
        return self.plane.to_xy(node["lat"], node["lon"])

    def _way_points(self, way: dict):
        return [self._xy(node_id) for node_id in way.get("nodes", []) if node_id in self.nodes]

    @staticmethod
    def _closed(way: dict) -> bool:
        nodes = way.get("nodes", [])
        return len(nodes) > 3 and nodes[0] == nodes[-1]

    # ------------------------------------------------------------------ runways
    def build_runways(self) -> None:
        groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
        areas: dict[tuple[str, str], list[dict]] = defaultdict(list)
        unreferenced: list[dict] = []
        for way in self.ways.values():
            tags = way.get("tags", {})
            if tags.get("aeroway") != "runway":
                continue
            life = _lifecycle(tags)
            ref = normalise_runway_ref(tags.get("ref", ""))
            if life:
                self._issue("info", "runway_lifecycle", f"Runway way w{way['id']} ({tags.get('ref', 'no ref')}) is {life}; excluded.",
                            osm=f"w{way['id']}")
                continue
            is_area = tags.get("area") == "yes" or (self._closed(way) and tags.get("area") != "no")
            if ref is None:
                if not is_area:
                    unreferenced.append(way)
                    continue
                ref = self._match_unreferenced_runway(way)
                if ref is None:
                    self._issue("warning", "runway_without_ref",
                                f"Runway area w{way['id']} has no usable designator and matches no reference runway; excluded.",
                                osm=f"w{way['id']}")
                    continue
            (areas if is_area else groups)[ref].append(way)
        self._merge_unreferenced_segments(groups, unreferenced)
        for ref in sorted(set(groups) | set(areas)):         # sorted: order must not depend on hash seed
            if ref in groups:
                self._runway_from_lines(ref, groups[ref])
            else:
                self._runway_from_area(ref, areas[ref])

    def _merge_unreferenced_segments(self, groups, unreferenced) -> None:
        """Assign undesignated runway centreline pieces to the designated OSM runway they continue.

        Uses OSM geometry only (never the reference, which validates the result): the piece must lie
        on the runway's axis and overlap it or adjoin it within SEGMENT_MERGE_GAP_M. Repeats so a chain
        of pieces is collected. Each assignment is recorded as an approximation.
        """
        pending = list(unreferenced)
        changed = True
        while pending and changed:
            changed = False
            for way in list(pending):
                points = self._way_points(way)
                if len(points) < 2:
                    pending.remove(way)
                    continue
                for ref, ways in groups.items():
                    line = [p for w in ways for p in self._way_points(w)]
                    a, b = max(((p, q) for i, p in enumerate(line) for q in line[i + 1:]), key=lambda pair: dist(*pair))
                    length = dist(a, b)
                    if length < 1:
                        continue
                    if angle_diff(bearing(points[0], points[-1]) % 180, bearing(a, b) % 180) > SEGMENT_MERGE_ANGLE_DEG \
                            and dist(points[0], points[-1]) > 50:
                        continue
                    if any(abs(signed_offset(p, a, b)) > SEGMENT_MERGE_LATERAL_M for p in points):
                        continue
                    along = [((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / length for p in points]
                    if max(along) < -SEGMENT_MERGE_GAP_M or min(along) > length + SEGMENT_MERGE_GAP_M:
                        continue
                    ways.append(way)
                    pending.remove(way)
                    changed = True
                    middle = points[len(points) // 2]
                    self._infer("runway_segment_merged", middle,
                                f"Runway piece w{way['id']} has no designator; it lies on the axis of {ref[0]}/{ref[1]} "
                                f"and continues it, so it was merged into that runway.",
                                runway=f"{ref[0]}/{ref[1]}", osm=[f"w{way['id']}"])
                    break
        for way in pending:
            self._issue("warning", "runway_without_ref",
                        f"Runway way w{way['id']} has no usable designator and continues no designated runway; excluded.",
                        osm=f"w{way['id']}")

    def _match_unreferenced_runway(self, way: dict):
        points = self._way_points(way)
        if len(points) < 2:
            return None
        for runway in self.reference_runways:
            ends = [self.plane.to_xy(*runway["ends"][end]) for end in runway["designators"]]
            if all(min(dist(point, end) for point in points) < 150 for end in ends):
                return tuple(runway["designators"])
        return None

    def _orient(self, ref, a_xy, b_xy):
        """Return {designator: xy} with each designator at the threshold it is flown from."""
        low, high = ref
        forward = bearing(a_xy, b_xy)
        if angle_diff(forward, designator_heading(low)) <= angle_diff(forward, designator_heading(high)):
            return {low: a_xy, high: b_xy}
        return {low: b_xy, high: a_xy}

    def _runway_record(self, ref, ends_xy, width_m, osm, source):
        low, high = ref
        identifier = f"{low}/{high}"
        heading = {low: bearing(ends_xy[low], ends_xy[high]), high: bearing(ends_xy[high], ends_xy[low])}
        for designator in ref:
            # Designators are magnetic and headings here are true; without declination data only a gross
            # mismatch (beyond typical variation plus rounding) can be flagged.
            if angle_diff(heading[designator], designator_heading(designator)) > DESIGNATOR_TOLERANCE_DEG:
                self._issue("warning", "runway_designator_mismatch",
                            f"Runway {identifier}: end {designator} points {heading[designator]:.0f} degrees true, more than "
                            f"{DESIGNATOR_TOLERANCE_DEG:.0f} degrees from its designator even allowing for magnetic variation.",
                            runway=identifier)
        self.runways[identifier] = {"id": identifier, "designators": [low, high], "ends_xy": ends_xy,
                                    "heading": heading, "length_m": dist(ends_xy[low], ends_xy[high]),
                                    "width_m": width_m, "osm": osm, "centreline_source": source}

    def _width(self, tags: dict, ref) -> float:
        try:
            return float(str(tags.get("width", "")).replace("m", "").strip())
        except ValueError:
            pass
        for runway in self.reference_runways:
            if tuple(runway["designators"]) == tuple(ref) and runway.get("width_m"):
                return float(runway["width_m"])
        return 45.0

    def _runway_from_lines(self, ref, ways: list[dict]) -> None:
        node_ids = []
        for way in ways:
            node_ids += [node_id for node_id in way.get("nodes", []) if node_id in self.nodes]
        unique = list(dict.fromkeys(node_ids))
        if len(unique) < 2:
            return
        points = {node_id: self._xy(node_id) for node_id in unique}
        best = max(((a, b) for i, a in enumerate(unique) for b in unique[i + 1:]),
                   key=lambda pair: dist(points[pair[0]], points[pair[1]]))
        ends_xy = self._orient(ref, points[best[0]], points[best[1]])
        identifier = f"{ref[0]}/{ref[1]}"
        layer, separated = _layer(ways[0].get("tags", {}))
        for way in ways:
            ids = [node_id for node_id in way.get("nodes", []) if node_id in self.nodes]
            for first, second in zip(ids, ids[1:]):
                a = self.graph.node(f"n{first}", points[first])
                b = self.graph.node(f"n{second}", points[second])
                self.graph.add_edge(a, b, kind="runway", runway=identifier, ref=identifier, way=f"w{way['id']}",
                                    layer=layer, separated=separated, approx=False)
        for node_id in unique:
            self.runway_of_node[f"n{node_id}"].add(identifier)
        self._runway_record(ref, ends_xy, self._width(ways[0].get("tags", {}), ref),
                            [f"w{way['id']}" for way in ways], "osm_centreline")

    def _runway_from_area(self, ref, ways: list[dict]) -> None:
        points = [point for way in ways for point in self._way_points(way)]
        cx = sum(p[0] for p in points) / len(points)
        cy = sum(p[1] for p in points) / len(points)
        sxx = sum((p[0] - cx) ** 2 for p in points)
        syy = sum((p[1] - cy) ** 2 for p in points)
        sxy = sum((p[0] - cx) * (p[1] - cy) for p in points)
        angle = 0.5 * math.atan2(2 * sxy, sxx - syy)
        ux, uy = math.cos(angle), math.sin(angle)
        along = [(p[0] - cx) * ux + (p[1] - cy) * uy for p in points]
        across = [-(p[0] - cx) * uy + (p[1] - cy) * ux for p in points]
        a = (cx + ux * min(along), cy + uy * min(along))
        b = (cx + ux * max(along), cy + uy * max(along))
        ends_xy = self._orient(ref, a, b)
        identifier = f"{ref[0]}/{ref[1]}"
        na, nb = self.graph.new_node(a, "rw"), self.graph.new_node(b, "rw")
        self.graph.add_edge(na, nb, kind="runway", runway=identifier, ref=identifier, way=f"w{ways[0]['id']}",
                            layer=0, separated=False, approx=True)
        self.runway_of_node[na].add(identifier)
        self.runway_of_node[nb].add(identifier)
        self._infer("runway_centreline_from_area", ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2),
                    f"Runway {identifier} is mapped only as an area; centreline derived from its principal axis.",
                    runway=identifier, osm=[f"w{way['id']}" for way in ways])
        self._runway_record(ref, ends_xy, max(across) - min(across), [f"w{way['id']}" for way in ways], "derived_from_area")

    # ------------------------------------------------------------------ taxiways
    def build_taxiways(self) -> None:
        for way in self.ways.values():
            tags = way.get("tags", {})
            kind = tags.get("aeroway")
            if kind not in TAXI_KINDS:
                continue
            life = _lifecycle(tags)
            if life:
                self.counts[f"taxi_{life}"] += 1
                continue
            if tags.get("area") == "yes":
                self.counts["taxi_area"] += 1      # paved-area outline, not a centreline
                continue
            layer, separated = _layer(tags)
            ids = [node_id for node_id in way.get("nodes", []) if node_id in self.nodes]
            for first, second in zip(ids, ids[1:]):
                a = self.graph.node(f"n{first}", self._xy(first))
                b = self.graph.node(f"n{second}", self._xy(second))
                self.graph.add_edge(a, b, kind=kind, ref=tags.get("ref", "") or tags.get("name", ""),
                                    way=f"w{way['id']}", layer=layer, separated=separated, approx=False)

    # ------------------------------------------------------------------ topology repair
    def _grid(self, kinds=None) -> SegmentGrid:
        grid = SegmentGrid(60.0)
        grid.kinds = kinds
        for eid, edge in self.graph.edges.items():
            if kinds is None or edge["kind"] in kinds:
                a, b = self.graph.seg(eid)
                grid.add(a, b, eid)
        self._live_grids.append(grid)
        return grid

    def _split(self, eid: int, nid: str) -> tuple[int, int]:
        """Split an edge and index the two halves in every live grid."""
        halves = self.graph.split(eid, nid)
        for grid in self._live_grids:
            for half in halves:
                if half is not None and (grid.kinds is None or self.graph.edges[half]["kind"] in grid.kinds):
                    grid.add(*self.graph.seg(half), half)
        return halves

    def connect_unshared_intersections(self) -> None:
        """Insert junctions where same-level ways cross without sharing a node."""
        graph = self.graph
        grid = self._grid(("runway",) + TAXI_KINDS)
        found = []
        checked = set()
        for eid, edge in list(graph.edges.items()):
            a, b = graph.seg(eid)
            for _, _, other in grid.near_segment(a, b):
                if other == eid or (min(eid, other), max(eid, other)) in checked:
                    continue
                checked.add((min(eid, other), max(eid, other)))
                second = graph.edges[other]
                if {edge["a"], edge["b"]} & {second["a"], second["b"]}:
                    continue
                hit = segment_intersection(a, b, *graph.seg(other))
                if hit is None:
                    continue
                point, t, u = hit
                found.append((eid, other, point))
        for first, second, point in found:
            e1, e2 = self._current_edge(first, point), self._current_edge(second, point)
            if e1 is None or e2 is None:
                continue
            edge1, edge2 = graph.edges[e1], graph.edges[e2]
            if (edge1["layer"], edge1["separated"]) != (edge2["layer"], edge2["separated"]) or edge1["separated"]:
                self.counts["grade_separated_crossings"] += 1
                self._issue("info", "grade_separated", f"{edge1['kind']} {edge1['ref'] or edge1['way']} and "
                            f"{edge2['kind']} {edge2['ref'] or edge2['way']} cross on different levels; not connected.")
                continue
            kinds = {edge1["kind"], edge2["kind"]}
            nid = self._junction_node(e1, e2, point)
            if "runway" in kinds and kinds & set(TAXI_KINDS):
                runway = edge1["runway"] if edge1["kind"] == "runway" else edge2["runway"]
                self.runway_of_node[nid].add(runway)
                self._infer("inferred_runway_crossing", point,
                            f"Taxiway {(edge2 if edge1['kind'] == 'runway' else edge1)['ref'] or '(unnamed)'} crosses runway "
                            f"{runway} without a shared OSM node; crossing point inferred.",
                            runway=runway, osm=[edge1["way"], edge2["way"]], node=nid)
            elif kinds == {"runway"}:
                for runway in (edge1["runway"], edge2["runway"]):
                    self.runway_of_node[nid].add(runway)
                self._infer("inferred_runway_intersection", point,
                            f"Runways {edge1['runway']} and {edge2['runway']} cross without a shared OSM node.",
                            osm=[edge1["way"], edge2["way"]], node=nid)
            else:
                self._infer("inferred_junction", point,
                            f"{edge1['ref'] or '(unnamed)'} and {edge2['ref'] or '(unnamed)'} cross without a shared OSM node.",
                            osm=[edge1["way"], edge2["way"]], node=nid)

    def _current_edge(self, original: int, point) -> int | None:
        """After earlier splits an original edge may be several edges; find the one containing point."""
        graph = self.graph
        if original in graph.edges:
            _, _, d = project_on_segment(point, *graph.seg(original))
            if d < 0.01:
                return original
        best = None
        for eid in graph.edges:
            _, _, d = project_on_segment(point, *graph.seg(eid))
            if d < 0.01 and (best is None or d < best[1]):
                best = (eid, d)
        return best[0] if best else None

    def _junction_node(self, e1: int, e2: int, point) -> str:
        graph = self.graph
        existing = None
        for eid in (e1, e2):
            for end in (graph.edges[eid]["a"], graph.edges[eid]["b"]):
                if dist(graph.xy[end], point) <= JUNCTION_REUSE_M:
                    existing = end
        nid = existing or graph.new_node(point, "j")
        for eid in (e1, e2):
            edge = graph.edges.get(eid)
            if edge and nid not in (edge["a"], edge["b"]):
                self._split(eid, nid)
        return nid

    def link_ends_at_runway_edge(self) -> None:
        """Join taxiway ends mapped to a runway's edge (not its centreline) to the centreline.

        Only a dead end lying within the paved half-width (+ margin) and heading towards the
        centreline qualifies. The link is one-sided, so it can never create a crossing by itself.
        """
        graph = self.graph
        for nid in list(graph.xy):
            incident = graph.adj.get(nid, set())
            if len(incident) != 1 or self.runway_of_node.get(nid):
                continue
            (eid,) = incident
            edge = graph.edges[eid]
            if edge["kind"] not in TAXI_KINDS:
                continue
            point, previous = graph.xy[nid], graph.xy[graph.other(eid, nid)]
            for identifier, runway in self.runways.items():
                low, high = runway["designators"]
                a, b = runway["ends_xy"][low], runway["ends_xy"][high]
                offset = abs(signed_offset(point, a, b))
                along = ((point[0] - a[0]) * (b[0] - a[0]) + (point[1] - a[1]) * (b[1] - a[1])) / max(runway["length_m"], 1)
                if offset > runway["width_m"] / 2 + RUNWAY_LINK_MARGIN_M or not 0 <= along <= runway["length_m"]:
                    continue
                if abs(signed_offset(previous, a, b)) <= offset:
                    continue            # not heading towards the centreline
                best = None
                runway_edges = {e for n in self.runway_nodes(identifier) for e in graph.adj[n]
                                if graph.edges[e]["kind"] == "runway" and graph.edges[e]["runway"] == identifier}
                for rid in runway_edges:
                    projected, _, d = project_on_segment(point, *graph.seg(rid))
                    if best is None or d < best[2]:
                        best = (rid, projected, d)
                if best is None:
                    continue
                rid, projected, d = best
                target = self._split_at(rid, projected)
                self.runway_of_node[target].add(identifier)
                graph.add_edge(nid, target, kind=edge["kind"], ref=edge["ref"], way=edge["way"], layer=edge["layer"],
                               separated=edge["separated"], approx=True, inference="runway_link_inferred")
                self._infer("runway_link_inferred", point,
                            f"{edge['ref'] or 'Taxiway'} ends at the edge of runway {identifier} ({offset:.0f} m from the "
                            f"centreline); linked to the centreline.", runway=identifier, osm=[edge["way"]], node=target)
                break

    def snap_dangling_ends(self) -> None:
        graph = self.graph
        grid = self._grid(("runway",) + TAXI_KINDS)
        for nid in list(graph.xy):
            incident = graph.adj.get(nid, set())
            if len(incident) != 1:
                continue
            (eid,) = incident
            if graph.edges[eid]["kind"] not in TAXI_KINDS:
                continue
            point = graph.xy[nid]
            best = None
            for _, _, other in grid.near_point(point, SNAP_END_M):
                if other not in graph.edges or other == eid or nid in (graph.edges[other]["a"], graph.edges[other]["b"]):
                    continue
                if graph.edges[other]["way"] == graph.edges[eid]["way"]:
                    continue
                projected, t, d = project_on_segment(point, *graph.seg(other))
                if d <= SNAP_END_M and (best is None or d < best[2]):
                    best = (other, projected, d)
            if best is None:
                continue
            other, projected, d = best
            target = graph.edges[other]
            if target["kind"] == "runway":
                previous = graph.xy[graph.other(eid, nid)]
                along_axis = angle_diff(bearing(previous, point) % 180, bearing(*graph.seg(other)) % 180) < 5
                name = graph.edges[eid]['ref'] or graph.edges[eid]['way']
                if along_axis:
                    self._issue("warning", "taxiway_overlaps_runway",
                                f"Taxiway {name} is mapped along the centreline of runway {target['runway']} "
                                f"(overlapping it, {d:.1f} m off axis); left unconnected because its role is ambiguous.",
                                runway=target["runway"])
                else:
                    self._issue("warning", "taxiway_ends_at_runway_unconnected",
                                f"Taxiway {name} ends {d:.1f} m from runway {target['runway']} without a node; "
                                f"not connected (no crossing is fabricated).", runway=target["runway"])
                continue
            end = target["a"] if dist(graph.xy[target["a"]], projected) <= JUNCTION_REUSE_M else (
                target["b"] if dist(graph.xy[target["b"]], projected) <= JUNCTION_REUSE_M else None)
            if end is None:
                end = graph.new_node(projected, "j")
                self._split(other, end)
            attrs = dict(graph.edges[eid])
            graph.add_edge(nid, end, kind=attrs["kind"], ref=attrs["ref"], way=attrs["way"], layer=attrs["layer"],
                           separated=attrs["separated"], approx=True, inference="dangling_end_joined")
            self._infer("dangling_end_joined", point,
                        f"End of {attrs['ref'] or '(unnamed)'} joined to {target['ref'] or '(unnamed)'} ({d:.1f} m gap).",
                        osm=[attrs["way"], target["way"]], gap_m=round(d, 2))

    # ------------------------------------------------------------------ runway access
    def runway_nodes(self, identifier: str) -> list[str]:
        return [nid for nid, runways in self.runway_of_node.items() if identifier in runways and nid in self.graph.xy]

    def analyse_access(self) -> None:
        """Every runway node touched by a taxi edge is an access point; classify sides and position."""
        graph = self.graph
        self.access: list[dict] = []
        for identifier, runway in self.runways.items():
            low, high = runway["designators"]
            a, b = runway["ends_xy"][low], runway["ends_xy"][high]
            for nid in self.runway_nodes(identifier):
                taxi = [eid for eid in graph.adj[nid] if graph.edges[eid]["kind"] in TAXI_KINDS]
                if not taxi:
                    continue
                point = graph.xy[nid]
                along = ((point[0] - a[0]) * (b[0] - a[0]) + (point[1] - a[1]) * (b[1] - a[1])) / max(runway["length_m"], 1)
                sides = {}
                for eid in taxi:
                    far = self._point_along(nid, eid, 25.0)
                    side = "R" if signed_offset(far, a, b) > 0 else "L"
                    angle = angle_diff(bearing(point, far), runway["heading"][low])
                    sides.setdefault(side, []).append({"edge": eid, "angle": round(min(angle, 180 - angle), 1)})
                self.access.append({"node": nid, "runway": identifier, "along_from": {low: along, high: runway["length_m"] - along},
                                    "sides": sides, "crossing": len(sides) == 2})

    def _point_along(self, nid: str, eid: int, distance: float):
        """A point `distance` metres from nid following eid and then degree-2 continuations."""
        graph = self.graph
        current, edge, travelled = nid, eid, 0.0
        while True:
            nxt = graph.other(edge, current)
            seg = dist(graph.xy[current], graph.xy[nxt])
            if travelled + seg >= distance or seg == 0:
                t = 0 if seg == 0 else (distance - travelled) / seg
                p, q = graph.xy[current], graph.xy[nxt]
                return (p[0] + (q[0] - p[0]) * min(1.0, t), p[1] + (q[1] - p[1]) * min(1.0, t))
            travelled += seg
            onward = [e for e in graph.adj[nxt] if e != edge and graph.edges[e]["kind"] in TAXI_KINDS]
            if len(onward) != 1:
                return graph.xy[nxt]
            current, edge = nxt, onward[0]

    def _centreline_offset(self, identifier: str, point) -> float:
        runway = self.runways[identifier]
        low, high = runway["designators"]
        return abs(signed_offset(point, runway["ends_xy"][low], runway["ends_xy"][high]))

    # ------------------------------------------------------------------ holding points
    def _access_distance_field(self) -> dict[str, tuple[float, str]]:
        """Taxi-path distance from every node to its nearest runway access (not passing other runway nodes)."""
        graph = self.graph
        best: dict[str, tuple[float, str]] = {}
        heap = []
        for access in self.access:
            heap.append((0.0, access["node"], access["runway"]))
        heapq.heapify(heap)
        while heap:
            d, nid, runway = heapq.heappop(heap)
            if nid in best or d > HOLD_CONTEXT_PATH_M:
                continue
            best[nid] = (d, runway)
            if d > 0 and self.runway_of_node.get(nid):
                continue
            for eid in graph.adj[nid]:
                if graph.edges[eid]["kind"] not in TAXI_KINDS:
                    continue
                other = graph.other(eid, nid)
                if other not in best:
                    heapq.heappush(heap, (d + graph.length(eid), other, runway))
        return best

    def place_holding_points(self) -> None:
        graph = self.graph
        candidates = []
        for node in self.nodes.values():
            tags = node.get("tags", {})
            if tags.get("aeroway") == "holding_position" and not _lifecycle(tags):
                candidates.append((f"n{node['id']}", self._xy(node["id"]), tags, f"n{node['id']}"))
        # Holding positions mapped as short lines across a taxiway: use the crossing point.
        grid = self._grid(TAXI_KINDS)
        for way in self.ways.values():
            tags = way.get("tags", {})
            if tags.get("aeroway") != "holding_position" or _lifecycle(tags):
                continue
            points = self._way_points(way)
            hit = None
            for p, q in zip(points, points[1:]):
                for _, _, eid in grid.near_segment(p, q):
                    if eid in graph.edges:
                        found = segment_intersection(p, q, *graph.seg(eid))
                        if found:
                            hit = (eid, found[0])
                            break
                if hit:
                    break
            if hit is None:
                self._issue("warning", "hold_line_off_network",
                            f"Holding-position line w{way['id']} ({tags.get('ref', 'no ref')}) crosses no taxiway; ignored.")
                continue
            eid, point = hit
            nid = graph.new_node(point, "h")
            self._split(eid, nid)
            candidates.append((nid, point, tags, f"w{way['id']}"))
            self._register_hold(nid, tags, f"w{way['id']}", "osm_line", approx=False)
        field = self._access_distance_field()
        grid = self._grid(TAXI_KINDS)
        for nid, point, tags, osm in candidates:
            if nid in self.holds:
                continue
            on_graph = nid in graph.xy and any(graph.edges[e]["kind"] in TAXI_KINDS for e in graph.adj.get(nid, ()))
            if on_graph:
                self._register_hold(nid, tags, osm, "osm", approx=False)
                continue
            best = None
            for _, _, eid in grid.near_point(point, HOLD_SNAP_M):
                if eid not in graph.edges:
                    continue
                projected, t, d = project_on_segment(point, *graph.seg(eid))
                if d > HOLD_SNAP_M:
                    continue
                edge = graph.edges[eid]
                reach = [(field[end][0] + dist(graph.xy[end], projected), field[end][1])
                         for end in (edge["a"], edge["b"]) if end in field]
                if not reach:
                    continue
                path, runway = min(reach)
                offset = self._centreline_offset(runway, projected)
                if path > HOLD_CONTEXT_PATH_M or not HOLD_MIN_OFFSET_M <= offset <= HOLD_MAX_OFFSET_M:
                    continue
                if best is None or d < best[2]:
                    best = (eid, projected, d, runway, offset)
            if best is None:
                self.counts["holds_unplaced"] += 1
                self._issue("warning", "hold_unplaced",
                            f"Holding position {osm} ({tags.get('ref', 'no ref')}) is not on the taxi network and has no "
                            f"plausible taxiway within {HOLD_SNAP_M:.0f} m leading to a runway; ignored.", osm=osm)
                continue
            eid, projected, d, runway, offset = best
            new = graph.new_node(projected, "h")
            self._split(eid, new)
            self._register_hold(new, tags, osm, "osm_snapped", approx=True)
            self._infer("hold_snapped", projected,
                        f"Holding position {tags.get('ref', osm)} snapped {d:.1f} m onto {graph.edges[next(iter(graph.adj[new]))]['ref'] or 'taxiway'} "
                        f"({offset:.0f} m from runway {runway} centreline).", osm=[osm], snap_m=round(d, 2))

    def _register_hold(self, nid: str, tags: dict, osm: str, source: str, approx: bool) -> None:
        kind = (tags.get("holding_position:type") or tags.get("holding_position") or "runway").lower()
        if kind not in ("runway", "ils", "intermediate", "road"):
            kind = "runway"
        self.holds[nid] = {"node": nid, "ref": tags.get("ref", ""), "type": kind, "source": source,
                           "osm": osm, "approx": approx}

    def protect_runway_access(self) -> None:
        """Every taxi branch leaving a runway must meet a runway holding point; synthesise missing ones.

        Phase 1 walks every branch without changing the graph; phase 2 inserts the missing holds. An
        insertion splits an edge, so phase 2 re-finds each branch by its departure direction.
        """
        graph = self.graph
        self.protection: list[dict] = []
        pending = []
        for access in self.access:
            for side, branches in access["sides"].items():
                for branch in branches:
                    result = self._walk_for_hold(access["node"], branch["edge"], access["runway"])
                    entry = {"access": access["node"], "runway": access["runway"], "side": side, **result,
                             "direction": bearing(graph.xy[access["node"]], self._point_along(access["node"], branch["edge"], 5.0))}
                    self.protection.append(entry)
                    if result["status"] in ("unprotected", "partial"):
                        pending.append(entry)
        for entry in pending:
            runway = self.runways[entry["runway"]]
            standard = 90.0 if runway["width_m"] >= 40 else 75.0
            eid = self._edge_towards(entry["access"], entry["direction"])
            ok, placed = self._synthesise_hold(entry["access"], eid, entry["runway"], standard) if eid else (False, [])
            entry["previous_status"] = entry["status"]
            entry["status"] = ("synthesised" if placed else "protected") if ok else "unprotectable"
            entry["holds"] = placed + entry["holds"]

    def _edge_towards(self, nid: str, direction: float) -> int | None:
        graph = self.graph
        best = None
        for eid in graph.adj[nid]:
            if graph.edges[eid]["kind"] not in TAXI_KINDS:
                continue
            diff = angle_diff(bearing(graph.xy[nid], self._point_along(nid, eid, 5.0)), direction)
            if best is None or diff < best[0]:
                best = (diff, eid)
        return best[1] if best and best[0] < 5 else None

    def _walk_for_hold(self, start: str, eid: int, identifier: str) -> dict:
        """Explore outward from a runway access along eid. Protected if every branch meets a hold."""
        graph = self.graph
        stack = [(graph.other(eid, start), eid, graph.length(eid))]
        visited = {start}
        holds, open_branches, links = [], 0, 0
        pavement = self.runways[identifier]["width_m"] / 2
        while stack:
            nid, via, travelled = stack.pop()
            if nid in visited:
                continue
            visited.add(nid)
            hold = self.holds.get(nid)
            if hold and hold["type"] in ("runway", "ils") and self._hold_serves(nid, identifier):
                holds.append(nid)
                continue
            if self.runway_of_node.get(nid):
                if identifier not in self.runway_of_node[nid]:
                    other = max(self.runways[r]["width_m"] / 2 for r in self.runway_of_node[nid] if r in self.runways)
                    if travelled <= pavement + other + INTERSECTION_LINK_MARGIN_M:
                        links += 1          # link inside a runway intersection area: no hold can exist here
                    else:
                        open_branches += 1  # reached another runway with no hold in between
                continue                    # back on the same runway (e.g. a loop between two exits)
            onward = [e for e in graph.adj[nid] if e != via and graph.edges[e]["kind"] in TAXI_KINDS]
            if travelled > HOLD_SEARCH_PATH_M:
                open_branches += 1
                continue
            if not onward:
                open_branches += 0 if travelled < 60 else 1
                continue
            for edge in onward:
                stack.append((graph.other(edge, nid), edge, travelled + graph.length(edge)))
        if not holds and not open_branches:
            status = "runway_link" if links else "dead_end"   # not an access route from the taxi network
        else:
            status = "protected" if holds and not open_branches else ("partial" if holds else "unprotected")
        return {"status": status, "holds": holds, "open_branches": open_branches}

    def _hold_serves(self, nid: str, identifier: str) -> bool:
        """A runway hold protects the runway whose centreline it is nearest to (and plausibly close)."""
        point = self.graph.xy[nid]
        offset = self._centreline_offset(identifier, point)
        if not HOLD_MIN_OFFSET_M <= offset <= HOLD_MAX_OFFSET_M:
            return False
        return all(offset <= self._centreline_offset(other, point) + 1.0 for other in self.runways if other != identifier)

    def _synthesise_hold(self, start: str, eid: int, identifier: str, standard: float) -> tuple[bool, list[str]]:
        """Place runway holds `standard` metres from the centreline on every branch leaving the runway.

        Rapid exits are often mapped as lead-off lines that fork while still on the runway pavement;
        a fork inside the pavement (plus margin) is part of the runway area, so the walk continues
        into each onward branch that keeps moving away from the centreline. Branches turning back
        towards the runway are other accesses and are protected on their own. Returns (every branch
        protected, holds placed); a branch may need none because it is already protected further out,
        dead-ends, or returns to this runway.
        """
        placed = []
        ok = self._synthesise_branch(start, eid, identifier, standard, placed, set(), depth=0)
        return ok, placed

    def _synthesise_branch(self, start, eid, identifier, standard, placed, visited, depth) -> bool:
        graph = self.graph
        runway = self.runways[identifier]
        pavement = runway["width_m"] / 2 + RUNWAY_LINK_MARGIN_M
        current, edge = start, eid
        for _ in range(200):
            nxt = graph.other(edge, current)
            if nxt in visited:
                return True
            visited.add(nxt)
            p, q = graph.xy[current], graph.xy[nxt]
            op, oq = self._centreline_offset(identifier, p), self._centreline_offset(identifier, q)
            if oq >= standard > op:
                t = (standard - op) / max(oq - op, 1e-6)
                point = (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)
                nid = graph.new_node(point, "h")
                self._split(edge, nid)
                self._register_hold(nid, {"ref": ""}, "", "synthesised", approx=True)
                ref = next((graph.edges[e]["ref"] for e in graph.adj[nid] if graph.edges[e]["ref"]), "") or "taxiway"
                self._infer("hold_synthesised", point,
                            f"No runway holding point mapped on {ref} towards runway {identifier}; synthesised "
                            f"{standard:.0f} m from the centreline.", runway=identifier, node=nid)
                placed.append(nid)
                return True
            if self.runway_of_node.get(nxt):
                return identifier in self.runway_of_node[nxt]       # back on this runway: nothing to protect
            existing = self.holds.get(nxt)
            if existing and existing["type"] in ("runway", "ils") and self._hold_serves(nxt, identifier):
                return True                                          # already protected further out
            onward = [e for e in graph.adj[nxt] if e != edge and graph.edges[e]["kind"] in TAXI_KINDS]
            if not onward:
                return True                                          # dead end: no route through here
            if len(onward) == 1:
                current, edge = nxt, onward[0]
                continue
            # A fork before the standard distance.
            if oq < pavement and depth < 4:
                outward = [e for e in onward
                           if self._centreline_offset(identifier, self._point_along(nxt, e, 10.0)) > oq]
                return all(self._synthesise_branch(nxt, e, identifier, standard, placed, visited, depth + 1)
                           for e in outward)
            if oq >= HOLD_MIN_OFFSET_M:
                self._register_hold(nxt, {"ref": ""}, "", "synthesised", approx=True)
                self._infer("hold_synthesised", q,
                            f"Runway {identifier}: taxiway branches before the standard holding distance; holding point "
                            f"synthesised at the junction {oq:.0f} m from the centreline.", runway=identifier, node=nxt)
                placed.append(nxt)
                return True
            return False
        return False

    # ------------------------------------------------------------------ descriptive polygons
    def build_polygons(self) -> None:
        for way in self.ways.values():
            tags = way.get("tags", {})
            kind = tags.get("aeroway")
            if kind in self.polygons and self._closed(way) and not _lifecycle(tags):
                self.polygons[kind].append({"osm": f"w{way['id']}", "ref": tags.get("ref", "") or tags.get("name", ""),
                                            "outline": self._way_points(way)})
        for relation in self.relations.values():
            tags = relation.get("tags", {})
            kind = tags.get("aeroway")
            if kind not in self.polygons or _lifecycle(tags):
                continue
            for member in relation.get("members", []):
                if member.get("type") == "way" and member.get("role", "outer") == "outer" and member["ref"] in self.ways:
                    way = self.ways[member["ref"]]
                    if self._closed(way):
                        self.polygons[kind].append({"osm": f"r{relation['id']}", "ref": tags.get("ref", "") or tags.get("name", ""),
                                                    "outline": self._way_points(way)})

    # ------------------------------------------------------------------ stands
    def build_stands(self) -> None:
        graph = self.graph
        taxi_grid = self._grid(TAXI_KINDS)
        block_grid = self._grid(("runway",) + TAXI_KINDS)
        terminal_edges = SegmentGrid(60.0)
        for polygon in self.polygons["terminal"]:
            outline = polygon["outline"]
            for p, q in zip(outline, outline[1:]):
                terminal_edges.add(p, q, polygon["osm"])
        raw = []
        for node in self.nodes.values():
            tags = node.get("tags", {})
            if tags.get("aeroway") == "parking_position" and not _lifecycle(tags):
                raw.append({"osm": f"n{node['id']}", "ref": tags.get("ref", ""), "xy": self._xy(node["id"]),
                            "lead_in": None, "tags": tags})
        for way in self.ways.values():
            tags = way.get("tags", {})
            if tags.get("aeroway") != "parking_position" or _lifecycle(tags):
                continue
            ids = [node_id for node_id in way.get("nodes", []) if node_id in self.nodes]
            if len(ids) < 2:
                continue
            if self._closed(way):
                points = self._way_points(way)
                centre = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
                raw.append({"osm": f"w{way['id']}", "ref": tags.get("ref", ""), "xy": centre, "lead_in": None, "tags": tags})
                continue
            shared = [node_id for node_id in ids if f"n{node_id}" in graph.xy
                      and any(graph.edges[e]["kind"] in TAXI_KINDS for e in graph.adj.get(f"n{node_id}", ()))]
            if shared:
                anchor = shared[0]
                tip = ids[-1] if anchor != ids[-1] else ids[0]
                raw.append({"osm": f"w{way['id']}", "ref": tags.get("ref", ""), "xy": self._xy(tip),
                            "lead_in": (f"n{anchor}", [self._xy(n) for n in (ids if tip == ids[-1] else ids[::-1])]),
                            "tags": tags})
            else:
                first, last = self._xy(ids[0]), self._xy(ids[-1])
                # The end nearer the taxi network is the lead-in end; the stand is the other end.
                def gap(p):
                    near = [project_on_segment(p, *graph.seg(e))[2] for _, _, e in taxi_grid.near_point(p, STAND_LINK_MAX_M)
                            if e in graph.edges]
                    return min(near) if near else 1e9
                tip, lead = (last, first) if gap(first) <= gap(last) else (first, last)
                raw.append({"osm": f"w{way['id']}", "ref": tags.get("ref", ""), "xy": tip, "lead_in": None,
                            "link_from": lead, "tags": tags})
        used_refs = defaultdict(int)
        for stand in raw:
            ref = stand["ref"].strip()
            if not ref:
                self.counts["stands_without_ref"] += 1
            used_refs[ref] += 1
        seen = defaultdict(int)
        for stand in raw:
            ref = stand["ref"].strip()
            seen[ref] += 1
            identifier = ref if ref and used_refs[ref] == 1 else (f"{ref}#{seen[ref]}" if ref else f"STAND-{stand['osm']}")
            record = {"id": identifier, "ref": ref, "osm": stand["osm"], "xy": stand["xy"], "node": None,
                      "connection": "none", "approx": False, "gate": ""}
            if any(point_in_polygon(stand["xy"], polygon["outline"]) for polygon in self.polygons["terminal"]):
                record["connection"] = "inside_terminal"
                self._issue("warning", "stand_inside_terminal", f"Stand {identifier} lies inside a terminal outline; excluded.")
                self.stands.append(record)
                continue
            if stand["lead_in"]:
                anchor, line = stand["lead_in"]
                tip = graph.new_node(stand["xy"], "s")
                graph.add_edge(anchor, tip, kind="stand", ref=identifier, way=stand["osm"], layer=0, separated=False,
                               approx=False, geometry=line)
                record.update(node=tip, connection="mapped_lead_in")
            else:
                origin = stand.get("link_from", stand["xy"])
                link = self._stand_link(origin, taxi_grid, block_grid, terminal_edges)
                if link is None:
                    record["connection"] = "unconnected"
                    self.counts["stands_unconnected"] += 1
                else:
                    eid, projected, d, inference = link
                    junction = self._split_at(eid, projected)
                    tip = graph.new_node(stand["xy"], "s")
                    geometry = [stand["xy"], origin, projected] if origin is not stand["xy"] else [stand["xy"], projected]
                    graph.add_edge(junction, tip, kind="stand", ref=identifier, way=stand["osm"], layer=0, separated=False,
                                   approx=True, inference=inference, geometry=geometry[::-1])
                    record.update(node=tip, connection="apron_link" if inference == "stand_apron_link" else "inferred_link",
                                  approx=True)
                    how = "across its apron" if inference == "stand_apron_link" else "no mapped lead-in"
                    self._infer(inference, projected,
                                f"Stand {identifier} connected to {graph.edges[next(iter(graph.adj[junction]))]['ref'] or 'taxilane'} "
                                f"({d:.0f} m connector; {how}).", osm=[stand["osm"]], link_m=round(d, 1))
            self.stands.append(record)
        for node in self.nodes.values():
            tags = node.get("tags", {})
            if tags.get("aeroway") == "gate" and tags.get("ref"):
                xy = self._xy(node["id"])
                self.gates.append({"ref": tags["ref"], "xy": xy, "osm": f"n{node['id']}"})
                nearest = min((s for s in self.stands if s["node"]), key=lambda s: dist(s["xy"], xy), default=None)
                if nearest is not None and dist(nearest["xy"], xy) <= 100 and not nearest["gate"]:
                    nearest["gate"] = tags["ref"]

    def _split_at(self, eid: int, point) -> str:
        graph = self.graph
        edge = graph.edges[eid]
        for end in (edge["a"], edge["b"]):
            if dist(graph.xy[end], point) <= 1.0:
                return end
        nid = graph.new_node(point, "k")
        self._split(eid, nid)
        return nid

    def _stand_link(self, origin, taxi_grid, block_grid, terminal_edges):
        graph = self.graph
        options = []
        for _, _, eid in taxi_grid.near_point(origin, STAND_LINK_MAX_M):
            if eid not in graph.edges:
                continue
            projected, t, d = project_on_segment(origin, *graph.seg(eid))
            if d <= STAND_LINK_MAX_M:
                options.append((d + (0 if graph.edges[eid]["kind"] == "taxilane" else 10), d, eid, projected))
        for _, d, eid, projected in sorted(options):
            if not self._link_clear(origin, projected, eid, block_grid, terminal_edges):
                continue
            return eid, projected, d, "stand_link_inferred"
        # No taxilane close by: stands on an open apron may be reached across it, but only if the
        # whole connector stays inside one mapped apron polygon.
        aprons = [polygon["outline"] for polygon in self.polygons["apron"] if point_in_polygon(origin, polygon["outline"])]
        if not aprons:
            return None
        options = []
        for _, _, eid in taxi_grid.near_point(origin, APRON_LINK_MAX_M):
            if eid not in graph.edges:
                continue
            projected, t, d = project_on_segment(origin, *graph.seg(eid))
            if STAND_LINK_MAX_M < d <= APRON_LINK_MAX_M:
                options.append((d, eid, projected))
        for d, eid, projected in sorted(options):
            steps = max(2, int(d // 10))
            # The apron usually ends at the taxiway edge, so the last APRON_EDGE_ALLOWANCE_M before the
            # joining point may lie outside it; everything else must be on the stand's apron.
            inside = all(any(point_in_polygon(sample, outline) for outline in aprons)
                         or dist(sample, projected) <= APRON_EDGE_ALLOWANCE_M
                         for sample in ((origin[0] + (projected[0] - origin[0]) * i / steps,
                                         origin[1] + (projected[1] - origin[1]) * i / steps) for i in range(1, steps)))
            if inside and self._link_clear(origin, projected, eid, block_grid, terminal_edges):
                return eid, projected, d, "stand_apron_link"
        return None

    def _link_clear(self, a, b, target: int, block_grid, terminal_edges) -> bool:
        graph = self.graph
        for _, _, eid in block_grid.near_segment(a, b):
            if eid == target or eid not in graph.edges:
                continue
            hit = segment_intersection(a, b, *graph.seg(eid))
            if hit and dist(hit[0], b) > 1.0:
                return False            # would cross a runway or another taxiway
        for p, q, _ in terminal_edges.near_segment(a, b):
            if segment_intersection(a, b, p, q):
                return False
        return True

    # ------------------------------------------------------------------ run
    def _phase(self, step) -> None:
        self._live_grids = []
        step()
        self._live_grids = []

    def build(self) -> dict:
        self.parse()
        for step in (self.build_runways, self.build_taxiways, self.connect_unshared_intersections,
                     self.link_ends_at_runway_edge, self.snap_dangling_ends, self.analyse_access,
                     self.place_holding_points,
                     self.analyse_access,          # holding points split edges; refresh the access branches
                     self.protect_runway_access, self.build_polygons, self.build_stands,
                     # Synthesised holds and stand links split edges after the access branches were
                     # recorded; re-derive them from the final graph so every branch keeps its side.
                     self.analyse_access):
            self._phase(step)
        return self.export()

    # ------------------------------------------------------------------ export
    def export(self) -> dict:
        from atc.airportdata.export import export_layout
        return export_layout(self)
