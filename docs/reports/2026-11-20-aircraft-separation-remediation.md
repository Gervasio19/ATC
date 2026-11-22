# Aircraft ground separation remediation — 2026-11-22 (baseline `f180175`)

Workstream 2 of 4. Replaces the 60 m "traffic on my path" stop with a predictive separation system:

* the 60 m baseline between aircraft reference points;
* aircraft-specific footprints, oriented along the route;
* predicted movement along the actual route geometry;
* fixed yielding rules;
* a per-second guarantee pass.

The 60 m baseline is unchanged and can only be raised.

## 1. Original root cause

`GroundControl._safety_limit` (increment 3) checked, each second:

* points every 5 m along the aircraft's **own** path ahead (up to 300 m), against the **current**
  position of every other surface aircraft;
* only aircraft lying within **20 m** (`on_path_m`) of that path were considered at all;
* a stop was made where the distance would fall below 60 m and was decreasing.

What this missed:

| Gap | Effect |
| --- | --- |
| The 20 m filter | Aircraft on parallel taxiways or taxilanes (typically 40–60 m apart) were never traffic. They passed side by side at 40–50 m. |
| No prediction of the other aircraft | Two aircraft converging from separate branches were not on each other's path until the merge. The intersection rule only covered junction nodes (zone ±60 m), so on shallow merges they came under 60 m before reaching the zone. |
| No dimensions | 60 m centre to centre is not physical clearance. Two widebodies 63 m apart abreast overlap wingtips. |
| Runway traffic | A take-off or landing roll was never traffic for the 60 m rule, and holding positions were trusted as placed. |

Reproduced with `tools/measure_tower.py` (the increment-3 controller: 30 minutes, high density, Arcade,
seed 7, every request granted at once). The baseline was re-measured at `f180175` in a temporary worktree
with the same tool and envelope definition:

| | VVTS | RJTT | YSSY | EDDF |
| --- | --- | --- | --- | --- |
| Increment-3 report (centre distance) | 47 m | 39 m | 44 m | 45 m |
| Re-measured at `f180175` | 47.1 m | 58.0 m (worst margin) | 43.8 m | 44.7 m (take-off roll past an aircraft holding 37 m from the centreline) |

With footprints, the baseline was worse than the centre distance suggested. Bounding rectangles
overlapped (clearance 0 m) at RJTT, VIDP, YSSY, FAOR and SBGR, and WSSS reached 0.8 m.

## 2. Reference-point audit (2026-11-22 clarification)

The approved rule is a 60 m baseline between **aircraft reference points**, plus an aircraft-specific
physical envelope, with the larger requirement applying. An earlier version of this report called the
baseline "nose to nose". The implementation was audited:

* The 60 m term is computed between `Pose.x, Pose.y` of the two aircraft
  (`SeparationRules.margin_prepared`, elements 0 and 1 of a prepared pose).
* `GroundControl.pose_of(plane)` takes them from `path.point_at(progress)`. The movement step writes
  exactly that point to `plane.x, plane.y`. The aircraft reference point is the same point increment 3
  measured its 60 m between, and the same point the radar draws.
* Verified on a live session: in 3,998 aircraft-samples (RJTT, 600 s, high density) the baseline point
  differed from `plane.x, plane.y` by exactly 0. A new test asserts this every second and asserts that
  the computed margin is never looser than (reference distance − 60 m).

**Result:** the 60 m reference-point interpretation was not changed. Only the wording was wrong, and it is
corrected below. "Nose" was the name given to where the physical footprint is anchored relative to the
reference point. That anchoring affects only the additional physical check, never the 60 m baseline.

## 3. The separation formula

