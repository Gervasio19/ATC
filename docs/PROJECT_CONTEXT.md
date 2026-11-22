# Project Context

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
