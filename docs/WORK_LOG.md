# Work Log

## 2026-11-25 — Initial parked airport traffic

- **Population.** 50–80 % of each Tower airport's parking capacity is filled with parked aircraft on every
  new session (all 14 real-layout airports). They are real aircraft instances outside the ATC lifecycle:
  not on radar as targets, not instructable, stationary, and drawn at their stands.
- **Activation.** Scheduled departures activate a parked aircraft (same instance and identity). Arrivals
  left without a reachable stand release a parked aircraft on a suitable stand.
- **Found while testing.** Filling the stands left too few for large arrivals (SBGR has one 60 m stand), so
  a 20 % large-stand reserve was added. Spending the shared flight counter on parked aircraft changed the
  scheduled traffic draws, so parked traffic now uses its own random stream and registration series.
- **Pre-existing, measured.** Arrivals can be stranded at some FAOR/SBGR exits without parked traffic too
  (seeds 8 and 10). YSSY gridlocks on 4 of 5 seeds without parked traffic.
- **Tests.** New `tests/test_parked_traffic.py` (21 tests) and a YSSY parked-traffic run.
  - `test_ground.quiet()` also clears parked traffic.
  - The original YSSY gridlock test measures its original scenario (`measure_tower --no-parked`).
  - Full suite: 466 passed, 1,965 subtests.
- **Benchmark.** `--no-parked` is identical to `b689f99`. With parked traffic: 230 → 225 movements, 0 taxi
  and 0 runway infringements. Details in `docs/reports/2026-11-25-parked-traffic.md`.

## 2026-11-25 — Global runway allocation audit, fixes and release

- **Audit of the 14 playable airports.** Covered identification, relationships, DEP/ARR pairings,
  automatic/manual switching and eligibility. Matrix in `docs/reports/2026-11-25-runway-allocation-audit.md`
  §3. Identification was correct everywhere.
- **D1 (all airports).** The panel's one-second refresh reset the Automatic switches and boxes, and the
  top-bar selector showed "auto" for per-role manual settings.
  - Fix: the panel keeps a draft, with Apply and Revert; the selector shows the per-role manual
    configuration.
- **D2 (VVTS, VVNB, SBGR; manually VIDP, EDDF, KATL).** Proximity under 760 m refused close parallels.
  - Fix: a close-parallel relation, used segregated only, with a dependent-departure hold of 2.5 NM;
    automatic mode pairs a lone runway with its close parallel.
- **D3 (found by the benchmark, pre-existing).** A departure could spawn inside a moving aircraft's
  separation envelope (SBGR, 30 taxi pair-seconds).
  - Fix: a stand clearance check at spawn.
- **Tests.** New `tests/test_runway_allocation_audit.py` (21 tests, data-driven over 14 airports). Nine
  existing tests were updated for the end of VVTS/VVNB single-runway defaults, with intent kept (report §6).
  - Full suite: 444 passed, 1,911 subtests.
- **Benchmark.** Baseline re-run on `536913e`, compared with the new build: 221 → 230 movements, 19 → 14
  go-arounds, 0 taxi and 0 runway infringements, FAOR deadlock unchanged.
- **Packaged self-test.** Now exercises the Runways panel: Automatic off through ticks, then DEP 25L /
  ARR 25R applied.

## 2026-11-25 — Runway roles: acceptance review

- All six decisions were approved by the Product Owner.
- **Defects fixed:**
  - D1: a role swap stranded an aircraft lined up on a runway that lost its departure role. Changes now wait
    while a runway in use that would leave, turn round or lose a role is occupied or reserved by a clearance;
    the pending change is retried each second.
  - D2: a runway reserved by a take-off clearance could be closed. Closure now requires the runway to be free;
    a closure that would strip a busy runway of a role is partial (the closed runway leaves at once) or, if a
    role would be left empty, refused.
  - Three regression tests were added.
- **Tests:** `python -m pytest -q`: 423 passed, 1,361 subtests.
- **Benchmark re-run:** 13 of 14 airports identical. KATL 7/12/1 → 7/11/1 (role change now waits). 221
  movements; the earlier 221 was an addition error for 222. Infringements 0/0.
- Docs corrected: `RUNWAY_CONFIGURATION.md`, `PROJECT_CONTEXT.md`, help text, report §6, §10 and §11.

## 2026-11-25 — Independent departure and arrival runway assignment

- **Audit:** one `active_runways` list (index 0 = the runway), one `runway_override`, `pending_runways` while
  occupied; every consumer read index 0. Occupancy was already per runway.
- **New `atc/runway_config.py`** (pure): eligibility; hard rules (closure, one direction per runway, dependent
  < 760 m or intersecting, opposed > 120°); weather guidelines; deterministic proposal; manual validation.
- **Session:**
  - role configuration, manual/automatic per role, closures, pending, demand review every 600 s with
    hysteresis;
  - new API: `set_runway_configuration`, `set_runway_roles`, `close_runway`, `reopen_runway`;
  - `set_runway` kept (one runway, both roles);
  - `active_runways` is now a compatibility property;
  - spawns, taxi, approach, ILS and take-off checks use the roles;
  - the traffic choice only picks types that fit a runway in use for their operation.
- **UI:** a Runways… panel (DEP/ARR lists, Automatic, reasons, closures) beside the top-bar selector; the
  status bar shows the configuration; the radar tags DEP/ARR and draws every arrival runway's approach.
- **Save:** optional `runway_roles`; older saves keep their single runway; schema 14.
- **Found during validation and fixed:**
  - opposite flows chosen at YSSY (now refused);
  - departures put on a short runway, so heavies could not depart (departures now take the longest);
  - an automatic role taking the controller's runway (now prefers others).
- **Measurement** (30 min, 14 airports): 183 → 221 movements, 52 → 19 go-arounds, 0 taxi and 0 runway
  infringements. FAOR seed 7 shows a 1,122 s unresolved taxiway deadlock. A five-seed comparison shows the
  same with a single runway (seed 10, 1,268 s): a pre-existing reservation-recovery limit, recorded.
- **Tests:**
  - new `test_runway_config.py` (34) and `test_runway_panel.py` (4);
  - approach, ground, UI and rendering tests updated to the role contract, intent kept;
  - `python -m pytest -q`: 420 passed, 1,361 subtests.
- Report: `docs/reports/2026-11-25-runway-roles.md`. Not committed.

## 2026-11-24 — Radar basemap, FIR audit, scope zoom, surrounding traffic

- Audit: the radar had no geography and FIR data was free-text labels. The zoom ladder was a fixed default ÷ 8
  to × 3, and transferred aircraft were deleted 16–22 NM past the area.
- Data, built by `tools/import_geodata.py` from pinned sources and reproducible byte for byte:
  - `data/geo/basemap.json.gz`: Natural Earth v5.1.2
  - `data/airspace/fir_boundaries.json.gz`: VAT-Spy at `aeeaa19`, CC BY-SA 4.0
  - `data/airspace/fir_registry.json`: authored
  VAT-Spy mixes network sectors, TMAs and groupings with FIRs, so only registry-named, unambiguous records
  are used. Rejected records are listed with reasons.
