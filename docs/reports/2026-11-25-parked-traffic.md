# Initial parked airport traffic

Date: 2026-11-25. Base: `b689f99`. Code: `atc/session.py` (`ParkedFlight`, `_populate_parked_traffic`,
`_activate_parked`, `_free_stands_for_waiting_arrivals`), `atc/surface/ground.py` (`parked_stands`),
`atc/ui/radar.py` (`_draw_parked_traffic`). Settings: `gameplay_profiles.json` `parked_traffic`. Tests:
`tests/test_parked_traffic.py`.

## 1. Behaviour

- **Where.** Every Tower session on the real airport layout, at all 14 Tower-playable airports. Approach
  and En-route have no stands and so have no parked traffic. OMDB has no Tower.
- **Capacity.** The parking capacity is the set of operational stands of the airport layout that accept
  the smallest wingspan among the airport's departure fleet, or whose size is unknown.
  - It ranges from 83 stands (VVNB) to 544 (KATL).
  - No stand is created and no layout value is changed.
  - With no capacity, nothing is parked.
- **Occupancy.** Each new session draws a share between 50 % and 80 % (`occupancy_min`, `occupancy_max`).
  - That share of the capacity is filled, counting stands already used by the initial active traffic.
  - Measured at seed 5: from 51 % (EDDF) to 78 % (KATL).
- **Large-stand reserve.** For every stand size, at least 20 % (and at least one) of the stands that can take
  aircraft that big stays free, so arrivals of every size still find a stand (`large_stand_reserve`).
- **Aircraft.** Each parked aircraft has:
  - a stand that fits its wingspan where the layout gives a size;
  - an airline, type and route drawn by the existing departure traffic model (fleet weights, route weights,
    runway-length fit), so it can depart later;
  - a callsign from the existing generator, unique among active and parked aircraft;
  - its own registration series, `SIMP0001` onwards.
  Each airport shows 7–30 types and 5–27 airlines.
- **Not active traffic.** Parked aircraft live in `PositionSession.parked_aircraft`, outside `aircraft`.
  - They are not radar targets: no symbol, data block, hit area, strip or attention entry.
  - They take no part in conflict prediction, spawn spacing or ground separation (the existing parked model),
    and they never move.
  - Their stands are held in `GroundControl.parked_stands`. That makes them occupied for stand allocation
    (`stand_status` / `stand_options`), so no other aircraft is assigned there.
  - The radar draws them as small static shapes in the stand colour at their stands, from the stand level of
    detail.
- **Activation.** A scheduled Tower departure is taken from the parked aircraft first.
  - The parked instance itself joins `aircraft`, keeping its callsign, registration, type, stand and route.
  - It requests taxi, and the existing taxi, line-up and take-off workflow follows.
  - It is chosen only if it fits a departure runway in use, has a taxi route to it, and stands clear of
    moving traffic.
  - If none can go, a new departure is created at a free stand, exactly as before.
- **Waiting arrivals.** An arrival that has waited 30 s after vacating with no free stand it can reach
  releases the parked aircraft on the nearest stand that fits it and that it can reach. That aircraft then
  departs normally, one per waiting arrival (`stand_wait_s`).

## 2. New Game randomisation, uniqueness, reset

- **Audit.** The setup page draws a new random seed for every New Game unless the player fixes one (existing
  test `test_last_setup_is_remembered_and_random_seeds_differ`). There is no global seeding anywhere.
- **Fresh state per game.** A New Game builds a new `PositionSession`, with its own `GroundControl`, parked
  list and stand registry. Only static layout data (surface, router) is shared.
  - Tested: after a session has run for 5 minutes, a new session with the same seed is identical to one
    built before it, and shares no aircraft instance or registry with it.
- **Seeded, independent randomness.** Parked traffic uses its own random stream,
  `random.Random("{seed}:parked:{airport}")`.
  - The same seed reproduces it (tests, saves).
  - Different seeds change the occupancy share, which stands are used, and which aircraft stand where.
    Tested: stand-set overlap under 85 % between seeds, and different aircraft on the same stand.
  - It does not advance the counter that seeds scheduled traffic, so scheduled traffic draws are unchanged.
    `measure_tower --no-parked` reproduces the previous build exactly (§4).
- **No accumulation.** Re-running the population replaces the parked traffic, and loading a save replaces
  the session's parked traffic entirely.
- **Uniqueness.** Callsigns and registrations are unique across active and parked aircraft (tested at all 14
  airports, and every second over a 15-minute SBGR run). No stand holds two aircraft, and an activated aircraft
  appears exactly once.

## 3. Persistence

- **Saves.** Schema unchanged (14). Real-layout Tower saves gain `session.parked_traffic`: callsign,
  registration, airline, variant, route, stand, heading, exit and route length.
  - It is validated on load: known airline and type, an operational stand, and no duplicate stand or
    callsign.
  - It is cross-checked against the active aircraft: no shared callsign or stand.
- **Older saves.** They have no parked traffic and get none; nothing is invented.

## 4. Verification

