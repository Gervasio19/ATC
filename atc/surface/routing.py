"""Safe taxi routes on an AirportSurface.

Search: Dijkstra over states (node, incoming edge, P, C), where
  P = runways protected by a holding point passed since the last runway node (bit mask), and
  C = runways crossed whose far-side holding point has not been passed yet (bit mask).
(node, incoming edge) alone cannot express the hold-short rules, which depend on what lies behind
the aircraft on the path; P and C make every rule a local check on each transition, so an unsafe
route is never produced. atc.surface.safety.check_route re-verifies routes independently.

Hard rules, applied when a step is added:
  1. Runway edges are never traversed (no taxiing along a runway).
  2. Stand edges only as the first step from the start stand or the last step into the goal stand.
  3. Heading deflection between consecutive edges <= MAX_DEFLECTION_DEG. Headings are measured over
     the HEADING_SAMPLE_M of edge geometry nearest the junction, so curved and kinked edges are
     judged by their real shape, not by node-to-node chords. An edge shorter than
     MIN_HEADING_EDGE_M has no direction; no turn is measured against it (as at a route's start).
     Leaving a stand, the turn from the lead-in onto the network is not limited: that movement is
     a pushback in reality, and pushback is not modelled (departures start taxiing from the stand).
     Turning into a stand at the end of a route is limited.
  4. Entering a runway node requires every runway at that node in P and C empty.
  5. A runway node is passed through only as a crossing: it must belong to exactly one runway and
     the outgoing edge must lie on the other side from the incoming one. The crossed runway is then
     added to C; the route must pass a hold protecting it on the far side before entering another
     runway node or ending (rule 6).
  6. A route can only end with C empty. Routes from a landing exit start with the landed runway in C,
     so the aircraft must pass that runway's holding point to have vacated it.

Operational blocks (set on the surface before the router is built): closed taxi edges and never-entered
runways are skipped, and one-way taxi edges (`surface.one_way_edges`: edge -> the node it is entered from;
none ship with any airport) are only taken in their direction.

Preference (cost only, never a substitute for the rules): length plus CROSSING_PENALTY_M per crossing.
Ties are broken by push order over sorted adjacency, so routes are deterministic.

Departure routes go to the entry nearest the threshold among the reachable ones (full-length
departure) and end at the last holding point before it; the hold-to-runway part is kept separately
as `lineup`.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field

from atc.surface.surface import NM_M, AirportSurface

MAX_DEFLECTION_DEG = 120.0
MIN_HEADING_EDGE_M = 1.0          # shorter edges (e.g. a stand mapped on the taxilane) have no direction
HEADING_SAMPLE_M = 15.0
CROSSING_PENALTY_M = 600.0
VACATE_BEYOND_M = 100.0           # vacate-only routes continue this far past the holding point
TAXI_KINDS = ("taxiway", "taxilane")


def _bearing(a, b) -> float:
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0


def _deflection(a: float, b: float) -> float:
    return abs((b - a + 180.0) % 360.0 - 180.0)


def _sample_heading(points) -> float:
    """Heading from points[0] to the point HEADING_SAMPLE_M along the polyline (or its end)."""
    start = points[0]
    travelled = 0.0
    target = HEADING_SAMPLE_M / NM_M
    for p, q in zip(points, points[1:]):
        seg = math.hypot(q[0] - p[0], q[1] - p[1])
        if travelled + seg >= target and seg > 0:
            t = (target - travelled) / seg
            return _bearing(start, (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
        travelled += seg
    return _bearing(start, points[-1])


@dataclass(frozen=True)
class RouteEvent:
    kind: str            # taxiway, hold_short, cross_runway, vacated, holding_point, stand
    along_nm: float
    node: str
    runway: str = ""
    ref: str = ""


@dataclass
class TaxiRoute:
    layout_version: str
    purpose: str                     # departure | to_stand
    nodes: list
    edges: list
    points: list
    length_nm: float
    events: list = field(default_factory=list)
    crossings: list = field(default_factory=list)   # (runway, hold_before, hold_after)
    taxiways: list = field(default_factory=list)
    runway_end: str = ""
    entry_node: str = ""
    lineup: list = field(default_factory=list)      # departure: points from the holding point to the entry
    stand: str = ""
    start_runway: str = ""                          # to_stand from a landing exit
    landing_end: str = ""                           # direction landed, for the turn off the runway
    lineup_edges: list = field(default_factory=list)  # departure: edges from the holding point to the entry

    def to_dict(self) -> dict:
        return {"layout_version": self.layout_version, "purpose": self.purpose, "nodes": list(self.nodes),
                "edges": list(self.edges), "runway_end": self.runway_end, "entry_node": self.entry_node,
                "stand": self.stand, "start_runway": self.start_runway, "landing_end": self.landing_end,
                "lineup_edges": list(self.lineup_edges)}

    @classmethod
    def from_dict(cls, surface: AirportSurface, raw: dict) -> "TaxiRoute":
        if raw.get("layout_version") != surface.layout_version:
            raise ValueError("Taxi route was made for a different airport layout version.")
        lineup, lineup_edges = [], list(raw.get("lineup_edges") or [])
        if raw.get("entry_node"):
            current = raw["nodes"][-1]
            if not lineup_edges:
                # Dictionaries written before lineup_edges existed only recorded single-edge line-ups.
                edge = next((surface.edges[e] for e in surface.adjacency.get(current, ())
                             if surface.edges[e].other(current) == raw["entry_node"]), None)
                lineup_edges = [edge.id] if edge else []
            for edge_id in lineup_edges:
                edge = surface.edges.get(edge_id)
                if edge is None or current not in (edge.a, edge.b):
                    raise ValueError("Taxi route line-up does not follow the airport graph.")
                points = edge.points_from(current)
                lineup += list(points if not lineup else points[1:])
                current = edge.other(current)
            if lineup_edges and current != raw["entry_node"]:
                raise ValueError("Taxi route line-up does not reach its runway entry.")
        return _assemble(surface, raw["purpose"], list(raw["nodes"]), list(raw["edges"]),
                         runway_end=raw.get("runway_end", ""), entry_node=raw.get("entry_node", ""),
                         stand=raw.get("stand", ""), start_runway=raw.get("start_runway", ""), lineup=lineup,
                         landing_end=raw.get("landing_end", ""), lineup_edges=lineup_edges)

    @property
    def phrase(self) -> str:
        return ", ".join(self.taxiways)


class TaxiRouter:
    def __init__(self, surface: AirportSurface) -> None:
        self.surface = surface
        self.bit = {runway: 1 << index for index, runway in enumerate(sorted(surface.runways))}
        self.node_mask = {node.id: self._mask(node.runways) for node in surface.nodes.values() if node.runways}
        self.hold_mask = {hold.node: self._mask(hold.protects) for hold in surface.holds.values()
                          if hold.type in ("runway", "ils") and hold.protects}
        # Heading leaving each node along each edge, and arriving at each node along each edge.
        self.leave, self.arrive = {}, {}
        for edge in surface.edges.values():
            for node in (edge.a, edge.b):
                if edge.length_nm * NM_M < MIN_HEADING_EDGE_M:
                    self.leave[(edge.id, node)] = self.arrive[(edge.id, node)] = None
                    continue
                away = _sample_heading(edge.points_from(node))
                self.leave[(edge.id, node)] = away
                # Arriving at `node` along this edge is travelling opposite to leaving it.
                self.arrive[(edge.id, node)] = (away + 180.0) % 360.0
        self.stand_node = {stand.node: stand.id for stand in surface.stands.values() if stand.node}
        self.side = {(access.node, edge): side for items in surface.access.values() for access in items
                     for side, edges in access.sides.items() for edge in edges}
        self._step_cache: dict = {}
        # Operational blocks (set on the surface from the airport's capabilities): never entered.
        self.blocked_edges = frozenset(getattr(surface, "blocked_edges", ()))
        self.blocked_mask = self._mask(getattr(surface, "blocked_runways", ()))
        self.one_way = dict(getattr(surface, "one_way_edges", {}) or {})     # edge -> node it is entered from

    def _mask(self, runways) -> int:
        mask = 0
        for runway in runways:
            mask |= self.bit.get(runway, 0)
        return mask

    # ------------------------------------------------------------------ search
    def _steps(self, incoming: str | None, node: str, heading: float | None = None) -> tuple:
        """Steps allowed from `node` after arriving by `incoming` under the static rules 1, 3 and 5.

        Cached per (incoming, node); the path-dependent rules 2, 4 and 6 are applied in _search.
        Arriving by a stand edge means leaving the start stand (rule 2), so no turn is limited
        there: that movement stands for the unmodelled pushback. `heading` is used only for the
        first step of a route from a landing exit.
        """
        key = (incoming, node, heading)
        cached = self._step_cache.get(key)
        if cached is not None:
            return cached
        surface, edges = self.surface, self.surface.edges
        on_runway = node in self.node_mask
        steps = []
        if not (on_runway and incoming is not None and bin(self.node_mask[node]).count("1") != 1):
            if incoming is None:
                arrival = heading
            elif edges[incoming].kind == "stand":
                arrival = None
            else:
                arrival = self.arrive[(incoming, node)]
            for edge_id in surface.adjacency.get(node, ()):
                if edge_id == incoming:
                    continue
                edge = edges[edge_id]
                if edge.kind == "runway":
                    continue                                                  # rule 1
                if edge_id in self.blocked_edges:
                    continue                                                  # closed (capabilities)
                if edge_id in self.one_way and self.one_way[edge_id] != node:
                    continue                                                  # against a one-way taxi edge
                if self.node_mask.get(edge.other(node), 0) & self.blocked_mask:
                    continue                                                  # a runway that is never entered
                leave = self.leave[(edge_id, node)]
                if arrival is not None and leave is not None and _deflection(arrival, leave) > MAX_DEFLECTION_DEG:
                    continue                                                  # rule 3
                if on_runway and incoming is not None:                         # rule 5: crossing only
                    side_in, side_out = self.side.get((node, incoming)), self.side.get((node, edge_id))
                    if side_in is None or side_out is None or side_in == side_out:
                        continue
                nxt = edge.other(node)
                steps.append((edge_id, nxt, edge.length_nm, edge.kind == "stand",
                              self.node_mask.get(nxt, 0), self.hold_mask.get(nxt, 0)))
        cached = tuple(steps)
        self._step_cache[key] = cached
        return cached

    def _search(self, start: str, *, initial_heading: float | None, initial_c: int, goals: set[str],
                goal_kind: str, stop_early: bool, stop_at: str | None = None, max_found: int | None = None,
                avoid: frozenset = frozenset()):
        """Dijkstra from `start` over (node, incoming edge, P, C). Returns {goal: (cost, state)} and parents.

        goal_kind "runway": entering a goal runway node (rule 4 applies) reaches that goal.
        goal_kind "stand": arriving at a goal stand node with C empty (rule 6) reaches that goal.
        With `stop_at`, the search is A* towards the goals (straight-line distance to the nearest
        goal never exceeds the remaining taxi length, so the result is still the shortest) and ends
        when `stop_at` is reached. With `max_found` the search ends once that many goals are reached;
        goals are reached in order of route cost, so these are the nearest ones. Edges in `avoid` (for
        example taxiway edges where other aircraft stand) are not used.
        """
        heuristic = None
        if stop_at is not None:
            targets = [(self.surface.nodes[g].x, self.surface.nodes[g].y) for g in goals]
            nodes_xy = self.surface.nodes

            def heuristic(node):
                n = nodes_xy[node]
                return min(math.hypot(n.x - x, n.y - y) for x, y in targets)
        start_state = (start, None, 0, initial_c)
        best = {start_state: 0.0}
        parent = {start_state: None}
        heap = [(0.0, 0, start_state)]
        counter = 0
        found = {}
        penalty = CROSSING_PENALTY_M / NM_M
        runway_goals = goal_kind == "runway"
        node_mask = self.node_mask
        while heap:
            cost, _, state = heapq.heappop(heap)
            if heuristic is None and best.get(state, math.inf) < cost:
                continue
            if heuristic is not None and best.get(state, math.inf) + heuristic(state[0]) < cost - 1e-12:
                continue
            node, incoming, protected, crossed = state
            if heuristic is not None:
                cost = best[state]                   # heap holds cost + heuristic
            if node in goals and state != start_state and node not in found:
                found[node] = (cost, state)          # first pop is the cheapest state for this node
                if (stop_early and len(found) == len(goals)) or node == stop_at or (
                        max_found is not None and len(found) >= max_found):
                    break
                # Keep expanding: a goal for one runway end can be the crossing point on the way to another.
            leaving_runway = node in node_mask
            base_p, base_c = (0, crossed | node_mask[node]) if leaving_runway else (protected, crossed)
            first = incoming is None
            for edge_id, nxt, length, is_stand, nxt_runways, nxt_hold in self._steps(
                    incoming, node, initial_heading if first else None):
                if avoid and edge_id in avoid:
                    continue
                if is_stand and not ((first and node == start) or (not runway_goals and nxt in goals)):
                    continue                                                  # rule 2
                new_p, new_c = base_p, base_c
                if nxt_hold:
                    new_p |= nxt_hold
                    new_c &= ~nxt_hold
                step = length
                if nxt_runways:                                               # rule 4
                    if (nxt_runways & ~new_p) or new_c:
                        continue
                    # Every runway node entered costs the penalty, including the departure entry: each
                    # route enters exactly one entry, so this only ranks crossings, whatever the goal set.
                    step += penalty
                elif not runway_goals and nxt in goals and new_c:
                    continue                                                  # rule 6
                state2 = (nxt, edge_id, new_p, new_c)
                total = cost + step
                if total < best.get(state2, math.inf):
                    best[state2] = total
                    parent[state2] = state
                    counter += 1
                    heapq.heappush(heap, (total + (heuristic(nxt) if heuristic else 0.0), counter, state2))
        return found, parent

    @staticmethod
    def _unwind(parent, state):
        nodes, edges = [], []
        while state is not None:
            nodes.append(state[0])
            if state[1] is not None:
                edges.append(state[1])
            state = parent[state]
        return nodes[::-1], edges[::-1]

    # ------------------------------------------------------------------ public interface
    def departure_routes(self, start_stand: str, ends: list[str] | None = None) -> dict[str, "TaxiRoute"]:
        """Routes from a stand to the full-length holding point of each runway end (one search)."""
        stand = self.surface.stands[start_stand]
        if not stand.node:
            return {}
        ends = ends or self.surface.runway_ends()
        entries = {end: [a.node for a in self.surface.departure_entries(end)] for end in ends}
        goals = {node for nodes in entries.values() for node in nodes}
        found, parent = self._search(stand.node, initial_heading=None, initial_c=0, goals=goals,
                                     goal_kind="runway", stop_early=False)
        routes = {}
        for end, candidates in entries.items():
            reachable = [node for node in candidates if node in found]      # nearest the threshold first
            if not reachable:
                continue
            entry = reachable[0]
            nodes, edges = self._unwind(parent, found[entry][1])
            routes[end] = self._departure(nodes, edges, end, entry)
        return routes

    def to_departure(self, start_stand: str, runway_end: str) -> "TaxiRoute | None":
        """One route (A*): the entry nearest the threshold that is reachable, by the shortest valid route."""
        stand = self.surface.stands[start_stand]
        if not stand.node:
            return None
        candidates = [a.node for a in self.surface.departure_entries(runway_end)]
        remaining = list(candidates)
        while remaining:
            found, parent = self._search(stand.node, initial_heading=None, initial_c=0, goals=set(remaining),
                                         goal_kind="runway", stop_early=False, stop_at=remaining[0])
            if remaining[0] in found:
                nodes, edges = self._unwind(parent, found[remaining[0]][1])
                return self._departure(nodes, edges, runway_end, remaining[0])
            remaining = [node for node in remaining[1:] if node in found] or []
            if remaining:
                nodes, edges = self._unwind(parent, found[remaining[0]][1])
                return self._departure(nodes, edges, runway_end, remaining[0])
        return None

    def stand_routes(self, exit_node: str, landing_end: str, stands: list[str] | None = None,
                     nearest: int | None = None) -> dict[str, "TaxiRoute"]:
        """Routes from a landing exit (a runway node) to stands, vacating the landed runway first.
        With `nearest`, only the that many stands nearest by taxi route are searched for."""
        runway = self.surface.runway_of_end(landing_end)
        heading = runway.ends[landing_end].true_heading
        stands = stands or [s.id for s in self.surface.operational_stands()]
        goals = {self.surface.stands[s].node: s for s in stands if self.surface.stands[s].node}
        found, parent = self._search(exit_node, initial_heading=heading, initial_c=self.bit[runway.id],
                                     goals=set(goals), goal_kind="stand", stop_early=False, max_found=nearest)
        routes = {}
        for node, stand_id in goals.items():
            if node in found:
                nodes, edges = self._unwind(parent, found[node][1])
                routes[stand_id] = _assemble(self.surface, "to_stand", nodes, edges, stand=stand_id,
                                             start_runway=runway.id, landing_end=landing_end)
        return routes

    def to_stand(self, exit_node: str, landing_end: str, stand: str) -> "TaxiRoute | None":
        """One route (A*) from a landing exit to a stand."""
        runway = self.surface.runway_of_end(landing_end)
        goal = self.surface.stands[stand].node
        if not goal:
            return None
        found, parent = self._search(exit_node, initial_heading=runway.ends[landing_end].true_heading,
                                     initial_c=self.bit[runway.id], goals={goal}, goal_kind="stand",
                                     stop_early=True, stop_at=goal)
        if goal not in found:
            return None
        nodes, edges = self._unwind(parent, found[goal][1])
        return _assemble(self.surface, "to_stand", nodes, edges, stand=stand, start_runway=runway.id,
                         landing_end=landing_end)

    # ------------------------------------------------------------------ gameplay: routes from a point on the network
    def arrival_heading(self, edge_id: str, node: str) -> float | None:
        """Heading of an aircraft arriving at `node` along `edge_id` (None for edges under 1 m)."""
        return self.arrive.get((edge_id, node))

    def departure_from(self, node: str, heading: float | None, runway_end: str,
                       avoid: frozenset = frozenset()) -> "TaxiRoute | None":
        """Shortest route from `node` (reached with `heading`) to the full-length holding point of `runway_end`.

        Same search and rules as to_departure; used to re-route an aircraft that is already taxiing.
        No holding point passed before `node` counts as protection, so an aircraft between a holding
        point and a runway never gets a route onto that runway from here (it is refused instead).
        """
        candidates = [a.node for a in self.surface.departure_entries(runway_end)]
        if not candidates or node not in self.surface.nodes:
            return None
        found, parent = self._search(node, initial_heading=heading, initial_c=0, goals=set(candidates),
                                     goal_kind="runway", stop_early=False, avoid=avoid)
        reachable = [entry for entry in candidates if entry in found]
        if not reachable:
            return None
        nodes, edges = self._unwind(parent, found[reachable[0]][1])
        return self._departure(nodes, edges, runway_end, reachable[0])

    def stands_from(self, node: str, heading: float | None, stands: list[str],
                    nearest: int | None = None, avoid: frozenset = frozenset()) -> dict[str, "TaxiRoute"]:
        """Routes from `node` (reached with `heading`, no runway left to vacate) to each reachable stand
        (with `nearest`, only to that many stands nearest by taxi route)."""
        goals = {self.surface.stands[s].node: s for s in stands if self.surface.stands[s].node}
        goals.pop(node, None)
        if not goals or node not in self.surface.nodes:
            return {}
        found, parent = self._search(node, initial_heading=heading, initial_c=0, goals=set(goals),
                                     goal_kind="stand", stop_early=True, max_found=nearest, avoid=avoid)
        routes = {}
        for goal, stand_id in goals.items():
            if goal in found:
                nodes, edges = self._unwind(parent, found[goal][1])
                routes[stand_id] = _assemble(self.surface, "to_stand", nodes, edges, stand=stand_id)
        return routes

    def join(self, prefix_nodes: list, prefix_edges: list, route: "TaxiRoute") -> "TaxiRoute":
        """The part of the current edge still to be taxied (prefix) followed by a new route from its end."""
        if not prefix_nodes or prefix_nodes[-1] != route.nodes[0]:
            raise ValueError("A re-route must start where the current edge ends.")
        return _assemble(self.surface, route.purpose, list(prefix_nodes) + list(route.nodes[1:]),
                         list(prefix_edges) + list(route.edges), runway_end=route.runway_end,
                         entry_node=route.entry_node, stand=route.stand, lineup=route.lineup,
                         lineup_edges=route.lineup_edges)

    def vacate_route(self, exit_node: str, landing_end: str) -> "TaxiRoute | None":
        """Shortest route from a landing exit to a holding point that vacates the landed runway.

        Used when no stand can be reached from the exit; the aircraft then waits past that holding point.
        """
        runway = self.surface.runway_of_end(landing_end)
        holds = {hold.node for hold in self.surface.holds_protecting(runway.id) if hold.type in ("runway", "ils")}
        if not holds:
            return None
        found, parent = self._search(exit_node, initial_heading=runway.ends[landing_end].true_heading,
                                     initial_c=self.bit[runway.id], goals=holds, goal_kind="stand",
                                     stop_early=False)
        if not found:
            return None
        best = min(found, key=lambda node: (found[node][0], node))
        nodes, edges = self._unwind(parent, found[best][1])
        # Continue a little past the holding point so the whole aircraft can clear it: follow allowed
        # steps (first in sorted order, never into a stand or onto a runway) for up to `beyond_m`.
        beyond = 0.0
        while beyond < VACATE_BEYOND_M / NM_M:
            options = [step for step in self._steps(edges[-1] if edges else None, nodes[-1])
                       if not step[3] and not step[4] and step[1] not in nodes]
            if not options:
                break
            edge_id, nxt, length = options[0][:3]
            nodes.append(nxt)
            edges.append(edge_id)
            beyond += length
        return _assemble(self.surface, "vacate", nodes, edges, start_runway=runway.id, landing_end=landing_end)

    def _departure(self, nodes, edges, end, entry) -> "TaxiRoute":
        runway = self.surface.runway_of_end(end).id
        # Truncate at the last holding point protecting the departure runway before the entry.
        cut = max(i for i, node in enumerate(nodes[:-1]) if runway in self._hold_runways(node))
        lineup_edges = edges[cut:]
        lineup = []
        current = nodes[cut]
        for edge_id in lineup_edges:
            points = self.surface.edges[edge_id].points_from(current)
            lineup += list(points if not lineup else points[1:])
            current = self.surface.edges[edge_id].other(current)
        return _assemble(self.surface, "departure", nodes[:cut + 1], edges[:cut], runway_end=end, entry_node=entry,
                         lineup=lineup, lineup_edges=lineup_edges)

    def _hold_runways(self, node: str) -> frozenset:
        hold = self.surface.holds.get(node)
        return hold.protects if hold and hold.type in ("runway", "ils") else frozenset()


def _assemble(surface: AirportSurface, purpose, nodes, edges, *, runway_end="", entry_node="", stand="",
              start_runway="", lineup=None, landing_end="", lineup_edges=None) -> TaxiRoute:
    """Polyline, events and crossing records for a node/edge path, in one forward pass."""
    def runway_hold(node):
        hold = surface.holds.get(node)
        return hold if hold and hold.type in ("runway", "ils") else None

    interior_runway = {i: surface.nodes[n].runways for i, n in enumerate(nodes) if 0 < i < len(nodes) - 1
                       and surface.nodes[n].runways}
    points, events, taxiways, crossings = [], [], [], []
    along, current_ref = 0.0, None
    pending = {start_runway} if start_runway else set()
    open_crossing = {}                       # runway -> index in crossings
    last_hold = {}
    for index, edge_id in enumerate(edges):
        node, nxt = nodes[index], nodes[index + 1]
        edge = surface.edges[edge_id]
        geometry = edge.points_from(node)
        points += list(geometry if not points else geometry[1:])
        if edge.kind in TAXI_KINDS and edge.ref and edge.ref != current_ref:
            events.append(RouteEvent("taxiway", along, node, ref=edge.ref))
            if not taxiways or taxiways[-1] != edge.ref:
                taxiways.append(edge.ref)
            current_ref = edge.ref
        along += edge.length_nm
        hold = runway_hold(nxt)
        if hold:
            for runway in sorted(hold.protects & pending):
                events.append(RouteEvent("vacated", along, nxt, runway, hold.ref))
                pending.discard(runway)
                if runway in open_crossing:
                    item = crossings[open_crossing.pop(runway)]
                    crossings[crossings.index(item)] = (item[0], item[1], nxt)
            for runway in sorted(hold.protects):
                last_hold[runway] = (nxt, along, hold.ref)
        if index + 1 in interior_runway:
            for runway in sorted(interior_runway[index + 1]):
                before = last_hold.get(runway)
                if before:
                    # The hold-short point is the last hold protecting this runway before the crossing.
                    events.append(RouteEvent("hold_short", before[1], before[0], runway, before[2]))
                events.append(RouteEvent("cross_runway", along, nxt, runway))
                crossings.append((runway, before[0] if before else None, None))
                open_crossing[runway] = len(crossings) - 1
                pending.add(runway)
    if purpose == "departure":
        hold = runway_hold(nodes[-1])
        events.append(RouteEvent("holding_point", along, nodes[-1], surface.runway_of_end(runway_end).id,
                                 hold.ref if hold else ""))
    elif purpose == "to_stand":
        events.append(RouteEvent("stand", along, nodes[-1], ref=stand))
    order = {"taxiway": 0, "vacated": 1, "hold_short": 2, "cross_runway": 3, "holding_point": 4, "stand": 5}
    events.sort(key=lambda e: (e.along_nm, order[e.kind]))           # stable: keeps path order on ties
    if not points:
        start = surface.nodes[nodes[0]]
        points = [(start.x, start.y)]
    return TaxiRoute(surface.layout_version, purpose, list(nodes), list(edges), points, along, events, crossings,
                     taxiways, runway_end=runway_end, entry_node=entry_node, lineup=list(lineup or []), stand=stand,
                     start_runway=start_runway, landing_end=landing_end, lineup_edges=list(lineup_edges or []))