- FIR audit:
  - all 14 hub FIR names confirmed
  - KJFK and KATL relabelled as ARTCCs (KZNY, KZTL)
  - RJJJ and YMMM boundaries unavailable, not reconstructed
  - SBGR still unnamed (ICAO places São Paulo flows in both the Brasília and Curitiba FIRs)
  - 44 neighbour records added as unverified
  - 109 computed adjacencies; 7 source overlaps ≥ 5 % recorded
- Radar:
  - basemap layers with a visual hierarchy, a pixmap cache and four simplification levels
  - FIR labels kept clear of traffic
  - airspace panel and attribution
  - gameplay areas labelled as gameplay
  - derived zoom ladders and scale bands
  - ownership classes by symbol and tag
- Session:
  - `display_only` / `separation_traffic` / `radar_coverage_nm` keep transferred aircraft visible without
    changing conflicts, spawning, scoring or command authority
  - `controlling_fir` / `neighbour_firs`
- Tests:
  - new `tests/test_airspace.py` (23) and `tests/test_radar_basemap.py` (11)
  - `test_session.py` overflight test updated to the display-only contract
  - `test_ground.py` legacy replay now permits only the extra display-only aircraft; everything else must
    match the schema-13 fixtures exactly (it does; fixtures not regenerated)
  - `python -m pytest -q`: 382 passed, 1,284 subtests (was 348 / 1,283)
- Visual check: offscreen renders of the 7 manual scenarios in `docs/reports/assets/radar-airspace/`, reviewed
  by eye. Hands-on interactive check still to do.
- Report: `docs/reports/2026-11-24-radar-airspace.md`. Not committed (awaiting authorisation).

## 2026-11-22 — Workstreams 3 and 4 finalised (Product Owner decisions)

- Guidance-only confirmed as: the ILS subsystem never moves an aircraft. The existing straight-in approach clearance is unchanged. ILS auto-follow stays a separate explicit clearance and is not an autoland.
- Legacy ILS presentation: schematic and legacy runways, and ILS records without a source, are shown as ILS UNVERIFIED (LEGACY) in the panel, the clearance button, the scope label, the notices and the help. Radio phraseology is unchanged, so the schema-13 fixtures were not regenerated, and the save schema is unchanged.
- Turnarounds: none, automatic or ATC-requested, without taxiway width and swept-body validation; the layouts have no widths, so `GroundControl.turnaround_permitted` always refuses. A re-route that would need one is refused with the reason, asking for another instruction. The old pivot test now asserts the refusal.
- Go-first recovery: kept under strict conditions. It needs a valid forward route and a resource not physically occupied, never takes a grant away, and gives priority by waiting time; it is not retried, and otherwise ATC is alerted.
- Simulated ILS defaults confirmed: 3.0°, 50 ft, no frequency. Real ILS sourcing and one-way taxiways are deferred.
- Recovery re-route cost: a directed (A*) search was tried and reverted (slower when the preferred entry is blocked). Documented as a known limitation: about 110–130 ms per search at EDDF, worst tick about 220 ms.
- Stand close-pairs: footprints never overlap; these are parked-model proximity, not infringements. Documented.
- Final validation: `python -m pytest -q tests` 348 passed, 1,283 subtests passed. pyflakes shows only the baseline findings. Save compatibility verified. The final 30-minute measurement reproduces the reported table.

## 2026-11-22 — Remediation workstreams 3 and 4: taxiway gridlock prevention; hybrid ILS

- Gridlock root cause (YSSY, reproduced at `3cff6c2`): no segment ownership or direction, so an arrival exiting A3 onto A and a departure queue on A met head-on; the separation rules stop both and nothing detected the circular wait. New `atc/surface/reservation.py`: junction and segment resources from the graph (dynamic / one-way / bidirectional, coupled parallels), lookahead reservation to a safe stopping point with the way out reserved, direction claims with precedence, starvation contests, wait-for-graph deadlock detection, forward-only re-route / one-goes-first / ATC alert. Report: `docs/reports/2026-11-20-taxiway-gridlock-remediation.md`.
- Measurement, 14 airports, 30 min: movements 157 → 183, aircraft waiting > 10 min at end 38 → 6 (YSSY runway-crossing queue), unresolved-deadlock seconds 0, conflicting ownership 0, infringements 0. Existing defect fixed: runway release on routes crossing the same runway twice.
- Hybrid ILS: new `atc/ils.py`. REAL only from a validated `IlsRecord` (none bundled; an invalid record gives ILS UNAVAILABLE, never a simulated fallback); SIMULATED from validated runway geometry with explicit simulation settings (`simulated_ils`, 3.0°, 50 ft, no frequency); guidance-only by default, explicit ILS auto-follow with independent localizer and glide-path capture, tracking, disengagement and loss of guidance; not an autoland. Scope, panel, notices and help name the provider. Report: `docs/reports/2026-11-20-hybrid-ils-remediation.md`.
- Tests: new `tests/test_taxiway_reservation.py` (22), `tests/test_ils.py` (22); updated `test_separation.py` (head-on now refused at entry), `test_ground.py` (surface save keys), `test_approach.py` (notice wording), `test_ui.py` (Approach commands). `python -m pytest -q tests` on the final tree: 348 passed, 1,283 subtests (was 304 / 1,275). Save schema unchanged (14); older saves load; schema-13 fixtures continue byte for byte.

## 2026-11-22 — Remediation workstreams 1 and 2: Product Owner clarifications

- Restricted Tower approved, with runway geometry verification, individual runway availability and Tower availability kept apart. `RunwayCapability` per runway: geometry (passed / failed_reference / not_in_layout), position (confirmed / position_confirmed_extent_disputed / unreliable / not_in_layout), take-off/landing, crossing/occupancy, position uncertainty. An excluded runway is crossed and occupied only when every reference end lies within half the mapped width of the mapped centreline and within the mapped length + 10 m; its lateral discrepancy widens its separation envelope. An unreliable runway is never entered (router + `GroundControl.assign`) and makes Tower unavailable. Taxi edges within the envelope of a runway missing from the layout are closed. Shipped data: VHHH 07C/25C (+12.4 m), 07L/25R, KJFK 04L/22R, KATL 09L/27R crossable; VTBS taxiways F8 and F9 (reachable, leading onto the unmapped 02L/20R) and F2, F10 closed — found here, no route had used them; routing coverage unchanged.
- OMDB: UAE AIP (GCAA eAIP) located; licence unresolved (GCAA copyright page reserves all rights; the CC BY 4.0 open data policy does not mention the AIP); the AD 2 OMDB and GEN 1.6 PDFs checked returned 404 (superseded cycles). Nothing transcribed; OMDB Tower stays unavailable; recorded in `data/airport_references/README.md`. Next: written confirmation from GCAA AIS.
- Separation audit: the 60 m baseline is, and always was in this change, measured between the aircraft reference points (`plane.x`, `plane.y`; verified identical over 3,998 samples); the report's "nose to nose" wording was wrong and is corrected everywhere. The 15 m physical clearance between footprints is an additional condition. The formula is written out in the report.
- Tests: new `tests/test_capabilities.py` (11: position classification, separation of the three statuses, shipped airports, unreliable runway never entered, VTBS closures, uncertainty margin); three baseline-semantics tests in `tests/test_separation.py`. `python -m pytest -q tests`: 304 passed, 1,275 subtests (7 min 42 s).