For two aircraft A and B, at every evaluated instant (now, every predicted sample, every candidate
waiting position, and the positions after each second's move):

    R_A, R_B   = aircraft reference points (simulation position on the taxi route centreline)
    d_ref      = |R_A − R_B|

    baseline condition:   d_ref ≥ 60 m

    physical envelope of an aircraft (length L, wingspan W, from its profile):
        axis      = unit vector from the route point L behind R to R
                    (for an aircraft without a route, a take-off roll: its heading)
        normal    = axis rotated 90°
        rectangle = L long, W wide; front edge through R, centred laterally on the axis,
                    extending L back along the axis
        C         = R − (L/2) · axis                        (rectangle centre)
        extent(u) = (L/2) · |u · axis| + (W/2) · |u · normal|   (support half-width along u)

    physical condition:   |C_A − C_B| − extent_A(u) − extent_B(u) ≥ 15 m,
                          u = (C_B − C_A) / |C_B − C_A|

    margin   = min(d_ref − 60 m,  |C_A − C_B| − extent_A(u) − extent_B(u) − 15 m)
    infringed  ⇔  margin < 0     (for a pair already too close: ⇔ margin falls below its current value)

    required reference distance (reporting) = max(60 m, d_ref − physical slack)

* The two conditions are independent and both must hold. The 15 m physical clearance is an additional
  constraint: a pair of very small aircraft 59 m apart infringes on the baseline alone, and two A380s
  80 m apart abreast infringe on the physical condition alone (both tested).
* The physical condition is a lower-bound test. If the two rectangles' projections on the line between
  their centres are at least 15 m apart, the true gap is at least 15 m. This is tested over 24
  directions × 6 relative headings against the exact rectangle distance (`SeparationRules.clearance_m`).
* Orientation and swept path: the rectangle's axis is the chord from the route point one length behind
  the reference point to the reference point. On straight taxiways it is the taxiway direction. In a
  turn the body is rotated towards the inside of the turn, following the route the aircraft has just
  taxied. This is evaluated at predicted positions along the route, not only now.
* Anchoring assumption: the reference point is the front of the footprint. It is the point the model
  stops 10 m before a holding bar and places on a stand node. The aircraft data has no nose-to-reference
  offsets, so none is invented. The part of the aircraft ahead of the reference point (a few metres on
  real types if the reference is the nose gear) is not in the rectangle and is covered only by the 15 m
  buffer. This is listed under limitations.
* Dimensions: `length_m` and `wingspan_m` from the profile. A missing or invalid value uses the dataset
  maximum for that dimension (length 76.3 m, B747-8F; wingspan 79.8 m, A380-800), recorded in
  `Footprint.source`, never zero.

Examples (reference-point distance required):

* A380 behind A380 in trail: 72.7 + 15 = 87.7 m.
* A320 behind A380: 87.7 m.
* A380 behind A320: 60 m (the baseline governs).
* Two A380s abreast: 79.8 + 15 = 94.8 m.
* Two A320s abreast: 60 m.

| Parameter (`surface_movement`) | Value | Note |
| --- | --- | --- |
| `separation_m` | 60 | agreed baseline; `SeparationRules.from_profile` refuses a lower value |
| `clearance_buffer_m` | 15 | simulation safety value, not a regulatory figure |
| `prediction_horizon_s`, `prediction_sample_s` | 30, 0.5 | detailed prediction |
| `prediction_extended_s`, `prediction_extended_step_s` | 120, 2 | coarse continuation |

Dimensions: `length_m` and `wingspan_m` from the aircraft profile (all 72 variants have them, labelled
estimated from manufacturer planning documents). A missing or invalid dimension uses the dataset maximum
for that dimension: length 76.3 m (B747-8F), wingspan 79.8 m (A380-800). The footprint records
`fallback:<field>`. Missing data is never zero.

## 4. Predictive algorithm (`atc/surface/ground.py`)

Every second, after the clearance limits and the existing path rules (intersections one at a time,
"don't block the box", 60 m on the path ahead):

1. **Tracks.** Every surface aircraft that is not parked gets a predicted track:
   * 0–30 s at 0.5 s steps, from the module's own movement model (`_advance`, the same function that
     moves the aircraft: area speeds, turn speeds from curvature, braking to slower areas and to the
     clearance limit, pivot rule);
   * then to 120 s at 2 s steps, along the route at area speed up to the clearance limit.

   Positions are on the route polyline, so turns are followed, not extrapolated along the heading. A
   departure cleared for take-off continues as its take-off roll down the runway, and an aircraft on a
   take-off roll is predicted straight down the runway, accelerating. Traffic is ignored in the
   prediction; that is what is being checked.
2. **Conflicts.** For every pair whose track bounding boxes come within reach, samples are compared in
   time. A conflict is the first sample where the pair would infringe; a pair already too close must not
   get closer. An aircraft still on its stand must be fully clear before it leaves.
