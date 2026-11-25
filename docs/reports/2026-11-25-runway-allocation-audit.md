# Global runway allocation audit and fixes

Date: 2026-11-25. Base: `536913e` (independent departure/arrival runways). Technical description:
`docs/RUNWAY_CONFIGURATION.md`. Tests: `tests/test_runway_allocation_audit.py`.

## 1. Reported problems

The Product Owner tested VVTS and reported two problems:

1. Automatic mode could not be reliably switched off.
2. DEP 25L with ARR 25R was refused because of a separation restriction, although 25L and 25R are separate
   parallel runways.

Every playable airport was audited independently; VVTS was treated as an example, not as proof of a defect
elsewhere.

## 2. Method

- **Physical identification.** For every usable end at every airport:
  - its pairing with its reciprocal end;
  - designators 18 apart, with L↔R and C↔C;
  - headings 180° apart;
  - the far end equal to the reciprocal threshold.
  For every same-direction parallel pair, the L/C/R letter was checked against the side the runway actually
  lies on, from the validated centrelines.
- **Relationships.** Each pair of physical runways was measured:
  - the closest distance between centreline segments (0 when they cross);
  - the heading difference.
- **Selection.** Every DEP/ARR pairing of usable ends (DEP x, ARR y) was validated at every airport, before
  and after the fix.
- **Switching.** Automatic/manual switching was exercised through the session API and through the panel,
  with the workstation's once-a-second refresh.
- **Allocation.** The automatic configuration was checked under every weather preset and density.

## 3. Audit matrix (14 playable airports)

OMDB is not playable at Tower: no runway passed validation, the pre-existing classification. It keeps the
schematic runway at Approach and has no role configuration.

| Airport | Runways (usable ends) | Identification | Close parallels (segregated) | Dependent (never together) | Valid / refused DEP×ARR pairings, before → after | Automatic before → after (seed 5, medium) | Defect |
|---|---|---|---|---|---|---|---|
| VVTS | 2 (4) | OK | 07L/25R × 07R/25L, 367 m | – | 4/12 → 8/8 | 25L both → **DEP 25L · ARR 25R** | **D2** |
| VVNB | 2 (4) | OK | 11L/29R × 11R/29L, 252 m | – | 4/12 → 8/8 | 29L both → **DEP 29L · ARR 29R** | **D2** |
| WSSS | 3 (6) | OK | – | – | 18/18 → 18/18 | DEP 20L · ARR 20C (unchanged) | none |
| VTBS | 2 (4) | OK | – | – | 8/8 → 8/8 | DEP 19 · ARR 20L (unchanged) | none |
| VHHH | 1 (2); 07C/25C and 07L/25R excluded (geometry) | OK | – | – | 2/2 → 2/2 | 25L both (unchanged) | none |
| RJTT | 4 (8) | OK | – | 04/22 × 16R/34L (crossing) | 40/24 → 40/24 | DEP 34R · ARR 34L (unchanged) | none |
| VIDP | 4 (8) | OK | 11L/29R × 11R/29L, 380 m | 09/27 × 10/28 (437 m, converging 13°) | 24/40 → 28/36 | DEP 29L · ARR 28 (unchanged) | **D2** (manual only) |
| EGLL | 2 (4) | OK | – | – | 8/8 → 8/8 | DEP 27R · ARR 27L (unchanged) | none |
| EDDF | 4 (8) | OK | 07C/25C × 07R/25L, 517 m | 18/36 with 07C/25C (620 m) and 07R/25L (584 m) | 24/40 → 28/36 | DEP 25L · ARR 25R (unchanged) | **D2** (manual only) |
| KJFK | 3 (6); 04L/22R excluded (geometry) | OK | – | 04R/22L with 13L/31R (233 m) and 13R/31L (250 m), perpendicular | 10/26 → 10/26 | DEP 31L · ARR 31R (unchanged) | none |
| KATL | 4 (8); 09L/27R excluded (geometry) | OK | 08L/26R × 08R/26L, 305 m | – | 28/36 → 32/32 | DEP 26L · ARR 27L (unchanged) | **D2** (manual only) |
| YSSY | 3 (5); end 34R excluded (no access) | OK | – | 07/25 × 16R/34L (crossing) | 11/14 → 11/14 | 34L both in north flow (unchanged) | none |
| FAOR | 2 (4) | OK | – | – | 8/8 → 8/8 | DEP 21R · ARR 21L (unchanged) | none |
| SBGR | 2 (4) | OK | 10L/28R × 10R/28L, 374 m | – | 4/12 → 8/8 | 28R both → **DEP 28R · ARR 28L** | **D2** |

