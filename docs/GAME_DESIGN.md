# Game Design — Prototype

## Design as of version 0.2.0

The player chooses one controller position for a shift and is only responsible for that position's traffic.

| Position | Core loop | Scored on |
| --- | --- | --- |
| Tower | Answer taxi requests on the real airport layout (runway or stand, re-routes), clear crossings, line-ups, take-offs and landings, hold aircraft, keep runways free | Landings, departures, go-arounds, wake spacing, waiting requests |
| Approach / Departure | Accept arrivals, build the sequence, clear the ILS, climb departures to their gate | Handoffs, spacing on final, exit gate and level, late acceptance |
| En-route | Accept from sectors, solve level conflicts, descend arrivals, hand off at the boundary | Handoffs, missed handoffs, exit point and level, separation |

Game mode sets how much the simulation does for the player; difficulty sets pressure; density sets volume. Every setup choice changes rules that the briefing shows in numbers. The first-run tutorial teaches selection, zoom, pan, handoff acceptance, heading and level changes on a quiet Approach session.

## Tower on the real airport layout (increment 3)

State transitions (real-layout Tower):

| Aircraft | Phase sequence | Who moves it on |
| --- | --- | --- |
| Departure | `PARKED` → `TAXIING` → (stops at a crossing: request `CROSS`) → `HOLD SHORT` (before the bar, request `TAKEOFF`) → `LINING UP` → `LINED UP` → `TAKEOFF ROLL` → airborne | ATC: taxi (runway), cross, line up, take-off. Line-up + take-off from `HOLD SHORT` is a rolling take-off. |
| Arrival | `APPROACH`/`FINAL` → `ROLLOUT` (touchdown, runway occupied, exit chosen, compatible stand proposed) → `VACATED` (past the vacating holding point; runway released; request `TAXI_IN`) → `TAXIING` → `AT GATE` | ATC: landing clearance, taxi (stand). |
| Any taxiing aircraft | `TAXIING` with a hold reason: ATC hold, traffic (predicted separation: 60 m or more for the two footprints), intersection, occupied runway, crossing | ATC: hold position / continue taxi / re-route. Safety stops lift by themselves when the conflict clears; the clearance is never changed by them. |

Runways: occupied from crossing a holding bar or touchdown until the far-side holding point (+40 m) or the take-off transition (300 ft or past the runway end). A crossing, line-up or take-off clearance reserves the runway against other clearances and landings. Stands: proposed automatically only if compatible (estimated wingspan limit); stands of unknown size can be chosen by ATC, incompatible stands are never offered.

## Approach on real runways (increment 4)

The runway in use is proposed by the wind and can be overridden by the player (top bar), in Tower and in
Approach. Approach clearances are straight-in approaches on the real runway centreline: no ILS is claimed
and no glide path is displayed because no ILS data is bundled. Runways whose geometry failed validation
are shown dotted and cannot be used.

## Current traffic-flow presentation

The approach workstation shows a live arrival order with approximate runway ETA and any sequencing delay. The prototype uses a coarse wake-category matrix, estimated constant-speed time to the field and larger spacing when visibility drops. Tower view shows the same arrival order beside runway occupancy. This gives the player an actionable picture; the model is an estimate and does not claim real-world separation standards.

## Product direction

The player is an air traffic controller. The primary play surface is a radar display with flight strips, clearances, radio/readback history, and safety alerts. The current slice represents an approach controller working a morning arrival/departure bank for VVTS.

## Current player loop

1. Observe aircraft targets, labels, assigned levels and strips.
2. Select a track on radar or its strip.
3. Issue heading, altitude or speed instructions.
4. Watch the simulated aircraft respond and readback appear.
5. Monitor predicted closest-point separation and manage the evolving traffic picture.

## Intended full game

Single airport, ARR/DEP and FIR positions should have distinct ownership, tasks, coordination and traffic sources. Arcade, Standard and Realistic presets should vary assistance and workflow complexity while using the same underlying simulation. Route following and vectors should coexist. Scheduled traffic and dynamic supplemental traffic should be data-driven.

## Prototype simplifications

Flights are illustrative, turns/climbs deterministic, phraseology basic text, conflict alerts sampled. Tower movement uses real airport graphs but a gameplay taxi model (no pushback, no ground vehicles, simple conflict rules). SIDs/STARs, voice recognition and adjacent-controller coordination are not modelled.
