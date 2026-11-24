# Radar map, airspace and zoom

This document describes how the radar draws geography and airspace, how its zoom limits are set, and how it
separates aircraft that are only visible from aircraft the player controls. It is for developers working on
`atc/airspace.py`, `atc/basemap.py`, `atc/radarmodel.py`, `atc/ui/basemap_layer.py` and `atc/ui/radar.py`.
Data provenance is in `data/airspace/README.md`, `data/geo/README.md` and `docs/DATA_SOURCES.md`. The
audit and measurements are in `docs/reports/2026-11-24-radar-airspace.md`.

## Concepts kept apart

| Concept | In the game | Source |
|---|---|---|
| FIR (or US ARTCC) | Registry record plus boundary polygon; drawn as dash-dot lines | Registry authored; boundary from VAT-Spy (community, approximate) |
| UIR | Not represented | None reliable |
| ATC sector | Not drawn. En-route handoff partners are named by compass octant ("Ho Chi Minh north sector"); these are gameplay names | Gameplay |
| TMA / terminal area | The 40 NM ring of the Approach position, labelled "TERMINAL AREA · GAMEPLAY" | Gameplay |
| CTR / aerodrome | Tower works the airport surface | OpenStreetMap layout |
| Control area (En-route) | The 130–150 NM circle around the hub, labelled "CONTROL AREA · GAMEPLAY (NOT FIR)" | Gameplay |
| Legacy VVTS sectors | `airspace_fir.json` WEST/CENTRAL/EAST rectangles on the illustrative legacy grid | Authored, legacy scenarios only |

The player's controlled area is always the gameplay area. A FIR boundary never grants or removes control.

## Modules

- `atc/airspace.py` (Qt-free) loads the registry and the boundary file into `AirspaceData`. It provides
  `fir_for_hub()`, `fir_at()`, `boundary()` and `neighbours()` (adjacency from the data, not from per-airport
  code), plus geometry helpers: point-in-polygon, shared border length, vertex overlap and structural
  validation. Missing or invalid boundary data leaves the FIR identity in place and records a problem; it
  never raises.
- `atc/basemap.py` (Qt-free) builds a `GeoScene` for one hub. It clips source data to ±35° around the hub,
  projects with `Projector`, which is identical to `World.project` (azimuthal equidistant, NM; a test
  checks this at every hub), and keeps each shape at four simplification tolerances (0, 1, 4 and 12 NM).
  Scenes are cached per hub by the radar and take 0.05–0.2 s to build.
- `atc/radarmodel.py` (Qt-free) holds the presentation policy: scale bands, layer visibility, zoom limits,
  ownership classes and label detail.
- `atc/ui/basemap_layer.py` paints a scene. It culls shapes against the view by bounding box, uses cosmetic
  pens, caches the static layers in a pixmap keyed by the view, and places FIR labels clear of aircraft.
- `atc/ui/radar.py` attaches the scene for position sessions (`geo_scene_for`), derives the zoom ladder,
  draws the ownership classes and the airspace panel. Legacy scenario sessions get no basemap because their
  grid is illustrative, not geographic.

## Scale bands and level of detail

| Band | Range | Shown |
|---|---|---|
| airport | ≤ 15 NM | land (1:10m), borders, FIR lines, control area, gameplay fixes |
| terminal | ≤ 80 NM | plus lakes, reference airports with labels, controlling-FIR label |
| area | ≤ 400 NM | plus neighbouring-FIR labels |
| regional | > 400 NM | 1:50m land; no gameplay fixes; airports without labels; traffic labels reduced |

The 1:10m coastline is used up to 300 NM and only while the whole view lies inside its ±420 NM box. Beyond
that the 1:50m outline is used. The simplification level keeps the tolerance under about 1.5 px.

Label detail follows `radarmodel.label_detail`. The selected aircraft always gets a full block. Controlled
traffic gets a full block until the regional band, then the callsign only. Inbound offers get a full block,
or a short one in the area band. Other traffic gets a short block, or symbol only in the regional band. FIR
and airport labels never overlap aircraft symbols or data blocks.

## Zoom limits

`gameplay_profiles.json` `radar_view` sets the widest range per position:

    maximum = clamp(extent × max_factor, max_floor_nm, max_cap_nm), snapped down to a ladder step

The extent is the position's own area: 14 NM for Tower, 40 NM for Approach, and for En-route the control
area or, if larger, the farthest boundary point of the controlling FIR. Results:

| Position | Ladder |
|---|---|
| Tower | 1–50 NM (1 NM only on a real airport layout) |
| Approach | 3–200 NM |
| En-route | 10 NM up to 400–1500 NM, depending on the FIR (VVTS 1200 from VVHM's 484 NM extent, EDDF 400 floor, WSSS 1500 cap, RJTT 400 with no boundary) |

Legacy sessions keep the original ladder (default ÷ 8 to default × 3). A saved view range is snapped to the
session's ladder.

## Traffic outside the controlled area

Visible traffic is not controllable traffic. The simulation is the only source of aircraft; the radar invents
none.

- `RELEASED` aircraft (transferred by the player) used to be removed once past a position-specific distance
  (Tower 16 NM, Approach departures area + 14, En-route area + 22). They now fly on while outbound, out to
  `radar_view.<position>.coverage_nm` (40, 160 and 400 NM), and are then removed.
- `PositionSession.display_only(plane)` is true past the old removal point. Display-only aircraft are left
  out of `conflicts()` and spawn spacing (`separation_traffic()`), so conflict alerts, spawning and scoring
  match the earlier behaviour. They accept no instructions: `_owned()` refuses every RELEASED aircraft, as
  before.
- Ownership classes on the scope:

  | Class | Symbol | Tag |
  |---|---|---|
  | controlled (OWNED) | filled | none |
  | inbound (PENDING, handoff offered) | hollow | `HO` |
  | transferred (RELEASED, inside the area) | hollow, dimmed | `XFR` |
  | outside (RELEASED, beyond the area) | hollow, dotted, dimmer | `OUT` |

  A key along the bottom edge and the tooltip spell the classes out. None of them relies on colour alone.
- Aircraft only enter the simulation at the existing spawn points (PENDING at about area + 16 NM). Traffic
  deep inside neighbouring FIRs, crossing traffic that never enters the area, and inbound aircraft further
  out are not simulated. See the report's follow-up section for a compatible extension.

`PositionSession.controlling_fir` and `neighbour_firs` expose the FIR context for future inter-FIR
coordination. Handoff logic does not use them yet.

## Manual validation

Run `python tools/render_radar_views.py OUT --airport A --position P --ranges r1,r2 [--density very_high]`.
It renders offscreen after a simulated warm-up. Use it for these scenarios:

1. Tower at VVTS: 4 and 40 NM.
2. Approach at EGLL: 45 and 200 NM.
3. Full FIR at VVTS: 170 NM.
4. Airport to regional at VVTS En-route: 40, 170, 400 and 1200 NM.
5. Adjacent FIRs at EDDF: 400 NM.
6. Scope switching: covered by `tests/test_radar_basemap.py`, and by starting a new session from the menu.
7. Dense traffic at WSSS, very high density: 170 and 800 NM.

The screenshots from 2026-11-24 are in `docs/reports/assets/radar-airspace/`.
