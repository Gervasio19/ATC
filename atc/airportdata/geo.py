"""Planar geometry for airport-scale work.

Positions are projected to a local east/north metre plane around the airport reference point
(equirectangular; distortion is far below a metre across an aerodrome). Everything that needs
distances, angles or intersections works in this plane; stored data stays in WGS84 lat/lon.
"""
from __future__ import annotations

import math
from collections import defaultdict

EARTH_RADIUS_M = 6371008.8
M_PER_FT = 0.3048


class LocalPlane:
    def __init__(self, latitude: float, longitude: float) -> None:
        self.lat0, self.lon0 = latitude, longitude
        self.ky = math.pi * EARTH_RADIUS_M / 180.0
        self.kx = self.ky * math.cos(math.radians(latitude))

    def to_xy(self, latitude: float, longitude: float) -> tuple[float, float]:
        return (longitude - self.lon0) * self.kx, (latitude - self.lat0) * self.ky

    def to_latlon(self, x: float, y: float) -> tuple[float, float]:
        return self.lat0 + y / self.ky, self.lon0 + x / self.kx


def dist(a, b) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def bearing(a, b) -> float:
    """Degrees clockwise from north (grid north of the local plane, i.e. true north)."""
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0


def angle_diff(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def polyline_length(points) -> float:
    return sum(dist(points[i], points[i + 1]) for i in range(len(points) - 1))


def segment_intersection(p1, p2, q1, q2, eps: float = 1e-9):
    """Proper or touching intersection of two segments: (point, t along p, u along q) or None."""
    rx, ry = p2[0] - p1[0], p2[1] - p1[1]
    sx, sy = q2[0] - q1[0], q2[1] - q1[1]
    denom = rx * sy - ry * sx
    if abs(denom) < eps:
        return None                       # parallel or collinear: not a crossing
    qpx, qpy = q1[0] - p1[0], q1[1] - p1[1]
    t = (qpx * sy - qpy * sx) / denom
    u = (qpx * ry - qpy * rx) / denom
    if -eps <= t <= 1 + eps and -eps <= u <= 1 + eps:
        return (p1[0] + t * rx, p1[1] + t * ry), t, u
    return None


def project_on_segment(p, a, b):
    """Closest point on segment ab to p: (point, t in [0,1], distance)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2))
    point = (a[0] + t * dx, a[1] + t * dy)
    return point, t, dist(p, point)


def project_on_polyline(p, points):
    """Closest point on a polyline: (point, segment index, t, distance, distance along from start)."""
    best = None
    along = 0.0
    for index in range(len(points) - 1):
        point, t, d = project_on_segment(p, points[index], points[index + 1])
        seg = dist(points[index], points[index + 1])
        if best is None or d < best[3]:
            best = (point, index, t, d, along + t * seg)
        along += seg
    return best


def signed_offset(p, a, b) -> float:
    """Perpendicular offset of p from the infinite line a→b; positive to the right of travel."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy) or 1.0
    return ((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / length


def point_in_polygon(p, polygon) -> bool:
    inside = False
    x, y = p
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1:
            inside = not inside
    return inside


class SegmentGrid:
    """Uniform grid index over segments for near-linear intersection and proximity searches."""

    def __init__(self, cell: float = 60.0) -> None:
        self.cell = cell
        self.cells: dict[tuple[int, int], list] = defaultdict(list)
        self.items: list = []

    def _keys(self, a, b, pad: float = 0.0):
        c = self.cell
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        for i in range(int(math.floor((x0 - pad) / c)), int(math.floor((x1 + pad) / c)) + 1):
            for j in range(int(math.floor((y0 - pad) / c)), int(math.floor((y1 + pad) / c)) + 1):
                yield i, j

    def add(self, a, b, payload) -> None:
        index = len(self.items)
        self.items.append((a, b, payload))
        for key in self._keys(a, b):
            self.cells[key].append(index)

    def near_segment(self, a, b, pad: float = 0.0):
        seen = set()
        for key in self._keys(a, b, pad):
            for index in self.cells.get(key, ()):
                if index not in seen:
                    seen.add(index)
                    yield self.items[index]

    def near_point(self, p, radius: float):
        return self.near_segment(p, p, radius)
