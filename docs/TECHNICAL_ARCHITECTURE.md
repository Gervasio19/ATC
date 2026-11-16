# Technical Architecture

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
