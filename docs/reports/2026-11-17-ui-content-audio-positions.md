# Implementation report — UI redesign, positions, audio and content expansion (v0.2.0)

Date: 2026-11-17. Scope: requirements 1–15 of the redesign brief.

## 1. Implemented

### User interface
- `atc/ui/` package replaces the single `atc/ui.py`: main window shell, menu pages, radar, workstation, tutorial, themes, help content.
- **Main menu**: Continue (active session or autosave), New session, Load session, Guided tutorial, Help, Settings, About, Exit, with a live radar preview.
- **Session setup** in the order mode → position → airport/sector → difficulty → density → options → advanced. A summary panel shows the resolved rules (traffic, separation, look-ahead, handoffs, extras, penalty factor). Last setup is remembered.
- **Workstation**: top bar (station, mode, runway/wind, score, clock, 1×/2×/4×, pause, mute, briefing, debrief, help); left panel with *Needs attention* and flight strips; radar; right panel with selected-aircraft details, only the commands that apply, and the communications log. Side panels can be hidden and the traffic panel hides itself below 1120 px width. Minimum window 1100×700.
- **Briefing** at session start lists responsibilities, what is not the player's job, objectives and the rules in force. **Debrief** shows score, grade and position-specific statistics.
- **Radar**: three full themes (Black, Ocean Blue, Green) covering background, rings, map, every track state, alerts and interface chrome; symbol shape also encodes arrival/departure/overflight/ground; collision-avoiding data blocks; one-minute vectors; trails; route of the selected aircraft; conflict lines, separation-loss rings and a banner.
- **Mouse**: wheel zoom moves one whole-NM range step and keeps the point under the cursor fixed; drag to pan; double-click to centre or reset; hover tooltips. Zoom indicator reads `RANGE 40 NM · 100%` (integers only, distinct for every step).
- **Settings**: theme with live preview and legend, display options, audio volumes, mute, voice switch, per-alert switches with Test buttons. Stored in `%APPDATA%\ATC Simulator\settings.json`.
- **Help**: 12 topics. **Tutorial**: 12-step coach card on a live Approach session, with action detection, Back/Next/Skip, restartable from menu and Help.

### Simulation and positions
- `SessionConfig` (`atc/config.py`) carries every setup choice and resolves to one rule set from `data/gameplay_profiles.json`.
- `PositionSession` (`atc/session.py`) extends the existing `Simulation` core:
  - **Tower**: stands, taxi out, hold short, line-up, take-off roll, automatic transfer to Departure; arrivals established on final needing landing clearance, touchdown, roll-out, vacate, taxi in; go-around when not cleared or the runway is occupied; short-final protection; wind-driven runway in use.
  - **Approach/Departure**: handoff offers from Control, acceptance, vectors, ILS clearance with localiser/glidepath capture, automatic transfer to Tower inside 8 NM with spacing check; departures to an exit gate at or above 10,000 ft.
  - **En-route**: overflights on great-circle chords through a circular area, arrivals to be descended to the terminal boundary, departures climbing out; semicircular cruise levels; sector handoffs in and out.
- Game mode changes separation, handoff automation, departure auto-routing, pilot requests, readback errors, emergencies and wake scoring. Difficulty changes flow rate, look-ahead, request/error/emergency rates, wind shifts, level pool, arrival spacing, prediction lines and penalties. Density changes target aircraft count and flights per hour.
- Pilot requests, readback errors that are flown until corrected, emergencies, wind shifts, optional session time limit, scoring and statistics.
- World geometry (`atc/world.py`) is built per hub from OurAirports runway ends; 15 hubs.
- Save schema 13 stores the session configuration, statistics and per-aircraft control state; schemas 1–12 still load.

### Content
- 72 aircraft variants (28 added) with an estimated service ceiling on all.
- 55 airlines in nine regions: full-service, low-cost, regional capacity-purchase, cargo and ACMI. 54 generate traffic; Lauda Europe is kept as a distinct wet-lease carrier and excluded.
- 395 fleet rows: 28 cited rows unchanged, 363 labelled estimates, 4 ineligible.
- Estimated route networks: 2,899 base–destination pairs for 54 operators. 67 authored pairs are excluded and listed in the data because no modelled aircraft passes the range or runway screen.
- `atc/traffic.py` selects flights by route weight (sourced frequency, trunk weights or a distance heuristic), then aircraft by fleet count × stage-length suitability, subject to range ×1.1, runway screening at both ends, an A380-capable airport list, route variant restrictions, date validity, and a cargo/passenger time-of-day factor.