All 14 airports had defect D1 (the panel), since the panel is shared.

**Pairing counts.** Each count covers every (DEP end, ARR end) combination of usable ends. The refused
pairings that remain after the fix are all genuine conflicts:
- reciprocal ends of one runway;
- opposite flows;
- dependent pairs.

**Identification.** Reciprocal pairing, headings and L/C/R sides were correct at all 14 airports. No runway
was misidentified; nothing in the defects comes from runway names.

**Pairings that are correctly refused**, for example at VVTS:
- DEP 25L / ARR 07R: the same runway in both directions;
- DEP 25L / ARR 07L: opposite flows.

## 4. Confirmed defects and root causes

### D1. Automatic could not be reliably switched off (all airports)

- **Root cause.** The workstation refreshes the open Runways panel every second
  (`Workstation._tick` → `RunwayPanel.refresh`). `refresh()` reset each role's Automatic switch and every
  runway box from the simulation. Unchecking Automatic was therefore undone within a second unless Apply was
  pressed first. Box ticks were also lost, and a refused Apply reset the controller's selection.
- **Secondary.** The top-bar selector showed "RWY auto" whenever the roles were not one common runway, even
  with a role in manual mode. The selector and the panel disagreed.

### D2. Close parallel runways could never be used together (VVTS, VVNB, SBGR; manually also VIDP, EDDF, KATL)

- **Root cause.** `runway_config.dependent()` treated every pair of physical runways closer than 760 m as
  dependent. Proximity alone refused the pair, whatever the roles: there was no distinction between close
  parallels, which can run segregated, and crossing or converging runways, which cannot.
- **Effect.** VVTS, VVNB and SBGR were limited to one runway in every mode. The manual pairing of close
  parallels was refused at VIDP, EDDF and KATL.
- **Origin.** This was the conservative Product Owner decision 2 of the runway-roles increment. This task
  revises it.

### D3. A departure could be spawned inside a taxiing aircraft's separation envelope (found by the benchmark)

- **Where it showed.** The first benchmark of the fixed build (§7) showed 30 taxi-class infringing
  pair-seconds at SBGR (baseline 0). The footprints touched: 31.9 m centre to centre.
- **Root cause.** A pre-existing gap in unchanged code. `_spawn_tower_departure_real` checked only that a stand
  was free. GLO512 was spawned on a stand 31.9 m from TAM6204, which had just left the neighbouring stand
  and was stopped by a taxiway reservation. Neither aircraft moved towards the other; the new segregated
  traffic at SBGR exposed the gap.
- **Fix.** A departure is no longer spawned at a stand where its footprint, at the stand's parking heading,
  would infringe the ground separation minimum of any aircraft moving on the surface
  (`_stand_clear_of_traffic`, using the existing separation rules). Parked aircraft keep the existing parked
  model. Regression test: `StandSpawnTests`.

## 5. Fixes (generic, no airport-specific rules)

- **Runway relationships** (`atc/runway_config.py`). `relation(first, second)` returns one of
  `same_runway`, `independent`, `close_parallel` or `dependent`, from the validated centreline geometry:
  - **Close parallel:** parallel within 5°, not intersecting, 210 m to 760 m apart. The 210 m floor is the
    smallest spacing at which parallel runways are planned for simultaneous use.
  - **Dependent:** intersecting, converging, or under 210 m.
  - `dependent()` now means only the latter. The new settings are in `gameplay_profiles.json`
    `runway_configuration`.
