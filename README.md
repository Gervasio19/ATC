# ATC Simulator

A Windows PC air traffic control simulator in active development. Current playable slices cover VVTS tower/surface operations, VVTS ARR/DEP, and a regional Ho Chi Minh FIR radar scenario. Supplemental traffic uses seed-reproducible, weighted airline fleets and published route connections.

## Run from source

Requires Python 3.11+ and PySide6 6.8+.

```powershell
python -m pip install -r requirements.txt
python main.py
```

## Build a Windows executable

For a quick development build, run:

```powershell
.\build_windows.ps1
```

For a release installer, install Inno Setup 7 and run:

```powershell
.\build_release.ps1
```

The release workflow validates Python and dependencies, runs automated tests, packages the onedir application, compiles `dist/installer/ATC-Simulator-Setup.exe`, verifies outputs, and records a timestamped log under `build/logs`. To use a nonstandard compiler location, pass `-InnoCompiler C:\path\ISCC.exe`. The onedir folder at `dist/ATC-Simulator` is also self-contained and can be used for development smoke checks.

## Prototype controls

- Use the **Control position** selector to start the distinct VVTS tower, VVTS approach or Ho Chi Minh FIR traffic scenario.
- Click an aircraft target or flight strip to select it.
- Use the heading, altitude and speed controls to issue clearances.
- Select **Follow Flight Plan** for waypoint navigation, or select a fix and issue **Direct To**; a heading clearance switches the aircraft to vector navigation.
- In **Single Airport**, select a surface target to taxi via a route to hold-short, issue takeoff clearance, or clear an established inbound aircraft to land and taxi in.
- Scroll over the radar to change range.
- Pause/resume the simulation or add a sample traffic contact.
- Use **Session → Save session…** (`Ctrl+S`) and **Load session…** (`Ctrl+O`) to resume an operation.
- Choose Arcade, Standard, Realistic or Custom in the left control rail. Custom can independently set horizontal separation, vertical separation and conflict look-ahead; these are alerting settings, not real-world separation guidance.
- ATC clearances appear in the radio log; the selected AI pilot reads the clearance back after a short simulated radio delay.
- In Entire FIR, synthetic WEST/CENTRAL/EAST sector boundaries assign tracks to an owning sector and offer a handoff when a track crosses; select that track and accept the transfer in Sector Coordination.
- ARR/DEP shows a live estimated arrival order and ETA. It applies coarse wake spacing and widens the suggested interval in reduced visibility; these are prototype advisories, not regulatory separation minima.

The game bundles OurAirports airport/runway records and selected airline fleet and route references. Supplemental flights are generated only from source-eligible fleet assignments and published routes that pass approximate runway and range screening; schedules and flight numbers remain simulated. Aircraft performance values are estimates. Detailed taxiways, gates, procedures and official local airport/FIR geometry are not included. See [data provenance and licensing](docs/DATA_SOURCES.md) and the generated [coverage report](docs/reports/2026-11-16-aviation-data-quality.json).

## Current limits

This remains an evolving playable slice, not a complete ATC simulator. Current weighted fleet generation is limited to three operators and four airport pairs, despite broader fleet/airline and global airport reference tables. Compatibility checks use estimated performance and runway records only; they do not model detailed gate/stand or taxiway limits, real-time weather performance, traffic curfews, or airport capacities. The flight strips may show illustrative scenario entries with no verified fleet variant. Routes, flight numbers/times, registrations, positions, sector boundaries and waypoint coordinates in authored scenarios are illustrative. The global airport database is community-contributed, has incomplete infrastructure fields and is not operationally authoritative. Single Airport, ARR/DEP and FIR remain early scope slices. Do not use this prototype for real-world aviation decisions.

## Windows installer

The release installer defaults to a selectable per-user install location, adds a Start Menu shortcut, and offers an optional desktop shortcut. Re-running the same AppId setup upgrades the application in place. User sessions are saved through a file picker, outside the installation directory, so upgrade/uninstall does not target them. The installer is built with Inno Setup 7; packaged installation/upgrade/uninstall smoke tests are available in `tools/test_installer.ps1`.

See [docs/PROJECT_CONTEXT.md](docs/PROJECT_CONTEXT.md), [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md) and [docs/DEVELOPMENT_ROADMAP.md](docs/DEVELOPMENT_ROADMAP.md).
