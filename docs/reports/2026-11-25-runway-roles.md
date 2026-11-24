# Independent departure and arrival runway assignment

Date: 2026-11-25. Base: `f829238` plus the uncommitted radar/airspace work of 2026-11-24. Not committed.
Technical description: `docs/RUNWAY_CONFIGURATION.md`.

## 1. Starting point

- `PositionSession` held one list, `active_runways`, of which index 0 was "the runway". It also held one
  `runway_override` (ATC choice) and `pending_runways`, which waited while that runway was occupied.
- Ends came from `usable_ends`: geometry verified and the end usable for arrivals and departures, from the
  capability model.
- Every consumer read `active_runways[0]`: spawns, taxi-out, approach clearance, ILS defaults, take-off
  checks, the arrival sequence, the radar and the top-bar selector.
- Occupancy was already per runway (`GroundControl`) and shared airport-wide.

## 2. Architecture changes

- **New `atc/runway_config.py`** (Qt-free, pure) contains:
  - `EndInfo`, `Configuration` and `Assessment`
  - hard rules: closures, one direction per runway, dependent runways (intersecting or < 760 m), opposed
    flows (> 120°)
  - weather guidelines: tailwind, crosswind, low-visibility approach
  - the deterministic automatic proposal (`propose`) and manual validation (`validate`)
- **`PositionSession`:**
  - `active_runways` becomes a property: the union of the roles, arrivals first. Its setter puts both roles
    on the given ends, so base-class, persistence and test assignments keep working.
  - New state: the role configuration, manual or automatic per role, closures, the pending configuration,
    warnings and the demand-review time.
  - New API: `set_runway_configuration`, `set_runway_roles`, `close_runway`, `reopen_runway`,
    `runway_status`, `arrival_runway_for`.
  - `set_runway` keeps its meaning: one runway for both roles, or None for automatic.
- **Consumers:**
  - tower arrival and departure spawns, approach departure spawns, approach clearance, ILS auto-follow,
    direct-to options, taxi targets, take-off/line-up checks, the commands list, the landing clearance
    (closed runway), the arrival sequence (each aircraft against its own runway) and texts
  - `TrafficModel.choose` gains an optional fit filter, so types match a runway in use for their operation
- **UI:** the top-bar selector is kept, and a **Runways…** button opens `RunwayPanel`:
  - DEPARTURE and ARRIVAL lists, each with an Automatic switch
  - a status per end: Active, Inactive with the reason, Closed, or "DEP + ARR"
  - Close/Reopen per runway, warnings, and Apply with the refusal shown
  The status bar shows the configuration with a ⚠ when there are warnings. The radar tags each end in use
  DEP, ARR or DEP/ARR and draws every arrival runway's centreline, FAF/IF and ILS label on the Approach scope.
- **Settings:** `gameplay_profiles.json` `runway_configuration`.

## 3. Automatic allocation

See `docs/RUNWAY_CONFIGURATION.md`. In short:
- one into-wind direction per runway, using the existing wind rule and tie-breaks;
- wind and visibility guidelines avoided when an alternative exists;
- greedy selection of mutually independent, non-opposed runways in wind-rank order, capped by density;
- an arrival/departure split by demand (no fixed ratio; hysteresis on review);
- departures on the longest runways;
- low visibility keeps an instrument approach for arrivals.

Initial configurations (seed 5, medium density):

| Airport | Configuration | Why |
|---|---|---|
| VHHH | one runway, both roles | only one usable runway (two excluded by validation) |
| VVTS, VVNB, SBGR | one runway, both roles | parallels 367 m / 252 m / 374 m apart: dependent |
| YSSY | south flow: DEP 16R · ARR 16L; north flow: 34L both | 07/25 crosses 16R/34L; 34R is an excluded end; opposite flows refused |
| EGLL, EDDF, KJFK, FAOR, VTBS, RJTT, VIDP, KATL, WSSS | one DEP and one ARR runway (three runways at WSSS, RJTT and KATL at high and very high density) | independent runways available |

## 4. Manual override and fallback

- A selection is per role, or both at once. Invalid requests are refused with reasons and nothing changes.
  The test cases cover dependent, opposite, both directions, empty, unknown, excluded, end without access
  and closed.
- Manual selections survive weather changes and demand reviews; weather only warns.
- With one role manual, the automatic role keeps its runway count, prefers runways the controller did not
  take, and shares them only as a last resort.
- A closure removes the runway from manual selections. An emptied role returns to automatic with a notice.
  Reopening lets the automatic roles recover the original configuration (tested).

## 5. Safety integration

- **Eligibility comes only from `usable_ends`.** Runways failing geometry, unreliable positions, missing
  runways and ends without access can never take a role (tested at KJFK, KATL, VHHH and YSSY). Restricted
  Tower and the capability model are unchanged. Sessions without real runway geometry (OMDB, legacy) cannot
  change roles.
