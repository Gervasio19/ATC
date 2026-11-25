# ATC Simulator

A Windows air traffic control game. Work **Tower**, **Approach/Departure** or **En-route** at 15 world hubs, with traffic drawn from 55 airlines, 72 aircraft variants and airline route networks. Version 0.2.0.

## What you get

- **Main menu and session setup**: game mode (Arcade, Standard, Realistic), operational position, airport or sector, difficulty (Easy to Expert), traffic density (Low to Very High), weather, time of day, session length, seed, and optional advanced rule overrides. A summary panel shows the actual rules each choice produces.
- **Three positions with different jobs**
  - *Tower*: taxi, line-up, take-off and landing clearances, go-arounds, runway occupancy.
  - *Parked traffic*: every Tower session on the real layout starts with 50–80 % of the airport's parking capacity occupied (a new random share, stands and aircraft each session). Parked aircraft are drawn at their stands but are not radar targets and take no instructions; scheduled departures come from them, keeping their callsign, registration, type and stand.
  - *Departure and arrival runways* are configured separately: automatic (wind, weather, traffic demand, more runways at higher density) or chosen by you per role, with runway closures. Close parallel runways (210–760 m apart, e.g. VVTS 25L/25R) are used together only segregated, one for departures and the other for arrivals, with take-off held while an arrival to the parallel is on short final. Crossing or converging runways and opposite flows are never used together. See [docs/RUNWAY_CONFIGURATION.md](docs/RUNWAY_CONFIGURATION.md).
  - *Approach/Departure*: accept arrivals, vector and sequence them onto the ILS, climb departures to their exit gate.
  - *En-route*: accept aircraft from adjacent sectors, resolve conflicts at cruise levels, descend arrivals to the terminal boundary, hand off before the area boundary.
- **15 hubs**: Ho Chi Minh City, Hanoi, Singapore, Bangkok, Hong Kong, Tokyo Haneda, Delhi, Dubai, London Heathrow, Frankfurt, New York JFK, Atlanta, Sydney, Johannesburg, São Paulo Guarulhos.
- **Radar**: three complete themes (Black, Ocean Blue, Green), de-cluttered data blocks, conflict and separation-loss display, pan, cursor-anchored zoom in whole-NM steps.
  - *Geographic map*: land, coastline, country borders and reference airports (Natural Earth). FIR boundaries are drawn as approximate community data (VAT-Spy). The controlling FIR is named and stronger; neighbouring FIRs are labelled; gameplay areas are labelled as gameplay.
  - *Zoom per position*: Tower 1–50 NM, Approach 3–200 NM, En-route out to a regional view around the FIR (up to 1500 NM). Map detail and labels thin out as the view widens.
  - *Traffic you have handed off* stays visible as it flies into neighbouring airspace, marked `XFR`/`OUT` with hollow symbols; it cannot be instructed.
- **Audio**: a distinct generated tone per event class, pilot transmissions spoken with the computer's text-to-speech voices, priority queueing, volume groups, per-alert switches. Spoken audio is synthetic speech, not recorded radio.
- **Communications panel**: full transcript, "reply needed" highlighting and filter, click a callsign to select the aircraft.
- **Help and tutorial**: in-game help pages and a skippable guided tutorial that can be repeated from the menu.
- **Scoring and debrief**, save/load, autosave with *Continue* on the main menu.

## Run from source

Requires Python 3.11+ and PySide6 6.8+ (developed on Python 3.13, PySide6 6.11).

```powershell
python -m pip install -r requirements.txt
python main.py
```

## Controls

| Action | Input |
| --- | --- |
| Select aircraft | Click it on the radar or in the traffic list |
| Zoom | Mouse wheel (centred on the cursor), `+` / `-` |
| Pan | Drag with the left or right button |
| Reset view | Double-click empty radar, middle-click, or `Home` |
| Centre on an aircraft | Double-click it |
| Pause | `Space` |
| Next aircraft needing attention | `Tab` |
| Heading / level / speed field | `H` / `A` / `S`, then `Enter` |
| Mute | `M` |
| Help | `F1` |
| Save session | `Ctrl+S` |

In-game **Help** explains each position, the radar symbols, the sounds and the scoring.

