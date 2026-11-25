"""Aircraft ground movement on the AirportSurface (Qt-free).

Everything here works on the session's AirportSurface and TaxiRouter: routes come from the router,
positions are points on the route geometry in the same world NM coordinates as the radar. Nothing
builds a second airport model.

Movement. A `GroundPath` is the polyline an aircraft follows: optionally the landing-runway centreline
from the threshold to the exit (rollout), the taxi route's edge geometry, and for departures the
line-up edges plus a short alignment along the runway heading. The aircraft's state is one number,
its distance along that path; position is interpolated on the geometry (never jumping between nodes),
heading is the direction of a short chord centred on the aircraft, rate-limited so turns stay smooth.

Speed. A base speed per movement area (taxiway, taxilane, stand lead-in, line-up), scaled by aircraft
category, capped in turns by the curvature of the geometry (v = sqrt(lateral acceleration x radius)),
and capped ahead of every stop point by a braking profile. Values come from the `surface_movement`
block of data/gameplay_profiles.json (gameplay defaults, not operator procedures).

Clearance limit. Each step the aircraft may move up to its clearance limit: the end of its path, or
the first point it is not cleared past: a departure holding point (taxi clearance only), a holding
point short of a runway it is not cleared to cross, a runway occupied by another aircraft, the point
past the vacating holding point where an arrival waits for its stand, an ATC "hold position", or a
safety stop. It never moves past the limit, so a holding bar is never crossed without clearance.

Safety stops (decided by the simulation, reported to ATC, never changing a clearance):
  * Predictive separation (atc/surface/separation.py for the pair rule): every second, each surface
    aircraft's movement over the next `prediction_horizon_s` is predicted with this module's own speed
    model along its own route geometry (turns included), and every pair is checked at
    `prediction_sample_s` steps against max(60 m between reference points, footprint clearance
    buffer). For a predicted infringement one aircraft yields, by fixed rules (an aircraft that cannot
    stop on a runway never yields; an aircraft still on its stand yields; a moving aircraft yields to one
    that is not moving; an aircraft outside a runway area yields to one inside; the follower yields to the
    leader; at a merge or crossing the one farther from the conflict yields; head-on both stop). The
    yielding aircraft gets a stop point: the farthest point on its route where, stopped, it stays clear of
    the other aircraft's whole predicted movement. It brakes to it with the normal braking profile and
    resumes when the prediction is clear. Nothing is rerouted and nobody is moved off its route.
  * Guarantee: after every aircraft's movement for the second has been computed, every pair is checked
    again at its new positions; a move that would infringe (or reduce an existing infringement margin)
    is cut back along the aircraft's own route to the farthest safe point, down to not moving. Cut-backs
    deeper than the maximum braking rate are counted as `emergency_stops` (diagnostics).
  * 60 m on the path: an aircraft also stops before coming closer than `separation_m` to another taxiing
    aircraft lying on its path ahead (kept from increment 3). Parked aircraft at stands are not traffic,
    nor is an aircraft cleared to taxi that has not left its stand yet (it waits until it can leave safely).
  * Taxiway reservations (atc/surface/reservation.py), before all of the above: intersections are
    exclusive conflict zones, single-lane segments are used in one direction at a time, and an aircraft
    moves only up to the latest safe point (outside every junction zone and runway area, and before a
    junction, outside the envelope of its traffic) covered by the resources it holds. One aircraft per
    junction: the junction owner is the aircraft inside it, else the one granted it. Circular waits are
    detected on the wait-for graph of stop reasons and resolved by a forward re-route or reported to ATC.

Runway occupancy is event-driven: a runway is occupied when an aircraft passes the holding bar onto it
(crossing or line-up) or touches down, and released only when the aircraft has passed the vacating
holding point by `vacate_release_m`, or (departures) by the session once airborne.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

from atc.surface.reservation import ReservationManager, ResourceMap, Visit, find_cycles
from atc.surface.routing import TaxiRoute, TaxiRouter
from atc.surface.safety import check_route
from atc.surface.separation import Footprint, Pose, SeparationRules, pose_from, prepare
from atc.surface.surface import COMPATIBLE_APPROXIMATE, INCOMPATIBLE, NM_M, UNKNOWN, AirportSurface

KT_MS = NM_M / 3600.0            # one knot in metres per second
ZONE_EPS_NM = 0.5 / NM_M         # an aircraft stopped on a junction-zone boundary is outside the zone
TAXI_KINDS = ("taxiway", "taxilane")
PARKED_PHASES = ("PARKED", "AT GATE")
CLEARANCES = ("", "taxi", "lineup", "takeoff")
GROUND_PHASES = ("PARKED", "TAXIING", "HOLD SHORT", "LINING UP", "LINED UP", "TAKEOFF ROLL", "ROLLOUT",
                 "VACATED", "AT GATE")


def _bearing(a, b) -> float:
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0


def _deflection(a: float, b: float) -> float:
    return abs((b - a + 180.0) % 360.0 - 180.0)


def _turn_towards(current: float, target: float, limit: float) -> float:
    delta = (target - current + 180.0) % 360.0 - 180.0
    return (current + max(-limit, min(limit, delta))) % 360.0


# ---------------------------------------------------------------------------------------------- performance
@dataclass(frozen=True)
class TaxiPerformance:
    speed_kt: dict
    category_factor: dict
    unknown_category_factor: float
    lateral_accel_ms2: float
    min_turn_speed_kt: float
    turn_window_m: float
    accel_kt_s: float
    brake_kt_s: float
    planning_decel_ms2: float
    rollout_decel_kt_s: float
    heading_window_m: float
    heading_rate_deg_s: float
    pivot_speed_kt: float
    separation_m: float
    on_path_m: float
    intersection_zone_m: float
    intersection_claim_m: float
    junction_cluster_m: float
    lookahead_m: float
    hold_stop_m: float
    vacate_release_m: float
    vacate_stop_m: float
    lineup_align_m: float
    direction_lookahead_m: float
    starvation_wait_s: float
    deadlock_confirm_s: float
    head_on_confirm_s: float
    starvation_reroute_s: float

    REQUIRED_SPEEDS = ("taxiway", "taxilane", "stand", "lineup", "runway_exit")

    @classmethod
    def from_profile(cls, raw: dict) -> "TaxiPerformance":
        values = {name: raw[name] for name in cls.__dataclass_fields__ if name != "REQUIRED_SPEEDS"}
        speeds = values["speed_kt"]
        if not isinstance(speeds, dict) or any(not 0 < float(speeds.get(k, 0)) <= 60 for k in cls.REQUIRED_SPEEDS):
            raise ValueError("surface_movement.speed_kt needs a positive speed for every movement area.")
        for name, value in values.items():
            if name in ("speed_kt", "category_factor"):
                continue
            if type(value) not in (int, float) or not value > 0:
                raise ValueError(f"surface_movement.{name} must be a positive number.")
        return cls(**{**values, "speed_kt": {k: float(v) for k, v in speeds.items()},
                      "category_factor": {k: float(v) for k, v in values["category_factor"].items()}})

    def factor(self, category: str) -> float:
        return self.category_factor.get(category, self.unknown_category_factor)

    def base_speed(self, kind: str, category: str) -> float:
        key = {"taxiway": "taxiway", "taxilane": "taxilane", "stand": "stand", "lineup": "lineup",
               "align": "lineup", "runway": "runway_exit"}.get(kind, "taxilane")
        return self.speed_kt[key] * self.factor(category)

    def turn_speed(self, radius_m: float) -> float:
        return max(self.min_turn_speed_kt, math.sqrt(self.lateral_accel_ms2 * max(radius_m, 0.0)) / KT_MS)

    def braking_nm(self, speed_kt: float) -> float:
        v = speed_kt * KT_MS
        return v * v / (2.0 * self.planning_decel_ms2) / NM_M


# ---------------------------------------------------------------------------------------------- path
class GroundPath:
    """A polyline in world NM followed by distance along it; each segment carries a movement-area kind."""

    def __init__(self, segments: list[tuple[list, str]]) -> None:
        self.points: list[tuple[float, float]] = []
        self.kinds: list[str] = []              # kind of the segment starting at points[i]
        for points, kind in segments:
            for point in points:
                if self.points and math.hypot(point[0] - self.points[-1][0], point[1] - self.points[-1][1]) < 1e-9:
                    continue
                if self.points:
                    self.kinds.append(kind)
                self.points.append((float(point[0]), float(point[1])))
        if not self.points:
            raise ValueError("A ground path needs at least one point.")
        self.cum = [0.0]
        for p, q in zip(self.points, self.points[1:]):
            self.cum.append(self.cum[-1] + math.hypot(q[0] - p[0], q[1] - p[1]))
        self.length = self.cum[-1]
        self._turns: list | None = None
        self._turn_s: list = []
        self._areas: list | None = None
        self._area_s: list = []

    def _segment(self, s: float) -> int:
        if len(self.points) == 1:
            return 0
        return max(0, min(len(self.points) - 2, bisect.bisect_right(self.cum, s) - 1))

    def point_at(self, s: float) -> tuple[float, float]:
        if len(self.points) == 1:
            return self.points[0]
        s = max(0.0, min(self.length, s))
        i = self._segment(s)
        span = self.cum[i + 1] - self.cum[i]
        t = 0.0 if span <= 0 else (s - self.cum[i]) / span
        p, q = self.points[i], self.points[i + 1]
        return p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t

    def kind_at(self, s: float) -> str:
        if not self.kinds:
            return "taxilane"
        return self.kinds[self._segment(max(0.0, min(self.length, s)))]

    def heading_at(self, s: float, window_nm: float) -> float | None:
        """Direction of a chord centred on `s` (smooths corners); None on a path without length."""
        if self.length <= 1e-9:
            return None
        a = self.point_at(max(0.0, s - window_nm))
        b = self.point_at(min(self.length, s + window_nm))
        if math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-9:
            return None
        return _bearing(a, b)

    def tail_point(self, s: float, back: float) -> tuple[float, float]:
        """The route point `back` behind `s`; before the start of the path, straight back along its first
        direction (the aircraft body behind a reference point that has just started)."""
        if s - back >= 0.0 or len(self.points) == 1:
            return self.point_at(s - back)
        (x0, y0) = self.points[0]
        for p in self.points[1:]:
            d = math.hypot(p[0] - x0, p[1] - y0)
            if d > 1e-9:
                ux, uy = (p[0] - x0) / d, (p[1] - y0) / d
                rest = back - s
                return x0 - ux * rest, y0 - uy * rest
        return self.points[0]

    def area_changes(self) -> list[tuple[float, str]]:
        """(distance, kind) wherever the movement area changes along the path."""
        if self._areas is None:
            changes = []
            for i, kind in enumerate(self.kinds):
                if i == 0 or kind != self.kinds[i - 1]:
                    changes.append((self.cum[i], kind))
            self._areas = changes
            self._area_s = [s for s, _ in changes]
        return self._areas

    def turn_limits(self, perf: TaxiPerformance) -> list[tuple[float, float]]:
        """(distance, speed limit in kt) at every vertex where the geometry turns, from its curvature."""
        if self._turns is None:
            window = perf.turn_window_m / NM_M
            turns = []
            for i in range(1, len(self.points) - 1):
                s = self.cum[i]
                before, here, after = self.point_at(s - window), self.points[i], self.point_at(s + window)
                if (math.hypot(here[0] - before[0], here[1] - before[1]) < 1e-9
                        or math.hypot(after[0] - here[0], after[1] - here[1]) < 1e-9):
                    continue
                angle = _deflection(_bearing(before, here), _bearing(here, after))
                if angle < 3.0:
                    continue
                radius = perf.turn_window_m / (2.0 * math.sin(math.radians(angle) / 2.0))
                turns.append((s, perf.turn_speed(radius)))
            self._turns = turns
            self._turn_s = [s for s, _ in turns]
        return self._turns


@dataclass
class PathInfo:
    """A ground path plus the route positions gameplay needs, all as distances along the path (NM)."""
    path: GroundPath
    prefix: float                  # rollout centreline before the route (0 when not landing)
    node_s: list                   # distance of every route node
    crossings: list                # (runway, s at the hold-short point, s at the far-side hold or None)
    vacate_s: float | None         # landed runway vacated (arrival routes)
    bar_s: float | None            # departure holding point (the bar before the runway)
    junctions: list                # (first s, last s, intersection id) of taxiway intersections on the route
    holds: dict = field(default_factory=dict)   # (runway, hold s, footprint) -> protected stop point (cache)


# ---------------------------------------------------------------------------------------------- state
@dataclass
class GroundState:
    """Persisted ground state of one aircraft (everything else is rebuilt from it)."""
    route: TaxiRoute | None = None
    progress_nm: float = 0.0
    clearance: str = ""                     # departures: taxi, lineup, takeoff; arrivals: taxi once a stand is assigned
    crossings: list = field(default_factory=list)   # runway ids this aircraft is cleared to cross on its route
    stand: str = ""                         # stand occupied (parked) or reserved (inbound)
    stand_assigned: bool = False            # inbound stand assigned by ATC (otherwise only proposed)
    rollout_end: str = ""                   # landing runway end while the path starts on its centreline
    atc_hold: bool = False                  # ATC "hold position"
    atc_hold_nm: float = 0.0                # where the aircraft stops for it (fixed when instructed)
    hold_reason: str = ""                   # why the aircraft is stopped (empty while moving)

    def to_dict(self) -> dict:
        return {"route": self.route.to_dict() if self.route else None, "progress_nm": self.progress_nm,
                "clearance": self.clearance, "crossings": list(self.crossings), "stand": self.stand,
                "stand_assigned": self.stand_assigned, "rollout_end": self.rollout_end, "atc_hold": self.atc_hold,
                "atc_hold_nm": self.atc_hold_nm, "hold_reason": self.hold_reason}


class _Track:
    """Predicted movement of one aircraft for one step (never saved)."""
    __slots__ = ("plane", "state", "info", "fp", "positions", "poses", "callsign", "moving", "bbox",
                 "yieldable", "priority", "at_stand", "route_poses", "prep", "grid")

    def __init__(self, plane, state, info, fp: Footprint, positions, poses: list) -> None:
        self.plane, self.state, self.info, self.fp = plane, state, info, fp
        self.positions, self.poses, self.callsign = positions, poses, plane.callsign
        first = poses[0]
        self.moving = any(abs(p.x - first.x) > 1e-9 or abs(p.y - first.y) > 1e-9 for p in poses)
        xs, ys = [p.x for p in poses], [p.y for p in poses]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))
        self.yieldable, self.priority, self.at_stand = True, False, False
        self.route_poses = None
        self.grid = None
        cache = {}
        self.prep = []
        for pose in poses:                 # poses repeat while an aircraft stands still: prepare each once
            if pose not in cache:
                cache[pose] = prepare(pose, fp)
            self.prep.append(cache[pose])


def resource_map(surface: AirportSurface, junction_cluster: dict, perf: TaxiPerformance) -> ResourceMap:
    """The taxiway resources of a surface (built once per surface and movement profile; read only)."""
    key = (perf.intersection_zone_m, perf.separation_m, perf.junction_cluster_m,
           tuple(sorted(getattr(surface, "one_way_edges", {}).items())))
    cache = surface.__dict__.setdefault("_resource_maps", {})
    if key not in cache:
        cache[key] = ResourceMap(surface, junction_cluster, perf.intersection_zone_m / NM_M, perf.separation_m / NM_M)
    return cache[key]


# ---------------------------------------------------------------------------------------------- controller
class GroundControl:
    """Moves surface aircraft along their routes and keeps runway, stand and junction state."""

    def __init__(self, surface: AirportSurface, router: TaxiRouter, perf: TaxiPerformance,
                 separation: SeparationRules, footprint_of) -> None:
        """`footprint_of(plane)` gives the aircraft's Footprint (profile dimensions or the explicit fallback)."""
        self.surface, self.router, self.perf = surface, router, perf
        self.separation = separation
        self.footprint_of = footprint_of
        self.emergency_stops = 0                       # diagnostics only (not saved)
        self.unresolved = 0                            # pair-steps no movement could keep apart (diagnostics)
        self.predicted_conflicts: list[tuple] = []     # last step: (yielding, other, rule) for display/tests
        self.states: dict[str, GroundState] = {}
        # Stands held by initial parked traffic (session.parked_aircraft): stand -> callsign. Those aircraft are
        # not in the ATC lifecycle, have no ground state and never move until activated.
        self.parked_stands: dict[str, str] = {}
        self.runway_occupancy: dict[str, str] = {}     # runway id -> callsign physically on it
        self._paths: dict[str, tuple] = {}             # callsign -> (route object, rollout_end, PathInfo)
        degree = {}
        for edge in surface.edges.values():
            if edge.kind in TAXI_KINDS:
                for node in (edge.a, edge.b):
                    degree[node] = degree.get(node, 0) + 1
        self.junction_nodes = frozenset(node for node, count in degree.items()
                                        if count >= 3 and not surface.nodes[node].runways)
        self.junction_cluster = self._cluster_junctions(perf.junction_cluster_m / NM_M)
        self.resources = resource_map(surface, self.junction_cluster, perf)
        self.reservations = ReservationManager(self, self.resources)
        self.deadlock_watch: dict[str, int] = {}        # cycle key -> seconds observed (saved)
        self.deadlocks: list[dict] = []                 # confirmed deadlocks awaiting ATC (this second)
        self.recoveries: list[dict] = []                # automatic recoveries applied (diagnostics, not saved)
        self.passes: dict[str, list[str]] = {}          # gridlock recovery: aircraft that go first -> over whom (saved)
        self.deadlock_gap: dict[str, int] = {}          # cycle key -> seconds it has been missing (saved)

    def _cluster_junctions(self, radius: float) -> dict:
        """node -> intersection id. Junction nodes closer than `radius` form one intersection: OpenStreetMap
        often maps one intersection as several nodes a few metres apart, and aircraft entering it through
        different nodes must still be one at a time."""
        nodes = sorted(self.junction_nodes)
        parent = {node: node for node in nodes}

        def find(node):
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node
        cells: dict = {}
        for node in nodes:
            n = self.surface.nodes[node]
            cells.setdefault((int(n.x // radius), int(n.y // radius)), []).append(node)
        for (cx, cy), members in cells.items():
            for node in members:
                a = self.surface.nodes[node]
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for other in cells.get((cx + dx, cy + dy), ()):
                            if other <= node:
                                continue
                            b = self.surface.nodes[other]
                            if math.hypot(a.x - b.x, a.y - b.y) < radius:
                                ra, rb = find(node), find(other)
                                if ra != rb:
                                    parent[max(ra, rb)] = min(ra, rb)
        clusters = {node: find(node) for node in nodes}
        self.cluster_members = {}
        for node, cluster in clusters.items():
            self.cluster_members.setdefault(cluster, []).append(node)
        return clusters

    # ------------------------------------------------------------------ paths
    def info(self, callsign: str) -> PathInfo | None:
        state = self.states.get(callsign)
        if state is None or state.route is None:
            return None
        cached = self._paths.get(callsign)
        if cached and cached[0] is state.route and cached[1] == state.rollout_end:
            return cached[2]
        info = self._build(state.route, state.rollout_end)
        self._paths[callsign] = (state.route, state.rollout_end, info)
        return info

    def _build(self, route: TaxiRoute, rollout_end: str) -> PathInfo:
        surface, segments = self.surface, []
        prefix = 0.0
        if rollout_end:
            start = surface.threshold_xy(rollout_end)
            exit_node = surface.nodes[route.nodes[0]]
            segments.append(([start, (exit_node.x, exit_node.y)], "runway"))
            prefix = math.hypot(exit_node.x - start[0], exit_node.y - start[1])
        current = route.nodes[0]
        for edge_id in route.edges:
            edge = surface.edges[edge_id]
            segments.append((list(edge.points_from(current)), edge.kind))
            current = edge.other(current)
        if not segments:
            node = surface.nodes[route.nodes[0]]
            segments.append(([(node.x, node.y)], "taxilane"))
        bar_s = None
        if route.purpose == "departure":
            current = route.nodes[-1]
            for edge_id in route.lineup_edges:
                edge = surface.edges[edge_id]
                segments.append((list(edge.points_from(current)), "lineup"))
                current = edge.other(current)
            entry = surface.nodes[route.entry_node]
            angle = math.radians(surface.end_heading(route.runway_end))
            align = self.perf.lineup_align_m / NM_M
            segments.append(([(entry.x, entry.y), (entry.x + math.sin(angle) * align, entry.y + math.cos(angle) * align)],
                             "align"))
        path = GroundPath(segments)
        # Node distances measured on the path itself (geometry lengths, not the file's length_m).
        # (Route events measure along with the file's length_m; they are mapped to path distances by node.)
        node_s = [prefix]
        for edge_id in route.edges:
            node_s.append(node_s[-1] + sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in
                                           zip(surface.edges[edge_id].points, surface.edges[edge_id].points[1:])))
        if route.purpose == "departure":
            bar_s = node_s[-1]
        position = {}
        for i, node in enumerate(route.nodes):
            position.setdefault(node, []).append(node_s[i])

        def at(node, near):
            options = position.get(node, [near])
            return min(options, key=lambda s: abs(s - near))

        crossings, vacate_s = [], None
        pending_hold = {}
        for event in route.events:
            if event.kind == "hold_short":
                pending_hold[event.runway] = at(event.node, prefix + event.along_nm)
            elif event.kind == "cross_runway":
                crossings.append([event.runway, pending_hold.pop(event.runway, None), None])
            elif event.kind == "vacated":
                s = at(event.node, prefix + event.along_nm)
                if event.runway == route.start_runway and vacate_s is None:
                    vacate_s = s
                for item in crossings:
                    if item[0] == event.runway and item[2] is None:
                        item[2] = s
        occurrences = []        # (s of the first node, s of the last node, intersection id), in path order
        for i, node in enumerate(route.nodes):
            cluster = self.junction_cluster.get(node)
            if cluster is None:
                continue
            if occurrences and occurrences[-1][2] == cluster:
                occurrences[-1] = (occurrences[-1][0], node_s[i], cluster)
            else:
                occurrences.append((node_s[i], node_s[i], cluster))
        zone = self.perf.intersection_zone_m / NM_M
        junctions = [(first - zone, last + zone, cluster) for first, last, cluster in occurrences]
        return PathInfo(path, prefix, node_s, [tuple(item) for item in crossings], vacate_s, bar_s, junctions)

    def route_visits(self, callsign: str) -> list[Visit]:
        """The taxiway resources on the aircraft's route, in path order (cached with its path)."""
        info = self.info(callsign)
        if info is None:
            return []
        if "visits" not in info.holds:
            info.holds["visits"] = self.resources.visits(self.states[callsign].route, info,
                                                         self.perf.intersection_zone_m / NM_M)
        return info.holds["visits"]

    def junction_wait_point(self, route: TaxiRoute, info: PathInfo, visit: Visit, fp: Footprint,
                            visits: list) -> tuple[float, bool]:
        """Where an aircraft waits before a junction it may not enter: (the latest point at or before the
        zone where it stays outside the separation envelope of any aircraft, the dataset's largest
        conservatively, on the junction's other taxi edges; whether such a point exists). The search goes
        back at most 200 m and never past the tail clear of the previous junction zone; when it reaches that
        bound without a clear point, the second value is False (the aircraft must wait before the previous
        junction instead)."""
        key = ("jwait", visit.resource, visit.s_in, fp)
        if key in info.holds:
            return info.holds[key]
        rules, user = self.separation, self.separation.fallback
        cluster = visit.resource[2:]
        members = set(self.cluster_members.get(cluster, (cluster,)))
        incoming = set()            # the route's own edge into the junction (the aircraft is on it)
        for i, node in enumerate(route.nodes):
            if i > 0 and node in members and visit.s_in - 1e-9 <= info.node_s[i] <= visit.s_out + 1e-9:
                incoming.add(route.edges[i - 1])
                break
        samples = []
        reach_m = 100.0
        for node in members:
            for edge_id in self.surface.adjacency.get(node, ()):
                edge = self.surface.edges[edge_id]
                if edge.kind not in TAXI_KINDS or edge_id in incoming or edge.other(node) in members:
                    continue
                points = edge.points_from(node)
                d, step = 0.0, 10.0 / NM_M
                for p, q in zip(points, points[1:]):
                    seg = math.hypot(q[0] - p[0], q[1] - p[1])
                    if seg <= 0:
                        continue
                    heading = _bearing(q, p)                 # towards the junction
                    t = 0.0
                    while t < seg and d + t <= reach_m / NM_M:
                        x, y = p[0] + (q[0] - p[0]) * t / seg, p[1] + (q[1] - p[1]) * t / seg
                        samples.append(self._pose_straight(x, y, heading))
                        t += step
                    d += seg
                    if d > reach_m / NM_M:
                        break
        floor = max(0.0, visit.s_in - 200.0 / NM_M)
        for v in visits:
            if v.kind == "junction" and v.s_out < visit.s_in:
                floor = max(floor, v.s_out + fp.length_m / NM_M)
        s, step = visit.s_in, 5.0 / NM_M
        reach = rules.reach_nm(fp, user)

        def clear(s):
            pose = self._pose_on(info, s, fp, 0.0)
            return all(abs(pose.x - q.x) > reach or abs(pose.y - q.y) > reach or rules.margin_m(pose, fp, q, user) >= 0
                       for q in samples)
        found = False
        while s >= floor - 1e-12 and s >= 0.0:
            if clear(s):
                found = True
                break
            s -= step
        info.holds[key] = (max(min(s, visit.s_in), min(floor, visit.s_in)), found)
        return info.holds[key]

    def reservation_text(self, callsign: str) -> str:
        """What the aircraft is waiting for when a reservation was refused ("" otherwise)."""
        refused = self.reservations.refused.get(callsign)
        if refused is None:
            return ""
        resource, who = refused
        label = self.resources.resources[resource].label
        if who == "one_way":
            return f"{label} is one-way against its route"
        return f"{label} in use by {who}"

    # ------------------------------------------------------------------ queries
    def position(self, callsign: str) -> tuple[float, float] | None:
        info = self.info(callsign)
        return info.path.point_at(self.states[callsign].progress_nm) if info else None

    def occupant(self, runway_id: str) -> str | None:
        return self.runway_occupancy.get(runway_id)

    def stand_status(self) -> dict[str, tuple[str, str]]:
        """stand -> (callsign, "occupied" | "reserved")."""
        status = {}
        for callsign, state in self.states.items():
            if state.stand:
                parked = state.route is None or (state.route.purpose == "to_stand" and state.hold_reason == "stand")
                status[state.stand] = (callsign, "occupied" if parked else "reserved")
        for stand, callsign in self.parked_stands.items():
            status.setdefault(stand, (callsign, "occupied"))
        return status

    def stand_options(self, wingspan_m: float, exclude: str = "") -> tuple[list[str], list[str]]:
        """Free operational stands: (compatible_approximate, size unknown). Incompatible stands never appear."""
        taken = {stand for stand, (callsign, _) in self.stand_status().items() if callsign != exclude}
        compatible, unknown = [], []
        for stand in sorted(self.surface.operational_stands(), key=lambda s: s.id):
            if stand.id in taken:
                continue
            verdict = stand.size.accepts(wingspan_m)
            if verdict == COMPATIBLE_APPROXIMATE:
                compatible.append(stand.id)
            elif verdict == UNKNOWN:
                unknown.append(stand.id)
            else:
                assert verdict == INCOMPATIBLE
        return compatible, unknown

    def cleared_crossing_holder(self, runway_id: str, exclude: str = "") -> str | None:
        for callsign, state in self.states.items():
            if callsign != exclude and runway_id in state.crossings:
                return callsign
        return None

    def upcoming_crossing(self, callsign: str, within_nm: float | None = None) -> tuple[str, float] | None:
        """First crossing ahead that is not yet cleared: (runway id, distance to its holding point)."""
        state, info = self.states.get(callsign), self.info(callsign)
        if state is None or info is None:
            return None
        for runway, hold_s, _ in info.crossings:
            if hold_s is None or hold_s < state.progress_nm - 1e-9:
                continue
            if runway in state.crossings:
                continue
            distance = hold_s - state.progress_nm
            if within_nm is None or distance <= within_nm:
                return runway, distance
            return None
        return None

    def inside_runway_area(self, callsign: str) -> str:
        """Runway id when the aircraft is past a holding bar and has not yet vacated that runway."""
        state, info = self.states.get(callsign), self.info(callsign)
        if state is None or info is None:
            return ""
        s = state.progress_nm
        release = self.perf.vacate_release_m / NM_M
        if info.vacate_s is not None and s < info.vacate_s + release:
            return state.route.start_runway or "runway"
        if info.prefix and s <= info.prefix:
            return state.route.start_runway or "runway"
        for runway, hold_s, far_s in info.crossings:
            if hold_s is not None and s > hold_s - 1e-9 and (far_s is None or s < far_s + release):
                return runway
        if info.bar_s is not None and s > info.bar_s - 1e-9:
            return self.surface.runway_of_end(state.route.runway_end).id
        return ""

    # ------------------------------------------------------------------ route assignment
    def assign(self, callsign: str, route: TaxiRoute, *, progress: float = 0.0, rollout_end: str = "",
               clearance: str = "taxi") -> None:
        problems = check_route(self.surface, route)
        if problems:
            raise ValueError(f"Taxi route rejected by the safety check: {problems[0]}.")
        blocked = self.route_blocks(route)
        if blocked:
            raise ValueError(f"Taxi route rejected: {blocked}.")
        state = self.states.setdefault(callsign, GroundState())
        state.route, state.progress_nm, state.rollout_end = route, progress, rollout_end
        state.clearance, state.crossings, state.hold_reason, state.atc_hold = clearance, [], "", False
        self._paths.pop(callsign, None)
        self.reservations.forget(callsign)          # a new route re-requests what it needs

    def route_blocks(self, route: TaxiRoute) -> str:
        """Why a route is not allowed by the airport's operational blocks ("" when it is): it uses a closed
        taxi edge, or enters a runway that never takes part in crossings or occupancy (independent of the
        router, which avoids both)."""
        surface = self.surface
        closed = [edge for edge in list(route.edges) + list(route.lineup_edges) if edge in surface.blocked_edges]
        if closed:
            return f"it uses closed taxi edge {closed[0]}"
        one_way = getattr(surface, "one_way_edges", {}) or {}
        for i, edge in enumerate(route.edges):
            if edge in one_way and route.nodes[i] != one_way[edge]:
                return f"it taxies against the one-way direction of taxi edge {edge}"
        nodes = list(route.nodes[1:]) + ([route.entry_node] if route.entry_node else [])
        for node in nodes:
            hit = surface.nodes[node].runways & surface.blocked_runways
            if hit:
                return f"it enters runway {sorted(hit)[0]}, whose position is not reliable"
        return ""

    TURNAROUND_REFUSED = ("turning round is not permitted: the airport layout has no taxiway width data to show "
                          "that the aircraft can turn round with its swept body clear")

    def turnaround_permitted(self, callsign: str) -> bool:
        """A stopped aircraft may turn round on a taxiway only where the pavement width and the swept-body
        clearance of the turn are validated. The layouts carry no taxiway widths, so this is never the case
        (Product Owner decision, 2026-11-22): a connected graph alone is no evidence."""
        return False

    def reroute_start(self, callsign: str, *, allow_turnaround: bool) -> list[tuple]:
        """Where a new route may begin: [(start node, heading there, prefix nodes, prefix edges, progress)].

        Forward: the next node ahead on the current edge. A turnaround on the current edge (to the node
        behind) is offered only when `allow_turnaround` is asked for and `turnaround_permitted` validates
        it, which needs taxiway width data the layouts do not have; so in practice every re-route is
        forward. Manual (ATC) and automatic re-routes both go through here.
        """
        state, info = self.states.get(callsign), self.info(callsign)
        if state is None or info is None or not state.route.edges:
            return []
        if self.inside_runway_area(callsign):
            return []
        s = min(state.progress_nm, info.node_s[-1] - 1e-9)
        index = max(0, min(len(state.route.edges) - 1, bisect.bisect_right(info.node_s, s) - 1))
        edge = state.route.edges[index]
        behind, ahead = state.route.nodes[index], state.route.nodes[index + 1]
        options = [(ahead, self.router.arrival_heading(edge, ahead), [behind, ahead], [edge], s - info.node_s[index])]
        if allow_turnaround and self.turnaround_permitted(callsign):
            options.append((behind, self.router.arrival_heading(edge, behind), [ahead, behind], [edge],
                            info.node_s[index + 1] - s))
        return options

    def edges_in_use(self, exclude: str = "") -> frozenset:
        """Taxi-route edges where other moving (non-parked) aircraft are now: re-routes avoid them."""
        used = set()
        for callsign, state in self.states.items():
            info = self.info(callsign)
            if callsign == exclude or info is None or not state.route.edges or state.hold_reason == "stand":
                continue
            index = bisect.bisect_right(info.node_s, state.progress_nm) - 1
            if 0 <= index < len(state.route.edges):
                used.add(state.route.edges[index])
        return frozenset(used)

    def _occupying(self, callsign: str) -> bool:
        return callsign in self.runway_occupancy.values()

    # ------------------------------------------------------------------ occupancy
    def occupy(self, runway_id: str, callsign: str) -> None:
        holder = self.runway_occupancy.get(runway_id)
        if holder not in (None, callsign):
            raise ValueError(f"Runway {runway_id} is already occupied by {holder}.")
        self.runway_occupancy[runway_id] = callsign

    def release(self, runway_id: str, callsign: str) -> bool:
        if self.runway_occupancy.get(runway_id) == callsign:
            del self.runway_occupancy[runway_id]
            return True
        return False

    def release_all(self, callsign: str) -> list[str]:
        released = [runway for runway, holder in self.runway_occupancy.items() if holder == callsign]
        for runway in released:
            del self.runway_occupancy[runway]
        return released

    def forget(self, callsign: str) -> None:
        """The aircraft leaves the movement network (take-off roll, removal): its reservations go with it."""
        self.states.pop(callsign, None)
        self._paths.pop(callsign, None)
        self.reservations.forget(callsign)

    # ------------------------------------------------------------------ the step
    def limit(self, plane, state: GroundState, info: PathInfo) -> tuple[float, str]:
        """Clearance limit (distance along the path) and its reason, before safety stops."""
        perf, s = self.perf, state.progress_nm
        limit, reason = info.path.length, "end"
        route = state.route

        def tighten(value, why):
            nonlocal limit, reason
            if value < limit:
                limit, reason = value, why

        fp = self.footprint_of(plane)
        if route.purpose == "departure":
            runway = self.surface.runway_of_end(route.runway_end).id
            if state.clearance not in ("lineup", "takeoff"):
                tighten(self.hold_point(info, runway, info.bar_s, fp), "holding_point")
            elif s < info.bar_s and self.runway_occupancy.get(runway) not in (None, plane.callsign):
                tighten(self.hold_point(info, runway, info.bar_s, fp), f"runway_occupied:{runway}")
        if info.vacate_s is not None and not state.stand_assigned:
            # Never onto the stand itself before ATC has assigned it.
            tighten(min(info.vacate_s + perf.vacate_stop_m / NM_M, info.path.length - 1e-7), "awaiting_taxi")
        for runway, hold_s, _ in info.crossings:
            if hold_s is None or s > hold_s + 1e-9:
                continue
            if runway not in state.crossings:
                tighten(self.hold_point(info, runway, hold_s, fp), f"crossing:{runway}")
            elif self.runway_occupancy.get(runway) not in (None, plane.callsign):
                tighten(self.hold_point(info, runway, hold_s, fp), f"runway_occupied:{runway}")
        if state.atc_hold:
            tighten(max(s, state.atc_hold_nm), "atc")
        return max(limit, s), reason

    def _obstacles(self, aircraft) -> list:
        found = []
        for other in aircraft:
            if other.movement_domain != "SURFACE" or other.phase in PARKED_PHASES:
                continue
            found.append(other)
        return found

    def _safety_limit(self, plane, state, info, obstacles, holders, limit, reason):
        perf, s = self.perf, state.progress_nm
        path = info.path
        horizon = min(limit, s + perf.lookahead_m / NM_M)
        step = 5.0 / NM_M
        for first, last, node in info.junctions:
            started = s > ZONE_EPS_NM
            if (started and s > first + ZONE_EPS_NM) or s >= last or first > horizon:
                continue                     # already inside or past it, or beyond what matters now
            holder = holders.get(node)
            if holder not in (None, plane.callsign):
                if first < limit:
                    limit, reason = max(s, first), f"intersection:{holder}"
                break
        here = path.point_at(s)
        separation, on_path = perf.separation_m / NM_M, perf.on_path_m / NM_M

        def blocked(a, b):
            """A stopped aircraft on the path between a and b, or an intersection there held by another."""
            for first, last, node in info.junctions:
                if last > a and first < b and holders.get(node) not in (None, plane.callsign):
                    return f"intersection:{holders[node]}"
            value = a
            while value <= b + 1e-12:
                x, y = path.point_at(value)
                for other in obstacles:
                    if other is not plane and other.speed < 1.0 and math.hypot(other.x - x, other.y - y) < on_path:
                        return f"traffic:{other.callsign}"
                value += 10.0 / NM_M
            return ""
        # Do not block the box: enter a runway crossing or an intersection only when the way out is clear.
        release, stop = perf.vacate_release_m / NM_M, perf.hold_stop_m / NM_M
        fp = self.footprint_of(plane)
        for runway, hold_s, far_s in info.crossings:
            if hold_s is None or far_s is None or s > hold_s - stop + ZONE_EPS_NM:
                continue
            entry = self.hold_point(info, runway, hold_s, fp)
            if s > entry + ZONE_EPS_NM:
                entry = hold_s - stop
            if entry > limit:
                continue
            if entry - s > perf.lookahead_m / NM_M:
                break
            why = blocked(hold_s, far_s + release + separation)
            if why and entry < limit:
                limit, reason = max(s, entry), why
            break
        for first, last, node in info.junctions:
            if s > first + ZONE_EPS_NM or s >= last or first > min(limit, s + perf.lookahead_m / NM_M):
                continue
            if holders.get(node) not in (None, plane.callsign):
                break                        # handled above
            why = blocked(last, last + separation)
            if why and first < limit:
                limit, reason = max(s, first), why
            break
        if s <= 1e-9 and plane.speed == 0:
            # Leaving the stand (the unmodelled pushback): not while a moving aircraft is close by.
            # Stopped aircraft are not waited for: they may themselves be waiting for this one.
            for other in obstacles:
                if (other is not plane and other.speed > 0
                        and math.hypot(other.x - here[0], other.y - here[1]) < separation):
                    return s, f"traffic:{other.callsign}"
        samples = []
        k = 1
        while s + k * step <= min(horizon, limit) + 1e-12:
            samples.append(s + k * step)
            k += 1
        if samples:
            points = [path.point_at(value) for value in samples]
            for other in obstacles:
                if other is plane:
                    continue
                if abs(other.x - here[0]) > 0.3 or abs(other.y - here[1]) > 0.3:
                    continue
                d0 = math.hypot(other.x - here[0], other.y - here[1])
                distances = [math.hypot(other.x - p[0], other.y - p[1]) for p in points]
                if min(distances) > on_path:
                    continue
                for value, distance in zip(samples, distances):
                    if distance < separation and distance < d0 - 1e-9:
                        candidate = max(s, value - step)
                        if candidate < limit:
                            limit, reason = candidate, f"traffic:{other.callsign}"
                        break
        return limit, reason

    # ------------------------------------------------------------------ movement model
    def _advance(self, plane, state: GroundState, info: PathInfo, s0: float, v0: float, heading: float,
                 limit: float, speed_cap) -> tuple[float, float, float, bool]:
        """One second of the movement model: (s1, speed, heading, stopped at the limit).

        Base speed of the area, curvature and slower areas ahead, braking to the limit, pivot rule; the
        aircraft never moves past `limit`. Used for the real step and, unchanged, for prediction."""
        perf, path = self.perf, info.path
        kind = path.kind_at(s0)
        if plane.phase == "ROLLOUT" and kind == "runway":
            cap = max(v0 - perf.rollout_decel_kt_s, perf.speed_kt["runway_exit"])
            brake = max(perf.brake_kt_s, perf.rollout_decel_kt_s)
        else:
            cap = speed_cap(plane, kind)
            brake = perf.brake_kt_s
        through = state.clearance == "takeoff" and limit >= path.length - 1e-9     # rolling take-off
        if limit - s0 <= 1e-9 and not through:
            allowed = 0.0
        else:
            allowed = cap
            ahead = s0 + perf.lookahead_m / NM_M
            turns = path.turn_limits(perf)
            for i in range(bisect.bisect_left(path._turn_s, s0 - 1e-9), len(turns)):
                s_c, v_c = turns[i]
                if s_c > ahead:
                    break
                d = (s_c - s0) * NM_M
                allowed = min(allowed, math.sqrt((v_c * KT_MS) ** 2 + 2 * perf.planning_decel_ms2 * d) / KT_MS)
            areas = path.area_changes()
            for i in range(bisect.bisect_right(path._area_s, s0), len(areas)):    # slow before a slower area
                s_c, area = areas[i]
                if s_c > ahead:
                    break
                if area == "runway":
                    continue
                v_c = speed_cap(plane, area)
                d = (s_c - s0) * NM_M
                allowed = min(allowed, math.sqrt((v_c * KT_MS) ** 2 + 2 * perf.planning_decel_ms2 * d) / KT_MS)
            if not through:
                d = max(0.0, (limit - s0) * NM_M)
                allowed = min(allowed, math.sqrt(2 * perf.planning_decel_ms2 * d) / KT_MS)
        target = path.heading_at(s0, perf.heading_window_m / NM_M)
        if target is not None and _deflection(heading, target) > 60:
            allowed = min(allowed, perf.pivot_speed_kt)
        if allowed >= v0:
            speed = min(allowed, v0 + perf.accel_kt_s)
        else:
            speed = max(allowed, v0 - brake, 0.0)
        # Never past the limit: if braking alone would overrun it, the aircraft stops at the limit.
        s1 = min(s0 + speed / 3600.0, limit)
        stopped = s1 >= limit - 1e-12 and not through
        if stopped:
            speed = 0.0
        new_heading = path.heading_at(s1, perf.heading_window_m / NM_M)
        if new_heading is not None:
            heading = _turn_towards(heading, new_heading, perf.heading_rate_deg_s)
        return s1, speed, heading, stopped

    # ------------------------------------------------------------------ separation: poses and tracks
    def _pose_on(self, info: PathInfo, s: float, fp: Footprint, heading: float) -> Pose:
        return pose_from(info.path.point_at(s), info.path.tail_point(s, fp.length_m / NM_M), heading)

    @staticmethod
    def _pose_straight(x: float, y: float, heading: float) -> Pose:
        return Pose(x, y, heading % 360.0)

    def pose_of(self, plane) -> Pose:
        """The aircraft's current pose: reference point at its position, body along the route behind it."""
        info = self.info(plane.callsign)
        if info is not None:
            return self._pose_on(info, self.states[plane.callsign].progress_nm, self.footprint_of(plane), plane.heading)
        return self._pose_straight(plane.x, plane.y, plane.heading)

    def _at_stand(self, plane, state) -> bool:
        """Cleared to taxi but still at its stand (not yet moved): treated like a parked aircraft."""
        return (state is not None and state.route is not None and state.route.purpose == "departure"
                and bool(state.stand) and state.progress_nm <= 1e-9 and plane.speed == 0)

    def outside_runway_envelope(self, pose: Pose, fp: Footprint, runway_id: str) -> bool:
        """An aircraft standing at `pose` keeps the separation minimum from any aircraft on the runway
        centreline, taking the largest aircraft of the dataset as the runway user (conservative)."""
        rules, runway = self.separation, self.surface.runways[runway_id]
        (x1, y1), (x2, y2) = [(runway.ends[d].x, runway.ends[d].y) for d in runway.designators]
        dx, dy = x2 - x1, y2 - y1
        length2 = dx * dx + dy * dy or 1e-18

        def closest(x, y):
            t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / length2))
            return x1 + dx * t, y1 + dy * t
        nx, ny = closest(pose.x, pose.y)
        # A runway whose mapped position differs from the reference laterally carries that difference as
        # extra margin (capabilities: position_confirmed_extent_disputed).
        extra = self.surface.runway_uncertainty_m.get(runway_id, 0.0)
        if math.hypot(pose.x - nx, pose.y - ny) * NM_M < rules.baseline_m + extra:
            return False
        cx, cy = pose.centre_m(fp)
        px, py = closest(cx / NM_M, cy / NM_M)
        user = rules.fallback
        heading = runway.ends[runway.designators[0]].true_heading
        h = math.radians(heading)
        ux, uy = math.sin(h), math.cos(h)
        for shift in (-user.half_length, 0.0, user.half_length):
            centre = (px + ux * shift / NM_M, py + uy * shift / NM_M)
            other = Pose(centre[0] + ux * user.half_length / NM_M, centre[1] + uy * user.half_length / NM_M, heading)
            if rules.geometry_slack_m(pose, fp, other, user) < extra:
                return False
        return True

    def hold_point(self, info: PathInfo, runway_id: str, hold_s: float, fp: Footprint) -> float:
        """Where an aircraft stops short of a runway: 10 m before its holding point, or earlier where that
        point lies inside the runway's separation envelope (holding points the importer synthesised too
        close to the runway): then at the first point back along the route that is outside it."""
        key = (runway_id, hold_s, fp)
        if key not in info.holds:
            s = hold_s - self.perf.hold_stop_m / NM_M
            step, earliest = 5.0 / NM_M, max(0.0, s - 400.0 / NM_M)
            while s > earliest and not self.outside_runway_envelope(self._pose_on(info, s, fp, 0.0), fp, runway_id):
                s -= step
            info.holds[key] = max(s, earliest)
        return info.holds[key]

    def has_runway_priority(self, callsign: str) -> bool:
        """Inside a runway area, or holding a line-up, take-off or crossing clearance for the runway ahead:
        others give way so that the runway is entered and vacated without delay."""
        state = self.states.get(callsign)
        if state is None or state.route is None:
            return False
        if self.inside_runway_area(callsign):
            return True
        if state.route.purpose == "departure" and state.clearance in ("lineup", "takeoff"):
            return True
        return bool(state.crossings)

    def _track(self, plane, state, info, limit, speed_cap, fp) -> "_Track":
        """Predicted movement (traffic ignored) along the aircraft's own route geometry.

        0 to `horizon_s`: this module's movement model, sampled every `sample_s`. Then, to
        `extended_s`, a coarse continuation every `extended_step_s` at the area's base speed up to the
        clearance limit, so that encounters that build up slowly (opposite directions on parallel
        taxiways) are seen before either aircraft has entered the shared section. A departure cleared for
        take-off continues as its take-off roll along the runway once it reaches the end of its path."""
        rules = self.separation
        seconds, speeds = [state.progress_nm], [plane.speed]
        s, v, h = state.progress_nm, plane.speed, plane.heading
        through = state.clearance == "takeoff" and limit >= info.path.length - 1e-9
        if v == 0 and limit - s <= 1e-9 and not through:
            # Held at its limit: it stays where it is (the movement model gives exactly this).
            seconds += [s] * rules.horizon_s
            speeds += [0.0] * rules.horizon_s
        else:
            for _ in range(rules.horizon_s):
                s, v, h, _ = self._advance(plane, state, info, s, v, h, limit, speed_cap)
                seconds.append(s)
                speeds.append(v)
        per_second = round(1.0 / rules.sample_s)
        times, values = [], []
        for k in range(rules.horizon_s):
            for m in range(per_second):
                times.append(k + m / per_second)
                values.append(seconds[k] + (seconds[k + 1] - seconds[k]) * m / per_second)
        times.append(float(rules.horizon_s))
        values.append(seconds[-1])
        t, s = float(rules.horizon_s), seconds[-1]
        while t < rules.extended_s - 1e-9:
            t += rules.extended_step_s
            if s < limit - 1e-12:
                v = max(speeds[-1], speed_cap(plane, info.path.kind_at(s)))
                s = min(limit, s + v * rules.extended_step_s / 3600.0)
            times.append(t)
            values.append(s)
        roll = None
        if state.route.purpose == "departure" and state.clearance == "takeoff":
            end_k = next((k for k, value in enumerate(seconds) if value >= info.path.length - 1e-9), None)
            if end_k is not None:
                roll = (end_k, speeds[end_k], self.surface.end_heading(state.route.runway_end))
            elif limit >= info.path.length - 1e-9 and values[-1] >= info.path.length - 1e-9:
                end_t = next(t for t, value in zip(times, values) if value >= info.path.length - 1e-9)
                roll = (end_t, speed_cap(plane, "lineup"), self.surface.end_heading(state.route.runway_end))
        return self._track_from(plane, state, info, fp, times, values, roll)

    def _track_from(self, plane, state, info, fp, times, values, roll=None) -> "_Track":
        poses, cache = [], {}
        end = info.path.point_at(info.path.length)

        def rolling(t):
            end_t, speed, heading = roll
            tau = t - end_t
            d = (speed * tau + 0.5 * 4.0 * tau * tau) / 3600.0
            h = math.radians(heading)
            return self._pose_straight(end[0] + math.sin(h) * d, end[1] + math.cos(h) * d, heading)
        horizon = float(self.separation.horizon_s)
        grid_values = grid_poses = None
        for t, s in zip(times, values):
            if roll is not None and t >= roll[0]:
                poses.append(rolling(t))
                continue
            if s not in cache:
                if t > horizon + 1e-9 and s > values[0]:
                    # Coarse part of the prediction: the nearest 10 m route sample (at most 5 m off).
                    if grid_values is None:
                        grid_values, grid_poses = self._path_poses(info, fp)
                    i = min(len(grid_values) - 1, max(0, round(s / (self.ROUTE_SAMPLE_M / NM_M))))
                    cache[s] = grid_poses[i]
                else:
                    cache[s] = self._pose_on(info, s, fp, plane.heading)
            poses.append(cache[s])
        track = _Track(plane, state, info, fp, values, poses)
        track.yieldable = not (plane.phase == "ROLLOUT" and state.progress_nm < info.prefix)
        track.priority = self.has_runway_priority(plane.callsign)
        track.at_stand = self._at_stand(plane, state)
        return track

    def _sample_times(self) -> list:
        rules = self.separation
        per_second = round(1.0 / rules.sample_s)
        times = [m / per_second for m in range(rules.horizon_s * per_second + 1)]
        t = float(rules.horizon_s)
        while t < rules.extended_s - 1e-9:
            t += rules.extended_step_s
            times.append(t)
        return times

    def _straight_track(self, plane, fp) -> "_Track":
        """Aircraft without a ground route (take-off roll): straight ahead on the runway, accelerating."""
        h = math.radians(plane.heading)
        ux, uy = math.sin(h), math.cos(h)
        accel = 4.0
        poses = []
        for t in self._sample_times():
            d = (plane.speed * t + 0.5 * accel * t * t) / 3600.0
            poses.append(self._pose_straight(plane.x + ux * d, plane.y + uy * d, plane.heading))
        track = _Track(plane, None, None, fp, None, poses)
        track.yieldable, track.priority = False, True
        return track

    # ------------------------------------------------------------------ separation: prediction and yielding
    def _first_conflict(self, a: "_Track", b: "_Track") -> int | None:
        """Index of the first sample where the pair would infringe (or lose margin it lacks already)."""
        if not (a.moving or b.moving):
            return None
        if (a.at_stand and not a.moving) or (b.at_stand and not b.moving):
            return None                        # still on its stand and staying there: like a parked aircraft
        rules = self.separation
        reach = rules.reach_nm(a.fp, b.fp)
        if (a.bbox[0] - reach > b.bbox[2] or b.bbox[0] - reach > a.bbox[2]
                or a.bbox[1] - reach > b.bbox[3] or b.bbox[1] - reach > a.bbox[3]):
            return None
        pa, pb = a.prep, b.prep
        reach_m = reach * NM_M
        # A pair already too close may not get closer; an aircraft leaving its stand must be fully clear.
        theta = (0.0 if a.at_stand or b.at_stand else min(0.0, rules.margin_prepared(pa[0], pb[0]))) - 1e-3
        for k in range(1, len(pa)):
            p, q = pa[k], pb[k]
            if abs(p[0] - q[0]) > reach_m or abs(p[1] - q[1]) > reach_m:
                continue
            if rules.margin_prepared(p, q) < theta:
                return k
        return None

    def _yielders(self, a: "_Track", b: "_Track", k: int) -> tuple[list, str]:
        """Which aircraft give way for a conflict predicted at sample k, and the rule that decided it."""
        if not a.yieldable and not b.yieldable:
            return [], "neither can stop"
        if not a.yieldable or not b.yieldable:
            return [b if not a.yieldable else a], "runway traffic that cannot stop has priority"
        if a.at_stand != b.at_stand:
            return [a if a.at_stand else b], "an aircraft on its stand waits"
        if a.moving != b.moving:
            return [a if a.moving else b], "a moving aircraft gives way to one that is holding"
        if a.priority != b.priority:
            return [b if a.priority else a], "an aircraft on or cleared onto a runway has priority"
        if self._same_lane_head_on(a, b):
            return [a, b], "head-on on the same taxiway: both stop"
        # Whoever is nearer (along its own route) to where the two routes come too close goes first. The
        # distances are geometric, so the order does not change while one aircraft waits.
        da, db = self._route_entry(a, b), self._route_entry(b, a)
        if abs(da - db) > 1.0:
            return [a if da > db else b], "the aircraft farther from the conflict area gives way"
        return [a if a.callsign > b.callsign else b], "tie: callsign order"

    @staticmethod
    def _edges_ahead(track: "_Track") -> list:
        """(edge, from node, to node) of the route from the aircraft's current edge to the farthest point
        it is predicted to reach."""
        state, info = track.state, track.info
        if info is None or not state.route.edges:
            return []
        first = max(0, bisect.bisect_right(info.node_s, track.positions[0]) - 1)
        last = max(first, bisect.bisect_right(info.node_s, track.positions[-1]) - 1)
        route = state.route
        return [(route.edges[i], route.nodes[i], route.nodes[i + 1]) for i in range(first, min(last + 1, len(route.edges)))]

    def _same_lane_head_on(self, a: "_Track", b: "_Track") -> bool:
        ahead = {(edge, end) for edge, _, end in self._edges_ahead(a)}
        return any((edge, start) in ahead for edge, start, _ in self._edges_ahead(b))

    ROUTE_SAMPLE_M = 10.0
    ROUTE_AHEAD_M = 2500.0
    GRID_M = 250.0                     # cell of the obstacle grids: at least the largest reach of any pair

    def _path_poses(self, info: PathInfo, fp: Footprint) -> tuple:
        """(s values, poses) every 10 m along the whole path (and its end), computed once per route."""
        key = ("poses", fp)
        if key not in info.holds:
            values, poses, step = [], [], self.ROUTE_SAMPLE_M / NM_M
            s = 0.0
            while s <= info.path.length + 1e-12:
                values.append(s)
                poses.append(self._pose_on(info, s, fp, 0.0))
                s += step
            values.append(info.path.length)
            poses.append(self._pose_on(info, info.path.length, fp, 0.0))
            info.holds[key] = (values, poses)
        return info.holds[key]

    def _path_samples(self, info: PathInfo, fp: Footprint) -> tuple:
        """(s values, prepared poses) every 10 m along the whole path, computed once per route."""
        key = ("samples", fp)
        if key not in info.holds:
            values, poses = self._path_poses(info, fp)
            info.holds[key] = (values, [prepare(pose, fp) for pose in poses])
        return info.holds[key]

    def _route_samples(self, track: "_Track") -> list:
        """[(distance ahead in m, prepared pose)] every 10 m along where the aircraft is going, from where it
        is now (its route to the end, or to its holding point without a line-up clearance; beyond the end
        of the path, its predicted take-off roll), at most 2.5 km. Time-independent."""
        if track.route_poses is None:
            samples = [(0.0, track.prep[0])]
            if track.info is not None:
                s0 = track.positions[0]
                end = track.info.path.length
                if track.state.route.purpose == "departure" and track.state.clearance not in ("lineup", "takeoff"):
                    end = min(end, track.info.bar_s)
                end = min(end, s0 + self.ROUTE_AHEAD_M / NM_M)
                values, prepared = self._path_samples(track.info, track.fp)
                for i in range(bisect.bisect_right(values, s0), len(values)):
                    if values[i] > end + 1e-12:
                        break
                    samples.append(((values[i] - s0) * NM_M, prepared[i]))
                if track.state.clearance == "takeoff":
                    beyond = [q for t, q in zip(track.positions, track.prep) if t >= track.info.path.length - 1e-9]
                    samples += [(math.inf, q) for q in dict.fromkeys(beyond)]
            else:
                first, h = track.poses[0], math.radians(track.poses[0].axis)
                d = self.ROUTE_SAMPLE_M
                while d <= self.ROUTE_AHEAD_M:
                    pose = Pose(first.x + math.sin(h) * d / NM_M, first.y + math.cos(h) * d / NM_M, first.axis)
                    samples.append((d, prepare(pose, track.fp)))
                    d += self.ROUTE_SAMPLE_M
            track.route_poses = samples
        return track.route_poses

    def _route_grid(self, track: "_Track") -> dict:
        if track.grid is None:
            grid: dict = {}
            for d, q in self._route_samples(track):
                grid.setdefault((int(q[0] // self.GRID_M), int(q[1] // self.GRID_M)), []).append((d, q))
            track.grid = grid
        return track.grid

    def _near(self, grid: dict, p: tuple):
        cx, cy = int(p[0] // self.GRID_M), int(p[1] // self.GRID_M)
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                yield from grid.get((gx, gy), ())

    def _route_entry(self, a: "_Track", b: "_Track") -> float:
        """Distance (m) along a's remaining route to its first point that is too close to any point of b's
        remaining route (infinity if none). Purely geometric: it does not change while either waits."""
        rules = self.separation
        reach_m = rules.reach_nm(a.fp, b.fp) * NM_M
        theta = min(0.0, rules.margin_prepared(a.prep[0], b.prep[0])) - 1e-3
        grid = self._route_grid(b)
        for d, p in self._route_samples(a):
            for _, q in self._near(grid, p):
                if abs(p[0] - q[0]) <= reach_m and abs(p[1] - q[1]) <= reach_m and rules.margin_prepared(p, q) < theta:
                    return d
        return math.inf

    def _stop_point(self, y: "_Track", other: "_Track", k: int) -> float:
        """Farthest point on y's route, at most where it would be at the conflict, where y can stand and
        stay clear of where the other aircraft is going (the rest of its route from where it is now, and
        its predicted take-off roll). Waiting clear of the other's route, not only of its next seconds, is
        what lets it pass; a follower can still follow, since the leader's route starts ahead of it.
        Its current position if no such point exists."""
        rules = self.separation
        s0, s_end = y.positions[0], y.positions[k]
        reach_m = rules.reach_nm(y.fp, other.fp) * NM_M
        theta = (0.0 if y.at_stand else min(0.0, rules.margin_prepared(y.prep[0], other.prep[0]))) - 1e-3
        grid = self._route_grid(other)

        def clear(s):
            p = prepare(self._pose_on(y.info, s, y.fp, y.plane.heading), y.fp)
            for _, q in self._near(grid, p):
                if abs(p[0] - q[0]) <= reach_m and abs(p[1] - q[1]) <= reach_m and rules.margin_prepared(p, q) < theta:
                    return False
            return True
        best, s = s0, s0
        while True:
            ahead = (s - s0) * NM_M
            s += (5.0 if ahead < 100.0 else 20.0) / NM_M           # fine near the aircraft, coarser beyond
            if s > s_end + 1e-12 or not clear(s):
                break
            best = s
        # Never wait inside a runway area not yet entered: wait at its holding point instead.
        if not self.inside_runway_area(y.callsign):
            info = y.info
            release = self.perf.vacate_release_m / NM_M
            areas = [(runway, hold_s, far_s) for runway, hold_s, far_s in info.crossings if hold_s is not None]
            if info.bar_s is not None:
                areas.append((self.surface.runway_of_end(y.state.route.runway_end).id, info.bar_s, None))
            for runway, hold_s, far_s in areas:
                entry = self.hold_point(info, runway, hold_s, y.fp)
                if entry < s0 - 1e-9:
                    continue
                if best > entry and (far_s is None or best < far_s + release):
                    best = max(s0, entry)
        return best

    def _predict(self, movers, others, speed_cap) -> dict:
        """callsign -> (stop point, other callsign) for every aircraft that must give way this second."""
        tracks, fps = [], {}
        for plane, state, info, limit in movers:
            fp = self.footprint_of(plane)
            fps[plane.callsign] = fp
            tracks.append(self._track(plane, state, info, limit, speed_cap, fp))
        tracks += [self._straight_track(plane, self.footprint_of(plane)) for plane in others]
        by_callsign = {track.callsign: track for track in tracks}
        limits = {plane.callsign: limit for plane, _, _, limit in movers}
        stops: dict = {}
        self.predicted_conflicts = []
        changed = {track.callsign for track in tracks}
        for _ in range(2):                    # second round: re-check the aircraft that now stop earlier
            found = []
            for i, a in enumerate(tracks):
                for b in tracks[i + 1:]:
                    if a.at_stand and b.at_stand:
                        continue
                    if a.callsign not in changed and b.callsign not in changed:
                        continue
                    k = self._first_conflict(a, b)
                    if k is not None:
                        found.append((a, b, k))
            changed = set()
            for a, b, k in found:
                yielders, rule = self._yielders(a, b, k)
                go = self._pass_between(a.callsign, b.callsign)
                if go and yielders:
                    # Gridlock recovery: of two aircraft that stopped for each other, one goes first.
                    yielders, rule = [b if go == a.callsign else a], "gridlock recovery: the other goes first"
                if not yielders:
                    self.unresolved += 1
                for y in yielders:
                    if y.info is None:
                        continue
                    other = b if y is a else a
                    point = self._stop_point(y, other, k)
                    if y.callsign not in stops or point < stops[y.callsign][0]:
                        stops[y.callsign] = (point, other.callsign)
                        changed.add(y.callsign)
                    self.predicted_conflicts.append((y.callsign, other.callsign, rule))
            for callsign in sorted(changed):
                old = by_callsign[callsign]
                limit = min(limits[callsign], stops[callsign][0])
                new = self._track(old.plane, old.state, old.info, limit, speed_cap, old.fp)
                tracks[tracks.index(old)] = by_callsign[callsign] = new
            if not changed:
                break
        return stops

    # ------------------------------------------------------------------ separation: the guarantee
    def _guarantee(self, proposals: dict, others, movers_by_callsign) -> None:
        """Cut back any move that would infringe separation at the new positions (or reduce the margin of
        a pair already too close), along the aircraft's own route, to the farthest safe point."""
        rules = self.separation
        entries = {}
        for callsign, item in proposals.items():
            plane, state, info = movers_by_callsign[callsign]
            if self._at_stand(plane, state) and item["s1"] <= item["s0"] + 1e-12:
                continue                       # still on its stand: like a parked aircraft
            fp = self.footprint_of(plane)
            item["fp"] = fp
            item["pose0"] = self._pose_on(info, item["s0"], fp, plane.heading)
            item["pose1"] = self._pose_on(info, item["s1"], fp, item["heading"])
            item["revertible"] = not (plane.phase == "ROLLOUT" and item["s0"] < info.prefix)
            item["priority"] = self.has_runway_priority(callsign)
            item["was_at_stand"] = self._at_stand(plane, state)
            entries[callsign] = item
        for plane in others:                   # take-off roll: where it will be after this second
            fp = self.footprint_of(plane)
            h = math.radians(plane.heading)
            d = (plane.speed + 4.0) / 3600.0
            entries[plane.callsign] = {"fp": fp, "pose0": self._pose_straight(plane.x, plane.y, plane.heading),
                                       "pose1": self._pose_straight(plane.x + math.sin(h) * d, plane.y + math.cos(h) * d,
                                                                    plane.heading),
                                       "revertible": False, "priority": True, "s0": 0.0, "s1": 0.0}
        names = sorted(entries)
        pairs = []
        for i, a in enumerate(names):
            ea = entries[a]
            for b in names[i + 1:]:
                eb = entries[b]
                reach = rules.reach_nm(ea["fp"], eb["fp"]) + 0.02
                if abs(ea["pose0"].x - eb["pose0"].x) > reach or abs(ea["pose0"].y - eb["pose0"].y) > reach:
                    continue
                if ea.get("was_at_stand") or eb.get("was_at_stand"):
                    theta = -1e-3              # leaving the stand: only into a fully separated position
                else:
                    theta = min(0.0, rules.margin_m(ea["pose0"], ea["fp"], eb["pose0"], eb["fp"])) - 1e-3
                pairs.append((a, b, theta))

        def violated(a, b, theta):
            ea, eb = entries[a], entries[b]
            return rules.margin_m(ea["pose1"], ea["fp"], eb["pose1"], eb["fp"]) < theta

        def cut(name, other, theta):
            """Largest s in [s0, s1] keeping the pair at or above theta (bisection on the route)."""
            e, o = entries[name], entries[other]
            plane, state, info = movers_by_callsign[name]
            lo, hi = e["s0"], e["s1"]
            pose_lo = e["pose0"]
            if rules.margin_m(pose_lo, e["fp"], o["pose1"], o["fp"]) < theta:
                hi = lo
            for _ in range(14):
                if hi - lo < 0.05 / NM_M:
                    break
                mid = (lo + hi) / 2
                pose = self._pose_on(info, mid, e["fp"], e["heading"])
                if rules.margin_m(pose, e["fp"], o["pose1"], o["fp"]) >= theta:
                    lo, pose_lo = mid, pose
                else:
                    hi = mid
            speed = (lo - e["s0"]) * 3600.0
            if speed < plane.speed - self.perf.brake_kt_s - 1e-6:
                self.emergency_stops += 1
            e["s1"], e["pose1"], e["speed"] = lo, pose_lo, speed
            e["stopped"] = lo <= e["s0"] + 1e-12
            e["reason"] = f"traffic:{other}"

        for _ in range(4 * len(entries) + 8):
            changed = False
            for a, b, theta in pairs:
                if not violated(a, b, theta):
                    continue
                ea, eb = entries[a], entries[b]
                movable = [n for n, e in ((a, ea), (b, eb)) if e["revertible"] and e["s1"] > e["s0"] + 1e-12]
                if not movable:
                    self.unresolved += 1
                    continue
                if len(movable) == 2:
                    # Cut the aircraft outside a runway area first, then the one whose own move costs more.
                    def own_cost(n):
                        e, o = entries[n], entries[b if n == a else a]
                        return rules.margin_m(e["pose1"], e["fp"], o["pose0"], o["fp"])
                    movable.sort(key=lambda n: (entries[n]["priority"], own_cost(n), n))
                name = movable[0]
                cut(name, b if name == a else a, theta)
                changed = True
                if violated(a, b, theta) and len(movable) == 2:
                    cut(movable[1], name, theta)
            if not changed:
                break
        else:
            for a, b, theta in pairs:          # did not settle: nobody involved moves this second
                if violated(a, b, theta):
                    for n in (a, b):
                        e = entries[n]
                        if e["revertible"] and e["s1"] > e["s0"]:
                            cut(n, b if n == a else a, math.inf)

    def step(self, aircraft, speed_cap) -> list[tuple]:
        """Advance every aircraft that follows a ground path by one second. Returns events for the session.

        `speed_cap(plane, kind)` gives the base speed for the aircraft on that kind of movement area.
        Events: ("stopped", callsign, reason) when an aircraft comes to rest for a new reason,
        ("moving", callsign, previous reason), ("enter_runway", callsign, runway),
        ("vacated", callsign, runway), ("stand_left", callsign, stand), ("path_end", callsign, purpose).
        """
        perf = self.perf
        events = []
        movers = []
        for plane in aircraft:
            state = self.states.get(plane.callsign)
            if state is None or state.route is None or plane.movement_domain != "SURFACE":
                continue
            if plane.phase in ("PARKED", "AT GATE", "TAKEOFF ROLL"):
                continue
            info = self.info(plane.callsign)
            movers.append((plane, state, info, self.limit(plane, state, info)))
        # 0. Taxiway reservations (junctions, segment directions, lookahead with a way out).
        reserved = self.reservations.update([(p, st, i, lim[0]) for p, st, i, lim in movers])
        holders = self._junction_owners()
        obstacles = self._obstacles(aircraft)
        release = perf.vacate_release_m / NM_M
        # 1. Clearance limits, reservations and the path rules (intersections, way out, on-path 60 m).
        limited = []
        for plane, state, info, (limit, reason) in movers:
            s0 = state.progress_nm
            if reason.startswith("crossing:"):
                # Not in a junction zone (nor in its traffic's way); within 300 m, so it can still ask.
                limit = self.reservations.safe_before(plane.callsign, limit, 300.0 / NM_M)
            if plane.callsign in reserved and reserved[plane.callsign][0] < limit:
                limit, reason = reserved[plane.callsign]
            safe_limit, safe_reason = self._safety_limit(plane, state, info, obstacles, holders, limit, reason)
            if plane.phase == "ROLLOUT" and s0 < info.prefix:
                safe_limit, safe_reason = (limit, reason) if safe_limit < info.prefix else (safe_limit, safe_reason)
            if safe_limit < limit:
                limit, reason = safe_limit, safe_reason
            limited.append((plane, state, info, limit, reason))
        # 2. Predictive separation: stop points for the aircraft that give way.
        rolling = [p for p in aircraft if p.movement_domain == "SURFACE" and p.phase == "TAKEOFF ROLL"]
        stops = self._predict([(p, st, i, lim) for p, st, i, lim, _ in limited], rolling, speed_cap)
        # 3. Each aircraft's move for this second.
        proposals = {}
        for plane, state, info, limit, reason in limited:
            if plane.callsign in stops and stops[plane.callsign][0] < limit:
                limit, reason = stops[plane.callsign][0], f"traffic:{stops[plane.callsign][1]}"
            s0 = state.progress_nm
            s1, speed, heading, stopped = self._advance(plane, state, info, s0, plane.speed, plane.heading, limit, speed_cap)
            proposals[plane.callsign] = {"s0": s0, "s1": s1, "speed": speed, "heading": heading,
                                         "stopped": stopped, "reason": reason}
        # 4. Guarantee at the new positions.
        by_callsign = {plane.callsign: (plane, state, info) for plane, state, info, _, _ in limited}
        self._guarantee(proposals, rolling, by_callsign)
        # 5. Apply.
        for plane, state, info, limit, _ in limited:
            item = proposals[plane.callsign]
            path, s0, s1, speed = info.path, item["s0"], item["s1"], item["speed"]
            stopped, reason = item["stopped"], item["reason"]
            if stopped:
                speed = 0.0
            state.progress_nm = s1
            plane.speed = speed
            plane.assigned_speed = speed
            plane.x, plane.y = path.point_at(s1)
            heading = path.heading_at(s1, perf.heading_window_m / NM_M)
            if heading is not None:
                plane.heading = _turn_towards(plane.heading, heading, perf.heading_rate_deg_s)
                plane.assigned_heading = plane.heading
            # Runway occupancy and stand events.
            route = state.route
            for runway, hold_s, far_s in info.crossings:
                if runway in state.crossings and hold_s is not None and s0 <= hold_s < s1 + 1e-12 and s1 > hold_s:
                    self.occupy(runway, plane.callsign)
                    events.append(("enter_runway", plane.callsign, runway))
                # Vacated: on passing this crossing's far-side release point (a route may cross one runway
                # twice; the second crossing's occupancy must not be released by the first one's record).
                if (far_s is not None and (hold_s is None or s0 >= hold_s - 1e-12)
                        and s0 < far_s + release <= s1 + 1e-12 and self.runway_occupancy.get(runway) == plane.callsign):
                    self.release(runway, plane.callsign)
                    if runway in state.crossings:
                        state.crossings.remove(runway)
                    events.append(("vacated", plane.callsign, runway))
            if route.purpose == "departure" and state.clearance in ("lineup", "takeoff") and s1 > info.bar_s >= s0 - 1e-12:
                runway = self.surface.runway_of_end(route.runway_end).id
                if self.runway_occupancy.get(runway) != plane.callsign:
                    self.occupy(runway, plane.callsign)
                    events.append(("enter_runway", plane.callsign, runway))
            if (info.vacate_s is not None and s1 >= info.vacate_s + release
                    and self.runway_occupancy.get(route.start_runway) == plane.callsign):
                self.release(route.start_runway, plane.callsign)
                events.append(("vacated", plane.callsign, route.start_runway))
            if (route.purpose == "departure" and state.stand and len(info.node_s) > 1 and s1 >= info.node_s[1]):
                events.append(("stand_left", plane.callsign, state.stand))
                state.stand = ""
            if stopped:
                why = "stand" if reason == "end" and route.purpose == "to_stand" else reason
                if why != state.hold_reason:
                    state.hold_reason = why
                    events.append(("stopped", plane.callsign, why))
            else:
                if state.hold_reason:
                    events.append(("moving", plane.callsign, state.hold_reason))
                    state.hold_reason = ""
                if s1 >= path.length - 1e-12:
                    events.append(("path_end", plane.callsign, route.purpose))
        self.reservations.note_waits([(p, st, i, lim) for p, st, i, lim, _ in limited])
        events += self._deadlocks(aircraft)
        return events

    # ------------------------------------------------------------------ reservations: owners, deadlocks, recovery
    def _junction_owners(self) -> dict:
        """intersection id -> the aircraft that holds it (inside it first, then the one granted it)."""
        owners = {}
        for item in self.reservations.table:
            if item.resource.startswith("J:") and item.state == "occupied":
                owners.setdefault(item.resource[2:], item.callsign)
        for item in self.reservations.table:
            if item.resource.startswith("J:") and item.state == "granted":
                owners.setdefault(item.resource[2:], item.callsign)
        return owners

    def wait_for_graph(self, aircraft) -> dict:
        """waiter -> the aircraft it is stopped for (from the stop reasons; stopped aircraft only)."""
        waits = {}
        for plane in aircraft:
            state = self.states.get(plane.callsign)
            if state is None or state.route is None or plane.speed > 0 or plane.phase in PARKED_PHASES:
                continue
            kind, _, who = state.hold_reason.partition(":")
            if kind in ("traffic", "intersection", "reservation") and who in self.states and who != plane.callsign:
                waits[plane.callsign] = who
            elif kind in ("runway_occupied", "crossing"):
                # The runway's occupant, or (waiting for a crossing clearance) whoever holds one for it.
                holder = self.runway_occupancy.get(who) or (self.cleared_crossing_holder(who, plane.callsign)
                                                            if kind == "crossing" else None)
                if holder and holder != plane.callsign and holder in self.states:
                    waits[plane.callsign] = holder
        return waits

    def crossing_way_out(self, callsign: str) -> str:
        """Before a crossing clearance: who prevents the aircraft from continuing on the far side of the
        next runway crossing ("" when the way out is available to it)."""
        upcoming = self.upcoming_crossing(callsign)
        if upcoming is None:
            return ""
        runway, _ = upcoming
        info = self.info(callsign)
        for item_runway, hold_s, _ in info.crossings:
            if item_runway == runway and hold_s is not None and hold_s >= self.states[callsign].progress_nm - 1e-9:
                return self.reservations.way_out_blocked(callsign, hold_s)
        return ""

    def _deadlocks(self, aircraft) -> list:
        """Detect circular waits; once one has lasted `deadlock_confirm_s`, try a recovery, else ask ATC."""
        events = []
        cycles = [tuple(sorted(cycle)) for cycle in find_cycles(self.wait_for_graph(aircraft))]
        seen = {}
        for cycle in cycles:
            key = "|".join(cycle)
            seen[key] = self.deadlock_watch.get(key, 0) + 1
        for first, second, _ in self.reservations.head_on:
            key = f"head-on:{first}|{second}"
            seen[key] = self.deadlock_watch.get(key, 0) + 1
        # A cycle whose waits flicker (one member's stop reason alternating between two blockers) is still the
        # same deadlock: it keeps its count through gaps of up to GAP_S seconds.
        gaps = {}
        for key, count in self.deadlock_watch.items():
            if key not in seen and not key.startswith("head-on:") and self.deadlock_gap.get(key, 0) < self.GAP_S:
                seen[key], gaps[key] = count, self.deadlock_gap.get(key, 0) + 1
        self.deadlock_watch, self.deadlock_gap = seen, gaps
        self.deadlocks = []
        self._expire_passes(cycles)
        confirm = int(self.perf.deadlock_confirm_s)
        by_callsign = {plane.callsign: plane for plane in aircraft}
        # Predicted head-on (each already on the other's way): re-route one early, while alternatives exist.
        for first, second, resources in self.reservations.head_on:
            key = f"head-on:{first}|{second}"
            if seen[key] == int(self.perf.head_on_confirm_s):
                outcome = self._recover((first, second), by_callsign)
                if outcome is not None:
                    callsign, text = outcome
                    self.recoveries.append({"cycle": (first, second), "rerouted": callsign, "text": text,
                                            "predicted": True})
                    events.append(("rerouted", callsign, text))
                    self.deadlock_watch.pop(key, None)
                else:
                    labels = sorted({self.resources.resources[r].label for r in resources})
                    events.append(("head_on", f"{first}|{second}", ", ".join(labels)))
        # Long waits for an aircraft that is itself not moving: re-route the waiter where an alternative exists.
        reroute_after = int(self.perf.starvation_reroute_s)
        for callsign, seconds in sorted(self.reservations.waiting_s.items()):
            if seconds < reroute_after or callsign in self.reservations.rerouted:
                continue
            blocker = self.reservations.refused.get(callsign, ("", ""))[1]
            if blocker not in by_callsign or by_callsign[blocker].speed > 0:
                continue
            outcome = self._recover((callsign, blocker), by_callsign, only=callsign)
            self.reservations.rerouted.append(callsign)          # one attempt per aircraft
            if outcome is not None:
                self.recoveries.append({"cycle": (callsign, blocker), "rerouted": outcome[0], "text": outcome[1],
                                        "starvation": True})
                events.append(("rerouted", outcome[0], outcome[1]))
        for cycle in cycles:
            key = "|".join(cycle)
            if seen[key] < confirm:
                continue
            resources = self._cycle_resources(cycle)
            labels = ", ".join(sorted({self.resources.resources[r].label for r in resources}))
            if seen[key] == confirm:
                # One attempt per cycle: a re-route that does not break it is not repeated (ATC is asked).
                outcome = self._recover(cycle, by_callsign)
                if outcome is not None:
                    callsign, text = outcome
                    self.recoveries.append({"cycle": cycle, "rerouted": callsign, "text": text})
                    events.append(("rerouted", callsign, text))
                    continue
                released = self._release_one(cycle, by_callsign)
                if released is not None:
                    self.recoveries.append({"cycle": cycle, "released": released[0], "text": released[1]})
                    events.append(("rerouted", released[0], released[1]))
                    continue
                events.append(("gridlock", key, labels))
            elif seen[key] == 2 * confirm and any(r["cycle"] == cycle for r in self.recoveries):
                events.append(("gridlock", key, labels))        # the recovery did not break it
            if seen[key] > confirm:
                self.deadlocks.append({"aircraft": cycle, "resources": resources, "seconds": seen[key]})
        return events

    GAP_S = 5

    def _pass_between(self, a: str, b: str) -> str:
        if b in self.passes.get(a, ()):
            return a
        if a in self.passes.get(b, ()):
            return b
        return ""

    def _release_one(self, cycle, by_callsign):
        """A circular wait of separation stops and/or refused reservations with no re-route: let one
        aircraft go first (approved 2026-11-22 under strict conditions). Conditions: no member waits for a
        runway or a crossing clearance; the two are not face to face; the chosen aircraft's forward route is
        valid; what it waits for is not physically occupied. Effect: its predicted yields to the others are
        suppressed and it wins precedence and starvation contests against them. Reservation ownership is not
        bypassed: occupied and granted resources still refuse it, and every reservation it gets is acquired
        normally. The separation guarantee still cuts back any move that would infringe, and the other
        members stay stopped where they are. If the cycle survives, ATC is asked once; the pass is not
        retried. Priority: runway traffic, then the longest wait, then callsign order. None when the
        conditions do not hold."""
        if any(not self.states[c].hold_reason.startswith(("traffic:", "reservation:", "intersection:")) for c in cycle):
            return None                                      # a runway or crossing wait: ATC decides
        members = set(cycle)
        if any({first, second} <= members for first, second, _ in self.reservations.head_on):
            return None                                      # face to face: going first only closes the gap
        # Priority: runway traffic first, then the longest wait (no starvation), then callsign order.
        waited = self.reservations.waiting_s
        go = min(cycle, key=lambda c: (not self.has_runway_priority(c), -waited.get(c, 0), c))
        state, info = self.states[go], self.info(go)
        if (state.route is None or info is None or self.route_blocks(state.route)
                or check_route(self.surface, state.route)):
            return None                                      # its forward route must be valid
        refused = self.reservations.refused.get(go)
        if refused is not None:
            # What it waits for must not be physically occupied by anyone: going first never overrides
            # occupation (nor any grant: the pass only changes precedence among the waiting aircraft).
            if any(item.resource == refused[0] and item.state == "occupied" and item.callsign != go
                   for item in self.reservations.table):
                return None
        self.passes[go] = sorted(set(self.passes.get(go, [])) | (set(cycle) - {go}))
        others = ", ".join(c for c in cycle if c != go)
        return go, f"{go} continues first to clear a ground gridlock with {others}."

    def _expire_passes(self, cycles) -> None:
        """A pass ends when either aircraft has left, or the two neither conflict nor wait for each other."""
        conflicting = {frozenset((y, o)) for y, o, _ in self.predicted_conflicts}
        waiting = {frozenset((c[i], c[(i + 1) % len(c)])) for c in cycles for i in range(len(c))}
        for go in sorted(self.passes):
            keep = [o for o in self.passes[go] if go in self.states and o in self.states
                    and (frozenset((go, o)) in conflicting or frozenset((go, o)) in waiting)]
            if keep:
                self.passes[go] = keep
            else:
                del self.passes[go]

    def _cycle_resources(self, cycle) -> list:
        members = set(cycle)
        return sorted({item.resource for item in self.reservations.table
                       if item.callsign in members and item.state in ("occupied", "granted", "waiting")})

    def _resource_edges(self, resource: str) -> set:
        res = self.resources.resources[resource]
        if res.kind == "segment":
            return set(res.edges)
        return {edge for node in res.nodes for edge in self.surface.adjacency.get(node, ())}

    def _recover(self, cycle, by_callsign, only: str = ""):
        """Re-route one member of a deadlock around everything the other members hold, forward only:
        aircraft never turn round (the layout has no pavement widths that would show where that is
        possible). Members on or cleared onto a runway, held by ATC, or without a destination to re-route
        to are not candidates. Of the candidates, the one whose new route adds the least distance is
        re-routed. None when no safe alternative exists (the aircraft stay stopped and ATC is asked)."""
        held = {}                       # what each member occupies or was granted: the re-route keeps off it
        for item in self.reservations.table:
            if item.callsign in cycle and item.state in ("occupied", "granted"):
                held.setdefault(item.callsign, set()).add(item.resource)
        candidates = []
        for callsign in cycle:
            if only and callsign != only:
                continue
            state = self.states.get(callsign)
            if (state is None or callsign not in by_callsign or state.route is None or state.atc_hold
                    or self.inside_runway_area(callsign) or state.clearance in ("lineup", "takeoff")
                    or state.route.purpose not in ("departure", "to_stand")
                    or (state.route.purpose == "to_stand" and not state.stand)):
                continue
            avoid = set()
            for other in cycle:
                if other != callsign:
                    # ... and off the stretch both routes use in opposite directions (it cannot pass there),
                    # and off the edge the other aircraft is on.
                    for resource in held.get(other, set()) | self.reservations.stretch.get((callsign, other), set()):
                        avoid |= self._resource_edges(resource)
                    avoid |= self._current_edges(other)
            if only:                     # a long wait: keep off every edge where other aircraft stand now too
                avoid |= set(self.edges_in_use(callsign))
            # Its own segments (it is on them) are where any new route starts; everything else is avoided.
            own = {item.resource for item in self.reservations.table if item.callsign == callsign
                   and item.state == "occupied" and item.resource.startswith("S:")}
            for resource in own:
                avoid -= self._resource_edges(resource)
            found = self._alternative(callsign, frozenset(avoid))
            if found is None:
                continue
            route, progress = found
            if self._same_way(callsign, route):
                continue                                 # not a different route: it would change nothing
            remaining_old = self.info(callsign).path.length - state.progress_nm
            candidates.append((route.length_nm - progress - remaining_old, callsign, route, progress))
        if not candidates:
            return None
        _, callsign, route, progress = min(candidates, key=lambda item: (round(item[0], 9), item[1]))
        state = self.states[callsign]
        stand, assigned, clearance = state.stand, state.stand_assigned, state.clearance
        self.assign(callsign, route, progress=progress, clearance=clearance)
        state = self.states[callsign]
        state.stand, state.stand_assigned = stand, assigned
        others = ", ".join(c for c in cycle if c != callsign)
        via = f" via {route.phrase}" if route.phrase else ""
        why = "around traffic" if only else "to clear a ground gridlock with"
        return callsign, f"{callsign} re-routed{via} {why} {others}."

    def _current_edges(self, callsign: str) -> set:
        """Route edges under the aircraft's body (nose to tail; 80 m covers the largest aircraft)."""
        state, info = self.states.get(callsign), self.info(callsign)
        if state is None or info is None or not state.route.edges:
            return set()
        tail = state.progress_nm - 80.0 / NM_M
        first = max(0, bisect.bisect_right(info.node_s, tail) - 1)
        last = max(0, bisect.bisect_right(info.node_s, state.progress_nm) - 1)
        return {state.route.edges[i] for i in range(first, min(last + 1, len(state.route.edges)))}

    def _same_way(self, callsign: str, route: TaxiRoute) -> bool:
        """The new route follows the aircraft's current route from where it is to the same end."""
        state, info = self.states[callsign], self.info(callsign)
        index = max(0, bisect.bisect_right(info.node_s, state.progress_nm) - 1)
        return list(route.edges) == list(state.route.edges[index:]) and route.lineup_edges == state.route.lineup_edges

    def _alternative(self, callsign: str, avoid: frozenset):
        """A forward route from the aircraft's position to its current destination that uses no edge in
        `avoid` and passes the safety check and the operational blocks: (route, progress) or None."""
        state = self.states[callsign]
        for node, heading, prefix_nodes, prefix_edges, progress in self.reroute_start(callsign, allow_turnaround=False):
            if set(prefix_edges) & avoid:
                continue
            if state.route.purpose == "departure":
                route = self.router.departure_from(node, heading, state.route.runway_end, avoid=avoid)
            else:
                route = self.router.stands_from(node, heading, [state.stand], avoid=avoid).get(state.stand)
            if route is None:
                continue
            joined = self.router.join(prefix_nodes, prefix_edges, route)
            if check_route(self.surface, joined) or self.route_blocks(joined) or set(joined.edges) & avoid:
                continue
            return joined, progress
        return None

    # ------------------------------------------------------------------ persistence
    def to_dict(self, order: list[str]) -> dict:
        return {"aircraft": {callsign: self.states[callsign].to_dict() for callsign in order if callsign in self.states},
                "runway_occupancy": dict(sorted(self.runway_occupancy.items())),
                "reservations": self.reservations.to_dict(),
                "deadlock_watch": dict(sorted(self.deadlock_watch.items())),
                "passes": {go: list(others) for go, others in sorted(self.passes.items())},
                "deadlock_gap": dict(sorted(self.deadlock_gap.items()))}

    def parse(self, raw) -> tuple[dict, dict]:
        """Validate a saved surface block against this layout without changing anything."""
        if not isinstance(raw, dict) or not isinstance(raw.get("aircraft"), dict) or len(raw["aircraft"]) > 5000:
            raise ValueError("Invalid saved airport surface state.")
        occupancy = raw.get("runway_occupancy")
        if not isinstance(occupancy, dict) or any(
                runway not in self.surface.runways or not isinstance(callsign, str) or not callsign
                for runway, callsign in occupancy.items()):
            raise ValueError("Saved runway occupancy refers to a runway that is not in this airport layout.")
        states = {}
        for callsign, item in raw["aircraft"].items():
            if not isinstance(callsign, str) or not isinstance(item, dict):
                raise ValueError("Invalid saved ground state.")
            state = GroundState()
            route = item.get("route")
            if route is not None:
                if not isinstance(route, dict) or route.get("purpose") not in ("departure", "to_stand", "vacate"):
                    raise ValueError(f"{callsign}: invalid saved taxi route.")
                nodes, edges = route.get("nodes"), route.get("edges")
                if (not isinstance(nodes, list) or not isinstance(edges, list) or not nodes
                        or len(edges) != len(nodes) - 1 or len(nodes) > 20000
                        or any(not isinstance(n, str) or n not in self.surface.nodes for n in nodes)
                        or any(not isinstance(e, str) or e not in self.surface.edges for e in edges)):
                    raise ValueError(f"{callsign}: saved taxi route refers to nodes or edges that are not in this layout.")
                for i, edge_id in enumerate(edges):
                    edge = self.surface.edges[edge_id]
                    if {edge.a, edge.b} != {nodes[i], nodes[i + 1]}:
                        raise ValueError(f"{callsign}: saved taxi route is not connected.")
                for key in ("runway_end", "entry_node", "stand", "start_runway", "landing_end"):
                    if not isinstance(route.get(key, ""), str):
                        raise ValueError(f"{callsign}: invalid saved taxi route.")
                if route.get("stand") and route["stand"] not in self.surface.stands:
                    raise ValueError(f"{callsign}: saved route goes to a stand that is not in this layout.")
                if route.get("purpose") == "departure":
                    if (route.get("runway_end") not in self.surface.runway_ends()
                            or route.get("entry_node") not in self.surface.nodes):
                        raise ValueError(f"{callsign}: saved departure route has no valid runway entry.")
                if route.get("start_runway") and route["start_runway"] not in self.surface.runways:
                    raise ValueError(f"{callsign}: saved route starts on an unknown runway.")
                lineup = route.get("lineup_edges", [])
                if not isinstance(lineup, list) or any(e not in self.surface.edges for e in lineup):
                    raise ValueError(f"{callsign}: saved line-up refers to edges that are not in this layout.")
                try:
                    state.route = TaxiRoute.from_dict(self.surface, route)
                except (KeyError, ValueError) as error:
                    raise ValueError(f"{callsign}: {error}") from error
                problems = check_route(self.surface, state.route)
                if problems:
                    raise ValueError(f"{callsign}: saved taxi route fails the safety check ({problems[0]}).")
            progress = item.get("progress_nm")
            if type(progress) not in (int, float) or not math.isfinite(progress) or progress < 0:
                raise ValueError(f"{callsign}: invalid taxi progress.")
            state.progress_nm = float(progress)
            state.clearance = item.get("clearance")
            if state.clearance not in CLEARANCES:
                raise ValueError(f"{callsign}: invalid taxi clearance.")
            crossings = item.get("crossings")
            if not isinstance(crossings, list) or any(r not in self.surface.runways for r in crossings):
                raise ValueError(f"{callsign}: invalid runway crossing clearance.")
            state.crossings = list(crossings)
            state.stand = item.get("stand")
            if not isinstance(state.stand, str) or (state.stand and state.stand not in self.surface.stands):
                raise ValueError(f"{callsign}: saved stand is not in this layout.")
            for key in ("stand_assigned", "atc_hold"):
                if type(item.get(key)) is not bool:
                    raise ValueError(f"{callsign}: invalid ground state.")
            state.stand_assigned, state.atc_hold = item["stand_assigned"], item["atc_hold"]
            hold_at = item.get("atc_hold_nm")
            if type(hold_at) not in (int, float) or not math.isfinite(hold_at) or hold_at < 0:
                raise ValueError(f"{callsign}: invalid hold position.")
            state.atc_hold_nm = float(hold_at)
            state.rollout_end = item.get("rollout_end")
            if not isinstance(state.rollout_end, str) or (state.rollout_end and (
                    state.rollout_end not in self.surface.runway_ends() or state.route is None
                    or self.surface.runway_of_end(state.rollout_end).id != state.route.start_runway)):
                raise ValueError(f"{callsign}: invalid landing rollout state.")
            state.hold_reason = item.get("hold_reason")
            if not isinstance(state.hold_reason, str) or len(state.hold_reason) > 80:
                raise ValueError(f"{callsign}: invalid hold state.")
            if state.route is not None:
                length = self._build(state.route, state.rollout_end).path.length
                if state.progress_nm > length + 1e-6:
                    raise ValueError(f"{callsign}: taxi progress lies beyond the end of its route.")
            elif state.progress_nm != 0:
                raise ValueError(f"{callsign}: taxi progress without a route.")
            states[callsign] = state
        stands = [state.stand for state in states.values() if state.stand]
        if len(stands) != len(set(stands)):
            raise ValueError("Two aircraft hold the same stand.")
        # Saves written before taxiway reservations existed carry neither block: reservations then start
        # from where the aircraft physically are.
        granted, waiting, rerouted = self.reservations.parse(raw.get("reservations"))
        watch = raw.get("deadlock_watch", {})
        if not isinstance(watch, dict) or any(not isinstance(k, str) or type(v) is not int or not 0 <= v <= 10**7
                                              for k, v in watch.items()):
            raise ValueError("Invalid saved gridlock watch.")
        passes = raw.get("passes", {})
        if not isinstance(passes, dict) or any(not isinstance(k, str) or not isinstance(v, list)
                                               or any(not isinstance(c, str) for c in v) for k, v in passes.items()):
            raise ValueError("Invalid saved gridlock recovery.")
        gap = raw.get("deadlock_gap", {})
        if not isinstance(gap, dict) or any(not isinstance(k, str) or type(v) is not int or not 0 <= v <= 60
                                            for k, v in gap.items()):
            raise ValueError("Invalid saved gridlock watch.")
        return states, dict(occupancy), {"granted": granted, "waiting": waiting, "rerouted": rerouted, "watch": dict(watch),
                                         "passes": {k: list(v) for k, v in passes.items()}, "gap": dict(gap)}

    def restore(self, states: dict, occupancy: dict, extra: dict | None = None) -> None:
        self.states = dict(states)
        self.runway_occupancy = dict(occupancy)
        self._paths = {}
        extra = extra or {"granted": {}, "waiting": {}, "rerouted": [], "watch": {}, "passes": {}, "gap": {}}
        self.reservations.restore(extra["granted"], extra["waiting"], extra["rerouted"])
        self.deadlock_watch = dict(extra["watch"])
        self.passes = {k: list(v) for k, v in extra.get("passes", {}).items()}
        self.deadlock_gap = dict(extra.get("gap", {}))
        self.deadlocks = []