### Audio
- `AudioDirector`: priority-ordered tone queue, cooldown de-duplication, tones at priority 60+ never dropped, one transmission at a time, emergency speech jumps the queue, stale routine speech is skipped (the transcript keeps it), periodic re-alert while separation stays lost.
- Ten generated tones; volume groups master/radio/alerts/interface; mute; per-alert switches.
- Pilot transmissions spoken through QtTextToSpeech with digits, runways and levels rewritten as radio phraseology; voice, rate and pitch vary by callsign.

### Distribution
- `build_release.ps1` writes the installer to `E:\ATC\ATC-Simulator-Setup.exe` (`-OutputDirectory` to change), stops with a clear message if the destination is unavailable, runs a packaged self-test and verifies the final file by hash.

## 2. Tested

| Area | Evidence |
| --- | --- |
| Automated tests | 130 tests, 1,045 subtests pass under `unittest` and `pytest` (51 pre-existing tests unchanged and passing) |
| Data validity | Unique identifiers, fleet references, labelled evidence tiers, every network pair has a capable aircraft, hubs build with consistent runway geometry |
| Traffic generation | Reproducible with a fixed seed; six seeds give six different sessions; every generated flight on all 15 hubs × 3 positions matches fleet, network, range and runway screens; density and difficulty change the number of flights; night shifts the mix towards cargo |
| Positions | Scripted tower departure and arrival, go-around, runway protection, approach capture and transfer, exit-gate scoring, manual handoff in Realistic, en-route crossing and descent, conflicts, readback errors, emergencies, wind shift |
| Save/load | All three positions round-trip and continue identically; legacy saves open; mismatched and damaged saves rejected |
| Audio logic | Priority, queueing, flood handling, cooldown, speech order, volumes, toggles; tone files valid |
| UI (Qt offscreen) | Menu navigation, setup → running configuration, last setup, continue/autosave, theme switching and persistence, audio/display settings, help, tutorial, zoom anchoring and label, commands per position, narrow window |
| Aviation data report | `docs/reports/2026-11-17-aviation-data-quality.json`: 53 airlines and 50 variants seen across 135 sampled sessions |
| Packaged application | `--self-test` in the frozen build: main menu shown, three positions started, 10 tone files loaded, tone playback started, speech started |
| Installer | Built to `E:\ATC\ATC-Simulator-Setup.exe`, 44,999,493 bytes. Silent install, upgrade, installed-copy self-test, 5-second launch and uninstall passed in a temporary folder with an external save file preserved |

## 3. Not tested or only partly tested

- Audio was checked by program state (files loaded, playback and speech started). Nobody listened to it during this work.
- The interface was exercised offscreen and through screenshots. No hands-on play session with a mouse was performed, so feel, pacing and balance are unverified.
- The interactive installer wizard and the Start Menu/desktop shortcuts were not inspected; only the silent path was run.
- The packaged build found the two SAPI voices; the WinRT voices seen when running from source were not present in the frozen build.

## 4. Partially implemented

- **Ground operations**: schematic taxi routes with no ground conflict detection, pushback, ground vehicles or runway crossings.
- **Tower local traffic patterns**: not modelled.
- **Approach**: no holding, no published procedures; ILS capture is a geometric rule.
- **En-route**: one circular area per hub rather than real sectors; adjacent units are named by compass direction.
- **Time of day**: affects start time and the cargo/passenger mix only.
- **Emergencies**: declared, flagged, prioritised by the player and scored; no failure-specific aircraft behaviour.
- **Legacy authored VVTS scenarios**: load from old saves into the new workstation; not offered for new sessions.

## 5. Known limitations and data provenance

- Estimated fleets and networks are approximations (about 2025) and will contain errors; they are labelled in the data and in the About page.
- Aircraft performance, runway requirements, stage-length suitability, separation values and capacity factors are gameplay estimates.
- Routes needing ultra-long-range sub-variants or payload-limited freighter legs are excluded rather than generated with an unsuitable type.
- One runway per airport; runway headings are true bearings from surveyed ends.

## 6. Recommendations

1. Play-test each position for balance (spawn rates, penalty sizes, approach capture tolerance) and tune `data/gameplay_profiles.json`.
2. Replace estimated fleets and networks with sourced data airline by airline, starting with the hub carriers of the 15 hubs.
3. Model parallel runways and real taxi layouts for the busiest hubs.
4. Add holding, SID/STAR routes and speed restrictions to Approach.
5. Add separate Ground and Delivery positions on the existing position profile structure.
6. Add recorded or higher-quality synthetic radio audio with a radio filter, and optional speech for the controller's side.
