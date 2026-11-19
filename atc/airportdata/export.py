"""Collapse the builder's node-to-node graph into a compact layout document.

Vertices kept: junctions and dead ends, runway access and runway end nodes, holding points, stand
nodes and every inferred node. Degree-2 shape nodes become edge geometry (simplified to 0.3 m).
A chain is also cut wherever kind, name, runway or approximation status changes, so every exported
edge has one uniform set of attributes and an approximate segment is never merged into mapped data.
"""
from __future__ import annotations

from atc.airportdata.geo import dist, polyline_length, signed_offset

SIMPLIFY_M = 0.3


def _douglas_peucker(points, tolerance):
    if len(points) < 3:
        return list(points)
    a, b = points[0], points[-1]
    worst, index = 0.0, 0
    for i in range(1, len(points) - 1):
        d = abs(signed_offset(points[i], a, b)) if dist(a, b) > 0 else dist(points[i], a)
        if d > worst:
            worst, index = d, i
    if worst <= tolerance:
        return [a, b]
    left = _douglas_peucker(points[:index + 1], tolerance)
    return left[:-1] + _douglas_peucker(points[index:], tolerance)


def _signature(edge: dict) -> tuple:
    return edge["kind"], edge.get("ref", ""), edge.get("runway"), bool(edge.get("approx")), edge.get("inference")