## 2026-11-22 — Remediation workstream 2: predictive aircraft ground separation

- Root cause of the 39–47 m passes (reproduced at `f180175` with the new `tools/measure_tower.py`): the 60 m rule compared points on the aircraft's own path ahead with the *current* position of others, and only for aircraft within 20 m of that path, so parallel lanes and converging branches were never traffic; nothing was predicted; no dimensions (with footprints, bounding rectangles overlapped at 5 airports).
- New `atc/surface/separation.py`: 60 m baseline between aircraft reference points (the simulation positions, as before); in addition a footprint = length × wingspan rectangle with its front edge at the reference point, behind it along the route (swept through turns), whose projected gap must be ≥ 15 m (the larger requirement applies); dataset-maximum fallback for missing dimensions; the 60 m baseline cannot be lowered in the profile.
- `GroundControl`: predicted tracks from the same movement function (0–30 s detailed, to 120 s coarse, take-off roll continued), pairwise conflicts, fixed geometric yielding rules, waiting points clear of the other aircraft's remaining route (never inside an unentered runway area), a per-second guarantee that cuts infringing moves back along the route; protected holding points outside the runway envelope; `runway_intruder` refuses line-up/take-off/landing and triggers go-arounds while an aircraft stands within a runway's envelope. No reroutes, no jumps, no new saved state.
- Defects found while testing, fixed: circular yielding (two departures waiting for each other at RJTT; speed-dependent rules replaced by geometric ones); departures leaving stands into an existing overlap; a take-off roll past an aircraft waiting at an importer-synthesised holding point 33 m from the EDDF 07R/25L centreline; opposite-direction parallel encounters detected only once both were inside the shared section (extended horizon + route-based waiting point); stop-point search cost (p99 143 → < 26 ms).
- Measurement (30 min, high density, seed 7, every request granted), 14 airports: 0 infringing pair-seconds (before: up to 1,648 taxi / 104 runway), 0 emergency stops, throughput similar (more waiting at RJTT and VIDP); tick median 4–9 ms, p99 ≤ 26 ms, max 134 ms.
- Tests: new `tests/test_separation.py` (13: envelope, fallback, configuration, rear-end per aircraft type, head-on, parallel both directions, shallow merge, intersection, turn and swept path, determinism, the four real-airport 39–47 m runs); one VVNB crossing test updated for the protected holding point. `python -m pytest -q tests`: 291 passed, 1,260 subtests (both workstreams). Report: `docs/reports/2026-11-20-aircraft-separation-remediation.md`.

## 2026-11-22 — Remediation workstream 1: Tower airport coverage

- Audit: the five refused airports (VTBS, VHHH, OMDB, KJFK, KATL) fail only runway-reference comparisons (one runway missing at VTBS; runway ends off the OurAirports reference elsewhere, the reference self-contradictory at OMDB and KJFK); every taxi-network check passes. The whole-airport gate `tower_playable = status != critical_failure` was too broad for runway-local findings.
- New `atc/surface/capabilities.py` (read-only, classification unchanged): geometry verified/unverified/schematic, ground, runway operations, Tower and Approach per airport. Tower is restricted at VTBS, VHHH, KJFK, KATL to the runways that passed (excluded runways stay runways for crossings); OMDB stays refused (no runway passed, no official reference; the schematic Tower does not meet the functional requirements). Tower coverage 14 of 15 hubs (was 10).
- Defects found, fixed: `_departure_ends` offered runways that failed validation; `layout_text` called every non-verified layout "approximate". Setup screen labels restricted airports; notices list excluded and missing runways.
- Routing coverage extended to the 14 Tower airports (0 unsafe routes, 0 unroutable departure pairs at the four new ones); the 10 existing baselines unchanged.
- Open decisions for the Product Owner: the restricted-Tower policy, and the OMDB exception (recommended: official reference from the UAE AIP after the licence review). Report: `docs/reports/2026-11-20-tower-coverage-remediation.md`.

## 2026-11-20 — Rendering & gameplay milestone, increment 4: Approach on the real runway geometry

- Finding: the bundled data has no ILS / navigation-aid records (no frequencies, localizer courses, glide slopes). Per the approved rules nothing is derived from runway geometry: no ILS is reported anywhere on real geometry, phraseology says "straight-in approach", no glide path or deviation is shown, and the scope says why. `navigation.IlsRecord` / `bundled_ils_records` (returns `[]`) is the tested integration point for a future sourced dataset (blocker for an operational ILS display; not imported).
- Approach uses `AirportSurface` runway geometry (threshold = mapped runway end, course = end true heading, touchdown reference = standard aiming-point rule, FAF/IF on the real centreline) at 14 hubs; per-runway exclusion from the existing `runway_comparisons` (VHHH 07C/25C, 07L/25R; KJFK 04L/22R; KATL 09L/27R). OMDB (no runway passed) keeps the schematic runway with an explicit warning. Classifications and layout data unchanged.
- Hybrid runway selection shared by Tower and Approach: existing wind rule proposes over usable ends; ATC override from the top-bar selector, kept through wind changes, waits while the runway is occupied; `runway_override` saved in schema 14.
- Radar Approach scope on real runways (excluded dotted), centrelines, touchdown reference, data notices; panel shows approach type and glide-path availability.
- Fixed while testing: the runway selector was routed through the per-aircraft command path and refused without a selected aircraft.
- Tests: new `tests/test_approach.py` (18), scope and selector tests; `python -m pytest -q tests`: 276 passed, 1,140 subtests. Schema-13 fixtures still continue bit-identically.
- Report: `docs/reports/2026-11-20-approach-integration.md`.

## 2026-11-20 — Rendering & gameplay milestone, increment 3: Tower gameplay on the airport surface

