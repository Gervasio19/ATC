# Taxiway gridlock remediation — 2026-11-22 (baseline `3cff6c2`)

Workstream "Prompt 3". This prevents taxiway deadlocks between aircraft moving in opposite directions on
interconnected taxiway segments, detects any that still form, and recovers from them. It works on the
airport graph for every airport. No layout data was changed, and no airport-specific movement script was
added.

## 1. Reproduction and root cause

**Reproduction** (`python tools/measure_tower.py YSSY`): high density, Arcade, seed 7, 30 minutes. The
test controller grants every request at once and never sequences, holds or re-routes. Baseline result:
1 landing, 0 departures, 5 go-arounds, 11 aircraft still waiting after 10 minutes.

**Diagnosis**:

* At t ≈ 140 s, MAS248 (arrival, A350) rolled out on 16R/34L and was committed to exit A3 onto taxiway A,
  heading north.
* JST322 (departure) was on taxiway A heading south, with three more departures queued behind it.
* At t ≈ 227 s the two stopped nose to nose. MAS248 held `traffic:JST322` and JST322 held
  `traffic:MAS248`: a two-aircraft circular wait. Every other aircraft then queued behind one of them.

**Mechanism that permitted it**:

1. **No segment ownership or direction.** The intersection rule (one aircraft per junction zone, held by
   the aircraft inside or the nearest claimant) protected junctions only. Two aircraft could enter the
   same single-lane taxiway from opposite ends, and nothing reserved the taxiway ahead.
2. **No exit strategy.** An aircraft could enter a junction, or the short stretch between two junctions,
   without its way out being available. It then stopped where it blocked the other.
3. **The predictive separation rules cannot resolve a head-on.** The rules decide who yields; for a
   head-on on one taxiway the rule is "both stop" (`_yielders`). A yielder's stop point is clear of the
   other's whole route, so an aircraft standing on that route stops where it is. Both wait forever.
4. **Nothing detected the circular wait**, so nothing could act on it.

Targeted changes were enough. Routing (`routing.py`), the safety check, the separation pair rule, the
movement model and runway occupancy are unchanged in design; the new layer sits in front of them. Two
existing defects found on the way were fixed (section 9).

## 2. Architecture

```
GroundControl.step (every second)
  0. ReservationManager.update   resources held, direction claims, precedence, lookahead grants
                                 -> per aircraft a reservation limit ("reservation:<who>")
  1. clearance limits, then the existing path rules (intersection owner = the reservation owner)
  2. predictive separation (unchanged rules; a gridlock "pass" can override one yield, section 7)
  3. movement model, 4. separation guarantee (unchanged), 5. apply (occupancy, stands)
  6. wait-for graph -> deadlock detection -> recovery or ATC alert
```

New module `atc/surface/reservation.py`: `ResourceMap`, `ReservationManager`, `find_cycles`.
Integration is in `atc/surface/ground.py`; ATC-facing messages are in `atc/session.py`. Parameters are in
`data/gameplay_profiles.json` → `surface_movement`: `direction_lookahead_m` 1500,
`starvation_wait_s` 90, `deadlock_confirm_s` 15, `head_on_confirm_s` 3, `starvation_reroute_s` 180.
These are gameplay values.

## 3. Resources and reservations

**Resources**, built once per airport from the graph:

| Resource | What | Mode |
| --- | --- | --- |
| `J:<cluster>` junction | a taxiway intersection: the existing junction cluster (OSM nodes within 25 m) | exclusive, one aircraft |
| `S:<n>` segment | a chain of taxi edges between break nodes (junction, runway node, holding point, dead end), with a canonical direction | dynamic, one-way or bidirectional (section 5) |

**Reservation record** (`Reservation`, rebuilt every second and exposed as `ReservationManager.table`):

| Field | Meaning |
| --- | --- |
| `resource` | the resource ID |
| `callsign` | the owning aircraft |
| `state` | `occupied`, `granted`, `claimed` or `waiting` |
| `direction` | the direction of use |
| `s_in`, `s_out` | the route context: path distances where the nose enters and leaves the resource |
| `basis` | why it is held: `inside`, `lookahead`, `committed`, `direction` or `refused:<who>` |

**Acquisition, every second, in a deterministic order**:

1. **Order.** Aircraft inside a runway area (rolling out or crossing) go first, then aircraft holding a
   gridlock pass, then aircraft keeping last second's grants, then waiting aircraft (longest first), then
   the rest by distance. Callsign order breaks ties.
2. **Occupied.** Everything the aircraft's body overlaps, nose to tail. This is never refused.
3. **Direction claims.** The route's directional segments within 1.5 km, including beyond the clearance
   limit (route intent).
