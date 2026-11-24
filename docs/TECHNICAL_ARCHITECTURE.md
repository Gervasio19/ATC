# Technical Architecture

## Architecture as of version 0.2.0

### Layers

| Layer | Modules | Notes |
| --- | --- | --- |
| Content | `data/*.json`, `data/aviation.sqlite3` | Airlines, aircraft, fleets, routes, networks, hubs, gameplay profiles. No code. |
| Domain core | `atc/simulation.py`, `navigation.py`, `traffic_management.py`, `aviation_data.py` | Qt-free. Fixed one-second step, clearances, conflict prediction, readbacks, legacy scenarios. |
| Airport data | `atc/airportdata/` (`overpass`, `build`, `export`, `validate`, `references`, `schema`, `geo`) | Qt-free, offline. OSM import, topology construction with recorded inferences, validation and the versioned layout format. |
| Airport surface | `atc/surface/` (`surface`, `routing`, `safety`, `ground`, `coverage`) | Qt-free runtime model of the shipped layouts in world coordinates, safe taxi routing, an independent route checker and aircraft ground movement. Used by Tower gameplay and the radar. |
| Session | `atc/config.py`, `world.py`, `traffic.py`, `session.py` | Qt-free. Setup choices to rules, hub geometry, route-network traffic, position logic and scoring. |
| Services | `atc/persistence.py`, `settings.py`, `audio.py`, `viewmath.py` | Save/load, player settings, audio director (Qt-free) and Qt audio backend, zoom/contrast maths. |
| Interface | `atc/ui/` | `main_window`, `pages` (menu, setup, settings, help, about), `workstation`, `radar`, `airport_layer`, `basemap_layer`, `comms`, `tutorial`, `theme`, `help_content`, `widgets`. |

The interface calls validated commands on the simulation and reads state back; the simulation never imports Qt. Simulation-to-interface notifications are plain dictionaries drained with `drain_events()`.

### Communications panel and heading vectors

`Simulation.communication_log` is the single chronological record (oldest first, trimmed to 100 from the front). `atc/ui/comms.CommsLog` mirrors it one row per entry, matching rows to entries by object identity, so it appends and trims without rebuilding and without a save-format change. It follows new messages only while the reader is at the bottom and otherwise anchors the top visible row.

The radar's heading vector uses `viewmath.heading_vector` (Qt-free) for direction and zoom-independent length, and `navigation.turn_delta` for the turn side, the same rule the flight model and the clearance phrase use. The preview value lives on the radar (`heading_preview`) and is set only by player edits of the heading field.

### Airport surface layouts

`data/airports/<ICAO>.json` documents (schema 1) are produced offline by `tools/import_osm_airport.py` and checked by `tools/validate_airports.py`; see `docs/AIRPORT_DATA.md`. The builder works in a local metre plane (`geo.LocalPlane`), keeps OSM node ids, and routes every inferred element through one recording function so nothing inferred is indistinguishable from mapped data. Each edge split re-indexes the two halves in the live spatial grids (`LayoutBuilder._split`); stale indexes previously made later stands and holds miss their taxiway. `validate.Validator` reads only the exported document plus `references.load_reference`, so shipped files can be re-validated without raw OSM data. `schema.check_document` verifies structure, cross-references and the content hash that forms `layout_version`, which save files will record.

### Runtime airport surface

`surface.load_surface(icao, world.project)` turns a layout file into an `AirportSurface` in world NM coordinates (the same projection as the radar), keeping status and approximation flags. `routing.TaxiRouter` searches over (node, incoming edge, protected-runway mask, unvacated-runway mask) so the hold-short and crossing rules are checked on each step; `safety.check_route` re-checks finished routes with a separate implementation. `TaxiRoute.to_dict()` stores node and edge ids plus the layout version for saves. Rendering and gameplay will consume the same `AirportSurface`. Rules, coverage and performance: `docs/AIRPORT_DATA.md`.

### Airport rendering

