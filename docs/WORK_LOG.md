# Work Log

## 2026-11-16 — Foundation and first workstation prototype

- Inspected the repository: no source files or prior commits were present.
- Confirmed target from Product Owner: Windows PC `.exe`.
- Selected Python 3 + PySide6 for rapid desktop radar/workstation development; PyInstaller is available for the Windows bundle. No standalone game engine or .NET SDK was installed in the environment.
- Implemented independent simulation state, deterministic local VVTS sample traffic, aircraft motion, heading/altitude/speed commands, text readbacks, conflict estimate, radar targets/labels, strips, selection, pause, traffic add and range control.
- Added JSON sample data for VVTS airport conditions/configuration, airline names/designators/radiotelephony callsigns, aircraft movement profiles and the morning traffic scenario.
- Added project documentation and simulation unit tests.
- Validation: all 7 simulation unit tests passed; Python compile checks passed; the PyInstaller Windows onedir build completed successfully; the packaged `.exe` remained running during a 5-second startup check and the bundled scenario data was present.
- Build output: `dist/ATC-Simulator/ATC-Simulator.exe` plus runtime/data files in the same folder. The executable is 1.7 MB; the full distributable folder includes Qt and Python dependencies.
- Build caveat: this host blocks direct PowerShell script execution, so the documented direct PyInstaller command was used successfully. The equivalent `build_windows.ps1` command is checked in for environments where scripts can run.

## Known remaining work

- Current prototype is not the complete feature set in the Master Project Brief. See roadmap and README for staged work and limitations.

## 2026-11-16 — Session save/load

- Added versioned `.atc` save files containing simulation clock, pause/speed, weather, aircraft state/history, selection, and key radar/workstation view settings.
- Saves use atomic replacement; loads validate schema, bounds, callsign uniqueness and histories before applying state, so invalid files do not partially overwrite a live session.
- Added Session menu, `Ctrl+S` / `Ctrl+O`, source-data provenance documentation and a phase report.
- Validation: all 10 unit tests passed, including round-trip and invalid-file protection; Python compile and offscreen Qt menu smoke checks passed; PyInstaller rebuilt the Windows onedir package; the packaged `.exe` remained running during a 5-second startup check and bundled scenario data was present.