- Live Tower sessions play on the real `AirportSurface` at the 10 Tower-playable airports; the radar draws the same surface object the aircraft move on. Tower is refused (greyed out in setup, with the validation reason) at the five `critical_failure` airports; classifications unchanged. Approach and En-route unchanged.
- `atc/surface/ground.py` (new): smooth movement along route geometry (distance along a path, chord heading, 20°/s), context-based speed (area × category, curvature, braking to slower areas and stops; defaults in `surface_movement`, `data/gameplay_profiles.json`), clearance limits (holding bar −10 m, uncleared crossings, occupied runway, awaiting stand, ATC hold), safety stops (60 m on path; one aircraft per intersection, junction nodes within 25 m grouped), event-driven per-runway occupancy, stands.
- Router additions (same search and rules): routes from a mid-route node with a heading, nearest-N stand searches, vacate routes, joined re-routes; `lineup_edges` persisted (multi-edge line-ups were lost by `from_dict`).
- Arrivals: exit chosen from the validator's exit set by rollout distance, skipping exits blocked by traffic; nearest compatible free stand proposed; ATC assigns (unknown-size stands selectable, incompatible never offered). Departures: automatic shortest route to the chosen runway; re-route to another runway, turn-round when stopped; crossings need clearance; line-up/take-off/crossing clearances reserve the runway.
- Save schema 14: `airport_layout` record + surface state (ids only, re-checked on load; other layout versions refused). Schema-13 position saves open on the schematic layout and continue bit-identically to the previous release (fixtures written by b9bee29 in `tests/data/legacy`).
- Defects found while testing, fixed before commit: a junction-zone boundary test that let an aircraft stopped on the boundary enter next tick; landing exits leading head-on into aircraft waiting to cross (runway blocked until ATC acted) — exits with a blocked way off are now avoided; touchdown computing stand routes from every exit (2.6 s ticks at EDDF) — first usable exit, nearest-stand search (≤ 70 ms); intersection nodes a few metres apart treated separately (two aircraft merging through one intersection); "hold position" recomputing its stop point every second (never stopped); aircraft slowing only after entering a slower area; a crossing aircraft stopping on the runway behind a queue (now: enter a crossing or intersection only when the way out is clear); re-routes running straight back into the aircraft blocking them (now: first avoid edges where other aircraft are).
- Known: head-on queues can gridlock when traffic is cleared without sequencing (YSSY in the 30-minute measurement); nothing unsafe happens, but resolution is the player's and may be impossible once queues form. Closest taxiing pairs 39–70 m (parallel lanes / shallow merges).
- Tests: new `tests/test_ground.py` (32 tests), live-Tower rendering, workstation and legacy-fixture tests; `python -m pytest -q tests`: 256 passed, 1,083 subtests (was 221 / 1,125: the all-hubs flight test no longer generates Tower flights at the five refused airports and asserts the refusal instead).
- Report: `docs/reports/2026-11-20-tower-gameplay.md`.

## 2026-11-19 — Rendering & gameplay milestone, increment 2: airport rendering

- `atc/ui/airport_layer.py` draws the AirportSurface (single geometry source): runways to width with designators, taxiways and taxilanes, aprons, terminals, stands, holding bars, taxiway names, stand and gate numbers, runways in use, optional inferred-element highlighting, the approximate-data notice and OSM attribution. Level of detail by pixels per metre; labels culled to the view and placed without overlaps.
- Cache: static pixmap with a half-view margin, keyed by size, DPR, scale, theme and display flags; pans inside the margin shift the blit, zoom animations scale it, ticks never redraw it. `RadarView.set_surface()` attaches the layer and adds a 1 NM zoom step; the schematic Tower map is unchanged.
- Not enabled in live Tower sessions: aircraft still move on the schematic layout until increment 3, and the real map under them would be misleading. The `highlight_inferred` setting exists; its Settings checkbox waits for increment 3.
- Defects found while testing, fixed: merged-path stroking took 175–850 ms per redraw at EDDF (replaced by per-edge culled polylines and the margin cache); the upright-text normalisation for runway designators was wrong; two hold bars had zero length because a geometry point duplicated the hold node, and VIDP H4 sits on a node with only zero-length edges (orientation now taken from the first point actually away from the node; every hold at all 15 airports draws).
- Verification: 36 offscreen screenshots (10 airports × 3 zoom levels, plus inferred and ocean variants) in `docs/reports/assets/airport-rendering/`; report `docs/reports/2026-11-19-airport-rendering.md`. The alignment test samples every runway of every playable airport against `RadarView.to_screen`. EDDF: cached frame 4–14 ms, 0 redraws over 40 pan steps, static redraw 115–265 ms after a zoom step.
- No gameplay, routing, layout data, runway configuration or save changes; classifications unchanged.

## 2026-11-19 — Importer fix: complete runway-access sides (builder 1.0.1), FAOR limitation documented

- Root cause: `analyse_access` recorded each branch's edge before hold synthesis and stand links split edges, so 6 of 850 accesses exported an empty edge id for a side (VTBS 3, VVTS 1, WSSS 2; 5 crossings unusable). Fix: re-derive access branches from the final graph as the builder's last step. New rule in `schema.check_document`: an access must give the side of every taxiway at it. The runtime geometry fallback added in increment 1 is removed.
- Rebuilt all 15 airports from the cached OSM state with the fixed builder: only VTBS, VVTS and WSSS change, so only those were re-imported. Diff review: in each file only `runway_access` changed (empty ids filled), plus `builder_version`/`built_at` in provenance; edges, nodes, holds, stands, inferred elements, runways, status, Tower availability and approximation counts are identical. Layout versions: VVTS `1a963c1ea7e3` → `b266349379ee`, WSSS `2a47b049e6e2` → `847d1f78bb6e`, VTBS `4189a8f2179c` → `3bba230a09ef`.
- Routing coverage re-run: gap sets identical at all 10 playable airports; the baseline changes only in the two layout versions. Validation report and the three plots regenerated.
- FAOR (decision: OSM correction, no inferred crossing): documented as a known airport-data limitation with a correction proposal naming the OSM ways (`docs/OSM_CORRECTIONS.md`); not submitted to OSM (needs a contributor account and usable evidence). Departures from 03R/21L stay unavailable; the exact unreachable set stays in the baseline.
- Tests: a new importer test fails on builder 1.0.0 and passes on 1.0.1; schema test for incomplete sides; shipped-data test that every access lists every taxiway.

## 2026-11-19 — Rendering & gameplay milestone, increment 1: runtime surface model and safe taxi routing

Decisions (Product Owner): multi-runway data model now, hybrid runway configuration next milestone; basic ground conflicts (≈60 m in-trail, one aircraft per intersection) later in this milestone; no pushback; conservative stand-size heuristic marked approximate; Approach/En-route stay available at the five critical airports with a "runway geometry unverified" notice; automatic shortest route. Work is committed directly to `main`.

### Built (no gameplay, rendering or save changes; no data or classification changes)

- `atc/surface/surface.py`: `AirportSurface` from a layout file in World coordinates (same projection as the radar); runways, graph, holds, runway access, stands, capabilities, polygons, gates; status and provenance unchanged. Stand wingspan heuristic with recorded basis; unknown is never unlimited.
- `atc/surface/routing.py`: `TaxiRouter` over (node, incoming edge, P, C). The review found (node, incoming edge) insufficient: hold-short and crossing-vacate rules depend on the path behind the aircraft. P/C masks make every rule local to a step. A* for single routes, Dijkstra for all ends; `TaxiRoute` with events (taxiway, hold_short, cross_runway, vacated, holding_point, stand), crossing records, line-up geometry and id-only serialisation.
- `atc/surface/safety.py`: independent `check_route`. `atc/surface/coverage.py` + `tools/routing_baseline.py`: exhaustive coverage and the reviewed baseline.

### Defects found by the independent checker and the A*/Dijkstra comparison, fixed

- Zero-length stand lead-ins (stand mapped on the taxilane) gave the router and checker different arbitrary headings; edges under 1 m now have no direction in both.
- Goal nodes were not expanded, so in an all-ends search the entry of one runway end blocked crossings on the way to another (SBGR 10R unreachable from all 208 stands; now 0 gaps).
- The crossing penalty was skipped at any goal node, so crossings at another end's entry were free in all-ends searches (181 routes at EDDF, 286 at KATL differed from single-route A*; now identical).
- Route events announced a hold-short at the exit's vacating hold for a crossing further on; hold-short now comes from the crossing record (last protecting hold before it).
- Leaving a stand, angled lead-ins needed > 120° turns that are in reality a pushback; that one turn is not limited (pushback is not modelled). Turning into a stand remains limited.
- Found in the data: 6 of 850 runway-access side lists are incomplete (importer export defect, see AIRPORT_DATA.md). Compensated at runtime from geometry, recorded in `sides_from_geometry`; not changed in the files.

