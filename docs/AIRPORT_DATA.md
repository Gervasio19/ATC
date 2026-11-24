# Airport surface layout data

How airport layouts are imported, what the importer may infer, how they are validated and what the
statuses mean. Code: `atc/airportdata/` (Qt-free). Tools: `tools/import_osm_airport.py`,
`tools/validate_airports.py`, `tools/plot_airport_layout.py`. Data: `data/airports/<ICAO>.json`.
Latest report: `docs/reports/2026-11-19-airport-validation.md` (plots in `docs/reports/assets/airport-validation/`).

Status of this component (2026-11-20): imported, validated, rendered on the radar and used by Tower
gameplay at the 10 Tower-playable airports (aircraft taxi, hold, cross and occupy runways on these graphs).
Approach uses the runway geometry of every airport where at least one runway passed the geometry checks
(14 of 15; not OMDB); runways that failed them are excluded per runway (VHHH 07C/25C and 07L/25R, KJFK
04L/22R, KATL 09L/27R). The runway-end position is the end of the mapped centreline (no displaced
thresholds in the data).

## Pipeline

1. **Fetch** (`overpass.py`, developer tool only). One Overpass query per airport selects the OSM
   aerodrome tagged with the ICAO code and every runway, taxiway, taxilane, apron, terminal,
   parking position, holding position, gate and stopway inside it (falls back to a bounding box when no
   aerodrome carries the ICAO tag; the file records which). The raw response is cached in
   `build/osm_cache/` with the endpoint, query, query hash and Overpass `timestamp_osm_base`.
2. **Build** (`build.py`, `export.py`). OSM ways become a node-to-node graph in a local metre plane;
   topology is repaired under the rules below, every inferred element recorded; the graph is then
   collapsed to junction-to-junction edges with polyline geometry.
3. **Validate** (`validate.py`, `references.py`). Runways against the reference, then connectivity,
   runway protection and completeness. Result in the file's `validation` block.
4. **Version and write** (`schema.py`). `layout_version` = `<ICAO>-<OSM data date>-<sha256[:12]>` of the
   content (everything except provenance and validation).

Re-running the importer on unchanged OSM data reproduces the same `layout_version`, independent of the
Python hash seed (tested). Files are written one record per line (`schema.dump_document`) for reviewable diffs.

## Inference rules

The importer infers only where the geometry itself shows the relationship. Everything it does is listed
in the file's `inferred` array (type, position, explanation, OSM ways) and the element is marked
`approximate`. Thresholds are constants at the top of `build.py`.

