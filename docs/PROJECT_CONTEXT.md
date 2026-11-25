# Project Context

## Current state (2026-11-25, latest): initial parked airport traffic

- **Population.** Every Tower session on the real layout (14 airports) starts with 50–80 % (random per
  session) of its parking capacity occupied.
  - Capacity: operational stands that fit the smallest departure type, or of unknown size. Nothing is
    invented.
  - Aircraft: stand-compatible types from the departure traffic model, with unique callsigns and a `SIMP`
    registration series.
  - At least 20 % of the stands for each stand size stay free.
- **Parked vs active.** Parked aircraft live in `PositionSession.parked_aircraft`, outside `aircraft`.
  - They are not radar targets and take no instructions; the radar draws them as static shapes at stands.
  - Their stands are held in `GroundControl.parked_stands`.
- **Activation.** A scheduled departure activates the parked instance itself, keeping its identity and
  stand, and the normal taxi workflow follows. An arrival waiting 30 s with no reachable stand releases a
  parked aircraft on a stand it can reach.
- **New Game.** Each session uses its own random stream (`{seed}:parked:{airport}`) and a fresh session
  object. Parked traffic leaves scheduled traffic draws unchanged: `measure_tower --no-parked` reproduces
  the previous build exactly.
- **Saves.** Schema 14 with optional `parked_traffic`; older saves have none.
- **Results.** Tests: 466 passed, 1,965 subtests. Benchmark: 0 taxi and 0 runway infringements at all
  airports. Report: `docs/reports/2026-11-25-parked-traffic.md`.

## Current state (2026-11-25, later): runway allocation audit, close parallels, panel fixes

- All 14 playable airports were audited (OMDB is not playable at Tower).
  - Runway identification (reciprocal ends, L/C/R sides) was correct everywhere.
  - Runway pairs are now classified by geometry (`runway_config.relation`): independent (760 m or more),
    close parallel (parallel within 5°, 210 to 760 m) or dependent (crossing, converging, or under 210 m).
  - Close parallels are used together **segregated only**: one runway for departures, the other for
    arrivals. Examples: VVTS DEP 25L · ARR 25R, also VVNB, SBGR, VIDP 11L/11R, KATL 08L/08R and EDDF
    07C/07R.
  - Take-off from a close parallel waits while an arrival to the other runway is within 2.5 NM on final.
  - In automatic mode, a lone independent runway is paired with its close parallel (VVTS, VVNB, SBGR).
  - Crossing, converging, opposite-flow and reciprocal combinations are still refused.
- **Runways panel.** The once-a-second refresh no longer overwrites unapplied choices, so Automatic can be
  switched off per role. Apply and Revert are explicit, and each role shows a per-role reason computed with
  the Apply validation. The top-bar selector shows "DEP … manual · ARR … auto" instead of claiming "auto".
- **Benchmark fix (D3).** A departure is no longer spawned at a stand inside the separation envelope of an
  aircraft moving on the surface. This was found at SBGR by the benchmark and is pre-existing.
- **Results.**
  - Save schema unchanged (14).
  - Tests: 444 passed, 1,911 subtests.
  - 30-minute benchmark: 221 → 230 movements, 0 taxi and 0 runway infringements at every airport. The FAOR
    deadlock is unchanged (pre-existing).
  - Report: `docs/reports/2026-11-25-runway-allocation-audit.md`. This revises Product Owner decision 2 of
    the runway-roles increment, at the Product Owner's request.

## Current state (2026-11-25): independent departure and arrival runways

- Departure and arrival runways are separate roles at Tower and Approach on the real layout
  (`atc/runway_config.py`, `PositionSession`). Each role is automatic or manual. A runway end may serve
  both (mixed), and `active_runways` is the union, arrivals first.
- **Automatic mode:**
  - wind direction per runway (the existing rule);
  - wind and visibility guidelines;
  - mutually independent runways only (no crossing runways, no parallels under 760 m, no opposite flows);
  - capped by density, 2/2/3/4;
  - split by demand with hysteresis;
  - departures on the longest runways.
- **Manual mode:**
  - per-role selections persist; invalid ones are refused with reasons;
  - closures and reopenings with fallback to automatic;
  - changes wait while a runway that would leave use, turn round or lose a role is occupied or reserved by
    a clearance; such a runway cannot be closed either.
