# ATC Simulator

A Windows PC air traffic control simulator in active development. Current playable slices cover VVTS tower/surface operations, VVTS ARR/DEP, and a regional Ho Chi Minh FIR radar scenario using deterministic authored traffic.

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

The sample airline identities, aircraft movement rates and traffic bank are loaded from `data/` JSON files. Sample routes, registrations, positions and the runway depiction are illustrative and are not operational aeronautical data.

## Current limits

This is an evolving playable slice, not a complete ATC simulator. The three scope selectors load distinct traffic scenarios and radar ranges, with a regional multi-airport picture for FIR. Single Airport supports a small sample of taxi routes, hold-short, takeoff and landing clearances, touchdown and single-runway occupancy. FIR has three synthetic rectangular sectors and manual acceptance of boundary-crossing handoffs. VVTS uses simplified local radar geometry; traffic, routes, registrations, sector boundaries and waypoint coordinates are illustrative; pilot readbacks are text-based; conflict prediction samples constant-heading tracks with bounded vertical rates. Difficulty currently changes conflict alert thresholds and look-ahead only; it does not yet model phraseology complexity or pilot error behavior. Ground vehicles, complete airport geometry/capacity, multiple runway operations, FIR workload coordination, voice audio, validated real procedures, tutorial and other full-release systems remain in development. ARR/DEP and FIR are early scope slices, not feature-complete controller positions. Sample routes are not an operational schedule. Do not use this prototype for real-world aviation decisions.

See [docs/PROJECT_CONTEXT.md](docs/PROJECT_CONTEXT.md), [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md) and [docs/DEVELOPMENT_ROADMAP.md](docs/DEVELOPMENT_ROADMAP.md).
