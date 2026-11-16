# ATC Simulator

A Windows PC air traffic control simulator prototype focused on the controller workstation. The current playable slice is a single-airport approach position for Tan Son Nhat (VVTS), with synthetic local radar coordinates and a deterministic sample morning traffic bank.

## Run from source

Requires Python 3.11+ and PySide6 6.8+.

```powershell
python -m pip install -r requirements.txt
python main.py
```

## Build a Windows executable

On Windows, run:

```powershell
python -m PyInstaller --noconfirm --clean --windowed --name ATC-Simulator --onedir --add-data "data;data" main.py
```

The build produces `dist/ATC-Simulator/ATC-Simulator.exe` with its Qt and Python runtime files. The folder is the distributable build; keep it together when copying the game to another PC. This is a self-contained Windows app bundle, though it consists of an `.exe` and supporting runtime/data files rather than one large executable file.

## Prototype controls

- Click an aircraft target or flight strip to select it.
- Use the heading, altitude and speed controls to issue clearances.
- Select **Follow Flight Plan** for waypoint navigation, or select a fix and issue **Direct To**; a heading clearance switches the aircraft to vector navigation.
- Scroll over the radar to change range.
- Pause/resume the simulation or add a sample traffic contact.
- Use **Session → Save session…** (`Ctrl+S`) and **Load session…** (`Ctrl+O`) to resume an operation.

The sample airline identities, aircraft movement rates and traffic bank are loaded from `data/` JSON files. Sample routes, registrations, positions and the runway depiction are illustrative and are not operational aeronautical data.

## Current limits

This is an evolving playable slice, not a complete ATC simulator. VVTS is represented by simplified local radar geometry; traffic, routes, registrations, and waypoint coordinates are illustrative; pilot readbacks are text-based; conflict prediction samples constant-heading tracks with bounded vertical rates; runway/taxiway movement, voice audio, real navigation procedure data, and the ARR/DEP/FIR game modes are not implemented yet. Airline identities and flight routes are sample scenario data, not an operational schedule. Do not use this prototype for real-world aviation decisions.

See [docs/PROJECT_CONTEXT.md](docs/PROJECT_CONTEXT.md), [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md) and [docs/DEVELOPMENT_ROADMAP.md](docs/DEVELOPMENT_ROADMAP.md).