| Situation in OSM | Rule | Recorded as |
| --- | --- | --- |
| Two same-level ways cross with no shared node | Junction inserted at the true intersection. Not done when either way is a bridge/tunnel or the layers differ (recorded as grade-separated, never connected). | `inferred_junction` |
| Taxiway crosses a runway with no shared node | Crossing point inserted on the runway centreline; it then needs holding points on both sides like any crossing. | `inferred_runway_crossing` |
| Runways cross with no shared node | Intersection inserted. | `inferred_runway_intersection` |
| Taxiway dead end within 5 m of another taxiway | Joined. Never joined to a runway. | `dangling_end_joined` |
| Taxiway mapped to the runway's paved edge | Linked to the centreline only if the end lies within half the runway width + 10 m and the taxiway heads towards the centreline. One-sided, so it can never create a crossing. | `runway_link_inferred` |
| Holding position node not on a taxiway | Snapped (≤ 20 m) only onto a taxiway that leads to a runway access within 400 m and at 25–250 m from that runway's centreline. Otherwise ignored with a warning. | `hold_snapped` |
| Runway access branch with no holding point | A runway hold serves the runway whose centreline it is nearest to, at 25–250 m. A branch leaving the runway that meets no such hold before 320 m, another runway, or the network gets one synthesised at 90 m (75 m for runways narrower than 40 m) on its first leg, or at the first junction if that is at least 25 m out. If neither is possible the access is **unprotectable** (critical). | `hold_synthesised` |
| Stand with a mapped lead-in that shares a node with the network | Used as is (not approximate). | — |
| Stand without a usable lead-in | Linked to the nearest taxilane (preferred) or taxiway within 80 m, never to a runway; the connector may not cross a runway, another taxiway or a terminal outline. | `stand_link_inferred` |
| Stand on an open apron with no taxilane within 80 m | Linked up to 250 m only if the whole connector lies inside the stand's mapped apron (the last 45 m before the taxiway may lie outside, where aprons usually end at the taxiway edge), with the same crossing restrictions. | `stand_apron_link` |
| Runway mapped only as an area | Centreline from the area's principal axis. | `runway_centreline_from_area` |
| Runway centreline split into pieces, some without a designator | A piece is merged into a designated OSM runway only if it lies on that runway's axis (≤ 2°, ≤ 15 m lateral) and overlaps or adjoins it within 60 m. Uses OSM geometry only, never the reference. | `runway_segment_merged` |
| Rapid exit mapped as lead-off lines that fork on the runway pavement | A fork within half the runway width + 10 m is part of the runway area; holds are synthesised on every branch leaving it (branches turning back to the runway are separate accesses). | `hold_synthesised` |
| Taxiway piece between two runways inside their intersection area | Not an access route (no hold can exist there); recorded as `runway_link` in `runway_protection`. | — |
| Taxiway way mapped along a runway centreline (overlapping it) | Left unconnected; warning `taxiway_overlaps_runway`. | — |

Runway designators are magnetic, headings here are true; without declination data only a mismatch above
30° is reported (`runway_designator_mismatch`).

Never inferred: runway crossings without geometric evidence, connections across bridges, links from a
stand to a runway, links that pass through terminals, and runways that are not mapped.

## Validation

### Reference data

Runway geometry is compared with, in order of preference:

1. **Official** values transcribed into `data/airport_references/<ICAO>.json` from the State AIP (AD 2.12
   runway physical characteristics, AD 2.13 declared distances), the aerodrome chart, or the FAA NASR
   for US airports, with publication title, effective date (AIRAC), URL and transcription date.
2. **Secondary**: the bundled OurAirports snapshot (public domain, community data).

When the reference contradicts itself (its stated length differs from the distance between its own end
coordinates by more than the length tolerance), a `reference_inconsistent` warning is raised and the
length check accepts agreement with either figure, recording which; the end-position checks still decide.
Connectivity checks run on every runway present in both OSM and the reference, so a geometry failure does
not hide connectivity problems (or invent them).

Each comparison in `validation.runway_comparisons` records the layout value, the reference value, the
difference, the tolerance and the reference source. No official reference has been transcribed yet
(see "Open items"); all comparisons so far are against OurAirports.

Reference file format:

```json
{"icao": "VVTS",
 "publication": {"title": "Viet Nam AIP AD 2 VVTS", "effective": "AIRAC 2026-11-26",
                 "url": "https://...", "transcribed": "2026-11-20"},
 "runways": [{"designators": ["07L", "25R"], "length_m": 3048, "width_m": 45,
              "thresholds": {"07L": [10.8, 106.6], "25R": [10.8, 106.6]},
              "displaced_threshold_m": {"07L": 0}}]}
```

### Findings

**Critical**: any one makes the layout `critical_failure` (`tower_playable: false`). Since 2026-11-22 the game derives Tower from per-mode capabilities (`atc/surface/capabilities.py`): when the only critical findings are runway-local (`runway_geometry`, `runway_missing`) and every network check passed, Tower is *restricted* to the runways that passed; the classification in the file is unchanged. Any other critical finding still disables Tower. A failing runway is crossed only when its position is reliable (reference ends on the mapped runway); an unreliable one disables Tower; taxiways leading onto a reference runway missing from the layout are closed (`atc/surface/capabilities.py`).