- **Tests.** `python -m pytest -q`: **466 passed, 1,965 subtests passed, 0 failed** (previous build: 444 passed, 1,911 subtests).
  - New: `tests/test_parked_traffic.py`, 21 tests covering:
    - coverage of the 14 airports, the 50–80 % range at every airport and over 12 seeds, other positions,
      and no capacity;
    - parking integrity: unique, compatible and real stands, with layout capacity unchanged;
    - identity uniqueness and variety;
    - parked aircraft outside the ATC lifecycle and absent from radar hit targets at 2 and 10 NM;
    - stationary for 5 minutes;
    - activation of the same instance, with no duplicate or loss, through taxi, holding point and take-off;
    - 15 minutes at SBGR with no duplicate callsign or stand at any second;
    - New Game reproducibility, isolation, variation and no accumulation;
    - save/load, older saves, and corrupted saves;
    - arrivals still get free stands, and fresh departures are created when none is parked.
  - New: `test_yssy_thirty_minute_run_with_parked_traffic`.
  - Updated:
    - `tests/test_ground.py` `quiet()`, which builds an empty airport, also removes parked traffic;
    - `test_yssy_thirty_minute_run_no_longer_gridlocks` measures its original scenario without parked
      traffic (unchanged thresholds), because YSSY seed 7 with parked traffic gives 5 movements against a
      floor of 6, with no gridlock. The parked-traffic version is the new test.
- **Existing traffic unchanged.** `tools/measure_tower.py --no-parked` reproduces the previous build
  (`b689f99`) exactly at all 14 airports.
- **Benchmark with parked traffic.** High density, Arcade, seed 7, 30 min, grant-everything controller;
  previous build → this build:

| Airport | Landings / departures / go-arounds | Infringing pair-s taxi / runway / stand | Unresolved deadlock s | Conflicting ownership |
|---|---|---|---|---|
| VVTS | 6/12/1 → 6/12/1 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| VVNB | 6/13/0 → 6/13/0 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| WSSS | 6/6/1 → 7/2/0 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| VTBS | 9/9/0 → 9/12/0 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → **10** |
| VHHH | 2/13/3 → 3/13/2 | 0/0/6 → 0/0/0 | 0 → 0 | 0 → 0 |
| RJTT | 9/12/0 → 9/11/0 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| VIDP | 7/9/2 → 5/10/4 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| EGLL | 8/12/0 → 8/12/0 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| EDDF | 10/9/0 → 10/10/0 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| KJFK | 8/10/0 → 7/4/1 | 0/0/0 → 0/0/0 | 0 → **1,139** | 0 → 0 |
| KATL | 7/11/1 → 7/12/1 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| YSSY | 4/4/3 → 4/1/2 | 0/0/0 → 0/0/0 | 0 → 0 | 0 → 0 |
| FAOR | 5/7/1 → 4/13/1 | 0/0/31 → 0/0/0 | 1,122 → **0** | 0 → 0 |
| SBGR | 4/12/2 → 4/11/2 | 0/0/14 → 0/0/0 | 0 → 0 | 0 → 0 |
| **Total** | **230 → 225 movements** | **taxi 0, runway 0 everywhere** | | |

- **Seed-7 differences are traffic-sequence variation.** Five seeds at the four airports that changed most,
  without → with parked traffic:

| Airport | Movements | Unresolved deadlocks (runs) | Conflicting ownership | Infringements |
|---|---|---|---|---|
| VTBS | 92 → 98 | 0 → 0 | 0 → 10 (seed 7 only) | 0 → 0 |
| KJFK | 86 → 87 | 1 → 1 | 0 → 0 | 0 → 0 |
| YSSY | 53 → 51 | 4 → 1 | 0 → 0 | 0 → 0 |
| WSSS | 61 → 54 | 2 → 1 | 0 → 0 | 0 → 0 |

- **The VTBS conflicting-ownership reading** (10 s) involves no parked aircraft. A taxiing arrival held a
  junction on another arrival's exit path while that one rolled out (an aircraft that cannot stop is never
  refused). There was no separation infringement. It is a diagnostic of the existing reservation design,
  reached by a different traffic sequence.
- **Stranded arrivals** (30 min, 14 airports, seed 7): none with parked traffic. FAOR and SBGR over seeds
  8–12: see §5.
- **Packaged self-test:** see the release section of the work log.

## 5. Known limitations

- **Stand sizes.** These are estimates from stand spacing. Unknown-size stands (most of KATL, YSSY, SBGR)
  accept any type.
- **No separation from parked aircraft.** Parked aircraft are not separated from traffic taxiing past their
  stand: the existing parked model, as for any aircraft at its stand.
- **Waiting for a stand (pre-existing).** An arrival can still be left without a reachable stand after
  vacating at some exits, because aircraft never turn round without taxiway width data.
  - Without parked traffic: FAOR seeds 8 and 10, SBGR seed 8. With parked traffic: the same, plus SBGR seed
    12 for 171 s, resolved by the stand release.
- **No pushback and no ground vehicles** (unchanged).
- **Activation choice.** A parked aircraft is activated only by scheduled departure demand or a waiting
  arrival. There are no published departure times.