- **Occupancy and separation stay airport-wide.**
  - A crossing aircraft blocks landing clearance on the arrival runway (tested).
  - A change waits while a runway that would leave use, turn round or lose a role is occupied or reserved
    by a clearance (tested; strengthened in the acceptance review, see §11).
  - Dependent and opposed runways are never active together: tested for every Tower airport under all four
    weather presets at very high density.
- **Committed aircraft are not disrupted.**
  - Established arrivals keep their runway and may land unless it is closed.
  - Aircraft lined up or rolling hold the runway, so the change waits.
  - Departures taxiing to a runway no longer used for departures are listed for ATC to re-taxi, because
    nothing is re-routed automatically on the ground. Take-off from it is refused.
  - Closures send Tower arrivals around and re-clear Approach arrivals.
- **The separation formula, reservations, routing and the capability model were not modified.**

## 6. End-to-end measurement

`python tools/measure_tower.py` uses the same scenario as earlier reports: high density, Arcade, seed 7,
30 minutes, and a test controller that grants every request.

| Airport | Configuration at start | Landings / departures / go-arounds (2026-11-20 → now) | Infringing pair-seconds taxi / runway | Unresolved-deadlock s |
|---|---|---|---|---|
| VVTS | 25L both | 5/9/2 → 5/9/2 | 0 / 0 | 0 |
| VVNB | one runway | 2/13/5 → 2/13/5 | 0 / 0 | 0 |
| WSSS | 3 runways | 3/11/5 → 6/6/1 | 0 / 0 | 0 |
| VTBS | DEP/ARR | 4/9/5 → 9/9/0 | 0 / 0 | 0 |
| VHHH | one runway | 2/13/3 → 2/13/3 | 0 / 0 | 0 |
| RJTT | 3 runways | 4/10/4 → 9/12/0 | 0 / 0 | 0 |
| VIDP | DEP/ARR | 4/4/4 → 7/9/2 | 0 / 0 | 0 |
| EGLL | DEP/ARR | 3/11/5 → 8/12/0 | 0 / 0 | 0 |
| EDDF | DEP/ARR | 4/6/6 → 10/9/0 | 0 / 0 | 0 |
| KJFK | DEP/ARR | 5/8/3 → 8/10/0 | 0 / 0 | 0 |
| KATL | 3 runways | 5/11/3 → 7/11/1 | 0 / 0 | 0 |
| YSSY | one runway (north flow) | 4/4/3 → 4/4/3 | 0 / 0 | 0 |
| FAOR | DEP/ARR | 3/12/3 → 5/8/1 | 0 / 0 | **1,122** |
| SBGR | one runway | 5/9/1 → 5/9/1 | 0 / 0 | 0 |
| **Total** | | **183 → 221 movements; 52 → 19 go-arounds** | **0 / 0** | |

- **Stand-class counts.** VVNB 16, VHHH 6 and SBGR 14 are the stand-class counts these runs have always
  shown. Those three airports reproduce their baseline traffic exactly. This is the parked-model proximity
  documented on 2026-11-22: footprints never overlap. FAOR shows 31 in the same class, now with different
  traffic.
- **FAOR deadlock.** Two departures to 21R meet head-on on single-lane segment S:530. The taxiway
  reservation recovery finds no forward re-route, so they stay stopped and ATC is alerted, as designed. The
  same scenario over five seeds, comparing roles against the old single runway:

  | Seed | Roles: moves / deadlock s | Single runway: moves / deadlock s |
  |---|---|---|
  | 7 | 13 / 1,122 | 15 / 0 |
  | 8 | 20 / 0 | 15 / 0 |
  | 9 | 18 / 0 | 14 / 0 |
  | 10 | 17 / 0 | 14 / **1,268** |
  | 11 | 17 / 0 | 11 / 0 |

  EGLL showed 0 deadlocks in both modes for seeds 7–11 (roles 7–20 movements, single 4–15).

  The 0 unresolved deadlocks reported on 2026-11-20 holds for that seed, not in general. Unresolved
  deadlocks are a pre-existing limit of the reservation recovery, not something runway roles introduce.
  It is recorded here as a known issue.

## 7. Tests

- New `tests/test_runway_config.py` (34 tests):
  - **allocation (pure):** 1, 2, 3 and 4 runways; density cap; one usable runway; closures; dependent,
    intersecting and opposed runways; wind and visibility; demand hysteresis; determinism
  - **session:** automatic initial configuration at every Tower airport; independent manual roles;
    persistence through weather; mixed mode; refusals; closure, recovery and fallback; pending while
    occupied; demand review; save/load; old saves without roles
  - **restrictions:** geometry or unreliable runways, ends without access, Tower unavailable or schematic,
    aircraft compatibility, weather warnings
  - **safety:** never dependent or opposed at any airport or weather; DEP-only and ARR-only use; shared
    occupancy; closure go-around; committed arrivals; route crossings
- New `tests/test_runway_panel.py` (4 tests): lists, status, manual apply and refusal, mixed display,
  closures.
