# Development Roadmap

## Version 0.2.0 — menu, positions, audio and content (done 2026-11-17)

- [x] Main menu, session setup, settings, help, about, tutorial; position-specific workstation.
- [x] Session configuration resolved into simulation rules (mode, difficulty, density, advanced overrides).
- [x] Tower, Approach/Departure and En-route sessions on 15 hubs with their own traffic, commands, transfers and scoring.
- [x] Three radar themes, pan, cursor-anchored integer zoom, conflict rendering, label de-cluttering.
- [x] Alert tones, text-to-speech pilot transmissions, audio priority queue and settings; communications panel.
- [x] 72 aircraft variants, 55 airlines, labelled estimated fleets and route networks; network-based traffic generation.
- [x] Installer output to the project's main folder (not `dist`), packaged self-test, installer smoke test.

## Next

- [ ] Hands-on play-testing and balancing of spawn rates, penalties and approach capture tolerance for each position.
- [ ] Replace estimated fleets and networks with sourced data, starting with the hub carriers.
- [ ] Parallel runways and real taxi layouts at the busiest hubs; ground conflict detection.
- [ ] Holding, SID/STAR routes and speed restrictions for Approach; real sector shapes for En-route.
- [ ] Separate Ground and Delivery positions using the existing position-profile structure.
- [ ] Tower local pattern traffic and runway crossings (needs more than one runway).
- [ ] Higher-quality radio audio with a radio filter; optional speech for the controller's transmissions.
- [ ] Listen-through audio verification and an interactive installer check on a clean Windows machine.

The sections below describe earlier increments and are kept for history.

## Aviation data and distribution foundation — current increment

- [x] Import global airport/runway reference data with provenance and hashes.
- [x] Add variant-level aircraft records, dated airline fleet assignments and route references.
- [x] Add seeded, fleet-weighted traffic constrained by route, range and approximate runway compatibility.
- [x] Add coverage reports and regression tests across multiple seeds.
- [x] Replace the placeholder arrival list with live ETA ordering and wake/visibility-aware sequence spacing.
- [x] Define Inno Setup 7 installer and distinct development/release build workflows.
- [ ] Expand eligible operators and operator-published route coverage; implement dated historical fleet selection.
- [ ] Expand taxiway, apron, stand, terminal, procedures and airport-specific operational data from reviewed sources; current weather/runway behavior is a limited authored VVTS gameplay model.
- [ ] Integrate true geographic projection and local real airport/sector scenarios.
- [x] Execute packaged install, upgrade, launch and uninstall validation on Windows in a temporary directory; preserve an external save sentinel.

## Phase 1 — Foundation and workstation slice (in progress)

- Set up a Windows desktop app and runnable source project.
- Separate simulation state from presentation.
- Implement fixed-step motion, select/command flow, strips, radar and initial conflict alerting.
- Package a Windows build and validate launch.
- Versioned atomic save/load for simulation state and workstation settings.
- Remaining: replace the illustrative runway/taxi layout with validated airport geometry; validate commands and expand scenario data/import tools.

## Phase 2 — Approach operational scenario (in progress)

- Implemented initial waypoint progression, follow-route/direct-to controls, and switching back to vectors with heading clearances; improve with validated procedure/airway data and altitude constraints.
- Add structured SID/STAR/approach legs, more detailed aircraft profiles and stable clearance/readback state.
- Improve arrival sequencing from the current ETA and coarse wake-spacing advisory to validated approach-path sequencing; add trajectory envelopes and resolution options.
- Synchronized horizontal/vertical projection at 15-second samples with difficulty-configured look-ahead is implemented; continue with trajectory envelopes and controller resolution suggestions.
- Provide scenario goals, scoring, assistance presets and workload indicators.
- Save schema version 8 includes scope, route, surface, difficulty, radio and sector state and migrates versions 1–7.
- Arcade, Standard and Realistic configure conflict-warning thresholds and look-ahead horizon; Custom allows independent adjustment.
- ATC clearances and delayed AI readbacks are shown in a bounded radio history; pending responses and history are saved.
- FIR has data-backed synthetic sector ownership and controller-accepted boundary handoffs; capacity, dynamic configuration, adjacent FIR coordination and other duties remain incomplete.
- Scope selector loads distinct airport/ARR-DEP/FIR traffic configurations; operational duties remain incomplete across all positions.

## Phase 3 — Airport operations

- Implemented first surface workflow: authored taxi paths from two stands to hold-short, taxi-in, landing/touchdown, takeoff and a runway occupancy lock.
- Add validated airport geometry, runway selection/capacity, ground vehicles, and distinct Tower/Ground positions.
- Connect airport throughput and weather to traffic generation.

## Phase 4 — ARR/DEP and multi-position coordination

- Model position ownership, adjacent units, handoffs, transfer state, arrival metering and departure flows.
- Establish a representative regional data bundle and import pipeline.

## Phase 5 — FIR operations and global content

- Implemented synthetic three-sector ownership, boundary handoff offers and manual acceptance; deepen with validated sector data, transfer coordination, capacity/workload, en-route procedures and traffic flow.
- Evaluate spatial indexing and performance at target traffic counts.

## Validation approach

- Unit tests for clock, pause, dynamics, clearances, and conflict predictions.
- Scenario-level checks for command response, traffic flow, separation warnings and deterministic replay.
- Build the Windows package on Windows and launch the packaged executable, not just the source program.
- Validate data source terms before any redistribution.