4. **Lookahead grants.** The aircraft walks its route ahead. It requests each resource up to the 300 m
   lookahead, or further through a zone, until a safe stopping point.
   * A junction is refused if another aircraft holds it, or held it last second (no taking a grant away
     from an aircraft that entered a zone on the strength of it).
   * A junction is also refused if an aircraft is physically in a neighbouring junction (centres within
     75 m) that is not on that aircraft's own path. The two would come within the separation minimum.
   * A directional segment is refused if it is used the other way over an overlapping stretch, if
     precedence was lost, or if a starving aircraft contests it.
   * Leaving a stand onto a segment part-way along it waits for same-direction traffic coming up to the
     join point (within 250 m) or just past it.
   * A follower never reserves beyond its leader's segment.
5. **Refusal.** On the first refusal, the movement limit becomes the latest safe point before it: never
   inside a junction zone or a runway area. Before a junction, the aircraft waits outside the separation
   envelope of the junction's traffic (the dataset's largest aircraft on every other incident edge). Where
   the gap after the previous junction is too short, it waits before that one instead. On its stand it
   stays on its stand. Grants beyond that point are released.

**Exit strategy.** An aircraft enters a junction, or a chain of overlapping zones, only with everything
reserved up to a point where it can stop clear. A runway-crossing holding point that lies inside a junction
zone becomes a wait short of the junction, at most 300 m back, so the crossing can still be requested.

**Release and lifecycle.** Reservations are rebuilt from the route, position and clearance limit every
second, so nothing goes stale:

| Event | Effect |
| --- | --- |
| Aircraft stops | keeps what it occupies; lookahead grants recomputed |
| ATC hold position | the limit moves back; grants beyond it are released (tested) |
| Route change or ATC re-route | `assign` drops the grants; the new route re-requests (tested) |
| Segment completed | released once the tail has left it (tested) |
| Aircraft leaves the network (take-off roll, removal) | `forget` drops everything (tested) |

Saved between seconds: last second's grants, wait times, one-time starvation re-routes, the deadlock watch
and gridlock passes. All are new optional blocks in the surface save (section 8).

## 4. Conflict zones

* **Junction zones are exclusive.** `GroundControl._junction_owners()` (the aircraft inside, else the one
  granted) replaces the old position-based holder rule. The existing intersection and way-out checks in
  `_safety_limit` now use it, so there is one occupancy system, not two.
* **Runway areas keep the existing logic**: runway occupancy and crossing clearances, unchanged in kind.
  Runway links (holding point to runway) are bidirectional segments, governed by that occupancy. Their
  integration:
  * runway-area aircraft are forced through to the first safe point after the runway (they cannot stop);
  * a crossing clearance is refused while the taxiway beyond the runway is used in the opposite direction
    by an aircraft with precedence (`clear_crossing`);
  * an aircraft waiting for a crossing clearance waits for whoever holds one (wait-for graph).

## 5. Directional control

| Mode | Where | Rule |
| --- | --- | --- |
| dynamic (default) | every single-lane segment with a stretch outside conflict zones | one direction at a time over overlapping stretches; the direction follows the traffic |
| one-way | edges in `surface.one_way_edges` (operational configuration) | routes against it are never produced (router), never accepted (`route_blocks`), never granted; same-direction traffic shares it |
| bidirectional | segments entirely inside junction zones, and runway links | no lock (another system already makes them exclusive) |

Geometry adds **coupling**: dynamic segments whose centrelines run side by side within the 60 m
separation minimum, away from junctions (at least 30 m of overlap, under 25° apart). Opposite directions
on the side-by-side part count as opposite directions on one segment; parallel taxiways further apart are
not coupled (tested).

**Precedence** between opposite claims:

1. an aircraft already on the stretch the other must use goes first;
2. otherwise one that could actually move goes first (not one stuck behind something else);
3. otherwise the longest waiter, once starving;
4. otherwise the nearer;
5. otherwise callsign order.

The loser may not enter the stretch. If each is already on the other's way (a predicted head-on), neither
may go further, and recovery is attempted at once (section 7).

**Not changed**:
* No taxiway was made one-way, and no layout was edited.
* The layouts carry no direction, width or aircraft-size data for taxiways, so no airport ships a one-way
  restriction, and aircraft-size compatibility of taxiways cannot be used (section 10).

## 6. Deadlock detection

* **Wait-for graph.** One edge per stopped aircraft, to the aircraft its stop reason names: traffic,
  intersection, reservation, the occupant of the runway it waits for, or the holder of a crossing
  clearance for that runway.