## Tests

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s tests      # or: python -m pytest -q
```

The tests cover simulation regression, the FIR registry and boundaries, the radar map, zoom limits and traffic ownership, aviation data validity, traffic generation across seeds and hubs, the three positions, save/load, audio queueing, and the user interface (menu navigation, setup, settings persistence, themes, zoom display, help and tutorial).

## Build the Windows installer

```powershell
.\build_windows.ps1                       # development build: dist\ATC-Simulator\ATC-Simulator.exe
.\build_release.ps1                       # tests, package, packaged self-test, installer
```

The release script writes the installer to **`ATC-Simulator-Setup.exe` in the project's main folder**. `dist\` only holds the intermediate application folder, never the installer. To write it elsewhere use `-OutputDirectory D:\Releases`; if that location is unavailable the script stops with a clear message. The installer is a build output and is ignored by Git. Other options: `-InnoCompiler C:\path\ISCC.exe`, `-SkipTests`.

The script verifies the file was produced by that build and prints its size and hash. `tools\test_installer.ps1 -SetupExe .\ATC-Simulator-Setup.exe` performs a silent install, upgrade, self-test of the installed copy, launch and uninstall in a temporary folder.

`ATC-Simulator.exe --self-test report.json` starts the application without interaction, runs the three positions, plays one tone and one spoken phrase, and records what the audio stack reported. It cannot tell whether sound was actually audible.

The installer is per-user, lets the user choose the folder, adds a Start Menu shortcut and an optional desktop shortcut, upgrades in place and includes an uninstaller. Settings and the autosave live in `%APPDATA%\ATC Simulator` and are not removed by upgrade or uninstall.

## Data and realism

| Content | Status |
| --- | --- |
| Airports and runways | OurAirports open data (public domain) |
| Aircraft profiles (72 variants) | Estimated planning values for gameplay |
| Fleets of 6 airlines | Cited, dated operator documents |
| Fleets of 48 airlines | **Estimates** from general public knowledge, labelled `estimated_public_knowledge` |
| Route networks | Mostly labelled estimates; 14 route records from operator sources |
| Flight numbers, times, taxi layouts, fixes, sector shapes | Generated for the game |
| Coastlines and country borders | Natural Earth v5.1.2 (public domain) |
| FIR names | Registry: 14 hub FIRs cross-checked, neighbours unverified |
| FIR boundaries | VAT-Spy community data, **CC BY-SA 4.0**, approximate, not official |

See [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md). Nothing here is suitable for real flight planning or air traffic control.

## Known limits

- Tower plays on the real airport layout (OpenStreetMap, validated, unverified against official publications) at 14 of the 15 hubs. At VTBS, VHHH, KJFK and KATL it is restricted to the runways that passed validation (the others stay runways for crossings but are not used for take-off or landing); it is not offered at OMDB, where no runway passed. Approach uses the real runway geometry where it passed validation (all hubs except OMDB, which keeps a schematic runway with a warning). No ILS data is bundled, so approaches are straight-in approaches on the runway centreline and no glide path is shown.
- Arrival gates, exit points, the 40 NM terminal ring and the circular en-route area are synthetic. The en-route circle is not the FIR and may cross real FIR boundaries. FIR boundaries are approximate community data. They are unavailable for Tokyo (Fukuoka FIR) and Sydney (Melbourne FIR), and the São Paulo FIR is not confirmed. No real ATC sectors, TMAs, airways or waypoints are drawn.
- Traffic only exists where the game simulates it: around the controlled area and aircraft handed off from it. Neighbouring FIRs do not have their own traffic.
- No ground vehicles, no pushback (aircraft start taxiing from the stand), no SID/STAR procedures, no holding patterns. Ground separation is predictive: at least 60 m between aircraft reference points, and in addition at least 15 m between the two aircraft footprints (length × wingspan, oriented along the route), so the larger requirement applies; checked along each aircraft's predicted route every second; aircraft give way and wait, they are never rerouted automatically. Parallel taxiways closer than 60 m cannot be passed in opposite directions at the same time, and head-on meetings on one taxiway are left to ATC.
- Parked traffic exists only at Tower on the real layout (Approach and En-route have no stands). Its stand sizes are estimates from stand spacing; stands of unknown size accept any type. Parked aircraft are not separated from aircraft taxiing past their stand (the existing parked model). Arrivals can still be left without a reachable stand after vacating at a few exits (FAOR, SBGR), as before this feature: aircraft never turn round without taxiway width data.
- Tower has no local pattern traffic. Close parallel runways are used only segregated (no simultaneous dependent approaches or paired departures, no wake dependency between them); crossing-runway procedures and opposite-direction operations are not modelled, so such runways are never used together.
- The player's own transmissions are not spoken, and there is no voice recognition.
- The legacy authored VVTS scenarios remain loadable from older save files but are no longer offered in the menu.

More detail: [docs/PROJECT_CONTEXT.md](docs/PROJECT_CONTEXT.md), [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md), [docs/DEVELOPMENT_ROADMAP.md](docs/DEVELOPMENT_ROADMAP.md), [docs/reports/2026-11-17-ui-content-audio-positions.md](docs/reports/2026-11-17-ui-content-audio-positions.md).