- **Eligibility** is unchanged (`usable_ends` from the capability model). Occupancy and separation stay
  airport-wide, and committed aircraft keep their runway.
- **UI:** the top-bar selector, plus a **Runways…** panel (DEP/ARR, automatic/manual, reasons, closures).
  The radar tags DEP/ARR.
- Save schema unchanged (14), with optional `runway_roles`. 30-minute measurement: 183 → 221 movements,
  0 taxi and 0 runway infringements. FAOR seed 7 shows an unresolved taxiway deadlock, which also occurs
  with a single runway at other seeds (pre-existing reservation limit). Report:
  `docs/reports/2026-11-25-runway-roles.md`. Product Owner decisions are listed there in §10.

## Current state (2026-11-24): radar map, FIR data, zoom, surrounding traffic

- The radar has a geographic basemap for position sessions:
  - land, coastline, lakes and country borders from Natural Earth (public domain)
  - reference airports
  - FIR boundaries: the controlling FIR is stronger and named, neighbours are labelled
  The map uses the radar's own projection. Legacy scenario grids get no basemap. Modules: `atc/airspace.py`,
  `atc/basemap.py`, `atc/radarmodel.py`, `atc/ui/basemap_layer.py`. Details: `docs/RADAR_AND_AIRSPACE.md`.
- FIR data is two layers:
  - an authored registry, `data/airspace/fir_registry.json`: 58 records, the 14 hub FIRs cross-checked, the
    neighbours unverified
  - VAT-Spy boundaries, `data/airspace/fir_boundaries.json.gz`: CC BY-SA 4.0, community data, approximate,
    not official; 56 boundaries, with computed adjacency and validation
  The audit confirmed every hub FIR name. KJFK and KATL are now New York ARTCC (KZNY) and Atlanta ARTCC
  (KZTL). The RJJJ and YMMM boundaries are unavailable and stated on the scope. SBGR's FIR remains
  unconfirmed. Gameplay areas are labelled as gameplay, never as FIR, TMA or sector. No real sectors,
  UIRs, airways or waypoints exist.
- Zoom limits are derived from the scope extent (`gameplay_profiles.json` `radar_view`): Tower 1–50 NM,
  Approach 3–200 NM, En-route up to 400–1500 NM according to the FIR. Four scale bands control layers,
  simplification and label detail.
- Handed-off aircraft stay on the scope while outbound, out to `coverage_nm` (40 / 160 / 400 NM).
  Past their old removal point they are `display_only`: excluded from conflicts and spawn spacing, and still
  refusing all instructions. Ownership classes are shown by symbol and tag (`HO`, `XFR`, `OUT`). Traffic in
  neighbouring FIRs is not generated (audited, extension proposed).
- Save schema unchanged (14). Report: `docs/reports/2026-11-24-radar-airspace.md`.

## Current state (2026-11-22)

- Tower coverage: 14 of 15 hubs on the real layout. The importer classification is unchanged; a per-mode capability model (`atc/surface/capabilities.py`) restricts Tower at VTBS, VHHH, KJFK and KATL to the runways that passed validation, because their only critical findings are runway-local reference disagreements and every taxi-network check passed. OMDB stays refused (no runway passed; the reference contradicts itself). The restricted-Tower policy and the OMDB exception await Product Owner approval. Report: `docs/reports/2026-11-20-tower-coverage-remediation.md`.
- Ground separation is predictive (`atc/surface/separation.py`, `GroundControl`): 60 m between aircraft reference points plus, in addition, 15 m physical clearance between the footprints (the larger requirement applies), predicted along each route (0–30 s detailed, to 120 s coarse), fixed yielding rules, waiting points clear of the other aircraft's route, protected holding points outside runway envelopes, runway clearances refused while an aircraft stands within the runway envelope, and a per-second guarantee. 0 infringements in the 30-minute measurement at all 14 airports (was up to 1,648 pair-seconds). Report: `docs/reports/2026-11-20-aircraft-separation-remediation.md`.

