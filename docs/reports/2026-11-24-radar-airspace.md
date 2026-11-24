# Radar and airspace visualisation: basemap, FIR audit, zoom, traffic visibility

Date: 2026-11-24. Base: `f829238` on `main`. Not committed.
Technical description: `docs/RADAR_AND_AIRSPACE.md`.

## 1. Initial problems

- **No geography.** Traffic was drawn over range rings and schematic circles on a blank background. No
  coastline or border data was bundled.
- **No FIR data.** Each hub had one free-text `fir_label`. There was no FIR geometry, no neighbours, and no
  distinction between FIR, UIR, sector and TMA. The En-route "FIR" scope was a 130–150 NM circle labelled
  "AREA BOUNDARY". The Approach ring was labelled "TMA", although it is a 40 NM gameplay ring.
  `airspace_fir.json` held three rectangular WEST/CENTRAL/EAST sectors on the legacy VVTS grid.
- **Zoom.** The ladder was always the default range ÷ 8 to × 3 (Tower 10 → 30, Approach 45 → 135,
  En-route 170 → 510). Zooming out shrank the same picture and revealed nothing else.
- **Traffic.** Aircraft were deleted soon after the player transferred them (Tower at 16 NM, Approach
  departures at area + 14, En-route at area + 22). Nothing outside the area was ever visible.
  Command authority was already correct: `_owned()` refuses PENDING and RELEASED aircraft.

## 2. Sources and provenance

| Data | Source | Version | Licence | Status |
|---|---|---|---|---|
| Land, lakes, country boundary lines | Natural Earth (`nvkelso/natural-earth-vector`) | v5.1.2, commit `f1890d9f…` | Public domain | Cartographic, small scale (1:50m global, 1:10m within ±420 NM of each hub) |
| FIR boundaries | VAT-Spy data project (VATSIM), `Boundaries.geojson` | commit `aeeaa19a…` (2026-11-21), SHA-256 `d40fffee…` | CC BY-SA 4.0 | Community data for a flight-simulation network, AIRAC-maintained by volunteers. **Approximate, not official.** |
| FIR identities | Authored registry `data/airspace/fir_registry.json` | 2026-11-24 | MIT | 14 hub FIRs `cross_checked`; 44 neighbours `unverified` |
| Spot checks | Airservices Australia (Melbourne/Brisbane FIR split; Sydney basin in Melbourne FIR); ICAO SAM documents (São Paulo TMA flows in both FIR Brasília and FIR Curitiba) | retrieved 2026-11-24 | — | Used for the two uncertain hubs only |

The two sources are never mixed in one file. The CC BY-SA boundary file stays separate from the MIT
registry and the ODbL airport layouts, and its licence text ships in `data/airspace/`. All source hashes are
in each output's `provenance`. `tools/import_geodata.py` rebuilds both files deterministically from the
pinned commits.

No primary FIR publication was checked: not ICAO Doc 7910, not State AIP ENR 2.1. The `name_status` field
says this for every record.

### Why VAT-Spy needed a curated registry

The VAT-Spy file holds 1,219 polygons. They are not all FIRs:

- network ACC sub-sectors (`EGTT-S`, `EDGG-BAD`)
- TMAs (`EGTL` London TMA)
- military areas (`EGVV`, `FAMR`)
- network groupings (`XVCL` "Mekong", `FASA`)
- Chinese ACC areas instead of FIRs (`ZGGG`, `ZJSY`)
- network splits of whole FIRs (Japan, Australia)

Its "UIR" section is network groupings such as "South East Asia Control", not real UIRs, and its names are
network display names ("U.A.E", "Tokyo - Tokyo Oceanic"). So the geometry is used only for registry FIRs, and
only when exactly one non-oceanic record matches. Official-style names come from the registry, not from
VAT-Spy.

## 3. FIR records: audited, updated, added, rejected

Hub FIRs, checked against the old `hubs.json` labels:

