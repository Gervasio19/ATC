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
  * 60 m: an aircraft stops before coming closer than `separation_m` to another taxiing aircraft that
    lies on its path ahead (in trail or head-on). Parked aircraft at stands are not traffic.
  * Intersections: one aircraft per taxiway junction. A junction zone is held by the aircraft inside
    it, otherwise by the nearest aircraft within `intersection_claim_m`; everybody else stops before
    the zone. Holders are recomputed from positions every step, in aircraft order, so the result is
    deterministic and needs no saved state.

Runway occupancy is event-driven: a runway is occupied when an aircraft passes the holding bar onto it
(crossing or line-up) or touches down, and released only when the aircraft has passed the vacating
holding point by `vacate_release_m`, or (departures) by the session once airborne.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

from atc.surface.routing import TaxiRoute, TaxiRouter
from atc.surface.safety import check_route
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

    def area_changes(self) -> list[tuple[float, str]]:
        """(distance, kind) wherever the movement area changes along the path."""
        changes = []
        for i, kind in enumerate(self.kinds):
            if i == 0 or kind != self.kinds[i - 1]:
                changes.append((self.cum[i], kind))
        return changes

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


# ---------------------------------------------------------------------------------------------- controller
class GroundControl:
    """Moves surface aircraft along their routes and keeps runway, stand and junction state."""

    def __init__(self, surface: AirportSurface, router: TaxiRouter, perf: TaxiPerformance) -> None:
        self.surface, self.router, self.perf = surface, router, perf
        self.states: dict[str, GroundState] = {}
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
        state = self.states.setdefault(callsign, GroundState())
        state.route, state.progress_nm, state.rollout_end = route, progress, rollout_end
        state.clearance, state.crossings, state.hold_reason, state.atc_hold = clearance, [], "", False
        self._paths.pop(callsign, None)

    def reroute_start(self, callsign: str, *, allow_turnaround: bool) -> list[tuple]:
        """Where a new route may begin: [(start node, heading there, prefix nodes, prefix edges, progress)].

        Forward first: the next node ahead on the current edge. With `allow_turnaround` (aircraft
        stopped), also turning round on the current edge to the node behind; aircraft pivot on the
        taxiway, which is a simplification of how a stopped aircraft turns round.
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
        if allow_turnaround:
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
        self.states.pop(callsign, None)
        self._paths.pop(callsign, None)

    # ------------------------------------------------------------------ the step
    def limit(self, plane, state: GroundState, info: PathInfo) -> tuple[float, str]:
        """Clearance limit (distance along the path) and its reason, before safety stops."""
        perf, s = self.perf, state.progress_nm
        stop = perf.hold_stop_m / NM_M
        limit, reason = info.path.length, "end"
        route = state.route

        def tighten(value, why):
            nonlocal limit, reason
            if value < limit:
                limit, reason = value, why

        if route.purpose == "departure":
            runway = self.surface.runway_of_end(route.runway_end).id
            if state.clearance not in ("lineup", "takeoff"):
                tighten(info.bar_s - stop, "holding_point")
            elif s < info.bar_s and self.runway_occupancy.get(runway) not in (None, plane.callsign):
                tighten(info.bar_s - stop, f"runway_occupied:{runway}")
        if info.vacate_s is not None and not state.stand_assigned:
            # Never onto the stand itself before ATC has assigned it.
            tighten(min(info.vacate_s + perf.vacate_stop_m / NM_M, info.path.length - 1e-7), "awaiting_taxi")
        for runway, hold_s, _ in info.crossings:
            if hold_s is None or s > hold_s + 1e-9:
                continue
            if runway not in state.crossings:
                tighten(hold_s - stop, f"crossing:{runway}")
            elif self.runway_occupancy.get(runway) not in (None, plane.callsign):
                tighten(hold_s - stop, f"runway_occupied:{runway}")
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

    def _junction_holders(self, movers) -> dict:
        """node -> callsign: aircraft inside a junction zone first, then the nearest claimant."""
        zone, claim = self.perf.intersection_zone_m / NM_M, self.perf.intersection_claim_m / NM_M
        inside, approaching = {}, {}
        for plane, state, info, limit in movers:
            s = state.progress_nm
            for first, last, node in info.junctions:
                started = s > ZONE_EPS_NM          # an aircraft still at its start point is a claimant
                if started and first + ZONE_EPS_NM < s < last - ZONE_EPS_NM:
                    inside.setdefault(node, plane.callsign)
                elif s < last and first - s <= claim - zone and first <= limit and (not started or s <= first + ZONE_EPS_NM):
                    distance = max(0.0, first - s)          # only zones it is cleared to reach
                    best = approaching.get(node)
                    if best is None or distance < best[0] - 1e-12:
                        approaching[node] = (distance, plane.callsign)
        holders = dict(inside)
        for node, (_, callsign) in approaching.items():
            holders.setdefault(node, callsign)
        return holders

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
        for runway, hold_s, far_s in info.crossings:
            if hold_s is None or far_s is None or s > hold_s - stop + ZONE_EPS_NM or hold_s - stop > limit:
                continue
            if hold_s - stop - s > perf.lookahead_m / NM_M:
                break
            why = blocked(hold_s, far_s + release + separation)
            if why and hold_s - stop < limit:
                limit, reason = max(s, hold_s - stop), why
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
        holders = self._junction_holders([(p, st, i, lim[0]) for p, st, i, lim in movers])
        obstacles = self._obstacles(aircraft)
        release = perf.vacate_release_m / NM_M
        for plane, state, info, (limit, reason) in movers:
            path, s0 = info.path, state.progress_nm
            safe_limit, safe_reason = self._safety_limit(plane, state, info, obstacles, holders, limit, reason)
            if plane.phase == "ROLLOUT" and s0 < info.prefix:
                safe_limit, safe_reason = (limit, reason) if safe_limit < info.prefix else (safe_limit, safe_reason)
            if safe_limit < limit:
                limit, reason = safe_limit, safe_reason
            # Speed: base speed of the area, curvature ahead, braking to the limit.
            kind = path.kind_at(s0)
            if plane.phase == "ROLLOUT" and kind == "runway":
                cap = max(plane.speed - perf.rollout_decel_kt_s, perf.speed_kt["runway_exit"])
                brake = max(perf.brake_kt_s, perf.rollout_decel_kt_s)
            else:
                cap = speed_cap(plane, kind)
                brake = perf.brake_kt_s
            if limit - s0 <= 1e-9 and not (state.clearance == "takeoff" and limit >= path.length - 1e-9):
                allowed = 0.0
            else:
                allowed = cap
                ahead = s0 + perf.lookahead_m / NM_M
                for s_c, v_c in path.turn_limits(perf):
                    if s_c < s0 - 1e-9:
                        continue
                    if s_c > ahead:
                        break
                    d = (s_c - s0) * NM_M
                    allowed = min(allowed, math.sqrt((v_c * KT_MS) ** 2 + 2 * perf.planning_decel_ms2 * d) / KT_MS)
                for s_c, area in path.area_changes():      # slow down before entering a slower area
                    if s_c <= s0 or area == "runway":
                        continue
                    if s_c > ahead:
                        break
                    v_c = speed_cap(plane, area)
                    d = (s_c - s0) * NM_M
                    allowed = min(allowed, math.sqrt((v_c * KT_MS) ** 2 + 2 * perf.planning_decel_ms2 * d) / KT_MS)
                rolling_takeoff = state.clearance == "takeoff" and limit >= path.length - 1e-9
                if not rolling_takeoff:
                    d = max(0.0, (limit - s0) * NM_M)
                    allowed = min(allowed, math.sqrt(2 * perf.planning_decel_ms2 * d) / KT_MS)
            target_heading = path.heading_at(s0, perf.heading_window_m / NM_M)
            if target_heading is not None and _deflection(plane.heading, target_heading) > 60:
                allowed = min(allowed, perf.pivot_speed_kt)
            if allowed >= plane.speed:
                speed = min(allowed, plane.speed + perf.accel_kt_s)
            else:
                speed = max(allowed, plane.speed - brake, 0.0)
            # Never past the limit: if braking alone would overrun it, the aircraft stops at the limit.
            s1 = min(s0 + speed / 3600.0, limit)
            stopped = s1 >= limit - 1e-12 and not (state.clearance == "takeoff" and limit >= path.length - 1e-9)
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
                if far_s is not None and s1 >= far_s + release and self.runway_occupancy.get(runway) == plane.callsign:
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
        return events

    # ------------------------------------------------------------------ persistence
    def to_dict(self, order: list[str]) -> dict:
        return {"aircraft": {callsign: self.states[callsign].to_dict() for callsign in order if callsign in self.states},
                "runway_occupancy": dict(sorted(self.runway_occupancy.items()))}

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
        return states, dict(occupancy)

    def restore(self, states: dict, occupancy: dict) -> None:
        self.states = dict(states)
        self.runway_occupancy = dict(occupancy)
        self._paths = {}