def export_layout(builder) -> dict:
    graph, plane = builder.graph, builder.plane

    def ll(xy):
        lat, lon = plane.to_latlon(*xy)
        return [round(lat, 7), round(lon, 7)]

    access_nodes = {access["node"] for access in builder.access}
    runway_end_nodes = {}
    for identifier, runway in builder.runways.items():
        nodes = builder.runway_nodes(identifier)
        for designator, xy in runway["ends_xy"].items():
            if nodes:
                nearest = min(nodes, key=lambda nid: dist(graph.xy[nid], xy))
                if dist(graph.xy[nearest], xy) < 1.0:
                    runway_end_nodes[(identifier, designator)] = nearest
    special = (access_nodes | set(builder.holds) | set(runway_end_nodes.values())
               | {stand["node"] for stand in builder.stands if stand["node"]})
    used = {nid for nid, edges in graph.adj.items() if edges}

    def kept(nid: str) -> bool:
        edges = graph.adj[nid]
        if len(edges) != 2 or nid in special or not nid.startswith("n"):
            return True
        first, second = (graph.edges[eid] for eid in edges)
        return _signature(first) != _signature(second)

    vertices = {nid for nid in used if kept(nid)}
    edge_map: dict[int, str] = {}
    exported = []
    consumed: set[int] = set()
    for start in sorted(vertices):
        for eid in sorted(graph.adj[start]):
            if eid in consumed:
                continue
            chain, current, edge = [start], start, eid
            members = []
            while True:
                consumed.add(edge)
                members.append(edge)
                nxt = graph.other(edge, current)
                chain.append(nxt)
                if nxt in vertices:
                    break
                onward = [e for e in graph.adj[nxt] if e != edge]
                current, edge = nxt, onward[0]
            attrs = graph.edges[members[0]]
            if attrs.get("geometry"):
                points = list(attrs["geometry"])
                if dist(points[0], graph.xy[chain[0]]) > dist(points[-1], graph.xy[chain[0]]):
                    points.reverse()
                points[0], points[-1] = graph.xy[chain[0]], graph.xy[chain[-1]]
            else:
                points = [graph.xy[nid] for nid in chain]
            identifier = f"e{len(exported) + 1}"
            for member in members:
                edge_map[member] = identifier
            record = {"id": identifier, "a": chain[0], "b": chain[-1], "kind": attrs["kind"],
                      "ref": attrs.get("ref", ""), "length_m": round(polyline_length(points), 1),
                      "geometry": [ll(p) for p in _douglas_peucker(points, SIMPLIFY_M)],
                      "approximate": bool(attrs.get("approx")), "osm": attrs.get("way", "")}
            if attrs.get("runway"):
                record["runway"] = attrs["runway"]
            if attrs.get("inference"):
                record["inference"] = attrs["inference"]
            exported.append(record)

    runway_sets = {nid: sorted(runways) for nid, runways in builder.runway_of_node.items() if nid in vertices}
    nodes = []
    for nid in sorted(vertices):
        record = {"id": nid, "lat": ll(graph.xy[nid])[0], "lon": ll(graph.xy[nid])[1]}
        if runway_sets.get(nid):
            record["runways"] = runway_sets[nid]
        if not nid.startswith("n"):
            record["inferred"] = True
        nodes.append(record)

    hold_runway = {}
    for entry in builder.protection:
        for nid in entry.get("holds", []):
            hold_runway.setdefault(nid, set()).add(entry["runway"])
    holds = []
    for index, (nid, hold) in enumerate(sorted(builder.holds.items()), start=1):
        runways = sorted(hold_runway.get(nid, ()))
        offsets = {runway: round(builder._centreline_offset(runway, graph.xy[nid]), 1) for runway in runways}
        holds.append({"id": f"H{index}", "node": nid, "ref": hold["ref"], "type": hold["type"],
                      "source": hold["source"], "approximate": hold["approx"], "osm": hold["osm"],
                      "protects": runways, "centreline_offset_m": offsets})

    runways = []
    for identifier, runway in sorted(builder.runways.items()):
        ends = {}
        for designator in runway["designators"]:
            ends[designator] = {"lat": ll(runway["ends_xy"][designator])[0], "lon": ll(runway["ends_xy"][designator])[1],
                                "node": runway_end_nodes.get((identifier, designator)),
                                "true_heading": round(runway["heading"][designator], 2)}
        runways.append({"id": identifier, "designators": runway["designators"], "ends": ends,
                        "length_m": round(runway["length_m"], 1), "width_m": round(runway["width_m"], 1),
                        "osm": runway["osm"], "centreline_source": runway["centreline_source"]})

    access = []
    for item in builder.access:
        access.append({"node": item["node"], "runway": item["runway"],
                       "along_m": {key: round(value, 1) for key, value in item["along_from"].items()},
                       "sides": {side: [{"edge": edge_map.get(branch["edge"], ""), "angle_deg": branch["angle"]}
                                        for branch in branches] for side, branches in item["sides"].items()},
                       "crossing": item["crossing"]})
    protection = [{"access": entry["access"], "runway": entry["runway"], "side": entry["side"],
                   "status": entry["status"], "holds": [nid for nid in entry.get("holds", []) if nid],
                   "open_branches": entry.get("open_branches", 0)} for entry in builder.protection]

    stands = []
    for stand in builder.stands:
        stands.append({"id": stand["id"], "ref": stand["ref"], "lat": ll(stand["xy"])[0], "lon": ll(stand["xy"])[1],
                       "node": stand["node"], "connection": stand["connection"], "approximate": stand["approx"],
                       "gate": stand["gate"], "osm": stand["osm"]})

    def polygons(kind):
        return [{"osm": polygon["osm"], "ref": polygon["ref"],
                 "outline": [ll(p) for p in _douglas_peucker(polygon["outline"], 1.0)]}
                for polygon in builder.polygons[kind]]

    return {
        "runways": runways, "nodes": nodes, "edges": exported, "runway_access": access,
        "holding_points": holds, "runway_protection": protection, "stands": stands,
        "gates": [{"ref": gate["ref"], "lat": ll(gate["xy"])[0], "lon": ll(gate["xy"])[1], "osm": gate["osm"]}
                  for gate in builder.gates],
        "aprons": polygons("apron"), "terminals": polygons("terminal"),
        "inferred": builder.inferred, "build_issues": builder.issues, "build_counts": dict(builder.counts),
    }