`ui/airport_layer.AirportLayer` turns an `AirportSurface` into painter paths and per-edge polylines in world NM coordinates once, and paints them through `AirportLayer.transform`, which equals `RadarView.to_screen`. The static layer is cached as a pixmap covering the view plus half a view on each side, keyed by size, device pixel ratio, scale, theme colours and display flags plus the centre it was drawn for; panning inside the margin shifts the blit, a zoom animation scales it, and a simulation tick never redraws it. Runways in use, the approximate-data notice and the OSM attribution are drawn per frame. `RadarView.set_simulation()` attaches the session's `radar_surface` (the same `AirportSurface` object the aircraft move on) for real-layout Tower sessions; schematic sessions keep the schematic map. The selected surface aircraft's remaining route is drawn solid to its clearance limit and dashed beyond; every occupied runway is outlined. Details and measurements: `docs/reports/2026-11-19-airport-rendering.md`.

### Departure and arrival runway roles (2026-11-25)

`atc/runway_config.py` (Qt-free, pure) holds runway end eligibility, hard rules (closures, one direction
per runway, no dependent or opposed runways), weather guidelines, the deterministic automatic proposal
and manual validation. `PositionSession` keeps a `Configuration` (departure and arrival ends), a manual or
automatic choice per role, closures and a pending configuration. `active_runways` is a compatibility view
(their union, arrivals first). Spawns, taxi, approach, ILS and take-off checks use the role lists, while
occupancy and separation stay airport-wide. `ui/runway_panel.RunwayPanel` edits the configuration; the
radar tags each runway end in use DEP, ARR or DEP/ARR. Full description: `docs/RUNWAY_CONFIGURATION.md`.

### Radar map, airspace and zoom (2026-11-24)

Qt-free: `atc/airspace.py` handles the FIR registry and boundaries, data-driven adjacency and point lookup.
`atc/basemap.py` builds a per-hub `GeoScene`: Natural Earth land, lakes and borders, and FIR rings, projected
with the radar's own azimuthal-equidistant projection, at four simplification levels. `atc/radarmodel.py`
holds the scale bands, layer visibility, zoom limits derived from each scope's extent (`gameplay_profiles.json`
`radar_view`), ownership classes and label detail. In the UI, `ui/basemap_layer.BasemapLayer` paints under
the range rings with a view-keyed pixmap cache and FIR labels placed clear of aircraft. `RadarView` attaches it
for position sessions only, since legacy grids are not geographic. `PositionSession.display_only()` and
`separation_traffic()` let handed-off aircraft stay on the display out to `coverage_nm` without affecting
conflicts, spawning or command authority. Full description: `docs/RADAR_AND_AIRSPACE.md`.

### Tower gameplay on the airport surface (increment 3)