| Hub | Old label | Result | Boundary |
|---|---|---|---|
| VVTS | Ho Chi Minh FIR (VVHM) | confirmed | drawn |
| VVNB | Hanoi FIR (VVHN) | confirmed | drawn |
| WSSS | Singapore FIR (WSJC) | confirmed | drawn |
| VTBS | Bangkok FIR (VTBB) | confirmed | drawn |
| VHHH | Hong Kong FIR (VHHK) | confirmed | drawn |
| RJTT | Fukuoka FIR (RJJJ) - Tokyo area | confirmed | **unavailable**: the source splits Japan into network sectors; not reconstructed |
| VIDP | Delhi FIR (VIDF) | confirmed | drawn |
| OMDB | Emirates FIR (OMAE) | confirmed | drawn |
| EGLL | London FIR (EGTT) | confirmed | drawn |
| EDDF | Langen FIR (EDGG) | confirmed | drawn |
| KJFK | New York Center area (ZNY) | **updated** to New York ARTCC (KZNY): kind ARTCC, 4-letter ICAO identifier | drawn (domestic record; the oceanic record, real ID KZWY, excluded) |
| KATL | Atlanta Center area (ZTL) | **updated** to Atlanta ARTCC (KZTL) | drawn |
| YSSY | Melbourne FIR (YMMM) - Sydney area | confirmed (Airservices Australia) | **unavailable**: the source has no YMMM record |
| FAOR | Johannesburg FIR (FAJA) | confirmed | drawn |
| SBGR | São Paulo en-route area | **still not named**: the community boundary puts it in SBBS, but ICAO describes the São Paulo terminal flows in both FIR Brasília and FIR Curitiba; DECEA's AIP not checked | none |

None of the existing hub FIR names was wrong. None used a country name in place of the FIR name.

Added: 44 neighbour records (36 FIRs, 8 US ARTCCs) with names marked `unverified`, so that every FIR next to
a drawn hub FIR is identified. Rejected source records, with reasons, are listed under
`rejected_source_records` in the registry: XVCL, CZQM/CZQX (ambiguous overlapping duplicates), Chinese ACC
areas, Indian ACC sub-areas, EGVV/EGTM/EGTL/EIDW, EDXX/LSAZ, FASA/FAMR/FQMA, TTZO and the KZNY oceanic
record. The legacy `airspace_fir.json` sectors stay unchanged. They are illustrative and used only by
legacy scenarios.

### Topology and adjacency

All 56 boundaries pass the structural checks: closed rings, at least four points, coordinates in range,
non-zero area. Each hub lies inside its FIR's polygon. Adjacency is computed rather than hand-written: two
FIRs are neighbours when at least 5 NM of their borders run within 2 NM of each other. That gives 109
symmetric pairs. For each pair, the share of one boundary's vertices lying inside the other is recorded.
Pairs at 5 % or above (source overlaps, reported here and not corrected):

| Pair | Shared border | Vertex overlap |
|---|---:|---:|
| LFFF / LFRR | 157 NM | 22 % |
| OMAE / OOMM | 186 NM | 19 % |
| OMAE / OTDF | 93 NM | 16 % |
| KZDC / KZNY | 581 NM | 11 % |
| LFEE / LFFF | 665 NM | 10 % |
| WBFC / WBGG | 601 NM | 9 % |
| KZBW / KZNY | 482 NM | 5 % |

Likely causes include vertically split FIR or ACC boundaries flattened into one polygon, and simplification
in the community data. These were not investigated against AIPs.

## 4. Map layers

From bottom to top:

1. land fill and coastline, low contrast (1:10m near the hub, 1:50m elsewhere)
2. lakes
3. country borders (dotted)
4. neighbouring FIRs (thin dash-dot)
5. controlling FIR (dash-dot, stronger, olive/amber in every theme, distinct from the blue gameplay boundary)
6. reference airports (large airports within 1500 NM, small squares)
7. range rings
8. gameplay areas, labelled "TERMINAL AREA · GAMEPLAY" and "CONTROL AREA … · GAMEPLAY (NOT FIR)"
9. gameplay fixes
10. traffic
11. FIR labels, placed inside the FIR and the view, clear of every aircraft symbol and data block
12. the airspace panel at top right: FIR, boundary source, adjacent FIRs, what the player controls,
    scale band and zoom range
13. attribution and the ownership key along the bottom edge

Not available and not drawn:

- **ATC sectors:** none exist in the data. The gameplay octant "sectors" are names only.
- **UIRs.**
- **Real TMAs and CTRs.**
- **Waypoints and airways:** no openly licensed global source is bundled.

## 5. Zoom and level of detail

The limits are derived from each scope's extent:

    maximum = clamp(extent × factor, floor, cap), snapped down to a ladder step

They are configured in `gameplay_profiles.json` `radar_view`:

| Position | Extent | Ladder |
|---|---|---|
| Tower | 14 NM | 1–50 NM (1 NM on a real layout) |
| Approach | 40 NM | 3–200 NM |
| En-route VVTS | VVHM extent 484 NM | 10–1200 NM |
| En-route WSSS | WSJC extent 860 NM | 10–1500 NM (cap) |
| En-route EDDF | EDGG extent 146 NM (× 2.5 = 365) | 10–400 NM (floor) |
| En-route RJTT | no FIR boundary | 10–400 NM (floor) |

The scale bands are:

