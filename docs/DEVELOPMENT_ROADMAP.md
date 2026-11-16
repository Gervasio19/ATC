# Development Roadmap

## Phase 1 — Foundation and workstation slice (in progress)

- Set up a Windows desktop app and runnable source project.
- Separate simulation state from presentation.
- Implement fixed-step motion, select/command flow, strips, radar and initial conflict alerting.
- Package a Windows build and validate launch.
- Versioned atomic save/load for simulation state and workstation settings.
- Remaining: replace the illustrative runway symbol with authored airport geometry; validate commands and expand scenario data/import tools.

## Phase 2 — Approach operational scenario (in progress)

- Implemented initial waypoint progression, follow-route/direct-to controls, and switching back to vectors with heading clearances; improve with validated procedure/airway data and altitude constraints.
- Add structured SID/STAR/approach legs, more detailed aircraft profiles and stable clearance/readback state.
- Add arrival sequencing, realistic conflict prediction and resolution options.
- Synchronized horizontal/vertical projection at 15-second samples over 12 minutes is implemented; continue with trajectory envelopes and controller resolution suggestions.
- Provide scenario goals, scoring, assistance presets and workload indicators.
- Save schema version 2 includes route state and migrates version 1 sessions.

## Phase 3 — Airport operations

- Add runway configuration, approaches/departures, taxiway graph, stands, surface movement and tower/ground positions.
- Connect airport throughput and weather to traffic generation.

## Phase 4 — ARR/DEP and multi-position coordination

- Model position ownership, adjacent units, handoffs, transfer state, arrival metering and departure flows.
- Establish a representative regional data bundle and import pipeline.

## Phase 5 — FIR operations and global content

- Add sectors, en-route airway/procedure following, multi-airport traffic, sector capacity/workload and coordination.
- Evaluate spatial indexing and performance at target traffic counts.

## Validation approach

- Unit tests for clock, pause, dynamics, clearances, and conflict predictions.
- Scenario-level checks for command response, traffic flow, separation warnings and deterministic replay.
- Build the Windows package on Windows and launch the packaged executable, not just the source program.
- Validate data source terms before any redistribution.