3. **Who gives way**, in this order:
   1. runway traffic that cannot stop (rolling out on the runway, take-off roll) has priority;
   2. an aircraft still on its stand waits;
   3. a moving aircraft gives way to one that is holding;
   4. an aircraft on or cleared onto a runway (line-up, take-off or crossing clearance, or inside a
      runway area) has priority;
   5. head-on on the same taxiway edge: both stop;
   6. otherwise the aircraft farther, along its own remaining route, from where the two routes come too
      close gives way (a purely geometric distance, so the order does not flip while one waits); ties go
      by callsign.

   The rules depend on geometry and state, not on speed. That removed a circular yield found in testing
   (RJTT: two departures each waiting for the other, 0 departures in 30 minutes).
4. **Stop point.** The yielding aircraft gets a stop point: the farthest point on its own route, up to
   where it would be at the conflict, from which it stays clear of the other aircraft's *whole remaining
   route*, not only its next seconds. This is what lets the other get past (an aircraft about to enter
   a parallel taxiway waits before it); a follower can still follow, since the leader's route starts
   ahead of it. A stop point is never inside a runway area the aircraft has not entered; it waits at the
   holding point instead. The normal braking profile brings it to a smooth stop.
5. A second round re-checks pairs involving the aircraft that now stop earlier.

**Runway protection.** Two further rules came from cases found in testing:

* **Protected holding point.** An aircraft holds short of a runway at its holding point minus 10 m, or
  earlier if that point lies inside the runway's separation envelope, then at the first point back along
  its route that is outside it. The runway user is assumed to be the largest aircraft in the dataset.
  This was found at EDDF: the importer synthesised holding points H189/H191 33 m from the 07R/25L
  centreline, and a take-off roll passed an aircraft waiting there at 45 m.
* **Runway path check.** Line-up, take-off and landing clearances are refused while another aircraft
  stands within the envelope of the runway path (`PositionSession.runway_intruder`). An arrival goes
  around at 0.45 NM if one is there.

## 5. Conflict resolution and the guarantee

* Resolution only limits how far an aircraft may move along its own route. Nothing is rerouted, nothing
  is moved off its route, and no clearance is changed. ATC is told: "X holding position for traffic Y".
  Movement resumes by itself when the prediction is clear.
* **Guarantee.** After every aircraft's move for the second has been computed, every pair is checked at
  the new positions. A move that would infringe, or reduce an existing shortfall, is cut back along the
  route, by bisection, to the farthest safe point (at worst, no movement this second). Aircraft on a
  landing rollout on the runway are not cut back, and a take-off roll is not moved by the ground module.
  A cut deeper than the maximum braking rate counts as an `emergency_stop` (diagnostics only, not saved).
  **0 emergency stops in all measurements.**
* Nothing new is persisted. Predictions, decisions and diagnostics are rebuilt every second, so save
  schema 14 is unchanged and save → load → continue stays bit-identical.

## 6. Performance and determinism

* Spatial culling by track bounding boxes, and 250 m grids for route samples. Route samples (every 10 m)
  are computed once per route and reused. Poses are pre-computed once per sample rather than per
  comparison. Aircraft held at their limit skip the movement simulation. The coarse continuation reuses
  the cached route samples.
* Profiling found the first version spending about three quarters of its time in the stop-point search;
  the measures above cut p99 from 143 ms to under 26 ms.