- **Validation.** Close parallels are accepted **segregated only**: no role on both runways of the pair.
  - Allowed: DEP 25L / ARR 25R.
  - Refused, with an explicit reason: DEP 25L + 25R, ARR on both, or a mixed runway beside a used parallel.
  - Reciprocal, opposed, dependent, closed and ineligible runways are refused exactly as before.
- **Automatic allocation.**
  - Independent runways are chosen as before.
  - When only one independent runway results and the density cap allows two, its best close parallel in the
    same direction joins it segregated.
  - Departures go on the longer runway, and low visibility keeps the instrument approach for arrivals (the
    existing split code).
  - Airports with independent runways are unchanged.
- **Dependent departures (safety).** A take-off clearance from a close parallel is refused while an arrival
  to the other runway is established inside 2.5 NM on final (`close_parallel_departure_hold_nm`).
  - Line-up and wait stays allowed.
  - This is in addition to the existing same-runway checks (occupancy, reservations, runway-path intruder,
    short final), which are unchanged.
- **Panel** (`atc/ui/runway_panel.py`):
  - The panel holds a *draft*. The periodic refresh updates the status texts but never overwrites unapplied
    switches or boxes.
  - Unchecking Automatic starts the manual choice from the runways that role uses now.
  - A refused Apply keeps the draft and shows the reasons; Revert discards it; a closure shows the new
    configuration.
  - Reasons are per role and computed with the same validation as Apply. Before, they came from the
    automatic proposal and could contradict the manual state.
- **Top-bar selector** (`atc/ui/workstation.py`). "RWY auto" appears only while both roles are automatic.
  Otherwise an entry such as "DEP 25L manual · ARR 25R auto" shows the configuration, and choosing it changes
  nothing. The tick refreshes the selector whenever its entries change.
- **Packaged self-test** (`atc/selftest.py`). It now opens the Runways panel at VVTS Tower, switches
  Automatic off through three workstation ticks, and applies DEP 25L / ARR 25R through the panel.

### Unchanged safety

- Eligibility (`usable_ends`, capability model) is unchanged.
- Closures are unchanged.
- Airport-wide occupancy and reservations (`_runway_user`) are unchanged.
- The runway-path intruder check, the short-final check and ground separation are unchanged.
- Taxi reservations, go-arounds and committed arrivals are unchanged.
- Pending changes while a runway is busy are unchanged.
- No safety rule was removed. The only relaxation is the explicit close-parallel segregated case, and the
  departure hold was added for it.

## 6. Tests

- New `tests/test_runway_allocation_audit.py` (21 tests), data-driven over the 14 airports:
  - the playable set;
  - reciprocal ends and L/C/R sides;
  - every runway relationship against the audit table;
  - every DEP×ARR pairing allowed or refused by its relationship;
  - close parallels never carrying one role on both runways;
  - the VVTS examples;
  - panel reasons;
  - automatic pairing at VVTS, VVNB and SBGR for every density and weather preset;
  - independent DEP/ARR automatic↔manual switching at every airport, with persistence through four weather
    presets;
  - save/load of manual and mixed modes at the six close-parallel airports;
  - a corrupted save refused;
  - closure fallback and reopening;
  - the departure hold and its absence on independent runways;
  - a 15-minute VVTS end-to-end run: spawning, taxi, approach, landing only on 25R, take-off only from 25L,
    and no take-off cleared inside the hold;
  - the panel draft surviving refreshes, Apply, refusal and Revert;
  - the top-bar selector state;
  - a departure never spawned inside a moving aircraft's envelope (D3).
