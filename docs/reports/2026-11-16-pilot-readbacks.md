# Phase Report — Delayed Pilot Readbacks

## Implemented

- Transmitted clearances enter a bounded 100-line radio history.
- The selected AI pilot schedules an exact clearance readback after a deterministic 2–5 simulated seconds.
- The UI renders recent ATC and pilot transmissions from simulation state instead of fabricating an immediate “Wilco” reply.
- Save schema v8 preserves radio history, queued readbacks and sector state, migrates versions 1–7 and validates pending callsigns/timing.

## Validation

- 30 simulation tests pass, including delayed response timing and save/load of a queued readback.
- Python compile checks pass.
- Offscreen Qt smoke check confirmed a pilot response appears in the communication panel only after advancing simulation time.
- Windows onedir package rebuilt; the `.exe` stayed running for five seconds and all nine data files were present.

## Limits

Readbacks echo the transmitted command in text. There is no voice audio, frequency/channel management, readback-error detection, controller correction workflow or configurable pilot autonomy yet.
