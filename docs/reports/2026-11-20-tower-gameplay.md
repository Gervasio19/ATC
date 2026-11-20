# Tower gameplay on the airport surface — 2026-11-20 (milestone 2, increment 3)

Live Tower sessions now play on the real airport layout. Aircraft taxi, hold, cross runways, line up,
take off, land, vacate and park on the same `AirportSurface` the radar draws (increment 2), in the same
world coordinates. No second airport or runway model was introduced: runway-end geometry for landing and
take-off comes from `AirportSurface` queries; routes come from the increment-1 `TaxiRouter` and are
re-checked by `safety.check_route`.

## Scope and availability

| | |
| --- | --- |
| Real-layout Tower | VVTS, VVNB, WSSS, RJTT, VIDP, EGLL, EDDF, YSSY, FAOR, SBGR (`tower_playable`, status approximate) |
| Tower not offered | VTBS, VHHH, OMDB, KJFK, KATL (`critical_failure`); the setup screen greys them out with the validation reason, `PositionSession` refuses them. Approach and En-route remain available. Classifications unchanged. |
| Unchanged | Approach and En-route (schematic runway until increment 4); legacy authored scenarios; schema 1–13 saves |

## Architecture

* `atc/surface/ground.py` (new, Qt-free): `TaxiPerformance` (configurable defaults, `surface_movement` in
  `data/gameplay_profiles.json`), `GroundPath`, `GroundState` (persisted), `GroundControl` (movement,
  clearance limits, safety stops, runway occupancy, stands).
* `atc/surface/routing.py`: `departure_from` / `stands_from` (routes from a node reached with a given
  heading, same search and rules), `vacate_route`, `join` (rest of the current edge + new route),
  `nearest`/`max_found` (Dijkstra stops after the N nearest goals), `lineup_edges` persisted (multi-edge
  line-ups were not restorable before).
* `atc/surface/surface.py`: runway-end queries (`threshold_xy`, `end_heading`, `final_geometry`,
  `final_point`, `end_capability`).
* `atc/session.py`: layout mode (`real` / `schematic`), geometry dispatch, real-layout spawns at
  compatible stands, landing and exit selection, taxi/cross/hold/continue/line-up/take-off/landing on
  the surface, runway-in-use choice over the surface's runway ends, schema-14 state.
* `atc/persistence.py`: schema 14; schema ≤ 13 position saves open on the schematic layout.
* UI: radar attaches the session's surface, outlines occupied runways, draws the selected aircraft's
  route (solid to the clearance limit, cross at the limit, dashed beyond); workstation "Taxi to"
  target list, Cross runway, Hold position, Continue taxi, ground status line; setup screen Tower
  availability; Settings "Highlight airport-layout elements inferred by the importer" (promised in
  increment 2); Tower help rewritten.

## Movement and speed

Position is the distance along a `GroundPath` (rollout centreline + route edges + line-up edges + 60 m
alignment along the runway). It is interpolated on the edge geometry (never between nodes), so aircraft
follow curved taxiways exactly. Heading is the direction of a 10 m centred chord, rate-limited to 20°/s;
an aircraft more than 60° off its path direction moves at 3 kt at most (it turns first).

Speed each second: the area speed (taxiway 20 kt, taxilane 12, stand lead-in 5, line-up 10, runway exit
20) × aircraft category factor (very large 0.8, widebody/cargo 0.9, others 1.0, unknown 0.8), capped by
curvature (v = √(1.0 m/s² × r), r from the turn over a 20 m window, at least 5 kt), and by a 0.8 m/s²
braking profile to every tighter turn, every slower area and the clearance limit ahead (300 m look-ahead).
Acceleration 1 kt/s, braking up to 3 kt/s; rollout decelerates at 3 kt/s down to the exit speed. The
aircraft never moves past its clearance limit.

## State transitions