- Taxiway gridlock prevention (`atc/surface/reservation.py`):
  - Taxiway resources from each airport's graph: exclusive intersections, single-lane segments used one
    direction at a time.
  - Lookahead reservation to a safe stopping point with the way out reserved; direction claims with
    precedence; waiting-time priority.
  - Wait-for-graph deadlock detection, then recovery: a forward-only re-route; or one aircraft goes first,
    under strict conditions that never bypass reservation ownership or separation; otherwise the aircraft
    stay stopped and ATC is alerted.
  - No turnaround, automatic or ATC-requested, without taxiway width data (none exists).
  - One-way taxiways deferred until authoritative data exists (mechanism only).
  - 30-minute measurement at 14 airports: 0 unresolved deadlocks and 0 infringements.
  - Report: `docs/reports/2026-11-20-taxiway-gridlock-remediation.md`.
- Hybrid ILS (`atc/ils.py`):
  - REAL ILS only from a validated sourced record (none bundled; real ILS sourcing deferred).
  - SIMULATED ILS from validated runway geometry with explicit simulation settings: 3.0°, 50 ft, no
    frequency.
  - ILS UNAVAILABLE for invalid records or geometry, with no silent fallback.
  - ILS UNVERIFIED (LEGACY) for schematic/legacy runways and records without a source.
  - Guidance is display only. The existing straight-in approach clearance is unchanged. ILS auto-follow is
    a separate explicit clearance with independent localizer and glide-path capture; it is not an autoland.
  - Report: `docs/reports/2026-11-20-hybrid-ils-remediation.md`.

## State on 2026-11-20

- Tower plays on the real airport layout (`AirportSurface`, OpenStreetMap) at the 10 Tower-playable airports: smooth taxi along real taxiways, context-based taxi speed, holding before the actual holding bars, runway crossings with clearances, per-runway occupancy, landing exits, stand proposal and assignment, re-routing, ATC hold, 60 m / one-per-intersection safety stops. The radar draws the same surface. Tower is not offered at the five airports whose layout failed validation (VTBS, VHHH, OMDB, KJFK, KATL). Report: `docs/reports/2026-11-20-tower-gameplay.md`.
- Save schema 14 (airport layout record and surface state). Schema 1–13 saves load as before; schema-13 position saves stay on the schematic layout.
- Approach uses the real runway geometry at 14 hubs (OMDB keeps the schematic runway with a warning), with wind-proposed runway selection and ATC override (shared with Tower), runways that failed validation excluded, and explicit warnings. There is no ILS data in the bundled navigation data, so no real ILS or glide path is shown anywhere on real geometry (superseded 2026-11-22 by the hybrid ILS above: simulated ILS is shown, labelled as such). Report: `docs/reports/2026-11-20-approach-integration.md`. En-route unchanged.

## Earlier state (version 0.2.0, 2026-11-17)

- The application starts on a main menu. A session is configured in the setup screen (game mode, operational position, airport or sector, difficulty, traffic density, weather, time of day, length, seed, advanced overrides) and then played in a position-specific workstation.
- Three operational positions are playable on 15 hubs: Airport/Tower, Approach/Departure and En-route/FIR. Each has its own radar scope, traffic generation, aircraft ownership, command set, transfers, objectives and scoring. A session cannot change position; a new session is started from the menu.
- `atc/simulation.py` remains the Qt-free core (motion, clearances, conflict prediction, readbacks, legacy authored VVTS scenarios). `atc/session.py` adds `PositionSession` on top of it; `atc/config.py` resolves setup choices into rules from `data/gameplay_profiles.json`.
- Content: 72 aircraft variants, 55 airlines, 395 fleet rows and estimated route networks. Six airlines have cited fleet data; the rest are labelled estimates. `tools/author_estimated_content.py` is the editable source of the estimated layer.
- Audio: generated alert tones and text-to-speech pilot transmissions through `atc/audio.py`. The spoken audio is synthetic.
- Settings (theme, display, audio, last setup, tutorial state) and the autosave are stored in `%APPDATA%\ATC Simulator`.
- Save schema 13; schemas 1–12 (legacy scenarios) still load and open in the new workstation.
- Release: PyInstaller onedir + Inno Setup; the installer is written to `ATC-Simulator-Setup.exe` in the project's main folder (ignored by Git), not under `dist`.
- Product decisions taken with the Product Owner on 2026-11-16: playable hubs include VVTS and VVNB plus other world hubs, each with Tower, Approach/Departure and its FIR area; estimated fleets and routes are acceptable when labelled; radio audio uses the built-in Windows voices plus tones.

