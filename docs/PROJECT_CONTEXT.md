# Project Context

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