| Band | Range |
|---|---|
| airport | ≤ 15 NM |
| terminal | ≤ 80 NM |
| area | ≤ 400 NM |
| regional | > 400 NM |

The bands set:

- which layers are visible
- whether gameplay fixes are drawn
- whether FIR and airport labels are drawn
- how detailed traffic labels are (`docs/RADAR_AND_AIRSPACE.md`)

The coastline switches from 1:10m to 1:50m beyond 300 NM, or when the view leaves the detailed box. Geometry
simplification keeps each line within about 1.5 px. Cursor-anchored animated zoom, panning, double-click
recentre and reset are unchanged.

## 6. Traffic visibility and control ownership

- Transferred (RELEASED) aircraft now keep flying while outbound, out to the position's `coverage_nm`
  (Tower 40, Approach 160, En-route 400 NM), instead of being deleted. They are the simulation's own aircraft
  continuing their flight. No visual-only or duplicate aircraft are created.
- Past the old removal point an aircraft is `display_only`. It is excluded from conflict prediction and spawn
  spacing, so alerts, spawning and scores match the previous behaviour. Command validation is unchanged:
  every instruction to a RELEASED aircraft is refused, and the tests show this for display-only traffic.
- Scope classes, each with a different symbol and tag so colour is never the only cue:

  | Class | Symbol | Tag |
  |---|---|---|
  | controlled | filled | none |
  | inbound (handoff offered) | hollow | `HO` |
  | transferred | hollow, dimmed | `XFR` |
  | outside the area | hollow, dotted, dimmer | `OUT` |

  The tooltip states the class.
- Existing handoffs (PENDING offers, accept, manual and automatic transfers) are unchanged.
  `PositionSession.controlling_fir` and `neighbour_firs` expose the data-driven FIR context for future
  inter-FIR coordination.
- **Limitation (audited, not extended):** traffic only spawns at the area's edge (PENDING at about
  area + 16 NM) or inside it. Neighbouring FIRs have no traffic of their own, crossing traffic that never
  enters the area does not exist, and inbound aircraft appear only shortly before the boundary. See §10.

## 7. Files changed

New:

- `atc/airspace.py`
- `atc/basemap.py`
- `atc/radarmodel.py`
- `atc/ui/basemap_layer.py`
- `tools/import_geodata.py`
- `tools/render_radar_views.py`
- `data/airspace/` (registry, boundaries, CC BY-SA 4.0 text, README)
- `data/geo/` (basemap, README)
- `docs/RADAR_AND_AIRSPACE.md`
- this report and `docs/reports/assets/radar-airspace/`
- `tests/test_airspace.py`
- `tests/test_radar_basemap.py`

Modified:

- `atc/session.py`: `display_only`, `separation_traffic`, `radar_coverage_nm`, `controlling_fir`,
  `neighbour_firs`, cleanup.
- `atc/ui/radar.py`: basemap, derived ladder, band rules, ownership presentation, panel, gameplay labels.
- `atc/ui/theme.py`: map colours for all three themes.
- `atc/ui/workstation.py`: saved range bound 600 → 2000.
- `atc/viewmath.py`: ladder accepts derived limits; steps up to 1500.
- `atc/ui/help_content.py`
- `data/gameplay_profiles.json`: `radar_view`.
- `data/hubs.json`: US labels and note.
- `tests/test_ground.py`: legacy replay allows only the extra display-only aircraft.
- `tests/test_session.py`: the en-route overflight test now asserts display-only, refused commands and
  removal at coverage, instead of removal at area + 22.
- `README.md`
- `docs/DATA_SOURCES.md`
- `docs/TECHNICAL_ARCHITECTURE.md`
- `docs/PROJECT_CONTEXT.md`
- `docs/WORK_LOG.md`

Save schema: unchanged (14). Saves store simulation state and the view range; the saved range is snapped to
the session's ladder.

## 8. Tests

- `tests/test_airspace.py` (23 tests, Qt-free):
  - hub FIR identities and naming conventions
  - labels agree with the registry
  - network groupings are not FIRs
  - registry refuses bad kinds, statuses and dangling hubs
  - boundaries are valid; unavailable ones are explicit
  - each hub lies in its FIR
  - adjacency is symmetric and matches expected neighbour sets
  - validation pairs and provenance
  - a missing or corrupt boundary file degrades to identity only
  - geometry helpers
  - projection equals `World.project` at all 15 hubs
  - scene layer separation and FIR roles
  - unconfirmed or unavailable FIR is reported, not guessed
  - missing basemap
  - clipping and simplification
  - bands and layer visibility
  - scope zoom limits
  - ownership classes and label detail
  - display-only traffic: visible, not controllable, not counted, removed at coverage
  - inbound released traffic is still removed
  - session FIR context