* Tick time (this machine, the same 30-minute runs): median **4–9 ms**, p99 **9–26 ms**, worst
  **134 ms** (a landing's exit and stand search at VIDP). The baseline was median 0.4–0.8 ms, worst 69 ms.
  The simulation steps once per second.
* Deterministic: aircraft are processed in list order, ties break by callsign, and nothing is random.
  The scenario test runs the same encounter twice and compares the traces exactly.

## 7. Tests and results

`tests/test_separation.py` (new, 13 tests). Synthetic layouts are built with the importer test helpers,
in metres. Every pair is checked after every second: no infringement, no move backwards, no jump, and
position always on the route.

| Scenario | Result |
| --- | --- |
| Required separation = max(60 m, footprints): trail, abreast, A380 versus A320 differ | exact values |
| Geometry condition implies ≥ 15 m physical clearance (24 directions × 6 headings) | pass |
| Missing dimensions: dataset maximum per field, recorded, never zero | pass |
| 60 m baseline cannot be lowered; parameters validated | pass |
| Rear-end: follower stops at 87.7 m behind an A380, 60 m behind an A320, reports traffic | pass |
| Head-on on one taxiway: both stop, separated | pass |
| Parallel taxiways 45 m apart, opposite directions: the aircraft about to enter waits on its branch, the other passes, both complete | pass |
| Parallel, same direction, nearly abreast: the one behind never draws level | pass |
| Shallow merge (about 9°): predicted while far apart, one gives way, then in trail | pass |
| Crossing intersection, A380 and A320 | pass, both complete |
| Turn: conflict on the leg after the corner; straight-line extrapolation sees nothing; the aircraft stops before it | pass |
| Swept path: in a turn the body is rotated towards the inside and covers a point a heading-aligned body leaves 19 m clear | pass |
| Determinism | identical traces |
| Real airports: the 39–47 m runs (VVTS, RJTT, EDDF, YSSY, 30 min each) | 0 infringing pair-seconds, closest ≥ 60 m |

Measurement, all 14 Tower airports (30 min, high density, Arcade, seed 7, every request granted). Before
is `f180175` with the same tool and envelope; after is this change. "Closest" is the closest pair of
taxiing aircraft: reference distance · footprint clearance. L/D/G = landings / departures / go-arounds.

| Airport | Infringing pair-seconds taxi / runway, before | after | Closest before | Closest after | L/D/G before | after | Tick median / p99 / max ms, before | after |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| VVTS | 681 / 0 | 0 / 0 | 47.1 m · 8.4 m | 62.7 m · 17.1 m | 5/9/2 | 5/9/2 | 0.54 / 1.71 / 4.62 | 6.26 / 25.9 / 84.54 |
| VVNB | 0 / 0 | 0 / 0 | 62.9 m · 18.4 m | 62.9 m · 18.4 m | 1/14/6 | 1/14/6 | 0.39 / 1.46 / 6.9 | 4.65 / 23.16 / 65.6 |
| WSSS | 1343 / 0 | 0 / 0 | 63.6 m · 0.8 m | 80.0 m · 17.2 m | 2/2/5 | 2/2/5 | 0.48 / 1.23 / 5.16 | 5.18 / 23.93 / 75.93 |
| VTBS | Tower refused | 0 / 0 | — | 96.3 m · 28.1 m | — | 4/9/5 | — | 4.92 / 21.36 / 53.21 |
| VHHH | Tower refused | 0 / 0 | — | 127.4 m · 17.3 m | — | 2/10/4 | — | 7.77 / 24.28 / 57.35 |
| RJTT | 388 / 0 | 0 / 0 | 58.0 m · 0.0 m | 80.0 m · 17.2 m | 5/9/3 | 3/9/4 | 0.61 / 1.68 / 69.42 | 7.58 / 18.28 / 63.04 |
| VIDP | 399 / 0 | 0 / 0 | 62.6 m · 0.0 m | 61.9 m · 44.3 m | 4/4/5 | 4/2/4 | 0.69 / 2.14 / 68.67 | 8.73 / 23.21 / 133.52 |
| EGLL | 0 / 0 | 0 / 0 | 78.6 m · 41.4 m | 78.6 m · 41.4 m | 3/11/5 | 3/11/5 | 0.46 / 1.92 / 13.63 | 4.4 / 11.12 / 22.14 |
| EDDF | 0 / 2 | 0 / 0 | 110.4 m · 75.4 m | 110.4 m · 75.4 m | 6/5/3 | 5/6/4 | 0.52 / 1.7 / 47.32 | 4.32 / 15.45 / 82.58 |
| KJFK | Tower refused | 0 / 0 | — | 60.0 m · 42.9 m | — | 5/5/2 | — | 6.65 / 17.96 / 117.27 |
| KATL | Tower refused | 0 / 0 | — | 79.9 m · 15.9 m | — | 4/12/3 | — | 4.48 / 14.32 / 19.79 |
| YSSY | 1648 / 0 | 0 / 0 | 43.8 m · 0.0 m | 69.1 m · 20.6 m | 1/0/4 | 1/0/5 | 0.75 / 1.85 / 17.39 | 5.41 / 11.95 / 41.63 |
| FAOR | 893 / 104 | 0 / 0 | 62.9 m · 0.0 m | 72.0 m · 18.9 m | 3/12/3 | 3/12/3 | 0.52 / 1.48 / 8.65 | 4.75 / 8.93 / 12.33 |
| SBGR | 1485 / 50 | 0 / 0 | 64.1 m · 0.0 m | 109.2 m · 18.2 m | 6/8/0 | 6/8/0 | 0.66 / 3.15 / 21.73 | 6.97 / 17.39 / 72.76 |

* "Runway" pairs are those involving an aircraft on a runway: rollout, line-up, take-off roll or crossing.
* SBGR also had 1 pair-second involving a departure still on its stand. Such aircraft count as parked
  (below), so these pairs are reported separately and not prevented.
* Throughput is similar. Waiting increased at RJTT (5 → 3 landings) and VIDP (4 → 2 departures): the
  stricter rule makes aircraft wait where they used to pass closer.
* Aircraft still waiting after more than 10 minutes at the end of the run:

  | WSSS | VHHH | RJTT | VIDP | KJFK | YSSY |
  | --- | --- | --- | --- | --- | --- |
  | 9 (baseline 9) | 5 | 2 (baseline 0) | 5 (baseline 0) | 6 | 11 (baseline 11) |

  The YSSY head-on gridlock under this unmanaged test controller is unchanged from increment 3.

Full suite (both workstreams): `python -m pytest -q tests`: **304 passed, 1,275 subtests** (7 min 42 s;
was 276 / 1,140). Schema-13 legacy fixtures still continue bit-identically, and the schema-14 round trip
is exact.

Updated existing test: `test_aircraft_hold_short_of_a_crossing_until_cleared` (VVNB). Its holding point
lies inside the runway envelope, so the aircraft now holds at the protected point (20 m before the hold
instead of 10 m). The test now asserts that point, and that the aircraft is outside the envelope.

## 8. Remaining limitations

* **Parallel taxiways closer than 60 m cannot carry opposite-direction traffic past each other.** This
  follows from the agreed baseline. One aircraft waits before the shared section; once both are inside
  it, they stop (as head-on) and ATC must re-route one. Real aerodromes design parallel taxiway spacing
  for wingtip clearance, not a 60 m reference-point minimum, so this is stricter than reality and costs
  throughput.
* Head-on meetings on one taxiway still stop both aircraft. There is no taxiway direction or segment
  reservation, so resolution stays with ATC, and gridlock remains possible if traffic is cleared without
  sequencing (YSSY).
* Footprints are bounding rectangles: conservative, but not the planform. The footprint's front edge is
  at the reference point: whatever lies ahead of it (nose ahead of the nose gear) is covered only by the
  15 m buffer. The swept path is the chord of the route behind the reference point, not a
  steering model.
* Aircraft parked at stands, and departures cleared to taxi that have not left their stand, are not
  traffic (unchanged since increment 3). An aircraft leaving its stand must be fully clear of everyone,
  and its body orientation flips because pushback is not modelled.
* Protected holding points assume the largest dataset aircraft on the runway, so some aircraft hold up
  to tens of metres early. Holding points synthesised too close to a runway (EDDF H189/H191, 33 m) are a
  layout-data issue; the runtime only compensates.
* The prediction ignores the other aircraft's own future yields; it is recomputed every second, and the
  guarantee covers the rest. A pair no movement can separate (neither can yield) is counted in
  `unresolved`. Prevention is upstream: clearances refused and go-arounds.
* Runway-to-runway intersections are still not occupied together (increment-3 limitation).
* The tick cost is about 10× the baseline (still a few milliseconds).

## 9. Deferred

* Taxiway direction or segment reservation to prevent head-on meetings in advance; departure sequencing aids.
* Showing predicted ground conflicts on the radar (the data is in `GroundControl.predicted_conflicts`).
* Correcting synthesised holding positions in the importer (distance from the runway by aircraft code).
* Per-runway-user envelopes for protected holding points (instead of the dataset maximum).