- **Updated: `tests/test_runway_config.py`.** These changes follow the revised rule and strengthen the
  tests; nothing was removed:
  - `test_dependent_and_intersecting_runways_are_never_used_together` checks:
    - close parallels proposed segregated;
    - the same role on both close parallels refused;
    - runways under 210 m and converging runways still never used together;
    - crossing runways unchanged.
  - `test_invalid_manual_selections_are_refused_and_change_nothing`:
    - DEP 25R / ARR 25L is now valid, so it was replaced by two still-invalid close-parallel cases (DEP on
      both, ARR on both);
    - the VVTS reciprocal case was added.
  - `test_no_dependent_or_opposed_runways_are_ever_active_together` also asserts that close parallels are
    always segregated, at every airport, under every weather preset.
- **Updated because VVTS and VVNB no longer start on one runway.** Nine existing tests assumed one runway,
  through `active_runways[0]`, `runway_occupied_by` (the primary arrival runway) or the schematic world's
  thresholds. Each keeps its intent:
  - `test_approach.py` *override waits while occupied*: compares the full list of runways in use.
  - `test_ground.py`:
    - *shortest safe route*: uses the departure runway;
    - *landing on an occupied runway*: puts both roles on 25L first, the scenario under test.
  - `test_session.py`:
    - *departure taxi/line-up/take-off*: checks occupancy of the departure's own runway;
    - *arrival lands and taxis to a stand*: grants the 25L crossing the arrival now requests;
    - *tower protects the runway*: both roles on 25L, the scenario under test. In segregated use the take-off
      refusal also holds, through the new departure hold;
    - *approach captures the ILS* and *wind shift*: use the session's runway geometry
      (`sim.final_point`, `sim.final_geometry`, `sim.opposite_end`) instead of the schematic world, which only
      knows one runway.
  - `test_ui.py` *taxi targets*: the first target is the departure runway.

**Results.**
- `python -m pytest -q`: **444 passed, 1,911 subtests passed**, 0 failed (7 min 30 s). Before this work: 423
  passed, 1,361 subtests.
- The first full run (before the test updates above) had 9 failures, all due to the one-runway assumption;
  each was examined, none was a code defect.
- pyflakes is clean on the new and changed modules, apart from one pre-existing unused variable in
  `atc/selftest.py`.
- Packaged self-test from source: ok, including the new runway-panel step.

## 7. Simulation benchmark

`python tools/measure_tower.py`: the same scenario as earlier reports (high density, Arcade, seed 7,
30 minutes, a test controller that grants every request). The baseline was re-run on `536913e` from a clean
checkout on the same machine; it matches report 2026-11-25-runway-roles §11.