| Code | Meaning |
| --- | --- |
| `runway_missing` | A reference runway is not mapped in OSM. |
| `runway_geometry` | An end is more than 150 m (+ published displacement) from the reference, the true heading differs by more than 2°, or the length by more than 5 %. |
| `runway_unreachable` | A runway has no entry or exit connected to the stands' network. |
| `runway_access_unprotected` | A taxi route reaches a runway without a runway holding point and none can be placed plausibly. |
| `no_departure_end` / `no_arrival_end` | No runway end has a reachable entry within max(400 m, 15 % of the length) of its threshold / no reachable exit beyond 35 % of the runway. |
| `too_few_stands` | Fewer than 8 operational stands (connected and able to reach a departure entry). |
| `malformed_document` | Schema, reference or versioning problem in the file. |

**Warnings**: operational limits that do not invalidate the layout: a runway end without a full-length
entry or without exits (that end is unavailable for departures or arrivals), stands without a
connection or without a route to a runway, network pieces not connected to the main network, runways
mapped in OSM but absent from the reference (excluded from operations), holding positions that could
not be placed.

**Missing details**: descriptive gaps: no official reference, stands or holding points without
designators, gates not mapped or not linkable to stands, no terminal or apron outlines, taxiways without
names. They never affect operational validity.

### Status

| Status | Meaning | Tower |
| --- | --- | --- |
| `critical_failure` | At least one critical finding. | disabled; restricted to the passing runways when every critical finding is runway-local (game capability, not a status) |
| `approximate` | No critical finding; contains inferred operational elements. | allowed, labelled approximate |
| `incomplete` | No critical finding and nothing inferred, but warnings or missing details. | allowed |
| `verified` | None of the above, and runway geometry checked against an official publication. | allowed |

Runway end capabilities (`validation.inventory.runway_end_capabilities`) say per end whether
departures and arrivals are possible, how many entries/exits are reachable, how far the nearest entry
is from the threshold, and which other runways are crossed on the shortest route from the stands. The
runway-configuration work will build on these.

## File format (schema 1)

Top level: `schema_version`, `layout_version`, `icao`, `name`, `reference_point`, `licence`,
`provenance`, `validation`, and the content:

* `runways`: `id`, `designators`, `ends{designator: lat, lon, node, true_heading}`, `length_m`,
  `width_m`, `osm`, `centreline_source`.
* `nodes`: `id` (`n<osm id>` for OSM nodes; other prefixes are inferred and carry `inferred: true`),
  `lat`, `lon`, `runways` (when on a runway).
* `edges`: `id`, `a`, `b`, `kind` (`runway`, `taxiway`, `taxilane`, `stand`), `ref`, `length_m`,
  `geometry` (lat/lon polyline), `approximate`, `inference`, `osm`, `runway`.
* `runway_access`: every runway node touched by a taxiway: `along_m` from each threshold, `sides`
  (L/R of the low-to-high direction) with the branch edges, `crossing` (taxiways on both sides).
* `holding_points`: `node`, `ref`, `type`, `source` (`osm`, `osm_line`, `osm_snapped`, `synthesised`),
  `approximate`, `protects`, `centreline_offset_m`.
* `runway_protection`: per access branch: `status` (`protected`, `synthesised`, `dead_end`,
  `unprotectable`), `holds`.
* `stands` (`connection`: `mapped_lead_in`, `inferred_link`, `apron_link`, `unconnected`,
  `inside_terminal`), `gates`, `aprons`, `terminals`, `inferred`, `build_issues`, `build_counts`.

`schema.check_document` verifies structure, every cross-reference and the content hash. `load_layout`
refuses a malformed or edited file.

## Reproducing a layout

The raw Overpass responses are not committed. `python tools/import_osm_airport.py <ICAO> --replay`
re-downloads the OSM data as it was at the layout's recorded `osm_base` (Overpass `[date:...]`
setting) and rebuilds it; `--out <folder>` writes elsewhere for comparison. Verified on 2026-11-19 for
VVTS and VVNB: identical `layout_version`. Replays depend on Overpass keeping historical (attic) data.

