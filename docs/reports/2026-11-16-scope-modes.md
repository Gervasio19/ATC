# Phase Report — Operational Scope Selection

## Implemented

- Data-driven scope profiles for VVTS tower, VVTS approach ARR/DEP, and Ho Chi Minh FIR.
- Separate authored traffic banks with respectively 7 close-in low-altitude tracks, 11 approach tracks, and 8 regional/en-route tracks.
- Scope-specific 20/40/120 NM base radar ranges, station labels, responsibility badges, FIR airport-node display and en-route track count.
- Selecting a scope starts its own scenario; saved sessions retain their scope. Save schema v3 migrates v1 and v2 saves.

## Validation

- 19 simulation unit tests pass.
- Offscreen Qt workflow verified switching ARR/DEP → FIR → airport and saving/reloading the FIR scope, including its traffic and radar range.

## Remaining to complete these scopes

- Single Airport needs Ground/Tower positions, taxiway graph, surface movement, runway occupancy and takeoff/landing clearances.
- FIR needs sector ownership, transfer points, handoffs, adjacent-unit coordination and sector workload/capacity.
- The regional map and scenario positions are synthetic gameplay data, not geographic aeronautical content.

## Follow-up implementation

The later Single Airport surface phase added a limited taxi/hold-short/takeoff/landing/taxi-in workflow and runway occupancy lock. See the Single Airport surface phase report and current README for remaining limits.