- Updated to the new contract, with intent kept (none removed or weakened):
  - **`test_approach.py`**
    - *Automatic mode:* asserts the wind proposal is in use with no end beyond the tailwind guideline,
      instead of one runway.
    - *Approach to another runway:* that runway is made an arrival runway first, and the refusal is checked.
  - **`test_ground.py`** (re-routing ×2, unreachable runway): the departure runway is changed first, because
    taxi clearances go only to departure runways in use.
  - **`test_ui.py`**
    - *Tower UI:* departures from 11L, which still produces the crossing of 11R.
    - *Selector test:* also opens the panel.
  - **`test_airport_rendering.py`:** runways in use may show their active outline colour.
- Full suite: `python -m pytest -q` gives **420 passed, 1,361 subtests passed** (9 min 54 s); after the acceptance
  review fixes **423 passed, 1,361 subtests passed** (§11). Before this
  work: 382 / 1,284. The affected suites were re-run after the last help and profile edits: 100 passed,
  223 subtests. pyflakes on the changed modules is clean; the two unused imports in
  `test_airport_rendering.py` are pre-existing.

## 8. Backward compatibility

- **Saves.** Schema unchanged (14). Real-layout saves gain `session.runway_roles`, which is validated on
  load. Older saves load with their single runway serving both roles and a saved selection kept as manual
  (tested). Schema-13 legacy replays still match exactly.
- **Single-runway airports and those with only dependent runways behave as before.** VVTS, VVNB, VHHH and
  SBGR reproduce their 2026-11-20 movement counts.
- **Schematic and legacy sessions are unchanged.**
- **Unchanged systems:** airport data, layout classifications, the separation formula, routing and the
  capability model.
- **Behaviour changes:**
  - Automatic mode now uses several runways at multi-runway airports.
  - Taxi and approach clearances to runways not in use for that operation are refused. Before, any usable
    end could be offered.
  - A heavy type is not generated when no runway of its role is long enough (the traffic model's screen).

## 9. Known limitations

- No dependent-runway procedures, so close parallels and crossing runways are never used together. This is
  conservative: VVTS, VVNB and SBGR operate one runway, and some real-world pairs are run segregated.
- No opposite-direction operations.
- Runway-length compatibility uses one planning field (`minimum_runway_length_ft`, take-off oriented) for
  both operations, with the traffic model's stage-length relaxation. This can be strict for landings.
- Demand share counts aircraft, not schedules. The global arrival spawn spacing is unchanged, so extra
  arrival runways add capacity only through fewer conflicts on the same runway.
- Closures come from ATC (the panel or API). There are no NOTAM or schedule-driven closures. A closed
  runway can still be crossed with a clearance.
- Taxiing departures are not re-routed automatically after a runway change; ATC re-taxis them.
- Unresolved taxiway deadlocks happen at some seeds in both modes (§6). This is a pre-existing limit.

## 10. Decisions (all six approved by the Product Owner, 2026-11-25)

1. Automatic mode uses several runways by default at multi-runway airports, capped by density (2/2/3/4).
2. The 760 m independence threshold and the refusal of crossing and opposed runways. VVTS, VVNB and SBGR
   stay on one runway until dependent procedures are modelled.
3. Approach and taxi clearances are strictly limited to runways in use for the operation; the player changes
   the configuration first.
4. Committed arrivals keep a runway that lost its arrival role; only closure forces a go-around.
5. Departures take the longest runways in automatic mode.
6. FAOR deadlocks (§6) are accepted as the existing reservation limit, or scheduled as their own work.

## 11. Acceptance review (2026-11-25)

Two defects were found in this increment and fixed. Both were reproduced before the fix and are covered by
regression tests in `tests/test_runway_config.py`.

- **D1. A role change could strand an aircraft on a runway.**
  - *Before:* the pending rule looked only at runway ends leaving the configuration, and only at occupancy.
    Swapping DEP and ARR while a departure was lined up applied at once. Take-off was then refused ("not a
    departure runway in use"), and an aircraft on a runway cannot be re-taxied.
  - *Fix:* a change now waits while any runway in use that would leave use, turn round or lose a role is
    busy. Busy means occupied, or reserved by a crossing, line-up or take-off clearance, the same check every
    runway clearance uses (`_runway_user`). The pending change is retried every second.
- **D2. A runway reserved by an outstanding take-off clearance could be closed**, so the aircraft would have
  rolled onto a closed runway.
  - *Fix:* closure is refused while the runway is busy.
  - If a closure would make another busy runway lose a role, only the closed runway leaves at once and the
    rest waits. If that would leave a role empty, the closure is refused for now and nothing changes.

Benchmark re-run on the fixed build (same seeded scenario):
- 13 of 14 airports are identical to the run in §6.
- KATL has one departure fewer (7/12/1 → 7/11/1), because the demand review's role change there now waits
  for a busy runway. Infringements, deadlocks, waits and ownership are unchanged.
- The total stays 221. The pre-fix run totalled 222; the 221 first written in §6 was an addition error that
  the fixed build happens to match.

Visual check: the runway panel (DEP/ARR lists, reasons, closures) and the radar DEP/ARR tags were rendered
offscreen and reviewed by eye. The tags can overlap an aircraft data block (cosmetic). No interactive session
with a person at the controls was run.