## Current status (2026-11-19)

Approximate (Tower allowed with an approximate-data notice): VVTS, VVNB, WSSS, RJTT, VIDP, EGLL, EDDF,
YSSY, FAOR, SBGR. Critical failure (Tower disabled until official references settle the runway
geometry): VHHH, VTBS, OMDB, KJFK, KATL. Verified: none. Thresholds are global and are not loosened
for individual airports; a justified exception will require an official reference and a documented
manual review recorded next to that reference (mechanism to be added with the first such case).

## Adding an airport

1. `python tools/import_osm_airport.py <ICAO>` (any ICAO code in the bundled airport database).
2. `python tools/validate_airports.py` regenerates the report and plots; review the plot and every
   critical finding. Fix data problems in OpenStreetMap itself rather than in the file, then re-import
   with `--refresh`.
3. Optionally transcribe official runway data into `data/airport_references/<ICAO>.json` and re-validate.

## Runtime surface and taxi routing (`atc/surface/`)

The game reads layouts through `atc.surface`, kept separate from the importer. `load_surface(icao,
project)` checks the file with `schema.check_document` and projects it with the session World's
projection, so the radar and the router use one graph in one coordinate system. Status,
`tower_playable`, approximation flags, inference types and OSM ids are carried over unchanged.

Values the runtime derives itself, each recording how:

* **Operational stands**: connected and in the network component holding most stands (the validator's
  rule; counts match the report).
* **Stand wingspan limit** (`Stand.size`): spacing to the nearest stand − 7.5 m clearance, capped at
  80 m, basis `spacing_heuristic`; `overlapping_positions` (< 20 m), `isolated` (> 150 m) and
  `not_connected` give `max_wingspan_m = None`. `accepts()` answers `compatible_approximate`,
  `incompatible` or `unknown`; unknown never means unlimited, and every value is approximate.

`TaxiRouter` searches over states (node, incoming edge, P, C): P = runways protected by holds passed
since the last runway node, C = runways crossed (or landed on) whose far-side hold has not been passed.
(node, incoming edge) alone cannot express hold-short rules, which depend on what lies behind the
aircraft; with P and C every rule is a local check on each step, so unsafe routes are never produced.

| Rule | |
| --- | --- |
| No runway edge is traversed | never taxis along a runway |
| Stand edges only from the start stand or into the goal stand | no transit through other stands |
| Heading deflection between consecutive edges ≤ 120°, each heading measured over the 15 m of geometry nearest the junction | curved and kinked edges judged by their shape, not node chords; edges < 1 m have no direction; the turn off the start stand's lead-in is not limited (it stands for the pushback, which is not modelled) |
| Entering a runway node needs every runway there in P and C empty | a hold protecting that specific runway, and no crossing left unvacated |
| A runway node is passed only as a crossing of one runway, to the other side | no same-side excursions, never through a runway intersection |
| After a crossing, and after landing, the runway is vacated past its hold before the next runway or the end | both holding points of a crossing |

Cost (preference only): length + 600 m per runway node entered. Departure routes end at the last hold
before the entry nearest the threshold that is reachable (full-length departure; the hold-to-runway
part is kept as `lineup`). `to_departure` / `to_stand` use A* (straight-line heuristic, admissible and
consistent) with early stop; `departure_routes` / `stand_routes` use Dijkstra to all goals. Tests check
that both give the same entry and length. Routes are deterministic (sorted adjacency, push-order ties).

`atc.surface.safety.check_route` re-verifies a finished route without sharing code with the router (own
heading sampler, runway sides from runway end coordinates, protections as sets).

### Coverage (2026-11-19)

Every operational stand × every departure-capable runway end, and every usable exit × every operational
stand, on the 10 Tower-playable airports: 14,664 departure routes and 134,273 exit-to-stand routes, all
passing `check_route`. Pairs without a route all disappear when only the turn limit is lifted, so they
are geometric limits under forward taxiing, not connectivity or rule defects. The exact sets are the
reviewed baseline `tests/data/routing_baseline.json` (`tools/routing_baseline.py`):