### Results

- Full coverage on the 10 playable airports: 14,664 departure routes and 134,273 exit-to-stand routes, all safe. Gaps: VVNB 15, RJTT 16, FAOR 410 departure pairs (FAOR: lens-shaped crossings of 03L/21R), all explained by the turn limit and fixed in the baseline.
- Performance: single departure route EDDF median 7 ms (p95 23, max 63), KATL 6 ms (p95 18, max 28); all-ends search EDDF ≈ 110 ms.
- `python -m pytest -q tests`: 206 passed, 1,115 subtests (3 min 35 s; the coverage test runs in parallel in about a minute).

## 2026-11-19 — Importer milestone closed: reproducibility, report assets, official-reference layer

Product Owner approved the importer milestone and set the rules for official references (see DATA_SOURCES.md).

- Reproducibility: `import_osm_airport.py --replay` re-downloads the OSM state recorded in a layout's `osm_base` (Overpass `[date:...]`). Replaying VVTS and VVNB from scratch produced identical `layout_version`s. Raw downloads stay uncommitted.
- Report images moved to `docs/reports/assets/airport-validation/` (one per airport, no duplicates) and saved with a fixed palette built from the legend colours: 4.7 MB → 1.3 MB with exact colours and full geometry (an adaptive palette was rejected because it merged the rare legend colours).
- Official-reference layer `data/airport_references/` with README: required publication/licence fields enforced by the loader; official values are withheld from the ODbL layout files (only difference, tolerance, result and source are kept); a test forbids committing a reference whose licence is unreviewed. None transcribed yet; priority VHHH, VTBS, OMDB, KJFK, KATL.
- Classifications unchanged (10 approximate, 5 critical failure, 0 verified) and all 15 `layout_version`s identical to the milestone commit. `pytest`: 172 passed.

## 2026-11-19 — Realism phase, increment 2: airport layout importer and validation (no gameplay change)

Scope agreed with the Product Owner: importer and validator only, run against all playable hubs, with a validation report for review before any rendering or gameplay integration. The game does not read the new files yet. Kept separate from increment 1 (committed on branch `realism-phase` as its own commit).

### Built

- `atc/airportdata/` (Qt-free): `overpass` (fetch + cache with query hash and OSM data timestamp), `build` (OSM → node graph with topology repair; every inference goes through one recording function and is flagged approximate), `export` (junction-to-junction graph, polyline geometry, no merging across approximate/mapped boundaries), `validate` (critical / warnings / missing details; per-comparison reference source), `references` (official reference files preferred, OurAirports secondary), `schema` (schema 1, content-hash `layout_version`, structural and referential checks), `geo`.
- Tools: `import_osm_airport.py` (any ICAO codes or `--hubs`), `validate_airports.py` (re-validates shipped files, writes the dated report, JSON and plots, including a zoomed plot for every located critical finding), `plot_airport_layout.py` (review plots, not the game renderer).
- Data: `data/airports/<ICAO>.json`, `README.md` and the full ODbL 1.0 text. About page credits OSM/ODbL. `docs/AIRPORT_DATA.md` documents rules, thresholds, statuses and format; `docs/DATA_SOURCES.md` adds the source and a licensing compliance checklist with open questions (not legally reviewed).

### Defects found while checking real airports, all fixed and covered by tests

- Overpass returns tagged nodes and then untagged skeleton copies; the parser let the copy overwrite the tags, so every mapped holding point, gate and stand node lost its tags (VVTS: 17 mapped holds read as 0).
- Edge splits left stale spatial-index entries; later stands and holds on the same taxiway were silently skipped (VVTS operational stands 88 → 99 after the fix).
- A walk from one runway counted a hold that belongs to the neighbouring parallel runway. Holds now serve only the runway whose centreline they are nearest to.
- Rapid exits mapped as lead-off lines that fork on the runway pavement had no place for a hold (VTBS six, WSSS one false critical). Forks inside the pavement now continue to every outward branch.
- Links between two runways inside their intersection area (RJTT 04/22 × 16R/34L) were reported as unprotected; now classified `runway_link`.
- Undesignated runway pieces were discarded, shortening runways (VIDP 11R/29L 2,326 m instead of 4,430 m). Pieces on a designated runway's axis that continue it are merged (OSM geometry only, recorded as approximate).
- A reference that contradicts itself (OurAirports stated length vs its own end coordinates; VIDP, OMDB) is flagged `reference_inconsistent`; the length check accepts agreement with either figure and says which, the position checks still decide.
- Connectivity checks counted only runways that passed geometry, so a geometry failure also produced a misleading "0 operational stands"; connectivity now runs on every runway present in both sources.
- The builder iterated a set of strings, so `layout_version` changed between processes (Python hash seed). Fixed; a test builds a five-runway fixture under eight seeds and fails without the fix.
- Runway designators (magnetic) were compared with true headings at 15°; São Paulo's ~21° variation produced four false mismatch warnings. Only mismatches above 30° are now reported.
- Taxiway ways drawn on top of a runway centreline (KJFK, EDDF, YSSY ×25) were reported as "ends 1.4 m from the runway"; the warning now says they overlap the runway and are left unconnected because their role is ambiguous.

### Results (report `docs/reports/2026-11-19-airport-validation.md`)

| Airport | Status | Tower | Reason for critical failure |
| --- | --- | --- | --- |
| VVTS, VVNB, WSSS, RJTT, VIDP, EGLL, EDDF, YSSY, FAOR, SBGR | approximate | allowed | — |
| VTBS | critical failure | disabled | OSM still tags runway 02L/20R as under construction; the reference lists it open. |
| VHHH | critical failure | disabled | OSM 07C/25C is 4,221 m and 07L/25R 3,971 m (runways are 3,800 m): pieces carried over from the 2022 redesignation / displaced-threshold segments. Needs the Hong Kong AIP. |
| OMDB | critical failure | disabled | OSM lengths agree with the reference's stated lengths (within 0.3 %), but the reference's own end coordinates are about 850 m too close together; positions cannot be settled without an official reference. |
| KJFK | critical failure | disabled | 04L/22R end 22R is 223 m from the reference, which is itself inconsistent (a displaced threshold is likely). |
| KATL | critical failure | disabled | 09L/27R end 27R is 151.9 m from the reference (tolerance 150 m); all other checks pass. The tolerance was not loosened. |

None is `verified` (no official reference). Data: 15 files, 9.4 MB; 4,361 stands mapped, 4,270 operational; 2,325 holding points mapped, 212 synthesised.

### Tests and checks

- `python -m pytest -q tests`: 169 passed, 1,075 subtests. The 28 new airport-data tests use synthetic OSM fixtures and cover every inference rule, each critical code, the reference-source records, versioning, hash-seed independence and all shipped files.
- The review plot of every airport was inspected; for VVTS, VVNB, WSSS, VTBS and RJTT, each critical finding was also checked on a zoomed plot before deciding whether it came from the data or the code.

