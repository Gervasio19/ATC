"""Taxiway resource reservation, directional control and deadlock detection (Qt-free).

Works on the AirportSurface graph; nothing here is airport-specific.

Resources (built once per airport by ResourceMap):
  * junction  "J:<cluster>": a taxiway intersection (GroundControl's junction cluster, i.e. the nodes
    OpenStreetMap uses for one intersection). An exclusive conflict zone: one aircraft at a time.
  * segment   "S:<n>": a chain of taxi edges between break nodes (junction nodes, runway nodes, runway
    holding points, dead ends). It has a canonical direction (its first node to its last); an aircraft
    uses it in direction +1 or -1. Operating modes:
      - dynamic:       a single centreline; aircraft may use it in one direction at a time (the direction
                       follows the traffic: whoever holds it sets it, and it frees when they leave);
      - one_way:       operationally restricted (`surface.one_way_edges`); routes against it are never
                       produced or accepted; same-direction traffic shares it;
      - bidirectional: no direction lock, because another system already makes it exclusive: segments that
                       lie entirely inside junction zones, and runway links (holding point to runway), which
                       runway occupancy and crossing clearances govern.
    Dynamic segments whose centrelines run side by side closer than the separation minimum (parallel
    taxiways, shallow merges) are "coupled": opposite directions on the pair are treated like opposite
    directions on one segment, because the separation rule would stop both aircraft there.

Reservation (ReservationManager.update, every second, for every aircraft that follows a taxi route):
  1. Occupied: every resource the aircraft's body overlaps (nose to tail along its route) is held. Physical
     occupation is never refused; it can only be reported (`conflicting_ownership`).
  2. Direction claims: an aircraft on the movement network claims the direction of each directional
     segment on its route ahead within `direction_lookahead_m` (and its clearance limit). Where two
     aircraft claim a segment (or a coupled pair) in opposite directions, precedence goes to the one
     already on the shared stretch (it can neither reverse nor pass the other), otherwise to the one
     nearer the first contested segment (callsign order on ties). The other may not enter that stretch.
  3. Lookahead grants: walking its route ahead, the aircraft requests each resource up to
     `lookahead_m` (further, through a zone, until a safe stopping point). Junctions are exclusive;
     directional segments need no opposite holder and no lost precedence. On the first refusal the
     aircraft's movement limit becomes the latest *safe* point before it: never inside a junction zone or
     a runway area (body included), and before a junction, at its wait point outside the separation
     envelope of traffic using that junction. Grants beyond that point are released. So an aircraft
     enters a junction only with its way out reserved, and never stops in a conflict zone.
  4. Order: aircraft that cannot stop (on the runway, or within braking distance of a zone) first, their
     requests forced; then aircraft keeping last second's grants (no flip-flopping); then waiting aircraft,
     longest wait first; then the rest by distance; callsign order breaks ties. Deterministic.
  5. Starvation: an aircraft refused for `starvation_wait_s` contests the segments it waits for; nobody
     who is not already on such a segment may then enter it in the other direction, so the opposite flow
     drains and the waiting aircraft goes next.

Lifecycle: reservations are rebuilt every second from the aircraft's current route, position and
clearance limit, so a stop, a new route (ATC re-route), an ATC hold (the limit moves back: lookahead
grants beyond it are released), completing a segment (the tail leaves it) and leaving the network
(take-off roll, stand, `forget`) all release what is no longer needed; nothing goes stale. Only what
keeps behaviour continuous is remembered between seconds (and saved): last second's grants, and how
long each aircraft has waited.

Deadlock detection (find_cycles): a wait-for graph with one edge per stopped aircraft, to the aircraft
its stop reason names (traffic, intersection, reservation, or the occupant of the runway it waits
for). A queue is a chain; a deadlock is a cycle. A cycle whose members are all stopped is a fixed point
of the simulation; it is acted on only after it has persisted `deadlock_confirm_s` seconds, so short
waits never cause re-routing.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

TAXI_KINDS = ("taxiway", "taxilane")
EPS_NM = 0.5 / 1852.0


@dataclass(frozen=True)
class Resource:
    id: str
    kind: str                  # junction | segment
    mode: str                  # exclusive (junction) | dynamic | one_way | bidirectional
    edges: tuple
    nodes: tuple               # segment: node chain in canonical order; junction: member nodes
    taxiways: tuple
    one_way: int = 0           # one_way segments: the allowed direction (+1 canonical, -1 reverse)
    length_nm: float = 0.0

    @property
    def directional(self) -> bool:
        return self.mode in ("dynamic", "one_way")

    @property
    def label(self) -> str:
        names = ", ".join(t for t in self.taxiways if t)
        if self.kind == "junction":
            return f"intersection {names}" if names else "intersection"
        return f"taxiway {names}" if names else "taxiway"


@dataclass(frozen=True)
class Visit:
    """One resource on an aircraft's route: path distances where the aircraft's nose enters and leaves it."""
    resource: str
    kind: str
    s_in: float
    s_out: float
    direction: int             # +1 / -1 along a segment's canonical direction; 0 for junctions
    offset: float = 0.0        # segments: canonical distance (NM) of the point where the route enters it


@dataclass
class Reservation:
    """A resource held or requested by an aircraft this second (for display, tests and diagnostics)."""
    resource: str
    callsign: str
    state: str                 # occupied (body on it) | granted (lookahead) | claimed (direction) | waiting (refused)
    direction: int
    s_in: float
    s_out: float
    basis: str                 # inside | lookahead | committed | direction | refused:<who>


# ---------------------------------------------------------------------------------------------- resources
class ResourceMap:
    """Junctions and segments of one airport's taxi network (immutable once built)."""

    def __init__(self, surface, junction_cluster: dict, zone_nm: float, coupling_nm: float) -> None:
        self.surface = surface
        self.resources: dict[str, Resource] = {}
        self.edge_resource: dict[str, tuple[str, int]] = {}     # edge -> (resource, +1 if a->b is canonical)
        self.node_offset: dict[str, dict[str, float]] = {}      # segment -> node -> canonical distance (NM)
        one_way = dict(getattr(surface, "one_way_edges", {}) or {})
        taxi = {e.id: e for e in surface.edges.values() if e.kind in TAXI_KINDS}
        degree: dict = {}
        for edge in taxi.values():
            for node in (edge.a, edge.b):
                degree[node] = degree.get(node, 0) + 1
        holds = {hold.node for hold in surface.holds.values()}
        breaks = {node for node in degree if degree[node] != 2 or node in junction_cluster
                  or surface.nodes[node].runways or node in holds}
        clusters: dict = {}
        for node, cluster in junction_cluster.items():
            clusters.setdefault(cluster, []).append(node)
        for cluster, members in clusters.items():
            refs = sorted({taxi[e].ref for m in members for e in surface.adjacency.get(m, ()) if e in taxi and taxi[e].ref})
            self.resources[f"J:{cluster}"] = Resource(f"J:{cluster}", "junction", "exclusive", (), tuple(sorted(members)),
                                                      tuple(refs))
        for edge in taxi.values():
            ca, cb = junction_cluster.get(edge.a), junction_cluster.get(edge.b)
            if ca is not None and ca == cb:
                self.edge_resource[edge.id] = (f"J:{ca}", 0)
        count = 0
        for edge_id in sorted(taxi):
            if edge_id in self.edge_resource:
                continue
            chain_nodes, chain_edges = self._chain(edge_id, taxi, breaks, surface.adjacency)
            rid = f"S:{count}"
            count += 1
            orient = []
            for i, e in enumerate(chain_edges):
                orient.append(1 if taxi[e].a == chain_nodes[i] else -1)
                self.edge_resource[e] = (rid, orient[-1])
            length = sum(taxi[e].length_nm for e in chain_edges)
            offsets, d = {chain_nodes[0]: 0.0}, 0.0
            for i, e in enumerate(chain_edges):
                d += sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(taxi[e].points, taxi[e].points[1:]))
                offsets.setdefault(chain_nodes[i + 1], d)
            self.node_offset[rid] = offsets
            mode, allowed = "dynamic", 0
            for i, e in enumerate(chain_edges):
                if e in one_way:
                    mode = "one_way"
                    allowed = 1 if one_way[e] == chain_nodes[i] else -1
                    break
            if mode != "one_way":
                ends = (chain_nodes[0], chain_nodes[-1])
                if any(surface.nodes[n].runways for n in chain_nodes):
                    mode = "bidirectional"                     # runway link: runway occupancy governs it
                elif all(n in junction_cluster for n in ends) and length <= 2 * zone_nm:
                    mode = "bidirectional"                     # entirely inside junction zones
            refs = tuple(sorted({taxi[e].ref for e in chain_edges if taxi[e].ref}))
            self.resources[rid] = Resource(rid, "segment", mode, tuple(chain_edges), tuple(chain_nodes), refs, allowed,
                                           length)
        self.coupled: dict[str, dict] = {}
        self._couple(taxi, junction_cluster, zone_nm, coupling_nm)
        # Junctions whose centres are closer than the separation minimum plus a margin: an aircraft in one
        # is in the way of an aircraft passing through the other (see ReservationManager._grantable).
        self.near_junctions: dict[str, set] = {}
        centres = {}
        for rid, res in self.resources.items():
            if res.kind == "junction":
                xs = [surface.nodes[n].x for n in res.nodes]
                ys = [surface.nodes[n].y for n in res.nodes]
                centres[rid] = (sum(xs) / len(xs), sum(ys) / len(ys))
        reach = coupling_nm + 15.0 / 1852.0
        grid: dict = {}
        for rid, (x, y) in centres.items():
            grid.setdefault((int(x // reach), int(y // reach)), []).append(rid)
        for rid, (x, y) in centres.items():
            cx, cy = int(x // reach), int(y // reach)
            for gx in (cx - 1, cx, cx + 1):
                for gy in (cy - 1, cy, cy + 1):
                    for other in grid.get((gx, gy), ()):
                        if other != rid and math.hypot(x - centres[other][0], y - centres[other][1]) < reach:
                            self.near_junctions.setdefault(rid, set()).add(other)

    @staticmethod
    def _chain(start: str, taxi: dict, breaks: set, adjacency: dict) -> tuple[list, list]:
        edge = taxi[start]
        nodes, edges = [edge.a, edge.b], [start]
        for forward in (True, False):
            while True:
                end = nodes[-1] if forward else nodes[0]
                if end in breaks:
                    break
                last = edges[-1] if forward else edges[0]
                nxt = [e for e in adjacency.get(end, ()) if e in taxi and e != last and e not in edges]
                if len(nxt) != 1:
                    break
                other = taxi[nxt[0]].other(end)
                if forward:
                    edges.append(nxt[0])
                    nodes.append(other)
                else:
                    edges.insert(0, nxt[0])
                    nodes.insert(0, other)
                if other in (nodes[0] if forward else nodes[-1],):
                    break                                 # a closed loop without a break node
        return nodes, edges

    def _couple(self, taxi, junction_cluster, zone_nm, coupling_nm) -> None:
        """Directional segments closer than `coupling_nm` side by side (away from junction zones)."""
        junction_xy = [(self.surface.nodes[n].x, self.surface.nodes[n].y) for n in junction_cluster]
        cell = max(coupling_nm, zone_nm)
        jgrid: dict = {}
        for x, y in junction_xy:
            jgrid.setdefault((int(x // cell), int(y // cell)), []).append((x, y))

        def near_junction(x, y):
            cx, cy = int(x // cell), int(y // cell)
            for gx in (cx - 1, cx, cx + 1):
                for gy in (cy - 1, cy, cy + 1):
                    for jx, jy in jgrid.get((gx, gy), ()):
                        if math.hypot(x - jx, y - jy) < zone_nm:
                            return True
            return False
        samples: dict = {}
        step = 10.0 / 1852.0
        for rid, res in self.resources.items():
            if res.kind != "segment" or res.mode != "dynamic":
                continue
            points = []
            for i, e in enumerate(res.edges):
                geometry = taxi[e].points_from(res.nodes[i])
                points += list(geometry if not points else geometry[1:])
            d = 0.0
            for p, q in zip(points, points[1:]):
                seg = math.hypot(q[0] - p[0], q[1] - p[1])
                if seg <= 0:
                    continue
                heading = math.atan2(q[0] - p[0], q[1] - p[1])
                t = 0.0
                while t < seg:
                    x, y = p[0] + (q[0] - p[0]) * t / seg, p[1] + (q[1] - p[1]) * t / seg
                    if not near_junction(x, y):
                        samples.setdefault((int(x // cell), int(y // cell)), []).append((x, y, heading, rid, d + t))
                    t += step
                d += seg
        votes: dict = {}
        for (cx, cy), items in samples.items():
            neighbours = [item for gx in (cx - 1, cx, cx + 1) for gy in (cy - 1, cy, cy + 1)
                          for item in samples.get((gx, gy), ())]
            for x, y, h, rid, at in items:
                for x2, y2, h2, rid2, at2 in neighbours:
                    if rid2 <= rid or math.hypot(x - x2, y - y2) >= coupling_nm:
                        continue
                    cos = math.cos(h - h2)
                    if abs(cos) < math.cos(math.radians(25.0)):
                        continue                     # crossing, not side by side
                    vote = votes.setdefault((rid, rid2), [0, 0, math.inf, -math.inf, math.inf, -math.inf])
                    vote[0 if cos > 0 else 1] += 1
                    vote[2], vote[3] = min(vote[2], at), max(vote[3], at)
                    vote[4], vote[5] = min(vote[4], at2), max(vote[5], at2)
        # pair -> (orientation, side-by-side interval on the first, on the second), both directions
        for (a, b), (same, opposite, a_lo, a_hi, b_lo, b_hi) in votes.items():
            if same + opposite < 3:                  # at least ~30 m side by side
                continue
            orient = 1 if same >= opposite else -1
            self.coupled.setdefault(a, {})[b] = (orient, (a_lo, a_hi), (b_lo, b_hi))
            self.coupled.setdefault(b, {})[a] = (orient, (b_lo, b_hi), (a_lo, a_hi))

    # ------------------------------------------------------------------ routes
    def visits(self, route, info, zone_nm: float) -> list[Visit]:
        """The resources on a route in path order, with entry and exit distances along its ground path."""
        found = []
        for i, edge_id in enumerate(route.edges):
            item = self.edge_resource.get(edge_id)
            if item is None or item[0].startswith("J:"):
                continue                              # stands, runways; junction interiors come from info.junctions
            rid, orient = item
            forward = self.surface.edges[edge_id].a == route.nodes[i]
            direction = orient if forward else -orient
            s_in, s_out = info.node_s[i], info.node_s[i + 1]
            if found and found[-1].resource == rid and found[-1].direction == direction and abs(found[-1].s_out - s_in) < 1e-12:
                last = found[-1]
                found[-1] = Visit(rid, "segment", last.s_in, s_out, direction, last.offset)
            else:
                found.append(Visit(rid, "segment", s_in, s_out, direction,
                                   self.node_offset.get(rid, {}).get(route.nodes[i], 0.0)))
        for first, last, cluster in info.junctions:
            found.append(Visit(f"J:{cluster}", "junction", first, last, 0))
        found.sort(key=lambda v: (v.s_in, v.kind != "junction"))
        return found

    def conflicting(self, a: str, da: int, sa: tuple, b: str, db: int, sb: tuple) -> bool:
        """Two uses oppose each other: on one segment in opposite directions over stretches that overlap, or
        on a coupled pair in opposite directions where both stretches reach the side-by-side part.
        sa, sb: (lo, hi) canonical stretch of each segment the aircraft still uses."""
        if a == b:
            return da == -db and _overlap(sa, sb)
        item = self.coupled.get(a, {}).get(b)
        if item is None:
            return False
        orient, ia, ib = item
        return da == -orient * db and _overlap(sa, ia) and _overlap(sb, ib)


def _overlap(a: tuple, b: tuple) -> bool:
    return a[0] <= b[1] + 1e-12 and b[0] <= a[1] + 1e-12


# ---------------------------------------------------------------------------------------------- manager
class _Mover:
    __slots__ = ("plane", "state", "info", "limit", "callsign", "s", "length", "fp", "visits", "at_stand", "unsafe",
                 "force_until", "claims", "physical", "inside_of")


class ReservationManager:
    """Reservations of one GroundControl (see the module docstring)."""

    def __init__(self, ground, resources: ResourceMap) -> None:
        self.ground, self.map = ground, resources
        self.granted: dict[str, list[str]] = {}       # callsign -> resources granted last second (kept, saved)
        self.waiting_s: dict[str, int] = {}           # callsign -> seconds refused and stopped (saved)
        self.rerouted: list[str] = []                  # aircraft already re-routed for a long wait (once each; saved)
        self.table: list[Reservation] = []            # this second's reservations (not saved)
        self.refused: dict[str, tuple[str, str]] = {}  # callsign -> (resource, blocking callsign) this second
        self.holders: dict[str, dict] = {}             # resource -> {callsign: (direction, stretch)} occupied/granted
        self.conflicting_ownership = 0                 # diagnostics: exclusive resources held by two (not saved)
        self.contested: dict[str, tuple[str, int]] = {}
        self.movers: dict = {}
        self.last_refused: dict = {}
        self.last_blocker: dict = {}
        self.previous_owner: dict = {}
        self.blocked: dict = {}
        self.head_on: list[tuple] = []                 # (a, b, resources): each already on the other's way (this second)

    # ------------------------------------------------------------------ per aircraft
    def _prepare(self, plane, state, info, limit) -> _Mover:
        g, perf = self.ground, self.ground.perf
        m = _Mover()
        m.plane, m.state, m.info, m.limit, m.callsign = plane, state, info, limit, plane.callsign
        m.s = state.progress_nm
        m.fp = g.footprint_of(plane)
        m.length = m.fp.length_m / 1852.0
        m.visits = g.route_visits(plane.callsign)
        m.at_stand = g._at_stand(plane, state)
        stop, release = perf.hold_stop_m / 1852.0, perf.vacate_release_m / 1852.0
        runway = []
        for _, hold_s, far_s in info.crossings:
            if hold_s is not None:
                runway.append((hold_s - stop, (far_s + release + m.length) if far_s is not None else math.inf))
        if info.vacate_s is not None:
            runway.append((-1.0, info.vacate_s + release + m.length))
        elif info.prefix:
            runway.append((-1.0, info.prefix + m.length))
        if info.bar_s is not None:
            runway.append((info.bar_s - stop, math.inf))
        m.unsafe = [(v.s_in, v.s_out) for v in m.visits if v.kind == "junction"] + runway
        # Committed: on a runway (rolling out, crossing): it cannot stop until it has vacated, so its way out
        # is forced. Inside a junction zone an aircraft can still stop (it then waits where it is); an aircraft
        # approaching a zone without a grant is stopped by its limit (the movement model never passes one).
        m.force_until = -math.inf
        if not m.at_stand and g.inside_runway_area(plane.callsign):
            for a, b in runway:
                if a < m.s - EPS_NM < b:
                    m.force_until = max(m.force_until, b)
        return m

    @staticmethod
    def span(m: _Mover, v: Visit) -> tuple:
        """(lo, hi) canonical stretch of segment v the aircraft still uses: from its tail (or the entry) to
        where it leaves the segment."""
        start = max(v.s_in, m.s - m.length) if not m.at_stand else v.s_in
        a = v.offset + v.direction * (start - v.s_in)
        b = v.offset + v.direction * (v.s_out - v.s_in)
        return (min(a, b), max(a, b))

    @staticmethod
    def latest_safe(m: _Mover, x: float) -> float:
        """Latest point at or before x where the aircraft can stand outside every zone and runway area."""
        changed = True
        while changed:
            changed = False
            for a, b in m.unsafe:
                if a + 1e-12 < x < b - 1e-12:
                    x, changed = a, True
        return x

    def safe_before(self, callsign: str, x: float, within: float) -> float:
        """For a runway-crossing holding point x that lies inside a junction zone: where the aircraft waits
        for its crossing clearance instead, short of the junction and clear of its traffic (as for any
        refused junction), but not more than `within` before x, so that it can still ask for the crossing.
        Never behind the aircraft. x itself when no such point exists."""
        m = self.movers.get(callsign)
        if m is None or not any(v.kind == "junction" and v.s_in + 1e-12 < x < v.s_out - 1e-12 for v in m.visits):
            return x
        point = self._wait_before_junction(m, self.latest_safe(m, x))
        return point if point >= x - within and point >= m.s - 1e-12 else x

    def _wait_before_junction(self, m: _Mover, point: float) -> float:
        """Waiting before a junction: outside the separation envelope of the traffic using it. Where the gap
        after the previous junction is too short for that, before the previous junction instead."""
        zone = self.ground.perf.intersection_zone_m / 1852.0
        junctions = [j for j in m.visits if j.kind == "junction"]
        k = next((i for i, j in enumerate(junctions) if j.s_in >= point - 1e-9 and j.s_in > m.s - 1e-12), None)
        if k is not None and junctions[k].s_in - point <= 2 * zone + 1e-9:
            while True:
                wait, clear = self.ground.junction_wait_point(m.state.route, m.info, junctions[k], m.fp, m.visits)
                point = min(point, wait)
                if clear or k == 0 or junctions[k - 1].s_in + EPS_NM < m.s:
                    break                            # clear, or the previous junction is behind (or under) it
                k -= 1
                point = self.latest_safe(m, junctions[k].s_in)
        return point

    def way_out_blocked(self, callsign: str, beyond: float) -> str:
        """Who prevents the aircraft from using a directional segment of its route that starts at or after
        path distance `beyond` (lost precedence, a starving waiter, or opposite occupation); "" if nobody.
        Used before a runway crossing is cleared: the far side must be available."""
        m = self.movers.get(callsign)
        if m is None:
            return ""
        for v, _ in m.claims:
            if v.s_in < beyond - 1e-12:
                continue
            who = self._grantable(m, v, self.holders, self.blocked)
            if who:
                return who
        return ""

    def _ahead(self, m: _Mover):
        """Visits not yet entered by the nose (for an aircraft on its stand: every visit)."""
        for v in m.visits:
            if v.s_out <= m.s - m.length + 1e-12:
                continue
            if not m.at_stand and v.s_in + EPS_NM < m.s:
                continue                                 # occupied already
            yield v

    # ------------------------------------------------------------------ the second
    def update(self, movers: list) -> dict:
        """movers: [(plane, state, info, clearance limit)]. Returns callsign -> (limit, reason) for every aircraft
        that must stop short of a resource it could not reserve."""
        g, perf, rmap = self.ground, self.ground.perf, self.map
        ms = [self._prepare(*item) for item in movers]
        by = {m.callsign: m for m in ms}
        self.movers = by
        for gone in [c for c in self.granted if c not in by]:
            del self.granted[gone]
        for gone in [c for c in self.waiting_s if c not in by]:
            del self.waiting_s[gone]
        self.rerouted = [c for c in self.rerouted if c in by]
        self.last_refused = {c: r for c, (r, _) in self.refused.items()}
        self.last_blocker = {c: who for c, (_, who) in self.refused.items()}
        self.table, self.refused, self.contested, self.head_on = [], {}, {}, []
        self.stretch: dict = {}                        # (a, b) -> segments their routes use in opposite directions
        holders: dict[str, dict[str, int]] = {}
        self.holders = holders
        self.along: dict[str, list] = {}               # segment -> [(callsign, direction, distance into it)]
        # 1. Physical occupation (never refused).
        for m in ms:
            m.physical = []
            if m.at_stand:
                continue
            for v in m.visits:
                # Nose past the entry (an aircraft stopped on a zone boundary is outside it), tail not yet out.
                if v.s_in + EPS_NM < m.s and v.s_out > m.s - m.length + 1e-12:
                    m.physical.append(v)
                    self._register(holders, v, m.callsign, "occupied", "inside")
                    if v.kind == "segment":
                        self.along.setdefault(v.resource, []).append(
                            (m.callsign, v.direction, v.offset + v.direction * (m.s - v.s_in)))
        # 2. Direction claims ahead: the route's intent, beyond the clearance limit too (an aircraft holding
        #    short of a runway still needs the far side; precedence is settled before anyone is cleared).
        look = perf.direction_lookahead_m / 1852.0
        for m in ms:
            end = m.s + look
            m.claims = [(v, max(0.0, v.s_in - m.s)) for v in m.visits
                        if v.kind == "segment" and rmap.resources[v.resource].directional
                        and v.s_out > m.s - m.length + 1e-12 and v.s_in < end + 1e-12]
        # 3. Precedence between opposite claims.
        blocked: dict[str, dict[str, str]] = {m.callsign: {} for m in ms}
        self.blocked = blocked                         # lost precedence: callsign -> {segment: winner} (this second)
        for m in ms:
            m.inside_of = set()                        # aircraft whose way this one is already on
        for i, a in enumerate(ms):
            for b in ms[i + 1:]:
                self._precedence(a, b, blocked)
        # 4. Starvation: long waiters contest what they wait for.
        starving = sorted((m for m in ms if self.waiting_s.get(m.callsign, 0) >= perf.starvation_wait_s),
                          key=lambda m: (-self.waiting_s[m.callsign], m.callsign))
        for m in starving:
            # Only what it waits for: the stretch it lost and the resource it was last refused.
            wanted = set(blocked[m.callsign]) | ({self.last_refused[m.callsign]} if m.callsign in self.last_refused else set())
            for v, _ in m.claims:
                if v.resource in wanted and v.s_in >= m.s - 1e-12 and v.resource not in self.contested:
                    self.contested[v.resource] = (m.callsign, v.direction, self.span(m, v))
        # 5. Lookahead grants in priority order (junctions granted last second stay with their holder).
        self.previous_owner = {}
        for callsign in sorted(self.granted):
            for resource in self.granted[callsign]:
                if resource.startswith("J:"):
                    self.previous_owner.setdefault(resource, callsign)

        def order(m):
            runway = bool(g.inside_runway_area(m.callsign))      # must vacate or cross without stopping
            committed = m.force_until > m.s
            sticky = bool(self.granted.get(m.callsign))
            waiting = self.waiting_s.get(m.callsign, 0)
            nxt = next(iter(self._ahead(m)), None)
            distance = (nxt.s_in - m.s) if nxt is not None else math.inf
            passing = m.callsign in g.passes
            group = 0 if runway else 1 if committed else 2 if passing else 3 if sticky else 4 if waiting else 5
            return (group, -waiting, distance, m.callsign)
        limits = {}
        for m in sorted(ms, key=order):
            result = self._walk(m, holders, blocked)
            if result is not None:
                limits[m.callsign] = result
        for m in ms:
            for v, _ in m.claims:
                if v.s_in >= m.s - 1e-12:
                    self.table.append(Reservation(v.resource, m.callsign, "claimed", v.direction, v.s_in, v.s_out,
                                                  "direction"))
        self.granted = {c: sorted({r.resource for r in self.table if r.callsign == c and r.state == "granted"})
                        for c in by}
        self.granted = {c: v for c, v in self.granted.items() if v}
        self._count_conflicts(holders)
        return limits

    def _register(self, holders, v: Visit, callsign: str, state: str, basis: str) -> None:
        m = self.movers.get(callsign)
        span = self.span(m, v) if (m is not None and v.kind == "segment") else (-math.inf, math.inf)
        holders.setdefault(v.resource, {})[callsign] = (v.direction, span)
        self.table.append(Reservation(v.resource, callsign, state, v.direction, v.s_in, v.s_out, basis))

    def _held_by(self, m: _Mover, resource: str) -> bool:
        return any(v.resource == resource for v in m.physical) or resource in self.granted.get(m.callsign, ())

    def _precedence(self, a: _Mover, b: _Mover, blocked) -> None:
        rmap = self.map
        pairs = [(va, vb) for va, _ in a.claims for vb, _ in b.claims
                 if rmap.conflicting(va.resource, va.direction, self.span(a, va),
                                     vb.resource, vb.direction, self.span(b, vb))]
        if not pairs:
            return

        def inside(x: _Mover, y: _Mover) -> bool:
            """x is already on the stretch y must use (or cannot stop before it)."""
            if x.force_until > x.s:
                return True
            mine = {va.resource for va, _ in x.claims if self._held_by(x, va.resource)}
            return any(rmap.conflicting(vx.resource, vx.direction, self.span(x, vx),
                                        vy.resource, vy.direction, self.span(y, vy))
                       for vx, _ in x.claims if vx.resource in mine for vy, _ in y.claims)
        a_in, b_in = inside(a, b), inside(b, a)
        if a_in:
            a.inside_of.add(b.callsign)
        if b_in:
            b.inside_of.add(a.callsign)
        if a_in and b_in and not self.ground._pass_between(a.callsign, b.callsign):
            # Each is already on the stretch the other must use, in the other direction: they cannot pass.
            # Waiting does not help; GroundControl tries a re-route (or asks ATC). Physical rules apply.
            # Neither may go further into the contested stretch (only an aircraft committed to a runway area
            # is still forced through it): both hold what they physically occupy.
            resources = sorted({p[0].resource for p in pairs} | {p[1].resource for p in pairs})
            first, second = sorted((a.callsign, b.callsign))
            self.head_on.append((first, second, resources))
            self.stretch[(a.callsign, b.callsign)] = self.stretch[(b.callsign, a.callsign)] = set(resources)
            for va, vb in pairs:
                if not self._held_by(a, va.resource):
                    blocked[a.callsign].setdefault(va.resource, b.callsign)
                if not self._held_by(b, vb.resource):
                    blocked[b.callsign].setdefault(vb.resource, a.callsign)
            return
        wait_a = self.waiting_s.get(a.callsign, 0)
        wait_b = self.waiting_s.get(b.callsign, 0)
        starve = self.ground.perf.starvation_wait_s
        # Free: last second it was either not refused or refused only because of the other one, so it could
        # move if given the stretch (an aircraft stuck behind something else should not hold it).
        free_a = self.last_blocker.get(a.callsign, b.callsign) == b.callsign
        free_b = self.last_blocker.get(b.callsign, a.callsign) == a.callsign
        go = self.ground._pass_between(a.callsign, b.callsign)
        if go and not (a_in and b_in):
            winner, loser = (a, b) if go == a.callsign else (b, a)          # gridlock recovery
        elif a_in or b_in:
            winner, loser = (a, b) if a_in else (b, a)
        elif free_a != free_b:
            winner, loser = (a, b) if free_a else (b, a)
        elif max(wait_a, wait_b) >= starve and wait_a != wait_b:
            winner, loser = (a, b) if wait_a > wait_b else (b, a)     # starvation: the longer wait goes first
        else:
            da = min(dist for (va, dist) in a.claims if any(va is p[0] for p in pairs))
            db = min(dist for (vb, dist) in b.claims if any(vb is p[1] for p in pairs))
            if abs(da - db) > 1e-9:
                winner, loser = (a, b) if da < db else (b, a)
            else:
                winner, loser = (a, b) if a.callsign < b.callsign else (b, a)
        self.stretch[(a.callsign, b.callsign)] = self.stretch[(b.callsign, a.callsign)] = (
            {p[0].resource for p in pairs} | {p[1].resource for p in pairs})
        lost = blocked[loser.callsign]
        for va, vb in pairs:
            mine = vb if loser is b else va
            if self._held_by(loser, mine.resource):
                continue                             # it is on it already: physical rules apply
            lost.setdefault(mine.resource, winner.callsign)

    def _grantable(self, m: _Mover, v: Visit, holders, blocked) -> str:
        """'' when m may have v; otherwise who (or what) prevents it."""
        rmap = self.map
        if v.kind == "junction":
            others = [c for c in holders.get(v.resource, {}) if c != m.callsign]
            if others:
                return others[0]
            # Granted to another aircraft last second (and it is still here): it keeps it. An aircraft may
            # have entered a zone on the strength of a grant for the next one; taking that away strands it.
            previous = self.previous_owner.get(v.resource)
            if previous and previous != m.callsign and previous in self.movers:
                return previous                           # a grant is never taken away, not even by a pass
            # A neighbouring junction occupied by an aircraft that is not going through this one: passing it
            # would bring the two within the separation minimum. (Physical occupation only: a grant for an
            # aircraft still away from it is not in the way, and counting it would make the two wait for
            # each other.)
            for near in sorted(rmap.near_junctions.get(v.resource, ())):
                for callsign in holders.get(near, {}):
                    other = self.movers.get(callsign)
                    if (callsign != m.callsign and other is not None
                            and any(w.resource == near for w in other.physical)
                            and not any(w.resource == v.resource and w.s_out > other.s - other.length
                                        for w in other.visits)):
                        return callsign
            return ""
        res = rmap.resources[v.resource]
        if res.mode == "bidirectional":
            return ""
        if res.mode == "one_way" and v.direction != res.one_way:
            return "one_way"
        mine = self.span(m, v)
        for rid in (v.resource, *rmap.coupled.get(v.resource, {})):
            for callsign, (direction, span) in holders.get(rid, {}).items():
                if callsign != m.callsign and rmap.conflicting(v.resource, v.direction, mine, rid, direction, span):
                    return callsign
        if v.resource in blocked[m.callsign]:
            return blocked[m.callsign][v.resource]
        if v.resource not in self.granted.get(m.callsign, ()):
            for rid in (v.resource, *rmap.coupled.get(v.resource, {})):
                contest = self.contested.get(rid)
                if (contest and contest[0] != m.callsign and contest[0] not in m.inside_of
                        and self.ground._pass_between(m.callsign, contest[0]) != m.callsign
                        and rmap.conflicting(v.resource, v.direction, mine, rid, contest[1], contest[2])):
                    return contest[0]
        return ""

    def _walk(self, m: _Mover, holders, blocked):
        perf = self.ground.perf
        zone = perf.intersection_zone_m / 1852.0
        horizon = min(m.limit, m.s + max(perf.lookahead_m / 1852.0, perf.braking_nm(m.plane.speed) + 2 * zone))
        tentative, refused = [], None
        # A leader ahead in the same direction on a segment: nothing beyond that segment may be reserved
        # before the leader has gone (a follower holding the way ahead of its leader is a circular wait).
        cap, leader = math.inf, ""
        for v in m.physical:
            if v.kind == "segment":
                ahead = self._leader(m, v, v.offset + v.direction * (m.s - v.s_in))
                if ahead and v.s_out < cap:
                    cap, leader = v.s_out, ahead
        for v in self._ahead(m):
            if v.s_in >= m.limit - 1e-12 and not (m.at_stand and v.s_in <= m.s + 1e-12):
                break
            if v.s_in >= cap - 1e-12 and v.s_in >= m.force_until:
                refused = (v, leader)
                break
            if v.s_in > horizon and self.latest_safe(m, v.s_in) >= v.s_in - 1e-12:
                break                                # beyond the lookahead, at a point where it can wait
            forced = v.s_in < m.force_until
            who = "" if forced else self._grantable(m, v, holders, blocked) or self._merging(m, v)
            if who:
                refused = (v, who)
                break
            tentative.append((v, forced))
            if v.kind == "segment":
                ahead = self._leader(m, v, v.offset)          # ahead of where this aircraft will join it
                if ahead and v.s_out < cap:
                    cap, leader = v.s_out, ahead
        if refused is None:
            for v, forced in tentative:
                self._register(holders, v, m.callsign, "granted", "committed" if forced else "lookahead")
            return None
        v, who = refused
        stop = perf.hold_stop_m / 1852.0
        point = self.latest_safe(m, min(m.limit, v.s_in - (stop if v.kind == "segment" else 0.0)))
        point = max(m.s, self._wait_before_junction(m, point))
        if m.at_stand:
            point = m.s                              # refused on its stand: it stays there (no pushback back)
        if m.force_until > m.s:                      # committed: never stop inside the zone or runway area
            point = max(point, min(m.limit, m.force_until))
        for t, forced in tentative:
            if t.s_in < point - 1e-12 or forced:
                self._register(holders, t, m.callsign, "granted", "committed" if forced else "lookahead")
        self.table.append(Reservation(v.resource, m.callsign, "waiting", v.direction, v.s_in, v.s_out, f"refused:{who}"))
        self.refused[m.callsign] = (v.resource, who)
        return point, f"reservation:{who}"

    MERGE_GIVE_WAY_M = 250.0

    def _merging(self, m: _Mover, v: Visit) -> str:
        """Leaving a stand onto a segment part-way along it: wait while an aircraft on that segment in the
        same direction is coming up to the join point (within MERGE_GIVE_WAY_M behind it) or has just
        passed it (less room ahead than the separation minimum plus this aircraft's length): pulling out
        in front of it, or too close behind it, would stop both. "" when nobody."""
        if v.kind != "segment" or v.s_in + EPS_NM < m.s:
            return ""
        if not m.at_stand:
            return ""                                    # it has started (it cannot go back): the other waits
        length = self.map.resources[v.resource].length_nm
        if v.offset <= 1e-9 or v.offset >= length - 1e-9:
            return ""                                    # entering at an end of the segment: not a merge
        reach = self.MERGE_GIVE_WAY_M / 1852.0
        room = (self.ground.perf.separation_m + m.fp.length_m + 20.0) / 1852.0
        best = None
        for callsign, direction, position in self.along.get(v.resource, ()):
            gap = (v.offset - position) * v.direction    # how far behind the join point it is (< 0: past it)
            # Behind and coming up to it, or just past it with too little room to fall in behind.
            if callsign != m.callsign and direction == v.direction and -room <= gap <= reach:
                if best is None or abs(gap) < best[0]:
                    best = (abs(gap), callsign)
        return best[1] if best else ""

    def _leader(self, m: _Mover, v: Visit, mine: float) -> str:
        """The nearest aircraft physically on segment v in the same direction ahead of canonical position
        `mine` (the leader this aircraft follows on that segment)."""
        best = None
        for callsign, direction, position in self.along.get(v.resource, ()):
            gap = (position - mine) * v.direction
            if callsign != m.callsign and direction == v.direction and gap > 1e-12:
                if best is None or gap < best[0]:
                    best = (gap, callsign)
        return best[1] if best else ""

    def _count_conflicts(self, holders) -> None:
        rmap = self.map
        for rid, owners in holders.items():
            res = rmap.resources[rid]
            if res.kind == "junction" and len(owners) > 1:
                self.conflicting_ownership += 1
            elif res.directional:
                items = list(owners.items())
                if any(rmap.conflicting(rid, d1, s1, rid, d2, s2)
                       for i, (_, (d1, s1)) in enumerate(items) for _, (d2, s2) in items[i + 1:]):
                    self.conflicting_ownership += 1

    def note_waits(self, movers) -> None:
        """After the second: how long each aircraft has been stopped by a refused reservation."""
        for plane, state, _, _ in movers:
            if state.hold_reason.startswith("reservation:") and plane.speed == 0:
                self.waiting_s[plane.callsign] = self.waiting_s.get(plane.callsign, 0) + 1
            else:
                self.waiting_s.pop(plane.callsign, None)

    def forget(self, callsign: str) -> None:
        """Drop what the aircraft holds (a new route re-requests it; leaving the network releases it)."""
        self.granted.pop(callsign, None)
        self.waiting_s.pop(callsign, None)

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict:
        return {"granted": {c: list(v) for c, v in sorted(self.granted.items())},
                "waiting_s": dict(sorted(self.waiting_s.items())), "rerouted": sorted(self.rerouted)}

    def parse(self, raw) -> tuple[dict, dict, list]:
        if raw is None:
            return {}, {}, []
        if not isinstance(raw, dict) or not isinstance(raw.get("granted", {}), dict) or not isinstance(raw.get("waiting_s", {}), dict):
            raise ValueError("Invalid saved taxiway reservations.")
        granted = {}
        for callsign, items in raw.get("granted", {}).items():
            if (not isinstance(callsign, str) or not isinstance(items, list)
                    or any(not isinstance(r, str) or r not in self.map.resources for r in items)):
                raise ValueError("Saved taxiway reservations refer to resources that are not in this layout.")
            granted[callsign] = list(items)
        waiting = {}
        for callsign, seconds in raw.get("waiting_s", {}).items():
            if not isinstance(callsign, str) or type(seconds) is not int or not 0 <= seconds <= 10**7:
                raise ValueError("Invalid saved taxiway reservation wait.")
            waiting[callsign] = seconds
        rerouted = raw.get("rerouted", [])
        if not isinstance(rerouted, list) or any(not isinstance(c, str) for c in rerouted):
            raise ValueError("Invalid saved taxiway re-routes.")
        return granted, waiting, sorted(set(rerouted))

    def restore(self, granted: dict, waiting: dict, rerouted: list = ()) -> None:
        self.granted, self.waiting_s, self.rerouted = dict(granted), dict(waiting), list(rerouted)


# ---------------------------------------------------------------------------------------------- wait-for graph
def find_cycles(waits: dict) -> list[tuple]:
    """Cycles of a wait-for graph given as {waiter: waited-for} (each aircraft waits for at most one).
    Each cycle is returned once, rotated to start at its smallest member."""
    cycles, done = [], set()
    for start in sorted(waits):
        if start in done:
            continue
        path, index = [], {}
        node = start
        while node in waits and node not in done and node not in index:
            index[node] = len(path)
            path.append(node)
            node = waits[node]
        if node in index:
            cycle = path[index[node]:]
            k = cycle.index(min(cycle))
            cycles.append(tuple(cycle[k:] + cycle[:k]))
        done.update(path)
    return cycles