* **Queue or deadlock.** A queue is a chain; a deadlock is a cycle (`find_cycles`).
* **Confirmation.** A cycle is keyed by its member set and tolerates gaps of up to 5 s, because a member's
  stop reason may alternate. It is acted on only after 15 s. Short waits never cause a re-route (tested:
  a follower held behind a leader).
* **Predicted head-ons** (each already on the other's way) are acted on after 3 s, while alternatives
  still exist.

## 7. Recovery

In order:

1. **Identify** the aircraft and resources (`GroundControl.deadlocks`; `_cycle_resources`).
2. **Re-route, forward only.** For each member that is not on or cleared onto a runway, not held by ATC,
   and has a destination, search a route from the node ahead. It must avoid what the others occupy or were
   granted, the stretch used in opposite directions, and the edges they stand on. It must pass the safety
   check and the operational blocks, and differ from the present route. The member whose new route adds
   the least distance is re-routed, keeping its clearance and stand. One attempt per cycle.
3. **Let one go first** (approved by the Product Owner, 2026-11-22, under strict conditions). Only when
   all of these hold:
   * no re-route exists;
   * the cycle consists only of separation and reservation waits (no runway or crossing wait);
   * the two are not face to face;
   * the chosen aircraft's forward route is valid (router, safety check, operational blocks);
   * what it waits for is not physically occupied by anyone.

   Priority: runway traffic, then the **longest wait** (against starvation), then callsign order.

   Effect: its predicted yields to the others are suppressed, and it wins precedence and starvation
   contests against them. **Reservation ownership is not bypassed**: occupied and granted resources still
   refuse it (a grant is never taken away, not even by a pass), and every reservation it gets is acquired
   normally. The separation guarantee still cuts back any move that would infringe the minimum. The other
   members stay stopped where they are. The pass is attempted once per cycle and ends when the two no
   longer interact.
4. **Ask ATC.** If none of this is safe, the aircraft stay stopped. One message: "Ground gridlock: … no
   safe automatic re-route exists. ATC intervention needed". If a recovery did not break the cycle, the
   message comes after twice the confirmation time. The cycle also appears in the attention list and the
   aircraft panel ("gridlock: ATC intervention needed").

**Starvation**:
* After 90 s refused, an aircraft contests what it waits for: others not already on it may not enter in
  the other direction.
* After 180 s waiting for a stopped aircraft, it is re-routed once where an alternative exists.

**No turnaround, automatic or ATC-requested** (Product Owner decision, 2026-11-22):
* `GroundControl.turnaround_permitted` requires validated taxiway width and swept-body clearance. The
  layouts have no taxiway widths, so it always refuses, and `reroute_start` offers only the forward start.
* A connected graph is not evidence.
* An ATC taxi instruction that would need a turnaround is refused with the reason, and ATC is asked for
  another instruction: "No valid taxi route from …'s position to runway … ahead of it; turning round is
  not permitted: the airport layout has no taxiway width data to show that the aircraft can turn round
  with its swept body clear. Give another instruction."
* Before this decision a stopped aircraft could pivot on an ATC re-route.

## 8. Persistence and compatibility

* The surface save block gains `reservations` (`granted`, `waiting_s`, `rerouted`), `deadlock_watch`,
  `deadlock_gap` and `passes`. These are resource IDs and counters, never geometry.
* The schema version is unchanged (14). Saves without the new blocks load, with reservations starting from
  where aircraft physically are (tested).
* Damaged blocks are refused: unknown resource IDs or invalid counts.
* The schema-14 round trip is exact and continues identically, and the schema-13 legacy fixtures continue
  byte for byte (full suite, section 9).

## 9. Results

**Measurement** (`python tools/measure_tower.py`, extended with gridlock columns): the same increment-3
scenario at all 14 Tower airports, baseline `3cff6c2` against this change.

| Airport | Landings / departures / go-arounds (baseline → now) | Waiting > 10 min at end | Circular waits seen | Seconds with an unresolved deadlock | Automatic recoveries | Conflicting ownership |
| --- | --- | --- | --- | --- | --- | --- |
| VVTS | 5/9/2 → 5/9/2 | 0 → 0 | 0 | 0 | 0 | 0 |
| VVNB | 1/14/6 → 2/13/5 | 0 → 0 | 0 | 0 | 0 | 0 |
| WSSS | 2/2/5 → 3/11/5 | 9 → 0 | 2 | 0 | 8 | 0 |
| VTBS | 4/9/5 → 4/9/5 | 0 → 0 | 0 | 0 | 1 | 0 |
| VHHH | 2/10/4 → 2/13/3 | 5 → 0 | 0 | 0 | 0 | 0 |
| RJTT | 3/9/4 → 4/10/4 | 2 → 0 | 0 | 0 | 2 | 0 |
| VIDP | 4/2/4 → 4/4/4 | 5 → 0 | 0 | 0 | 1 | 0 |
| EGLL | 3/11/5 → 3/11/5 | 0 → 0 | 0 | 0 | 0 | 0 |
| EDDF | 5/6/4 → 4/6/6 | 0 → 0 | 2 | 0 | 3 | 0 |
| KJFK | 5/5/2 → 5/8/3 | 6 → 0 | 0 | 0 | 2 | 0 |
| KATL | 4/12/3 → 5/11/3 | 0 → 0 | 0 | 0 | 1 | 0 |
| **YSSY** | **1/0/5 → 4/4/3** | **11 → 6** | 1 | **0** | 3 | 0 |
| FAOR | 3/12/3 → 3/12/3 | 0 → 0 | 0 | 0 | 0 | 0 |
| SBGR | 6/8/0 → 5/9/1 | 0 → 0 | 0 | 0 | 2 | 0 |
| **Total** | **157 → 183 movements** | **38 → 6** | | **0** | | **0** |

Reading the table:

* Taxi and runway separation infringements: 0 everywhere, before and after.
* "Waiting > 10 min" now also counts reservation waits, so the new figures are stricter than the
  baseline's.
* The 6 YSSY waits queue behind departures that must cross the landing runway 16R/34L. This controller
  clears every arrival, so there is always one on short final and the crossing is never cleared. That is
  runway sequencing, the player's job, not a taxiway deadlock: no cycle is involved.
* **"Stand" pair-seconds rose** at VVNB, FAOR and SBGR, from about 0. These pairs are one aircraft still
  on its stand (cleared to taxi but not moved) and one taxiing past or waiting nearby.
  * An aircraft on its stand is parked in the separation model. This is unchanged from the baseline
    design and is what the measurement's "stand" class exists to show separately.
  * The closest pairs (VVNB 22 m centre distance, FAOR 82.7 m, SBGR 106.4 m) have footprint clearances of
    5.9 m, 15.9 m and 0.0 m: **no envelope overlap**. They are below the traffic minimums only because a
    parked aircraft is not traffic.
  * They are more frequent because a stand departure now waits on its stand while traffic passes on the
    taxilane (the merge rule), instead of pulling out in front of it.
  * Interpretation: normal proximity at stands, not a safety violation. Taxi and runway infringements
    stay 0, the 60 m baseline and the 15 m clearance are unchanged, and no stand restriction was added.
* **Tick time**: median about 5 ms, comparable to the baseline. The worst ticks (about 110–250 ms at
  EDDF, a few times in 30 minutes) are recovery re-route searches: one full route search over the airport
  costs about 110–130 ms there, and a two-aircraft cycle may search for both.
  * A directed (A*) search towards the preferred runway entry was tried. It made the case where that entry
    is blocked slower (about 300 ms), so it was reverted.
  * Repeated searches are already bounded: one attempt per cycle, one starvation re-route per aircraft, no
    retry for unchanged conditions.
  * Remains a **known performance limitation** (section 10).

**YSSY, the original gridlock.** No unresolved deadlock in 30 minutes. MAS248 waits on A3 clear of A;
JST322 and the queue pass; MAS248 then gets taxiway A. The test
`test_yssy_thirty_minute_run_no_longer_gridlocks` asserts: no unresolved deadlock at the end, no
conflicting ownership, no taxi or runway infringement, at least 6 movements.

**Stress and scenario tests** (`tests/test_taxiway_reservation.py`, 22 tests, synthetic layouts checked
every second for separation, single ownership of junctions, no opposite directions on a directional or
coupled segment, and no reversing):

* Resource map: segments between junctions with a direction; runway links bidirectional; parallel
  taxiways 45 m apart coupled, 150 m apart not; crossing taxiways not coupled; route visits in order and
  direction.
* Opposing flows: two aircraft never on the lane together; the waiter waits outside the junction zone;
  3 + 3 aircraft queues from both ends all cross with no cycle, no deadlock and no recovery needed; a
  waiter against a stream of 5 gets through (no starvation).
* Intersections: no entry into a junction whose way out is held the other way (a queue, not a deadlock);
  one aircraft per intersection.
* Lifecycle: hold releases grants beyond the hold point and keeps what is occupied; a route change drops
  the old route's segment; `forget` drops everything; segments released once the tail has left; save
  round trip exact, old saves load, damaged blocks refused.
* Directional modes: one-way respected by the router, the reservations and `assign`; same-direction
  traffic shares it; bidirectional segments take no lock.
* Deadlocks: wait-for cycles against queues; face to face with no alternative stays stopped and alerts
  ATC exactly once, with no turnaround; a head-on is resolved by a forward re-route via the bypass; a
  short wait behind a leader is not a deadlock.
* Go-first recovery: the longest waiter goes first; no pass when what it waits for is physically occupied.
* YSSY 30-minute regression (above).

**Existing tests updated** (behaviour intentionally changed):
* `test_separation.py::test_head_on_on_one_taxiway_both_stop_separated`: the second aircraft now never
  enters the taxiway (`reservation:EAST`), and the pair is reported as a gridlock.
* `test_ground.py::test_schema_14_round_trip_is_exact_and_deterministic`: the surface block's key set.

**Defects found and fixed in existing code**:
* Runway release on a route that crosses the same runway twice: the first crossing's "vacated" check
  released the second crossing's occupancy and clearance while the aircraft was on the runway. It is now
  a transition on passing that crossing's release point. A recovery re-route exposed this.
* Physical occupancy now treats an aircraft stopped exactly on a zone boundary as outside, as the old
  junction rule did.

**Final release validation (2026-11-22, final tree):**

* `python -m pytest -q tests`: **348 passed, 1,283 subtests passed, 0 failed** (6 min 17 s). Was 304 tests / 1,275 subtests at `3cff6c2`.
* Static check: `python -m pyflakes atc tests tools main.py` reports exactly the 7 findings present at the baseline, all in files this work did not change; none are new.
* Save compatibility:
  * schema 14 unchanged;
  * schema-13 legacy fixtures continue byte for byte (`LegacyCompatibilityTests`);
  * Tower and Approach round trips are exact and continue identically;
  * saves without the new blocks load;
  * damaged blocks are refused.
* The final 30-minute measurement reproduces the section 9 table exactly (deterministic).
* No airport layout data or legacy fixture changed; the only data change is `data/gameplay_profiles.json` (new parameters).

Existing tests changed because the behaviour changed by decision:
* the turnaround test now asserts the refusal;
* the OMDB notice test expects the legacy ILS notice;
* the UI command tests include the ILS buttons.

## 10. Remaining limitations

* **One-way taxiways are deferred** until authoritative airport-specific data exists (Product Owner,
  2026-11-22). The mechanism exists (`surface.one_way_edges`, router, reservations, `route_blocks`), but
  no airport is configured and none was invented. Aircraft-size restrictions likewise need data the
  layouts do not have.
* **Turnarounds are refused everywhere until taxiway width data exists.** Some ATC re-routes that a pivot
  used to allow (e.g. a departure at its holding point sent to another runway behind it) are now refused
  with the reason.
* **Recovery re-route searches are slow at large airports**: about 110–130 ms each at EDDF, a tick up to
  about 250 ms when two are needed. It is rare and bounded, but not optimised (section 9).
* **Runway-crossing starvation is not solved.** It depends on runway sequencing (YSSY above).
* **Separation-layer cycles are handled reactively.** They are detected and resolved by a pass or ATC,
  not prevented by the reservations. Two aircraft passing through different junction clusters closer than
  the separation minimum are prevented by the 75 m junction coupling when one is physically inside. Other
  close geometries can still produce a cycle that recovery must handle.
* **Direction claims reach 1.5 km**, a conservative choice: on long single taxiways opposite traffic waits
  longer than strictly needed.
* **A rolling-out aircraft can still stop at its exit.** If its exit junction is physically occupied, it
  stops on the runway side (pre-existing `_safety_limit` behaviour). Arrivals waiting there are rare in the
  measurements.
* **Recovery re-routes can be long**: they avoid everything the other members use. The detours found
  (e.g. WSSS, EDDF) are valid by the router and the safety check, but not what a controller would choose.

## 11. Product Owner decisions (final, 2026-11-22)

1. **Turnarounds**: no automatic or ATC-requested turnaround without taxiway width and swept-body
   validation; without width data it is rejected with an explanation. **Implemented** (section 7).
2. **Letting one aircraft go first**: approved under strict conditions (valid forward route, reservations
   acquired normally, zones protected, separation enforced, no conflicting ownership, the others stopped,
   waiting time in the priority; otherwise stopped and ATC asked, no repeated attempts). **Implemented**
   (section 7).
3. **One-way taxiways**: deferred until authoritative airport data exists. **Not implemented for any
   airport**; the mechanism is kept.