### Not done / limits

No official reference transcribed (FAA NASR download and index refused automated requests: 503/403); see the report for per-airport results and `docs/AIRPORT_DATA.md` "Open items".

## 2026-11-19 — Realism phase, increment 1: communications panel and heading vectors

Phase plan (agreed with the Product Owner 2026-11-19): (1) comms panel, (2) heading vectors, (3) airport layout model + OSM importer + validation, (4) multi-runway hybrid configuration, (5) real FIR boundaries and neighbour handoffs, (6) persistence and verification. Decisions: OSM (ODbL) and VATSpy (CC BY-SA 4.0) are candidate sources, with a licensing compliance review before public release; en-route play is a ~200 NM sector of the real FIR with real neighbour handoffs where the real boundary is inside it and labelled approximate internal sectors elsewhere; runway crossings need explicit clearance in Realistic and are automatic in Arcade/Standard; airports whose critical geometry or connectivity cannot be validated get no Tower play until fixed.

### Communications panel

- Root cause: the stored log and the row order were already chronological (oldest first). The panel rebuilt its whole document with `QTextBrowser.setHtml` on every refresh; that resets the scroll position to the top and the old code only restored it when the reader was already at the bottom. A reader scrolled to 402 px was thrown back to 0 (oldest messages) on the next transmission, and every tick re-rendered the whole transcript.
- Fix (UI layer, `atc/ui/comms.py`): `CommsLog` mirrors `communication_log` one row per entry, matched by object identity (no save-format change). New entries are appended at the bottom, aged-out entries removed from the top, and only rows whose state changes are restyled. The view follows new messages only while the reader is at the bottom; otherwise the top visible row is anchored, so additions, removals and the filter don't move the reader, and a "↓ N new messages" button appears. New rows are marked NEW for 8 s (or until read); "reply needed" rows keep their highlight. All 100 retained entries are shown (previously the last 60).
- Defect found during verification: rows removed on a session switch were only scheduled with `deleteLater` and stayed painted over the new transcript. They are now hidden immediately; the session-switch test now checks the painted widgets, not only the row list.

### Heading vectors

- Root cause: the radar drew only the one-minute track leader; the heading field had no connection to the radar.
- The selected aircraft shows its instructed heading as a dash-dot line with an arrowhead and an `HDG nnn L/R` label. While the heading field is being edited, a dotted `PREVIEW` line shows the prepared heading and updates on every change. Issuing turns the preview into the assigned vector; Escape cancels the preview (a second Escape deselects). Changing aircraft never carries a preview over, and programmatic syncs of the field never create one. Works in Approach/Departure and En-route; Tower has no vectors.
- Length = distance flown in N minutes at ground speed (Settings: 1–5 min, default 2), clamped to 70 px minimum and 40 % of the radar's short side, so it is legible at every zoom (`viewmath.heading_vector`, Qt-free). Optional setting: show vectors for all turning aircraft (off by default to avoid clutter).
- The vector shows the controller's instruction, not a misread value from a Realistic-mode readback error; the error remains visible as the track diverging from the vector.
- Fixed an inconsistency found while adding the L/R label: for an exact 180° change the phrase said "turn right" while the aircraft turned left. Dynamics, phraseology and the radar now share `navigation.turn_delta` / `turn_direction`.
- New theme key `vector` in all three radar themes; help topics updated.

### Validation

- `python -m pytest -q tests`: 141 passed, 1,045 subtests (was 130). New tests cover chronological append-only rows, follow-at-bottom, reader anchoring with the new-messages button, trimming from the top, filter and markers, session switch, vector direction for every 15°, zoom clamping, turn-direction agreement, the preview → assigned lifecycle in Approach and En-route, Tower exclusion and misread readbacks.
- Offscreen workstation screenshots (with system fonts) checked by eye for Approach (VVTS) and En-route: the preview, assigned vector, route line and track leader are distinguishable; the aircraft visibly turns into the vector; the comms transcript reads oldest→newest with the open request at the bottom.
- Not verified: a hand-played session in the interactive window; mouse-wheel scrolling of the comms panel by a person.

## 2026-11-17 — Installer location moved to the project's main folder

- `build_release.ps1` now compiles the installer directly to `ATC-Simulator-Setup.exe` in the project's main folder and removes any `dist\installer` copy; `-OutputDirectory` still selects another location. `installer/ATC-Simulator.iss` uses the same default. The file is listed in `.gitignore`.
- This replaces the `E:\ATC` destination described in the entry below.

## 2026-11-17 — Version 0.2.0: UI redesign, operational positions, audio, content expansion

- Replaced the single-screen prototype UI with a menu-driven application: main menu, session setup, settings, help, about and a position-specific workstation (`atc/ui/` package). Added a 12-step guided tutorial and 12 in-game help topics.
- Added `SessionConfig` and `PositionSession`: game mode, difficulty, density, weather, time of day, duration and advanced overrides are resolved into simulation rules; Tower, Approach/Departure and En-route have their own traffic, ownership, commands, transfers, objectives and scoring on 15 hubs built from OurAirports runway data.
- Rewrote the radar with three complete themes, de-cluttered data blocks, conflict rendering, panning and cursor-anchored zoom in whole-NM steps (`RANGE 40 NM · 100%`).
- Added the audio system: generated alert tones, text-to-speech pilot transmissions, priority queueing and audio settings. Added a reviewable communications panel with "reply needed" highlighting.
- Expanded content to 72 aircraft variants, 55 airlines, 395 fleet rows (363 labelled estimates) and estimated route networks with 2,899 pairs; added `tools/author_estimated_content.py` as their editable source. 67 authored pairs are excluded and recorded because no modelled aircraft passes range or runway screening.
- Fixes found by the new tests: runway surface spellings such as `ASPH` were rejected by the compatibility screen (Delhi had no usable runway); altitude clearances read "80 thousand feet"; en-route aircraft offered just outside the boundary were transferred out immediately; airlines with both passenger and freighter aircraft ignored the night cargo factor; two implausibly short cargo/passenger pairs near Hong Kong were removed.
- Save schema 13 persists the session configuration, statistics and per-aircraft control state; schemas 1–12 still load. Autosave on leaving a session provides *Continue* on the main menu.
- Release pipeline: `build_release.ps1` now writes the installer to `E:\ATC\ATC-Simulator-Setup.exe` (`-OutputDirectory` to change), fails clearly when the destination is unavailable, runs a packaged `--self-test` and verifies the copied file by hash.
- Validation: 130 tests / 1,045 subtests pass (`unittest` and `pytest`). Release build passed; installer 44,999,493 bytes at `E:\ATC\ATC-Simulator-Setup.exe`. Packaged self-test: main menu shown, three positions started, 10 tone files loaded, tone playback and speech started. Installer smoke test passed silent install, upgrade, installed-copy self-test, launch and uninstall with an external save preserved.
- Not verified: nobody listened to the audio or played a session by hand; the interactive installer wizard and shortcuts were not inspected. See `docs/reports/2026-11-17-ui-content-audio-positions.md`.

## 2026-11-16 — Route-level fleet constraints and traffic diversity