| Aircraft | Phases | Clearances / events |
| --- | --- | --- |
| Departure | `PARKED` → `TAXIING` → `HOLD SHORT` → `LINING UP` → `LINED UP` → `TAKEOFF ROLL` → airborne | Taxi (runway option; shortest route from the router). Stops 10 m before an uncleared crossing's holding point (request `CROSS`) and 10 m before its departure holding bar (request `TAKEOFF`). Line-up / take-off: occupancy starts when it passes the bar. Take-off from `HOLD SHORT` is a rolling take-off. Released at 300 ft or past the runway end. |
| Arrival | `FINAL` → `ROLLOUT` → `VACATED` → `TAXIING` → `AT GATE` | Touchdown occupies the runway. Exit: the first exit (≥ 35 % of the runway, validator's rule) reachable at 3 kt/s deceleration whose way off is not blocked by traffic; the route goes to the nearest compatible free stand (proposed, reserved), or only past the vacating hold if none can be reached. Released 40 m past the vacating holding point; waits 60 m past it for ATC. ATC assigns the proposed or another stand; `AT GATE` occupies it. |
| Any | hold reasons | `atc` (Hold position, fixed stop point), `traffic:X` (60 m), `intersection:X`, `runway_occupied:R`, `crossing:R`, `holding_point`, `awaiting_taxi`. Safety stops never change a clearance; ATC is told when one starts. |

Runway use is checked through one function (`_runway_user`): the physical occupant, else a holder of a
crossing, line-up or take-off clearance. Line-up, take-off, crossing and landing clearances are refused
while another aircraft uses the runway; crossing, line-up and take-off are refused with an arrival within
2.5 NM; an arrival goes around at 0.45 NM if the runway is used. A cleared aircraft still stops at the bar
if the runway is physically occupied, so the rules cannot produce two occupants.

## Conflict handling

* 60 m: a taxiing aircraft stops before coming within 60 m of another taxiing aircraft lying within 20 m of
  its path ahead (in trail or head-on). Parked aircraft at stands are not traffic. An aircraft leaving its
  stand waits while a moving aircraft is within 60 m.
* Intersections: junction nodes (≥ 3 taxiway/taxilane edges) within 25 m of each other form one
  intersection (OpenStreetMap often maps one intersection as several nodes). Its zone on each path runs
  from 60 m before its first node to 60 m after its last. The aircraft inside holds it; otherwise the
  nearest aircraft within 120 m that is cleared to reach it. Others stop at the zone edge. Holders are
  recomputed every second in aircraft order (deterministic, nothing saved).
* Do not block the box: an aircraft enters a runway crossing, or an intersection, only when its way out
  (to 60 m past the far-side holding point + 40 m, or 60 m past the intersection) has no stopped aircraft
  and no intersection held by someone else. (Found in testing: a crossing aircraft stopping on the runway
  behind a queue kept the runway occupied.)
* Head-on meetings and chains of waiting aircraft are reported, not resolved: ATC re-routes (a stopped
  aircraft may turn round) or holds aircraft. Re-routes first avoid the edges where other taxiing aircraft
  are, then fall back to the shortest route.

## Re-routing

A new route starts at the next node ahead on the current edge (heading = arrival heading there), or, for a
stopped aircraft, at the node behind (turn-round); the remaining part of the current edge is joined in
front, so position is continuous. The joined route must pass `safety.check_route`. Aircraft past a holding
bar and not yet vacated (crossing, lining up, rolling out) are never re-routed.

## Save schema 14

`simulation.session.airport_layout` = `{"mode": "real", "icao", "layout_version"}` or `{"mode":
"schematic"}`; real-layout sessions add `simulation.session.surface` = `{"aircraft": {callsign: {route
(node/edge ids, runway_end, entry_node, stand, start_runway, landing_end, lineup_edges), progress_nm,
clearance, crossings, stand, stand_assigned, rollout_end, atc_hold, atc_hold_nm, hold_reason}},
"runway_occupancy": {runway: callsign}}`. Aircraft positions, headings, speeds, phases and the assigned
runway (`surface_runway`) are in the existing aircraft rows. No geometry is saved: paths, junction zones,
node distances and turn limits are rebuilt from the ids.

On load every node, edge, stand and runway reference is checked against the installed layout, routes must
be connected and pass `check_route`, progress must lie on the route, occupancy must name existing
aircraft, every surface aircraft must have consistent state, and the layout version must equal the
installed one (otherwise: "Aircraft positions are never moved to a different layout, so this save cannot
be opened"). Nothing is changed when a check fails. Save → load → continue is bit-identical (tested at
VVNB with a crossing, a taxiing departure and a rolling-out arrival).

Schema 13: position saves open on the schematic layout (`airport_layout` defaults to schematic for schema
< 14) and continue exactly as the previous release played them: `tests/data/legacy` holds three saves
written by commit b9bee29 (Tower VVTS, Tower VTBS, Approach EDDF) and the state the old build reached 300
s later; the new build reproduces that state exactly. A schema-13 file loaded into a real-layout session
is refused (no silent conversion). A reloaded legacy session saves as schema 14 with `{"mode":
"schematic"}` and stays schematic.

## Verification

`tests/test_ground.py` (new): movement on the route polyline, continuity, heading rate and direction,
coordinate identity with the radar projection; area, category and curvature speeds and braking before
slower areas; configuration validation; automatic departure route = router's route; stopping 10 m before
the actual holding bar and waiting; line-up occupancy on physically passing the bar; rolling take-off;
release only after the take-off transition; unauthorised entry impossible; clearances refused when the
runway is occupied or reserved; runway change while taxiing (continuous position) and turn-round from the
holding point; no re-route inside a runway area; hold position / continue; crossing hold, clearance,
occupancy across the runway and release after the far-side hold, refusals (occupied, short final),
reservation; landing, exit (≥ 35 %), occupancy until vacated, waiting for the stand; stand proposal
compatible, options never incompatible, ATC choice, stand reserved/occupied/freed; landing refused
(go-around) on an occupied runway; 60 m in trail with a reported, self-clearing hold; 1,500 s saturated
traffic at VVTS and EGLL with checks every second (no shared intersection, no uncleared bar passed,
occupancy consistent with positions); all 10 Tower-playable airports end to end; classification respected
(the five critical airports refused, Approach still available, missing layout reported); disconnected /
unreachable runway refused (FAOR 03R) and only operational stands offered; schema-14 round trip and
deterministic continuation; damaged references, other layout version, unknown occupant, missing state,
progress beyond the route and unknown layout mode refused without side effects; schema-13 fixtures.
`tests/test_airport_rendering.py`: every playable airport's live Tower session draws its own surface
object under aircraft standing on stand nodes; the selected aircraft's route is drawn; schematic sessions
keep the schematic map. `tests/test_ui.py`: taxi target list, crossing and hold controls in the
workstation. `tests/test_session.py`: the all-hubs test now asserts the Tower refusal at the five critical
airports; the departure test asserts occupancy only after physical entry.

## Measurements

30 simulated minutes per airport, high density, Arcade, seed 7, with a test controller that grants every
request at once (taxi to the proposed target, crossings, take-offs, landings) and never sequences, holds or
re-routes, so the airports congest. Checked every second; this machine.

| Airport | Landings | Departures | Go-arounds | Stops for traffic / intersection | Two aircraft in one intersection | Closest taxiing pair | Median / worst tick |
| --- | --- | --- | --- | --- | --- | --- | --- |
| VVTS | 5 | 9 | 2 | 39 | 0 | 47 m | 0.4 / 2 ms |
| VVNB | 1 | 14 | 6 | 24 | 0 | 63 m | 0.4 / 5 ms |
| WSSS | 2 | 2 | 5 | 15 | 0 | 64 m | 0.4 / 7 ms |
| RJTT | 5 | 9 | 3 | 21 | 0 | 39 m | 0.5 / 37 ms |
| VIDP | 4 | 4 | 5 | 15 | 0 | 54 m | 0.6 / 9 ms |
| EGLL | 3 | 11 | 5 | 3 | 0 | 70 m | 0.5 / 15 ms |
| EDDF | 6 | 5 | 3 | 8 | 0 | 45 m | 0.5 / 79 ms |
| YSSY | 1 | 0 | 4 | 20 | 0 | 44 m | 0.7 / 20 ms |
| FAOR | 3 | 12 | 3 | 15 | 0 | 62 m | 0.5 / 32 ms |
| SBGR | 6 | 8 | 0 | 39 | 0 | 62 m | 0.7 / 54 ms |

Worst ticks are landings (exit and nearest-stand search, ≤ 80 ms at EDDF); before the nearest-N search
they reached 2.6 s. YSSY: at about 3.5 minutes departures queued on taxiway A met arrivals queued the other
way; with queues behind both, no route around exists and the test controller does nothing, so the field
stays gridlocked. Nothing unsafe happens (no shared intersection, no runway conflict), but this is the
failure mode an unmanaged flow produces: see limitations. The closest pairs below 60 m are aircraft on
neighbouring parallel taxiways/taxilanes or merging at a shallow angle (not on each other's path).

Full suite: `python -m pytest -q tests`: 256 passed, 1,083 subtests (4 min 16 s).

## Known limitations

* No pushback (aircraft start taxiing from the stand; the first turn off the lead-in is unlimited) and no
  ground vehicles. A stopped aircraft can turn round on the taxiway, which large aircraft cannot do on
  most real taxiways.
* The 60 m rule applies to traffic on the path ahead and the intersection rule to junctions both paths
  use. Aircraft on parallel taxilanes, or merging at a shallow angle, can come closer (straight-line) than
  60 m: the closest taxiing pairs in the measurements are listed above.
* Head-on meetings are not prevented in advance (there is no taxiway direction or segment reservation).
  The simulation stops both aircraft safely; ATC must resolve it. When queues have formed behind both,
  there may be no route around (YSSY in the measurements): good sequencing is the player's job, and a
  gridlock is possible if traffic is cleared without it.
* One runway end is in use for arrivals and departures at a time (chosen from the wind over the layout's
  runway ends; parallel runways tie and the previous primary runway wins). Mixed-mode or segregated
  parallel operations are increment 4 / later.
* Holding positions are the layout's (OSM-mapped or synthesised by the importer, flagged approximate).
  Runway-end positions are the mapped centreline ends; displaced thresholds are not in the data.
* Stand sizes come from the increment-1 spacing heuristic (approximate); stands of unknown size are only
  offered to ATC, never proposed.
* Runway intersections: an aircraft on one runway does not occupy a runway it crosses at an intersection.
* FAOR 03R/21L stays unreachable for departures from the main apron (known data limitation).
* A Tower session cannot move to a newer layout version; such saves are refused by design.