The sections below record earlier increments.

## Confirmed product requirements

- PC game with a Windows `.exe` release target.
- Focus on ATC operations and an information-dense controller workstation.
- Long-term operational scopes: single airport, ARR/DEP and entire FIR.
- Route-based and vector-based control, AI pilots/readbacks, predictive conflict monitoring, airline identity, configurable realism, weather and data-driven airport/airline content.

## Current repository state

- New prototype using Python 3.11+ and PySide6 6.11.
- The simulation is independent of Qt presentation and advances in one-second fixed steps; sample airport, airline, aircraft-profile, and scenario data are separate JSON files.
- Current workstation includes radar targets, flight strips, data-backed identities, aircraft profiles, vector/route commands, text readbacks, conflict display, pause, and supplemental traffic insertion.
- Scope selector loads three distinct traffic banks: close-in VVTS tower traffic (7 tracks / 20 NM), VVTS arrival/departure approach traffic (11 / 40 NM), and Ho Chi Minh FIR multi-airport/en-route traffic (8 / 120 NM). FIR displays synthetic WEST/CENTRAL/EAST sectors with track ownership and accepted handoffs. Airport has an initial surface workflow; complete controller positions and sector operations remain incomplete.
- Single Airport has two parked surface aircraft, four authored taxi routes, hold-short, takeoff and conditional landing clearances, touchdown, taxi-in and single-runway occupancy. Ground vehicles, complete airport geometry/capacity and more realistic runway operations remain unimplemented.
- Session save/load is integrated through the Session menu and `Ctrl+S`/`Ctrl+O`; versioned sessions validate before applying and write atomically.
- Route strings map to sample waypoint legs; players can follow the plan or direct a selected aircraft to a fix, and a heading clearance changes navigation back to vector mode. Pilot readbacks are queued on a deterministic 2–5 second radio delay. Save schema version 8 preserves scope, surface/runway state, route progress, difficulty, radio and sector state and migrates versions 1–7.
- Windows package workflow: PyInstaller onedir, intended to bundle the Python and Qt runtimes alongside the executable.

## Aviation-data expansion and installer update (2026-11-16)

- Embedded the OurAirports public-domain airport/runway snapshot (86,368 airport records, 47,359 open runway records) in SQLite. It is global reference data with community-submitted accuracy; most airports have no bundled taxiway/gate/procedure details.
- Expanded aircraft profiles to 43 variants and operator identities to 15 airlines across 12 countries. Added source-dated fleet rows and operator-published routes. Weighted generation is intentionally restricted to five operators with dated variant quantities, and only three route operators/four airport pairs are presently connected to session traffic.
- Supplemental aircraft now receive a variant selected by airline fleet counts, use published route links, pass approximate airport runway/range screens and vary reproducibly by session seed. Existing SIA scenario samples were corrected from 737-800 to A350-900.
- The approach panel now calculates arrival ordering and ETA from active tracks; wake category, visibility and runway occupancy affect the suggested sequence slots. These remain illustrative controller aids.
- Added a global data report and aviation data tests; save schema 10 persists the seed and variant identity. Compatibility is an approximate screen, not performance dispatch.
- Added an Inno Setup 7 installer definition, release build script, app icon and Windows version resources. The quick PyInstaller workflow remains separate from full release packaging.
- Release build produced `dist/installer/ATC-Simulator-Setup.exe`. A Windows smoke workflow installed it, reran setup as an upgrade, launched the installed app, uninstalled it, and confirmed an external user-save sentinel remained intact.

## Confirmed versus proposed

- Confirmed: Windows PC and `.exe` target, as requested by the Product Owner.
- Chosen implementation for this prototype: Python + PySide6 + PyInstaller, based on available tools, desktop UI needs, and quick Windows packaging.
- Proposed future architecture: keep simulation core engine-independent and represent scope, airport, airline, aircraft, and route content as data. This prototype starts that separation but does not yet have a global database or implemented multi-scope operation.

## Known limitations

See README and the technical architecture document. Current positions and procedures are illustrative local coordinates, not authoritative aeronautical data.