- Re-reviewed the route catalog and removed two VietJet HAN–DAD records whose cited source only supported SGN–DAD. Replaced them with documented VietJet SGN–SIN/SIN–SGN services and added Emirates OMDB–VVTS/VVTS–OMDB service.
- Enforced route-specific variant restrictions so the newly documented Emirates Vietnam service can only generate the A350-900. Route selection now weights published daily frequency where available; missing frequencies retain a neutral scenario weight of one. Aircraft variants remain weighted by dated operator fleet counts.
- Expanded the coverage report with airport/type and operator-country distributions, operator variant counts, route compatibility checks, traffic frequency breakdowns and session-repetition measurements.
- Validation: 49 tests and 12 route subtests pass. Across 100 seeds/800 generated contacts: 12 directed routes from 4 operators across 4 airport pairs were eligible, 100 unique session compositions and 24 first-contact compositions were observed, with zero invalid generated contacts. The Windows release build succeeded; installer install/upgrade/launch/uninstall smoke passed and preserved the external save sentinel.
- Limitations: data-driven VVTS traffic still has only four operator route networks; the wider airline and airport catalogs do not yet participate in global traffic generation. Session date/history, actual timetables, cargo/GA traffic, cross-session anti-repetition and temporal fleet filtering remain outstanding.

## 2026-11-16 — Weather-driven runway operations

- Added four authored VVTS weather presets with wind, visibility and precipitation; the workstation can switch conditions during play.
- Runway direction now follows headwind using surveyed runway endpoint headings when available. Taxi/takeoff/landing commands use the active runway and heading; a runway change waits until occupancy clears.
- Reduced supplemental traffic targets and increased arrival spacing for low visibility or precipitation. Session schema 11 persists weather selection and active/pending runway configuration, with older saves migrated to the default scenario weather.
- Validation: 45 automated tests pass, including runway selection, capacity effects, occupancy-delayed changes and weather save/load consistency. Offscreen Qt weather-control smoke passed. `build_release.ps1` produced the onedir executable and installer; Windows installer smoke passed install, upgrade, launch, uninstall and external-save preservation.
- Limitations: weather presets are scenario-authored gameplay values; runway choice is constrained to 07L/25R because only those ends have taxi routes in the prototype. The traffic-capacity factor only affects dynamic supplemental traffic, not authored schedule arrivals. This is not a weather engine or published runway-procedure model.

## 2026-11-16 — Live arrival sequencing assistance

- Replaced the hard-coded arrival-order text in the workstation with a live sequence from current VVTS-bound tracks.
- Added ETA estimates from radar distance and ground speed, coarse wake-category spacing, reduced-visibility spacing increase, and a runway-occupancy delay for the first arrival slot.
- The ARR/DEP view shows up to four sequenced arrivals with ETA and estimated queue delay; tower view shows the first three arrivals alongside runway state.
- Validation: 43 automated tests pass, including ordering/filtering, wake spacing, reduced visibility, runway occupancy and prior simulation/data checks. Qt offscreen interaction refreshed ARR/DEP, Airport and FIR views without errors.
- Limitation: straight-line ETA and simplified wake spacing are prototype assistance only; no published arrival tracks, wind-corrected trajectory, runway occupancy time model or regulatory separation minima are represented.

## 2026-11-16 — Global aviation data and Windows distribution foundation

- Reviewed the existing datasets and generation path: six generic aircraft profiles, seven airlines without fleet composition, eight synthetic regional airport coordinates, three illustrative scheduled flights, and supplemental traffic hard-coded to A320. The system did not enforce operator fleet or airport compatibility.
- Replaced the aircraft sample with 43 variant profiles spanning 11 manufacturers/21 families and nine operational categories. Performance and runway values are explicitly estimated for gameplay.
- Added 15 airline/operator identities across 12 countries; 24 source-dated fleet assignment rows, with 20 eligible rows across five operators; 10 operator-published directed routes across four airport pairs. Unknown fleet quantities/subtypes are excluded from weighted generation rather than guessed.
- Imported 86,368 OurAirports airports and 48,430 runway records into indexed SQLite; 47,359 runways are marked open. Import metadata retains public-domain license, retrieval date, input SHA-256 hashes and an accuracy disclaimer.
- Supplemental traffic now chooses a published VVTS-related route, weighted by eligible airline fleet counts. It rejects insufficient-range or runway-screen failures, applies variant climb/descent data and can be reproduced from a saved seed. Corrected SIA sample aircraft types from B738 to A359 and aligned the timed FIR flight with the published SIA route/fleet records.
- Added coverage reporting and tests for global airport lookups, runway screening, fleet/route eligibility, save/load scope restoration and seed variation. Save schema 10 preserves session seed and aircraft variant.
- Added application icon/version metadata, an Inno Setup installer definition and `build_release.ps1`; quick development builds remain separate.
- Validation: 40 automated tests pass. `python tools/report_aviation_data.py` tested 100 seeds and generated 800 contacts; 16 distinct first-contact compositions appeared with no invalid fleet references. PyInstaller built the Windows onedir executable and Inno Setup 7 compiled `ATC-Simulator-Setup.exe`. The packaged Windows smoke test installed, upgraded, launched for five seconds, uninstalled, and confirmed the external save sentinel remained intact.
- Build artifacts: `dist/ATC-Simulator/ATC-Simulator.exe` and `dist/installer/ATC-Simulator-Setup.exe`. Release logs are written to ignored `build/logs/`.
- Limitations: generated traffic currently uses three route operators and four airport pairs. No global taxiways, stands, gates, procedures, capacity, time-of-day schedule, historical fleet selection, persistent cross-session anti-repetition history, or geographic radar projection are present. See `docs/DATA_SOURCES.md` for data status.

## 2026-11-16 — Foundation and first workstation prototype

- Inspected the repository: no source files or prior commits were present.
- Confirmed target from Product Owner: Windows PC `.exe`.
- Selected Python 3 + PySide6 for rapid desktop radar/workstation development; PyInstaller is available for the Windows bundle. No standalone game engine or .NET SDK was installed in the environment.
- Implemented independent simulation state, deterministic local VVTS sample traffic, aircraft motion, heading/altitude/speed commands, text readbacks, conflict estimate, radar targets/labels, strips, selection, pause, traffic add and range control.
- Added JSON sample data for VVTS airport conditions/configuration, airline names/designators/radiotelephony callsigns, aircraft movement profiles and the morning traffic scenario.
- Added project documentation and simulation unit tests.
- Validation: all 7 simulation unit tests passed; Python compile checks passed; the PyInstaller Windows onedir build completed successfully; the packaged `.exe` remained running during a 5-second startup check and the bundled scenario data was present.
- Build output: `dist/ATC-Simulator/ATC-Simulator.exe` plus runtime/data files in the same folder. The executable is 1.7 MB; the full distributable folder includes Qt and Python dependencies.
- Build caveat: this host blocks direct PowerShell script execution, so the documented direct PyInstaller command was used successfully. The equivalent `build_windows.ps1` command is checked in for environments where scripts can run.

## Known remaining work

- Current prototype is not the complete feature set in the Master Project Brief. See roadmap and README for staged work and limitations.

## 2026-11-16 — Session save/load

