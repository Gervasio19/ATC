"""Independent safety check of a finished taxi route.

Deliberately shares no code with atc.surface.routing: it measures headings with its own sampler,
decides runway sides from the runway's end coordinates (not from the importer's access records) and
tracks protections with plain sets of runway ids. A route that passes the router but fails here
points at a defect in one of the two, which the tests treat as a failure.

check_route returns a list of human-readable problems; an empty list means the route is safe under:
  * same layout version; consecutive edges join consecutive nodes;
  * no runway edges; stand edges only as the first or last edge, at the route's own stand;
  * heading deflection at every junction (and leaving a landing runway) <= 120 degrees, measured
    over the 15 m of geometry nearest the junction (edges under 1 m have no direction; the turn off
    the start stand's lead-in stands for the unmodelled pushback and is not limited);
  * runway nodes inside the route belong to one runway and are crossed to the other side;
  * every runway node entered (including the departure entry) is preceded by a holding point
    protecting that runway since the previous runway node, with no crossing left unvacated;
  * after a crossing, and after landing, the runway is vacated past its holding point before the
    next runway or the end of the route.
"""
from __future__ import annotations

import math

LIMIT_DEG = 120.0
SAMPLE_M = 15.0
SIDE_SAMPLE_M = 10.0
NM_M = 1852.0


def _point_at(points, metres: float):
    """Point `metres` along a polyline from its first point (or its last point)."""
    remaining = metres / NM_M
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        length = math.hypot(x2 - x1, y2 - y1)
        if length >= remaining and length > 0:
            f = remaining / length
            return x1 + (x2 - x1) * f, y1 + (y2 - y1) * f
        remaining -= length
    return points[-1]


def _heading(a, b) -> float:
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0


def _turn(a: float, b: float) -> float:
    d = (b - a) % 360.0
    return min(d, 360.0 - d)


def _oriented(edge, node):
    return list(edge.points) if node == edge.a else list(reversed(edge.points))


def _side(runway, point) -> int:
    (x1, y1), (x2, y2) = [(runway.ends[d].x, runway.ends[d].y) for d in runway.designators]
    cross = (x2 - x1) * (point[1] - y1) - (y2 - y1) * (point[0] - x1)
    length = math.hypot(x2 - x1, y2 - y1) or 1.0
    offset_m = cross / length * NM_M
    return 0 if abs(offset_m) < 0.5 else (1 if offset_m > 0 else -1)


def check_route(surface, route) -> list[str]:
    problems = []
    if route.layout_version != surface.layout_version:
        return ["route was made for a different layout version"]
    nodes, edges = list(route.nodes), list(route.edges)
    if len(edges) != len(nodes) - 1 or not nodes:
        return ["node and edge sequences do not match"]
    for i, edge_id in enumerate(edges):
        edge = surface.edges.get(edge_id)
        if edge is None or {edge.a, edge.b} != {nodes[i], nodes[i + 1]}:
            return [f"edge {edge_id} does not join {nodes[i]} and {nodes[i + 1]}"]
        if edge.kind == "runway":
            problems.append(f"taxis along runway edge {edge_id}")
        if edge.kind == "stand" and 0 < i < len(edges) - 1:
            problems.append(f"passes through stand lead-in {edge_id}")
    stand_nodes = {stand.node: stand.id for stand in surface.stands.values() if stand.node}
    if edges and surface.edges[edges[0]].kind == "stand" and nodes[0] not in stand_nodes:
        problems.append("starts on a stand lead-in without starting at that stand")
    if route.purpose == "to_stand":
        if stand_nodes.get(nodes[-1]) != route.stand:
            problems.append(f"does not end at stand {route.stand}")
    # Turns, measured over the geometry nearest each junction.
    previous_heading = None
    if route.start_runway:
        runway = surface.runways[route.start_runway]
        if route.landing_end not in runway.designators:
            return problems + ["landing route does not say which direction it landed"]
        previous_heading = runway.ends[route.landing_end].true_heading
    for i, edge_id in enumerate(edges):
        edge = surface.edges[edge_id]
        geometry = _oriented(edge, nodes[i])
        length_m = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(geometry, geometry[1:])) * NM_M
        if length_m < 1.0:
            previous_heading = None      # a point-like edge has no direction to turn from or to
            continue
        leave = _heading(geometry[0], _point_at(geometry, SAMPLE_M))
        pushback = i == 1 and surface.edges[edges[0]].kind == "stand" and nodes[0] in stand_nodes
        if previous_heading is not None and not pushback and _turn(previous_heading, leave) > LIMIT_DEG:
            problems.append(f"turn of {_turn(previous_heading, leave):.0f} degrees at {nodes[i]}")
        back = list(reversed(geometry))
        previous_heading = _heading(_point_at(back, SAMPLE_M), back[0])
    # Runway nodes, holding points and vacating.
    protected, unvacated = set(), set()
    if route.start_runway:
        if route.start_runway not in surface.nodes[nodes[0]].runways:
            problems.append("landing route does not start on the landed runway")
        unvacated.add(route.start_runway)
    sequence = nodes[1:] + ([route.entry_node] if route.purpose == "departure" else [])
    for k, node in enumerate(sequence, start=1):
        hold = surface.holds.get(node)
        if hold and hold.type in ("runway", "ils"):
            protected |= set(hold.protects)
            unvacated -= set(hold.protects)
        runways = set(surface.nodes[node].runways) if node in surface.nodes else set()
        if not runways:
            continue
        missing = runways - protected
        if missing:
            problems.append(f"enters runway {', '.join(sorted(missing))} at {node} without passing its holding point")
        if unvacated:
            problems.append(f"enters a runway at {node} before vacating {', '.join(sorted(unvacated))}")
        is_entry = route.purpose == "departure" and k == len(sequence)
        if is_entry:
            if surface.runway_of_end(route.runway_end).id not in runways:
                problems.append(f"entry {node} is not on the runway of {route.runway_end}")
            continue
        if len(runways) != 1:
            problems.append(f"passes through runway intersection {node}")
        else:
            runway = surface.runways[next(iter(runways))]
            if k < len(nodes) - 1:
                before = _oriented(surface.edges[edges[k - 1]], node)
                after = _oriented(surface.edges[edges[k]], node)
                side_in = _side(runway, _point_at(before, SIDE_SAMPLE_M))
                side_out = _side(runway, _point_at(after, SIDE_SAMPLE_M))
                if side_in == 0 or side_out == 0 or side_in == side_out:
                    problems.append(f"does not cross runway {runway.id} at {node} (same-side excursion)")
        protected = set()
        unvacated |= runways
    if unvacated:
        problems.append(f"ends without vacating {', '.join(sorted(unvacated))}")
    if route.purpose == "departure":
        hold = surface.holds.get(nodes[-1])
        runway = surface.runway_of_end(route.runway_end).id
        if not hold or runway not in hold.protects:
            problems.append("departure route does not end at a holding point for its runway")
    return problems