`PositionSession` has a layout mode. `"real"` (new Tower sessions wherever the airport's Tower capability is available or restricted, see below) loads the shared `AirportSurface` and `TaxiRouter` once per airport (`session.surface_for`) and creates a `surface.ground.GroundControl`; `"schematic"` (Approach, En-route, and Tower sessions restored from schema-13 saves) keeps the original constructed layout untouched. `session.airport_capabilities` (`surface/capabilities.py`) derives per-mode capabilities from the layout's validation record without changing it: ground movement needs every taxi-network check; runway operations use the runways that passed every reference comparison; Tower is `available`, `restricted` (only runway-local critical findings — `runway_geometry`, `runway_missing` — so those runways are excluded from take-off and landing but stay runways for crossings) or `unavailable` (OMDB). `tower_layout_status` and `approach_layout_status` read it. Per runway (`RunwayCapability`), geometry verification, take-off/landing and crossing/occupancy are separate: an excluded runway is crossed only when its reference ends lie on the mapped runway (lateral uncertainty added to its envelope); otherwise it is never entered and Tower is unavailable. `session.apply_operational_blocks` sets `blocked_runways`, `blocked_edges` (within the envelope of a reference runway missing from the layout) and `runway_uncertainty_m` on the surface before routers are built (session and coverage); `TaxiRouter` never steps onto them and `GroundControl.assign` rejects routes that would.

Geometry goes through one dispatch (`final_geometry`, `final_point`, `threshold_point`, `runway_length_nm`): in real mode it is answered by `AirportSurface` runway-end queries, otherwise by the schematic `World`. There is no second runway or airport model.

`GroundControl` keeps, per surface aircraft, a `GroundState` (route as node/edge ids, distance along it, clearance, cleared crossings, stand, rollout end, ATC hold, hold reason) and the per-runway occupancy. A `GroundPath` (rollout centreline + route edges + line-up edges + alignment) is rebuilt from that state on demand; position is interpolated on it, heading is a 10 m centred chord rate-limited to 20°/s. Each second, in aircraft order: clearance limit (holding point — moved back out of the runway's separation envelope where needed —, uncleared crossing, occupied runway, awaiting stand, ATC hold), then path rules (60 m to traffic on the path ahead; one aircraft per intersection, with junction nodes within 25 m forming one intersection; way out clear), then predictive separation and the guarantee (next section), then a speed profile (area speed × category factor, curvature limit, braking to every slower area and to the limit). The aircraft never passes its limit. Runway occupancy changes only on physical events (passing a bar, touchdown, passing the far-side hold + 40 m, take-off transition). The session turns `GroundControl` events into phases, requests and messages. Re-routes join the rest of the current edge to a new router route from the next node (or, when stopped, from the node behind: turn-round) and are re-checked by `safety.check_route`; aircraft inside a runway area are never re-routed. Details and measurements: `docs/reports/2026-11-20-tower-gameplay.md`.

### Predictive ground separation (2026-11-22)

`surface/separation.py` holds the pair rule: the reference point is the aircraft's simulation position on the route (`plane.x`, `plane.y`); the footprint is the length × wingspan rectangle with its front edge at the reference point, lying behind it along the route (body axis = chord to the route point one length back, so turns rotate it); infringed when the reference-point distance < 60 m, or, as an additional condition, the projected gap between the footprints on the line between their centres < 15 m (the larger requirement applies). Missing dimensions use the dataset maximum per field. `GroundControl.step` now: limits and path rules → `_predict` (tracks from `_advance`, the same movement function, 0–30 s at 0.5 s and coarse to 120 s; conflicts per pair; fixed yielding rules; stop points clear of the other aircraft's remaining route, never inside an unentered runway area; two rounds) → each aircraft's move (`_advance`) → `_guarantee` (pairwise at the new positions; infringing moves cut back along the route by bisection; `emergency_stops`/`unresolved` diagnostics) → apply and events. `PositionSession.runway_intruder` refuses line-up, take-off and landing clearances and triggers go-arounds while an aircraft stands within a runway's envelope. Nothing new is saved. Details: `docs/reports/2026-11-20-aircraft-separation-remediation.md`; measurement tool `tools/measure_tower.py`.

### Approach on the real runway geometry (increment 4)

`real_runways` (the session has an `AirportSurface`) is separate from `real_layout` (Tower ground movement). New Approach sessions use the surface wherever at least one runway passed every geometry check in the layout's `validation.runway_comparisons` and has an arrival-capable end (`approach_layout_status`); OMDB (no runway passed) keeps the schematic runway with a stated warning. Runway ends are *usable* when their runway passed the checks and the validator found the end usable for arrivals and departures; failing runways are listed in `excluded_runways` with the reason and are never selectable.

* Geometry: the same dispatch as Tower (`final_geometry`, `final_point`, `threshold_point`, `runway_length_nm`) answered by `AirportSurface` runway-end queries (mapped centreline end = threshold reference, end true heading = course). `touchdown_point` adds the standard aiming-point distance by runway length (ICAO Annex 14 rule), labelled as such. FAF/IF gameplay fixes are recomputed on the real extended centreline of every usable end.
* Runway selection: `proposed_runway()` is the existing wind rule (largest headwind component, two-decimal ties to the primary runway, then length) over the usable ends. `set_runway(end)` is the ATC override (`None` returns to the proposal); a wind change never replaces an override; changes wait while the runway in use is occupied. Tower and Approach share the code. `runway_override` is saved (schema 14, real-runway sessions only).
* ILS: `navigation.IlsRecord` and `navigation.bundled_ils_records(icao)` are the only source of ILS parameters. The bundled navigation data has none, so the function returns `[]` for every airport. Records are accepted only for a usable end whose heading matches the localizer course within 5°; others are listed in `ils_rejected`. `approach_kind(end)` is "ILS" only for an accepted record, otherwise "straight-in"; phraseology follows it on real runways (schematic sessions keep their original wording). `glide_path(plane)` returns a reference height and deviation only when the record has a glide-slope angle and threshold crossing height.
* Display: `RadarView._map_approach_real` draws every mapped runway (excluded ones dotted), the extended centreline of each usable end, the FAF/IF and touchdown reference of the runway in use; `approach_notices()` (data status, excluded runways, missing or rejected ILS data) are drawn at the top left. The workstation top bar has the runway selector ("RWY auto (wind: X)" + usable ends).

### Session configuration

`SessionConfig` holds position, airport, mode, difficulty, density, seed, weather, time of day, duration and advanced overrides. `SessionConfig.rules()` merges the mode, difficulty, density and time-of-day entries of `data/gameplay_profiles.json` with the overrides into one dictionary (`auto_accept_handoff`, `auto_transfer`, separation, look-ahead, traffic target and rate, request/error/emergency rates and so on). `PositionSession` reads only that dictionary, so a rule can be tuned in data without code changes. The setup screen displays the same resolved values.

### Positions

`PositionSession(Simulation)` overrides airport loading, the tick loop and traffic generation, and adds commands. A position is described by a profile in `gameplay_profiles.json` (label, radar range, responsibilities, objectives) plus spawn builders named `_spawn_<position>_<kind>` and branches in `_coordinate` (offers and transfers), `commands_for`, `altitude_options` and `summary`. Adding a position such as Ground or Delivery means adding a profile, its spawn builders and its coordination rules.

Aircraft carry a `control` state: `PENDING` (offered, not yet on frequency), `OWNED` or `RELEASED`. Commands are refused unless the aircraft is `OWNED`. The interface asks `commands_for(plane)` which controls to show.

- Tower: surface phases `PARKED → TAXIING → HOLD SHORT → LINING UP → LINED UP → TAKEOFF ROLL`, then airborne and released at 2,500 ft; arrivals `APPROACH → FINAL → ROLLOUT → VACATED → TAXIING → AT GATE`. On the real layout: one aircraft per runway, crossings need a clearance, line-up/take-off/crossing clearances reserve the runway (schematic sessions: one runway, as before).
- Approach: arrivals offered at 46 NM, forced onto frequency at 37 NM with a penalty; ILS capture when within 1 NM of the centreline, 2.5–24 NM out, within 60° of the course and not more than 2,500 ft above the 318 ft/NM path; released to Tower inside 8 NM. Departures must leave near their exit gate at or above 9,000 ft.
- En-route: area radius from `hubs.json`; overflights follow the great-circle chord between two network airports where it crosses the area; arrivals are released to Approach at the 40 NM ring; outbound transfers only happen while the aircraft is flying away from the hub.

### World geometry

`build_world` projects the hub with an azimuthal-equidistant projection in NM. The longest runway with surveyed ends gives the runway direction and length. Stands, taxi routes, hold-short and exit points, eight compass gates, FAF/IF markers and the terminal ring are constructed around it and are schematic.

### Traffic generation

`TrafficModel` merges `airline_networks.json` (estimated) with `airline_routes.json` (sourced; takes precedence, including variant restrictions, frequency and service dates). For the hub it builds arrival and departure options and, for En-route, overflight options from pairs whose great circle passes within 85% of the area radius with both airports at least 60 NM outside it. Route choice is weighted by sourced frequency, a trunk-weight table or a distance heuristic, times a passenger or cargo time-of-day factor. Aircraft choice is weighted by fleet count × stage-length suitability among variants that pass range (distance × 1.1), runway screening at both ends (`runway_screen`, relaxed for short sectors), the A380 airport list and date validity. Each flight uses its own generator seeded from the session seed, position, airport and a running index, so sessions are reproducible and saves need no generator state.

### Audio

`AudioDirector.submit(event, now)` maps an event category to a tone, volume group and priority. Tones wait in a priority queue of at most 12; tones of priority 60 or more are never dropped. Speech is queued separately and played one transmission at a time after pending tones; routine speech older than 25 seconds is skipped while the transcript keeps it. `set_condition("loss", active)` repeats the alert every 5 seconds while separation stays lost. `QtAudioBackend` plays WAV files generated at first run into `%APPDATA%\ATC Simulator\audio` with `QSoundEffect` and speaks with `QTextToSpeech`; `NullBackend` is used in tests and when no device exists.

### Persistence

Save schema 14. `open_session(path)` reads the file, builds a `PositionSession` from the saved configuration and layout mode (or a legacy `Simulation`), and calls `load_session`, which validates everything before changing live state. Session extras (score, statistics, conflict history, timers, `airport_layout`, `surface`) are validated by `PositionSession.validate_session_state`; `validate_session_references` then cross-checks the surface block against the restored aircraft. Schema 14 records `airport_layout` (`{"mode": "real", "icao", "layout_version"}` or `{"mode": "schematic"}`), `runway_override` for real-runway sessions, and, for real-layout Tower sessions, `surface` = `{"aircraft": {callsign: GroundState}, "runway_occupancy": {runway: callsign}}`. Routes are stored as node/edge ids and re-checked on load; no geometry is saved. A save whose `layout_version` differs from the installed layout is refused with an explanation. Schema 1–13 position saves are restored on the schematic layout and continue exactly as before (fixtures from the previous release in `tests/data/legacy`).

### Tests and release

Tests live in `tests/`: `test_simulation`, `test_aviation_data`, `test_traffic_management` (pre-existing), `test_content`, `test_session`, `test_audio`, `test_ui` (Qt offscreen). `build_release.ps1` runs them, packages with PyInstaller, runs the frozen `--self-test`, and compiles the installer straight into the project's main folder (`-OutputDirectory` to change).

The sections below describe earlier increments; statements there about the VVTS-only scope refer to the legacy scenarios.

## Current prototype

The desktop client uses PySide6 widgets and a custom `QPainter` radar view. `atc/simulation.py` contains aircraft state, a deterministic sample scenario, fixed-step motion, clearances, and closest-point conflict prediction. `atc/ui.py` presents state and translates button actions to simulation commands. The renderer does not own aircraft state and the model does not import Qt.

## Aviation data layer (2026-11-16)

- `data/aviation.sqlite3` is a read-only embedded SQLite import of global airport and runway records. `atc/aviation_data.py` resolves ICAO/IATA/GPS identifiers and screens runway length, width and surface. `tools/import_ourairports.py` reproducibly imports source CSVs and records their hashes, license, quality note and retrieval date.
- `data/aircraft_profiles.json` stores 43 aircraft variants separately from their ICAO type code. The simulator retains variant identity on each flight and uses variant climb/descent profiles and category turn rates. Performance numbers are estimates, not certified performance.
- `data/airlines.json`, `data/airline_fleets.json` and `data/airline_routes.json` separate marketing/operator identity, fleet assignment and route relationships. Counts are dated and source-linked. Fleet assignments lacking subtype/count certainty are excluded from weighted generation.
- Supplemental flight generation uses a stored session seed and per-flight deterministic RNG. It first selects an operator-published route appropriate to the active VVTS scope, then fleet-weights eligible variants and rejects airport runway/range incompatibilities. Times and flight numbers are still simulated, not a schedule feed.
- Global airport data is reference data, while the current radar remains on the legacy synthetic VVTS local grid. A real map projection and airport-specific scenario loader are still required before the global coordinates can drive radar motion or full airport operations.

Coverage generation is available with `python tools/report_aviation_data.py`; the checked report lives under `docs/reports/`. Persistent cross-session repetition history, time-of-day waves, curfews, route schedules, subsidiary/codeshare execution and current-date fleet selection remain future work.

Route records may constrain aircraft variants and carry published daily frequency. The generator selects only routes active on the simulation date with an eligible, range-capable and airport-compatible fleet; it weights route choice by published frequency where available (neutral weight 1 when unknown), then samples variants by dated fleet counts. Fleet and service `valid_from`/`valid_to` bounds are enforced. Snapshot `as_of` values are not treated as lifetime intervals. The data default date is 2026-11-16 and can be supplied to `Simulation(simulation_date=...)`; it advances with full simulation days and is persisted in save schema 12. As of this release, VVTS route generation covers 5 operators and 5 airport pairs; fictional flight numbers and times remain separate from source facts.

Historical fleet selection remains incomplete: most assignments have snapshot dates but no documented start/end validity windows. Those records are not automatically excluded before/after the snapshot because doing so would incorrectly infer fleet retirement/introduction dates.

## Arrival sequence assistance

`atc/traffic_management.py` calculates a live arrival queue from aircraft position, ground speed, broad wake category, runway occupancy and airport visibility. ETA uses straight-line distance with a short final-leg allowance; each following aircraft receives a coarse wake-based spacing slot, enlarged when visibility is poor. `Simulation.arrival_sequence()` exposes the estimate to the UI. This is advisory gameplay logic on synthetic radar coordinates, not procedure-grade trajectory prediction or regulatory separation guidance.

## Weather and runway configuration

The VVTS scenario defines authored weather presets in `data/airport_vvts.json`. Selecting one updates wind, visibility, precipitation and a coarse traffic-capacity factor. Runway direction is selected by comparing wind direction against surveyed runway-end bearings from the bundled OurAirports database. The prototype taxi network only models 07L/25R, so runway selection is limited to those ends; a change requested during runway occupancy is queued until the runway is vacated. Taxi, takeoff and landing clearances use the active end and its heading. These weather values and capacity factors are gameplay data, not live meteorology or published airport procedures.

Session schema 12 stores the selected weather preset, active runway, queued configuration and simulation date. Earlier saves migrate to scenario defaults. Dataset runway ends without surveyed endpoint coordinates use the authored local-grid fallback heading.

## Windows distribution

Development uses PyInstaller onedir; `build_windows.ps1` adds the app icon and Windows version resources. The release entry point `build_release.ps1` validates dependencies, runs unit tests, builds onedir, invokes Inno Setup 7, verifies `ATC-Simulator-Setup.exe` and captures a timestamped log. The Inno script uses a stable AppId, per-user installation, selectable location, Start Menu shortcut and optional desktop shortcut. It does not delete user save files. `tools/test_installer.ps1` tests install, upgrade, launch and uninstall in a temporary directory.

## State model

An aircraft currently carries callsign, airline name/designator/radiotelephony callsign, registration, type, origin/destination, local east/north position in NM, heading, speed, altitude, assigned values, operational phase, arrival/departure role, route label, and a short position history. Airport, airline, aircraft profile, and scenario samples live in JSON under `data/`. Conflict results carry both callsigns, estimated closest distance, vertical separation, time to CPA, and severity.

## Update and performance

The UI timer requests one simulation second per tick. Position integration uses knot-to-NM conversion per fixed second and is independent of render rate; turns and vertical motion are rate limited. Aircraft can follow waypoint legs, accept direct-to amendments, and switch to vectors on heading assignment. Sample waypoints use a synthetic NM grid. Conflict prediction samples horizontal and bounded vertical projections at the same 15-second intervals. Arcade, Standard and Realistic presets vary horizontal/vertical alert thresholds and prediction horizon; Custom exposes those values independently. The initial workload is tiny (11 aircraft); pairwise projection is O(n² × horizon samples), appropriate for a small radar picture. For FIR-scale traffic, use spatial/sector indexing and measured update budgets.

## Extension boundaries

Next modules should split domain types, flight plans/navigation, aircraft performance, traffic scheduling, airport geometry/ground routing, airspace/sector ownership, communication/readback state, weather, and traffic-flow services. Operational scope should be a domain configuration (owned positions, airspace, airport dependencies, handoff rules) rather than a radar zoom setting. UI adapters should issue validated commands to the simulation and display events from it.

The initial scope selector loads separate authored traffic banks, controller station labels, responsibility summaries and radar ranges from `game_modes.json`. The FIR scope uses a separate multi-airport/en-route scenario and airport-node layer. Scope choice is included in saved state. Single Airport has separate surface movement, taxi-route progression, hold-short, landing/touchdown and a runway occupancy lock. FIR aircraft receive an owner from the synthetic rectangular WEST/CENTRAL/EAST sectors in `airspace_fir.json`. Crossing a boundary queues a transfer offer; the controller accepts it explicitly. Ownership and pending offer survive save/load. Sample coordinates and boundaries are illustrative, with no validated real FIR sector data or inter-FIR coordination.

## Packaging

PyInstaller's Windows onedir build creates an `.exe` plus bundled runtime and Qt files. Build on Windows for Windows. Do not redistribute external aviation datasets until their source licenses permit it. Current sample traffic is authored for this prototype.

## Save/load

`atc/persistence.py` owns the versioned `.atc` envelope and atomic filesystem writes. Version 8 saves include scope, waypoint legs, surface/runway state, difficulty settings, radio history, pending readbacks and sector/handoff state, with migrations from versions 1–7. The loader checks save size/schema, runtime values, aircraft identifier uniqueness, surface states, numeric bounds and track history before mutating the active simulation. The simulation provides a JSON-compatible snapshot; UI-only selections such as radar range are stored in a separate view object. Incompatible future schemas require an explicit migration.

## Trade-offs

Python/PySide6 is fast to iterate and well suited to vector-heavy desktop tooling. It is less suitable than a compiled game engine for elaborate 3D scenes and requires careful profiling if the simulation grows substantially. The chosen build bundles Python/Qt and is larger than a minimal native binary. This is acceptable for an ATC workstation prototype.