| Airport | Departure pairs without a route | Notes |
| --- | --- | --- |
| VVTS, WSSS, VIDP, EGLL, EDDF, YSSY, SBGR | 0 | |
| VVNB | 15 of 512 | five stands on remote spurs that join their taxiway at an acute angle (e.g. QS4A via N / P5) |
| RJTT | 16 of 3,080 | two stands, all eight ends |
| FAOR | 410 of 836 | **known airport-data limitation, not a routing result to fix in code.** Crossings of 03L/21R are mapped as lens-shaped fillet pairs; crossing would need a 172–178° turn on the centreline, so 03R/21L is unreachable from the main apron. Decision (2026-11-19): no inferred crossing; an OSM correction is proposed in `docs/OSM_CORRECTIONS.md`; departures from 03R/21L stay unavailable until corrected data is imported. |

Since 2026-11-22 the coverage also runs on the four airports where Tower is restricted (every
departure-capable end, excluded runways included), with no unsafe route and no unexplained gap:

| Airport | Departure pairs without a route | Exit routes (misses) |
| --- | --- | --- |
| VTBS | 0 of 768 | 4,608 (0) |
| VHHH | 0 of 1,386 | 12,420 (54) |
| KJFK | 0 of 3,040 | 30,996 (164) |
| KATL | 0 of 5,760 | 48,960 (0) |

Exit-to-stand misses (an exit cannot reach a particular stand without a sharp turn) are also in the
baseline; exits angled for the opposite landing direction are "unusable" for that direction by design.

Performance on this machine (8 cores): a single departure route takes 6–8 ms median at EDDF, KATL,
RJTT and YSSY (p95 ≤ 38 ms, max 64 ms); one all-ends search from a stand takes about 110 ms at EDDF.
The full coverage test runs in about one minute in parallel.

## Runway roles

Which runway ends may take departure or arrival roles follows from this data: only the `usable_ends`
(runway geometry passed, take-off and landing permitted, end with departure and arrival access). Allocation,
manual selection, dependent-runway rules (spacing below 760 m between centrelines, or intersecting) and
closures are described in `docs/RUNWAY_CONFIGURATION.md`. The layout files and their classification are
unchanged by runway roles.

## Saves

Schema-14 Tower saves record the `layout_version` and store taxi routes as node and edge ids of that
layout. A save whose layout version is no longer shipped is refused with an explanation; aircraft
positions are never migrated into a different layout. Schema-13 saves keep using the original schematic
layout. Routes loaded from a save are re-checked with `safety.check_route`.

## Open items

* No official references transcribed yet. Official values are withheld from the ODbL files and kept in
  `data/airport_references/`; each publication's terms still need review (see DATA_SOURCES.md).
* Runway end positions are compared with OurAirports end coordinates, which mix physical ends and
  thresholds; displaced thresholds are not in the snapshot, so tolerances are generous (150 m).
* Holding-point placement uses ICAO-typical distances, not the airport's published positions, when OSM
  has none.
* FAOR lens-shaped runway crossings make 03R/21L unreachable for departures from the main apron
  (see `docs/OSM_CORRECTIONS.md`).

## Fixed defects

* Builder 1.0.1 (2026-11-19): runway-access side lists missed a branch whose edge was split after the
  access was recorded (a synthesised hold or a stand link), leaving an empty edge id; 6 of 850 accesses
  (VTBS 3, VVTS 1, WSSS 2) and 5 crossings were affected. The builder now re-derives access branches from
  the final graph, and `schema.check_document` rejects any access that does not give the side of every
  taxiway at it. Only VTBS, VVTS and WSSS were re-imported (from the same OSM state); rebuilding all 15
  with 1.0.1 reproduces the other 12 files exactly (their provenance still says 1.0.0). In the three
  files only `runway_access` changed (empty ids replaced by the real edges); classifications, inferred
  elements and approximation counts are unchanged.
