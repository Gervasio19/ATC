# Technical Architecture

## Current prototype

The desktop client uses PySide6 widgets and a custom `QPainter` radar view. `atc/simulation.py` contains aircraft state, a deterministic sample scenario, fixed-step motion, clearances, and closest-point conflict prediction. `atc/ui.py` presents state and translates button actions to simulation commands. The renderer does not own aircraft state and the model does not import Qt.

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
