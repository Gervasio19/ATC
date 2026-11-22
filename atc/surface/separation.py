"""Aircraft ground separation: safety envelopes and the pair rule (Qt-free).

Distance semantics. An aircraft's *reference point* is its simulation position (`plane.x`, `plane.y`;
`GroundState.progress_nm` on its `GroundPath`): the point on the taxi route centreline that the movement
model advances, stops 10 m before a holding bar and places on a stand node, and that the radar draws.
The 60 m baseline is measured between reference points. Two quantities are kept apart:

* reference distance - straight-line distance between the two reference points;
* clearance          - the physical gap between the two aircraft footprints.

The footprint (physical envelope) is the aircraft's bounding rectangle, length x wingspan, anchored with
its front edge at the reference point. Its axis runs from the route point one aircraft length behind the
reference point to the reference point, so in a turn the body is rotated relative to the taxiway
direction (swept path through the turn, approximated by the chord). Within that length and wingspan the
rectangle contains the planform (wings, fuselage, tail); anything ahead of the reference point is not in
it (no nose-to-reference offsets are in the data) and is covered only by the buffer.

Pair rule, at every instant: separation is infringed when

    reference distance < baseline (60 m)                                  [baseline]
    or  centre distance < extent(A towards B) + extent(B towards A) + buffer   [physical, additional]

The extent of a rectangle towards a direction u is its support half-width along u
(half_length * |u . axis| + half_span * |u . normal|). The second condition says the projections of the
two rectangles on the line between their centres are less than `buffer` apart; when it holds, the true
gap is at least `buffer` (a projection gap on any axis is a lower bound of the distance between convex
shapes). It is exact in trail and side by side and conservative for diagonal geometry. Together the two
conditions are required separation = max(60 m, geometry-derived requirement): the larger requirement
always applies. `margin_m` is the smaller of the two slacks (negative: infringed).

Dimensions come from the aircraft profile (`length_m`, `wingspan_m`). When a profile has no usable
dimension, the largest value of that dimension in the bundled aircraft dataset is used and the footprint
records it; missing data is never treated as zero.

These are simulation safety rules, not a regulatory standard.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

NM_M = 1852.0


@dataclass(frozen=True)
class Footprint:
    length_m: float
    wingspan_m: float
    source: str                      # "profile" or "fallback:<fields>"

    @property
    def half_length(self) -> float:
        return self.length_m / 2.0

    @property
    def half_span(self) -> float:
        return self.wingspan_m / 2.0

    @property
    def reach_m(self) -> float:
        """Distance from the reference point to the farthest point of the footprint."""
        return math.hypot(self.length_m, self.half_span)


@dataclass(frozen=True)
class Pose:
    """Reference point (x, y: the aircraft's simulation position) and body axis heading, world NM / degrees."""
    x: float
    y: float
    axis: float

    def centre_m(self, fp: Footprint) -> tuple[float, float]:
        h = math.radians(self.axis)
        return self.x * NM_M - math.sin(h) * fp.half_length, self.y * NM_M - math.cos(h) * fp.half_length


def pose_from(reference: tuple, tail: tuple, fallback_heading: float) -> Pose:
    """Pose from the reference point and the route point one aircraft length behind it."""
    dx, dy = reference[0] - tail[0], reference[1] - tail[1]
    if math.hypot(dx, dy) * NM_M < 1.0:
        return Pose(reference[0], reference[1], fallback_heading % 360.0)
    return Pose(reference[0], reference[1], math.degrees(math.atan2(dx, dy)) % 360.0)


@dataclass(frozen=True)
class SeparationRules:
    baseline_m: float                # minimum reference-point distance, whatever the aircraft
    clearance_buffer_m: float        # minimum physical gap between footprints
    horizon_s: int                   # detailed prediction horizon (movement model)
    sample_s: float                  # time step of the conflict check along predicted trajectories
    fallback: Footprint              # dimensions used where a profile has none
    extended_s: float = 120.0        # coarse continuation of the prediction (route at area speed)
    extended_step_s: float = 2.0     # its time step

    BASELINE_M = 60.0                # agreed baseline: may be raised in the profile, never lowered

    @classmethod
    def from_profile(cls, raw: dict, fallback: Footprint) -> "SeparationRules":
        values = {"separation_m": raw.get("separation_m"), "clearance_buffer_m": raw.get("clearance_buffer_m"),
                  "prediction_horizon_s": raw.get("prediction_horizon_s"),
                  "prediction_sample_s": raw.get("prediction_sample_s"),
                  "prediction_extended_s": raw.get("prediction_extended_s"),
                  "prediction_extended_step_s": raw.get("prediction_extended_step_s")}
        for name, value in values.items():
            if type(value) not in (int, float) or not value > 0:
                raise ValueError(f"surface_movement.{name} must be a positive number.")
        if values["separation_m"] < cls.BASELINE_M:
            raise ValueError("surface_movement.separation_m must not be below the 60 m baseline.")
        if values["prediction_sample_s"] > 1.0 or int(values["prediction_horizon_s"]) != values["prediction_horizon_s"]:
            raise ValueError("surface_movement.prediction_sample_s must be at most 1 s and the horizon whole seconds.")
        if values["prediction_extended_s"] < values["prediction_horizon_s"]:
            raise ValueError("surface_movement.prediction_extended_s must not be shorter than the horizon.")
        return cls(float(values["separation_m"]), float(values["clearance_buffer_m"]),
                   int(values["prediction_horizon_s"]), float(values["prediction_sample_s"]), fallback,
                   float(values["prediction_extended_s"]), float(values["prediction_extended_step_s"]))

    def footprint(self, variant: dict | None) -> Footprint:
        """Footprint from an aircraft profile row; missing or invalid dimensions use the fallback."""
        variant = variant or {}
        missing, values = [], {}
        for name, default in (("length_m", self.fallback.length_m), ("wingspan_m", self.fallback.wingspan_m)):
            value = variant.get(name)
            if type(value) in (int, float) and math.isfinite(value) and value > 0:
                values[name] = float(value)
            else:
                values[name] = default
                missing.append(name)
        return Footprint(values["length_m"], values["wingspan_m"],
                         "profile" if not missing else "fallback:" + ",".join(missing))

    # ------------------------------------------------------------------ pair geometry
    def reach_nm(self, fa: Footprint, fb: Footprint) -> float:
        """Reference distance beyond which the pair cannot infringe in any geometry (spatial culling)."""
        return max(self.baseline_m, fa.reach_m + fb.reach_m + self.clearance_buffer_m) / NM_M

    def margin_m(self, a: Pose, fa: Footprint, b: Pose, fb: Footprint) -> float:
        """Smaller slack of the two conditions, in metres (negative: separation infringed)."""
        return self.margin_prepared(prepare(a, fa), prepare(b, fb))

    def margin_prepared(self, a: tuple, b: tuple) -> float:
        """margin_m on poses already passed through `prepare` (the same arithmetic, without repeating the
        trigonometry for every comparison)."""
        reference = math.hypot(b[0] - a[0], b[1] - a[1]) - self.baseline_m
        dx, dy = b[2] - a[2], b[3] - a[3]
        d = math.hypot(dx, dy)
        if d < 1e-9:
            return min(reference, -(a[6] + b[6] + self.clearance_buffer_m))
        ux, uy = dx / d, dy / d
        extent_a = a[6] * abs(ux * a[4] + uy * a[5]) + a[7] * abs(ux * a[5] - uy * a[4])
        extent_b = b[6] * abs(ux * b[4] + uy * b[5]) + b[7] * abs(ux * b[5] - uy * b[4])
        return min(reference, d - (extent_a + extent_b + self.clearance_buffer_m))

    def geometry_slack_m(self, a: Pose, fa: Footprint, b: Pose, fb: Footprint) -> float:
        (ax, ay), (bx, by) = a.centre_m(fa), b.centre_m(fb)
        d = math.hypot(bx - ax, by - ay)
        if d < 1e-9:
            return -(fa.half_length + fb.half_length + self.clearance_buffer_m)
        ux, uy = (bx - ax) / d, (by - ay) / d
        return d - (_extent(fa, a.axis, ux, uy) + _extent(fb, b.axis, ux, uy) + self.clearance_buffer_m)

    def required_m(self, a: Pose, fa: Footprint, b: Pose, fb: Footprint) -> float:
        """Required reference distance for the pair as it is placed now: the baseline, or more when the
        footprints need it (reference distance + geometry shortfall)."""
        reference = math.hypot(b.x - a.x, b.y - a.y) * NM_M
        return max(self.baseline_m, reference - self.geometry_slack_m(a, fa, b, fb))

    def clearance_m(self, a: Pose, fa: Footprint, b: Pose, fb: Footprint) -> float:
        """Exact physical gap between the two footprint rectangles (0 when they overlap), in metres."""
        pa, pb = _corners(a, fa), _corners(b, fb)
        if _overlap(pa, pb):
            return 0.0
        best = math.inf
        for poly, other in ((pa, pb), (pb, pa)):
            for p in poly:
                for q, r in zip(other, other[1:] + other[:1]):
                    best = min(best, _point_segment(p, q, r))
        return best


def fallback_footprint(variants) -> Footprint:
    """The conservative fallback: the largest length and the largest wingspan in the dataset."""
    variants = list(variants)
    lengths = [v["length_m"] for v in variants if type(v.get("length_m")) in (int, float) and v["length_m"] > 0]
    spans = [v["wingspan_m"] for v in variants if type(v.get("wingspan_m")) in (int, float) and v["wingspan_m"] > 0]
    if not lengths or not spans:
        raise ValueError("The aircraft dataset has no dimensions to derive a conservative fallback from.")
    return Footprint(float(max(lengths)), float(max(spans)), "fallback:dataset_maximum")


def prepare(pose: Pose, fp: Footprint) -> tuple:
    """(reference x m, reference y m, centre x m, centre y m, axis sin, axis cos, half length, half span)."""
    h = math.radians(pose.axis)
    fx, fy = math.sin(h), math.cos(h)
    xm, ym = pose.x * NM_M, pose.y * NM_M
    hl = fp.length_m / 2.0
    return (xm, ym, xm - fx * hl, ym - fy * hl, fx, fy, hl, fp.wingspan_m / 2.0)


def _extent(fp: Footprint, axis_deg: float, ux: float, uy: float) -> float:
    h = math.radians(axis_deg)
    fx, fy = math.sin(h), math.cos(h)
    return fp.half_length * abs(ux * fx + uy * fy) + fp.half_span * abs(ux * fy - uy * fx)


def _corners(pose: Pose, fp: Footprint) -> list:
    cx, cy = pose.centre_m(fp)
    h = math.radians(pose.axis)
    fx, fy = math.sin(h), math.cos(h)
    rx, ry = fy, -fx
    hl, hs = fp.half_length, fp.half_span
    return [(cx + fx * hl + rx * hs, cy + fy * hl + ry * hs), (cx + fx * hl - rx * hs, cy + fy * hl - ry * hs),
            (cx - fx * hl - rx * hs, cy - fy * hl - ry * hs), (cx - fx * hl + rx * hs, cy - fy * hl + ry * hs)]


def _overlap(pa: list, pb: list) -> bool:
    for poly in (pa, pb):
        for p, q in zip(poly, poly[1:] + poly[:1]):
            nx, ny = q[1] - p[1], p[0] - q[0]
            a = [nx * x + ny * y for x, y in pa]
            b = [nx * x + ny * y for x, y in pb]
            if max(a) < min(b) or max(b) < min(a):
                return False
    return True


def _point_segment(p, q, r) -> float:
    dx, dy = r[0] - q[0], r[1] - q[1]
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((p[0] - q[0]) * dx + (p[1] - q[1]) * dy) / length))
    return math.hypot(p[0] - (q[0] + t * dx), p[1] - (q[1] + t * dy))