- Added versioned `.atc` save files containing simulation clock, pause/speed, weather, aircraft state/history, selection, and key radar/workstation view settings.
- Saves use atomic replacement; loads validate schema, bounds, callsign uniqueness and histories before applying state, so invalid files do not partially overwrite a live session.
- Added Session menu, `Ctrl+S` / `Ctrl+O`, source-data provenance documentation and a phase report.
- Validation: all 10 unit tests passed, including round-trip and invalid-file protection; Python compile and offscreen Qt menu smoke checks passed; PyInstaller rebuilt the Windows onedir package; the packaged `.exe` remained running during a 5-second startup check and bundled scenario data was present.

## 2026-11-16 — Fixed-step motion and route navigation

- Corrected aircraft position integration: knot velocity is converted from NM/minute to movement per one-second simulation step; conflict projections continue to use NM/minute.
- Added data-backed sample waypoints, multi-leg follow-route behavior, direct-to amendments, route/vector navigation state, and switching back to vector instructions with heading clearances.
- Radar highlights the selected aircraft's active route. Save format v2 stores navigation state and migrates v1 sessions.
- Validation: all 14 unit tests passed, including one-second distance, route completion, vector override, v1 migration and save round-trip; Qt route-control and save/load workflow smoke checks passed; Python compile check passed; the Windows onedir package rebuilt and the `.exe` remained running during a 5-second launch check with navigation data bundled.

## 2026-11-16 — Predictive separation alerts

- Replaced mixed-time horizontal/vertical checks with synchronized trajectory samples at 15-second intervals over 12 minutes.
- Alerts now report predicted loss-of-separation time, horizontal distance and vertical separation; pair evaluation can return multiple conflicts.
- Validation: all 16 unit tests passed, including approaching traffic and a different-time horizontal/vertical case; Qt alert-panel smoke check and Python compile passed; Windows package rebuilt and `.exe` launch checked for five seconds.

## 2026-11-16 — Operational scope selection

- Added data-backed Single Airport, ARR/DEP and Ho Chi Minh FIR mode definitions, each with a distinct scenario bank and radar range.
- Airport mode loads 7 close-in tower tracks; ARR/DEP loads 11 approach tracks; FIR loads 8 multi-airport arrival, departure and en-route tracks plus a regional airport layer.
- Scope switching resets into a new scenario and updates station, responsibilities, map range, airport/sector information and traffic counts. Session schema v3 stores and restores scope.
- Validation: 19 unit tests passed, including mode profile/reset, and an offscreen UI workflow switched scopes, saved FIR, switched away, then restored the FIR scenario and range.
- Validation: 19 unit tests passed, including mode profile/reset, and an offscreen UI workflow switched scopes, saved FIR, switched away, then restored the FIR scenario and range. PyInstaller rebuilt the app; the packaged executable remained running during a 5-second launch check, and all mode/scenario assets were present.
- Limit: these are initial operational slices. Surface/taxi/runway clearances and FIR handoffs/sector ownership are still required before the scopes meet the full brief.

## 2026-11-16 — Single Airport surface operations

- Added surface-domain aircraft, four stand/taxi/hold-short routes, route-origin validation and rate-limited taxi movement.
- Added hold-short and runway-clearance rules, a runway occupancy lock, takeoff roll/climb-out, conditional landing clearance, touchdown and taxi-in.
- The tower scenario now starts with two parked aircraft and an inbound aircraft established for landing. The UI exposes taxi/takeoff/landing controls by selected aircraft state and plots taxi paths/targets.
- Save schema v5 persists surface-domain, landing-clearance, runway assignment and runway occupancy state; prior schema migrations remain covered.
- Validation: all 26 simulation tests passed; Qt smoke workflows completed taxi → hold-short → takeoff and landing → touchdown → taxi-in. PyInstaller rebuilt the Windows onedir package successfully; the packaged `.exe` remained running during a 5-second startup check and all 9 bundled data files were present.
- Limit: sample surface graph and runway are synthetic; no ground vehicles, conflict-free taxi routing, complete capacity model or authoritative airport geometry.

## 2026-11-16 — Difficulty and conflict-alert settings

- Added Arcade, Standard and Realistic alert profiles and editable Custom horizontal separation, vertical separation and prediction horizon controls.
- Conflict prediction now reads the active profile; loss/warning severity follows its configured thresholds. Version 6 session files preserve settings and migrate schemas 1–5 to Standard.
- Validation: all 28 unit tests pass, including custom range validation and save/load of settings; Python compile and offscreen UI preset/custom interaction checks passed. PyInstaller rebuilt the Windows onedir package; its `.exe` remained running during a 5-second startup check and all 9 data files were bundled.

## 2026-11-16 — Delayed pilot readbacks

- ATC clearances now enter a bounded radio history and schedule an AI readback after a deterministic 2–5 simulated seconds; readbacks appear in the workstation communication panel when due.
- Save schema v7 preserves communication history and queued readbacks, migrates versions 1–6, and validates pending aircraft references and timing before restoring.
- Validation: all 30 unit tests pass, including delay timing and save/load of a pending readback; Python compile and offscreen readback UI checks passed. PyInstaller rebuilt the package and its `.exe` remained running during a 5-second startup check with all 9 data files bundled.

## 2026-11-16 — FIR sector ownership and handoffs

- Added a data-backed synthetic three-sector FIR structure. Aircraft retain sector ownership after crossing a boundary until the controller accepts the offered transfer.
- Added sector load summary, selected-track handoff controls and save schema v8 migration/persistence for owner and pending offer.
- Validation: all 32 simulation tests pass, including boundary crossing, explicit transfer acceptance and saving/restoring a pending handoff; Python compile and offscreen UI smoke checks passed. PyInstaller rebuilt the Windows package; its `.exe` stayed running during a 5-second startup check and all 10 data files were present.

## 2026-11-16 — Date-aware fleet and route eligibility

- Added explicit date-window filtering for route service and dated aircraft fleet assignments. The session calendar advances with simulation time, appears in the workstation header, and is persisted in save schema v12; fleet `as_of` snapshots are deliberately not treated as inferred introduction/retirement dates.
- Added a sourced THAI 2025 year-end fleet snapshot and its first A321neo service date. Added the BKK–SGN scheduled route, restricted to A320-200 equipment based on the referenced schedule data. Airline annual-report route evidence and third-party schedule equipment evidence are distinguished in data provenance.
- Added date eligibility regression tests. `python -m pytest -q`: 51 passed, 14 subtests passed. `python tools/report_aviation_data.py`: 44 aircraft variants / 11 manufacturers / 21 families; 15 operators; 32 fleet assignments (28 generation eligible); 14 route records; 100 seeds produced 100 distinct session compositions and zero invalid generated contacts.
- Limit: the UI displays the operational date but does not yet provide a date picker. Fleet snapshots are not a complete historically intervalized global fleet; estimated gameplay performance and approximate airport compatibility remain unsuitable for dispatch planning.
- Release validation: `build_release.ps1` passed all 51 tests and generated `dist/installer/ATC-Simulator-Setup.exe`; the installer smoke test passed install, upgrade, launch, uninstall and external-save preservation. An offscreen Qt smoke check confirmed the date label renders.