- `tests/test_radar_basemap.py` (11 tests, Qt offscreen):
  - land and sea pixels where the projection puts them
  - no basemap for legacy sessions
  - FIR and gameplay layers distinct and labelled
  - unavailable boundary stated on the scope
  - FIR labels clear of an aircraft placed on the label anchor
  - per-scope ladders and the zoom-out limit
  - band rules
  - scope switching rebuilds map and ladder
  - ownership tags and symbols
  - outside traffic drawn but refusing commands
  - dense regional paint cost (≥ 30 aircraft: first paint < 1.5 s, cached < 0.5 s)
- `tests/test_ground.py` legacy replay: see §8.1.
- Full suite: see §8.1.

### 8.1 Full suite result

`python -m pytest -q` on the final tree: **382 passed, 1,284 subtests passed** (8 min 10 s). The previous
log recorded 348 tests and 1,283 subtests. pyflakes on the changed modules is clean.

The first full run had 2 failing subtests: `LegacyCompatibilityTests` for the schema-13 Tower saves (VVTS,
VTBS). The only difference was 3 handed-off departures still present after 300 s (VVTS: VJC704 and HVN4138;
VTBS: THA898). With those aircraft removed, the 300-second replay matched the fixture exactly: score, stats,
spawns, communications, RNG state and every other aircraft. The test now asserts that the extra aircraft are
display-only and new, and that everything else replays exactly. The fixtures were not regenerated.

## 9. Visual evidence

Rendered offscreen with `tools/render_radar_views.py` after a 20–30 minute simulated warm-up, at high or very
high density, in `docs/reports/assets/radar-airspace/`:

| Scenario | Files |
|---|---|
| 1. Tower | `VVTS_tower_0004nm.png`, `VVTS_tower_0040nm.png` |
| 2. Approach | `EGLL_approach_0045nm.png`, `EGLL_approach_0200nm.png` |
| 3. Full FIR | `VVTS_enroute_0170nm.png` |
| 4. Airport to regional | `VVTS_enroute_0040nm.png` → `0170` → `0400` → `1200` |
| 5. Adjacent FIRs | `EDDF_enroute_0400nm.png` (Langen and seven neighbours), `KJFK_enroute_1000nm.png` |
| 6. Scope switching | automated (`test_switching_scope_rebuilds_map_and_ladder`); not captured |
| 7. Dense traffic | `dense/WSSS_enroute_0170nm.png` (37 aircraft, 12 display-only), `dense/WSSS_enroute_0800nm.png` |

These images were reviewed by eye. The unit tests do not prove visual quality. The interactive application
was not run with a person at the controls during this work. Panning feel, animation smoothness on a real
display, and the 1:10m to 1:50m switch while zooming still need a hands-on check.

## 10. Remaining limitations and follow-up

1. **FIR boundaries are approximate community data**, with recorded overlaps. For official boundaries,
   transcribe State AIP ENR 2.1 per FIR, after checking each AIP's terms, as was done for aerodrome
   references.
2. **No boundary for RJJJ or YMMM**, and no FIR for SBGR. Resolve them from the Japanese and Australian
   AIPs and from DECEA.
3. **Neighbour FIR names are unverified.** Check them against ICAO Doc 7910 or the AIPs.
4. **The gameplay control areas are circles** and cross real FIR boundaries (visible at EDDF and WSSS). Making
   the En-route area follow the FIR would change gameplay (spawns, transfers, scoring) and needs a design
   decision.
5. **No real ATC sectors, TMAs, CTRs, UIRs, waypoints or airways.** No openly licensed global source was
   found. The FAA's public-domain CIFP and NASR data could cover KJFK and KATL first.
6. **Surrounding traffic** (proposal, not implemented):
   - spawn inbound aircraft as PENDING earlier, flying along their entry track from about the coverage
     distance, with the same timing at the boundary, so approaching traffic is visible sooner
   - optionally add en-route crossing flows between neighbouring FIRs, using the existing route network
     (`TrafficModel` overflight options), always as RELEASED or display-only aircraft
   Both use the existing generator and ownership states. They change spawn timing and would need their own
   tests and a decision on density budgets.
7. **Label overlap in very dense clusters** (an existing behaviour of the data-block placer, which falls back
   to NE). Map labels never cover traffic, but traffic labels can still overlap each other.
8. **Inter-FIR handoff** uses gameplay octant names. `neighbour_firs` is ready for a later coordination
   feature.
9. **Licensing.** The CC BY-SA 4.0 boundary file must stay share-alike and attributed. The in-game
   attribution line and `data/airspace/` provide this. As with ODbL, a legal review before public release is
   recommended.