| Airport | Landings / departures / go-arounds | Infringing pair-seconds taxi / runway / stand | Unresolved deadlock s | Emergency stops | Median tick ms | vs baseline |
|---|---|---|---|---|---|---|
| VVTS | 5/9/2 → **6/12/1** | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 | 5.0 → 6.4 | changed (DEP 25L · ARR 25R) |
| VVNB | 2/13/5 → **6/13/0** | 0/0/16 → 0/0/**0** | 0 → 0 | 0 → 0 | 4.6 → 5.2 | changed (DEP 29L · ARR 29R) |
| WSSS | 6/6/1 | 0/0/0 | 0 | 0 | 11.4 → 9.9 | identical |
| VTBS | 9/9/0 | 0/0/0 | 0 | 0 | 4.6 → 4.5 | identical |
| VHHH | 2/13/3 | 0/0/6 | 0 | 0 | 4.8 → 4.8 | identical |
| RJTT | 9/12/0 | 0/0/0 | 0 | 0 | 5.9 → 5.4 | identical |
| VIDP | 7/9/2 | 0/0/0 | 0 | 0 | 7.8 → 6.6 | identical |
| EGLL | 8/12/0 | 0/0/0 | 0 | 0 | 5.7 → 5.4 | identical |
| EDDF | 10/9/0 | 0/0/0 | 0 | 0 | 5.9 → 5.5 | identical |
| KJFK | 8/10/0 | 0/0/0 | 0 | 0 | 7.0 → 6.4 | identical |
| KATL | 7/11/1 | 0/0/0 | 0 | 0 | 7.1 → 6.1 | identical |
| YSSY | 4/4/3 | 0/0/0 | 0 | 0 | 14.9 → 13.1 | identical |
| FAOR | 5/8/1 → 5/7/1 | 0/0/31 → 0/0/31 | **1,122 → 1,122** | 0 → 0 | 8.8 → 8.4 | changed (D3: one stand skipped) |
| SBGR | 5/9/1 → **4/12/2** | 0/0/14 → 0/0/14 | 0 → 0 | 0 → 0 | 8.6 → 7.0 | changed (DEP 28R · ARR 28L) |
| **Total** | **221 → 230 movements; 19 → 14 go-arounds** | **taxi 0, runway 0** everywhere | | | | |

**Changes by airport:**
- Ten airports are identical apart from tick time (machine load).
- VVTS, VVNB and SBGR change because they now run a segregated close-parallel pair.
- FAOR has one departure fewer, because D3 skipped a stand next to a moving aircraft.

**Stand-class counts.** These count an aircraft that has not left its stand beside passing traffic, the
documented parked-model proximity. They are equal to or lower than baseline everywhere; VVNB's 16 is gone.

**First run before D3.** It had identical figures except SBGR 4/12/2 with **30 taxi-class pair-seconds**.
That was the D3 finding: fixed, then re-measured.

**FAOR.** The unresolved deadlock (1,122 s, two departures head-on on single-lane segment S:530) is
unchanged from baseline. It is the pre-existing reservation-recovery limit, not a new defect.

**Dependent-departure hold.** The 15-minute VVTS end-to-end test asserts that no take-off was cleared while a
25R arrival was inside 2.5 NM.

## 8. Backward compatibility

- **Save schema** unchanged (14), with no new fields.
  - Saves written by the previous build always load: their configurations contained no close-parallel pair,
    which that build refused.
  - Older saves without `runway_roles` keep their single runway (existing test).
  - A save from this build that uses a segregated pair will be refused by the previous build. Forward
    compatibility is not supported.
- Schematic and legacy sessions are unchanged.
- **Behaviour changes:**
  - VVTS, VVNB and SBGR now start on a segregated pair in automatic mode.
  - The close-parallel pairings listed in §3 can now be chosen manually.

## 9. Remaining limitations

- **Close parallels are only segregated.** There is no simultaneous dependent approach or departure
  procedure (staggered approaches, paired departures), so a role is never on both runways.
- **No wake-turbulence dependency between close parallels.** The existing wake rule only scores consecutive
  departures.
- **Crossing, converging and very close runways are never used together.** This covers RJTT, YSSY, EDDF 18,
  KJFK 04R and VIDP 09/27 × 10/28. There are no LAHSO or crossing-runway procedures.
- **Automatic mode adds a close parallel only to a lone independent runway.** At airports with independent
  runways (EDDF, KATL, VIDP), close parallels are used together only by manual choice.
- **Pre-existing: unresolved taxiway deadlocks (FAOR).** These occur at some seeds, in both the single-runway
  and the role modes. They are a limit of the reservation recovery and are not introduced by this work
  (report 2026-11-25-runway-roles §6). This run: 1,122 s, the same as baseline.
- **Pre-existing: parked-model proximity.** An aircraft at its stand is not separated from traffic passing
  the stand (stand-class counts in §7). D3 only stops new aircraft appearing inside a moving aircraft's
  envelope.
- `runway_occupied_by` (status bar and save compatibility) shows the primary arrival runway only. With
  separate runways, each runway's occupancy is in the per-runway state and on the radar. This is unchanged
  from the runway-roles increment.
- **Unchanged from the runway-roles increment:**
  - no opposite-direction operations;
  - departures are not re-taxied automatically after a role change;
  - one length field is used for both operations.
