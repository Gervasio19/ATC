# Departure and arrival runway configuration

This document is for developers working on runway assignment. Code: `atc/runway_config.py` (pure rules),
`PositionSession` in `atc/session.py` (state, application, aircraft assignment, persistence),
`atc/ui/runway_panel.py` (panel) and `atc/ui/radar.py` (role tags). Settings: `gameplay_profiles.json`
`runway_configuration`. Reports: `docs/reports/2026-11-25-runway-roles.md` (the increment) and
`docs/reports/2026-11-25-runway-allocation-audit.md` (14-airport audit, close parallels, panel fixes).

## Model

- A **configuration** is two tuples of runway ends: `departure` and `arrival`. An end may appear in both
  (mixed operations). `active_runways` is a compatibility view: every end in use, arrival runways first.
  Assigning a list to it puts both roles on those ends. Schematic and legacy sessions always have one runway
  in mixed mode.
- **Eligible ends** are exactly `usable_ends`: the runway passed geometry verification, the capability model
  permits take-off and landing, and the end has departure and arrival access. Excluded runways (geometry
  failed, unreliable position, missing from the layout) and excluded ends never reach the configuration
  rules, so no role can be given to them. Crossing and occupancy permissions are unchanged. Sessions where
  Tower is unavailable have no real runway geometry and cannot change roles.
- **Runway ends are not interchangeable.** A physical runway is used in one direction at a time across both
  roles. Ends are paired into physical runways by the validated layout (`runway_id`, `opposite_end`), never by
  designator; the audit test checks that designators agree with that geometry (reciprocal numbers, L/C/R on
  the correct side) at all 14 airports.

## Runway relationships (`runway_config.relation`)

Every pair of physical runways is classified from the closest distance between their validated centreline
segments and their headings:

| Relation | Geometry | Use together |
|---|---|---|
| independent | at least `min_independent_spacing_m` (760 m) apart | any roles |
| close parallel | parallel within `max_parallel_divergence_deg` (5°), not intersecting, `min_close_parallel_spacing_m` (210 m) to 760 m | segregated only: one runway departures, the other arrivals |
| dependent | intersecting (crossing), converging, or under 210 m | never |

Close parallels at the playable airports: VVTS (367 m), VVNB (252 m), SBGR (374 m), VIDP 11L/29R–11R/29L
(380 m), KATL 08L/26R–08R/26L (305 m), EDDF 07C/25C–07R/25L (517 m). Dependent pairs: RJTT 04/22 × 16R/34L
and YSSY 07/25 × 16R/34L (crossing), VIDP 09/27 × 10/28 (437 m, converging 13°), EDDF 18/36 with 07C/25C
(620 m) and 07R/25L (584 m), KJFK 04R/22L with 13L/31R and 13R/31L (about 240 m, perpendicular).

**Dependent departures.** On a close parallel used for departures, a take-off clearance is refused while an
arrival to the parallel runway is established inside `close_parallel_departure_hold_nm` (2.5 NM) on final
(`PositionSession._runway_checks`). Line-up and wait stays allowed. A go-around therefore never meets a
departure climbing out beside it. Wake turbulence between the parallels is not modelled (as before).

## Hard rules (refused in manual mode, never chosen automatically)

1. The end is eligible and its runway is not **closed**.
2. One direction per physical runway.
3. No two dependent runways (intersecting, converging, or under 210 m; see the table above).
4. Close parallels only segregated: no role on both runways of a close-parallel pair. DEP 25L / ARR 25R at
   VVTS is allowed; DEP 25L + 25R, or ARR on both, is refused. Proximity alone does not refuse a pair.
5. No opposite flows: no two runways whose headings differ by more than `max_flow_divergence_deg` (120°).

## Weather guidelines (avoided automatically, warned when chosen manually)

- Tailwind above `max_tailwind_kt` (5 kt) or crosswind above `max_crosswind_kt` (25 kt).
- Visibility below `low_visibility_km` (1.5 km): arrival ends need an instrument approach (REAL or
  SIMULATED ILS).

## Automatic allocation (`runway_config.propose`, deterministic)

1. Drop closed runways.
2. For each runway, take the best-ranked end that meets the wind guidelines. The ranking is the existing
   wind rule: headwind fraction to two decimals, then the runway the schematic world used, then length,
   then designator. The first-ranked runway is `proposed_runway()`.
3. Greedily keep a set of mutually independent, non-opposed runways in ranking order.
4. Cap the number at `runways_by_density` (low 2, medium 2, high 3, very high 4). When only one independent
   runway results and the cap allows two, its best-ranked close parallel in the same direction joins it as a
   segregated pair (VVTS DEP 25L · ARR 25R, VVNB DEP 29L · ARR 29R, SBGR DEP 28R · ARR 28L in a westerly).
5. With one runway, both roles go on it. Otherwise arrivals get `round(n × arrival share)` runways, at least
   one of each role. The share comes from current demand (arrivals airborne against departures still on the
   ground), or 0.55, the arrival weight of the traffic mix, while there are fewer than 4 aircraft.
6. Departures take the longest runways, because take-off is the more length-demanding operation. In low
   visibility a runway with an instrument approach is kept for arrivals. Arrivals take the rest.

The configuration is re-evaluated:
- when the weather changes;
- when a runway is closed or reopened;
- every `demand_review_s` (600 s), when the split only moves if demand crosses the `demand_hysteresis`
  band.

Nothing changes when the outcome is the same.

## Manual mode and fallback

- **Panel.** Each role has its own Automatic switch. Unchecking it starts a manual draft from the runways the
  role uses now; nothing changes until Apply. The workstation refreshes the panel every second, but a refresh
  never overwrites a draft (switches and boxes), so Automatic can be switched off reliably. A refused Apply
  keeps the draft with the reasons; Revert discards it. Each inactive end shows, per role, the reason adding
  it would be refused, computed with the same validation as Apply.
- **Top-bar selector.** "RWY auto" only while both roles are automatic; one entry per runway end (both roles
  on it); and, while the roles are set separately with at least one manual, an entry such as
  "DEP 25L manual · ARR 25R auto" showing that configuration.

- `set_runway_configuration(departure, arrival)` sets both roles at once. A list is a manual selection;
  None leaves that role automatic. `set_runway_roles(role, ends)` changes one role.
- `set_runway(end)` (the top-bar selector) puts both roles on one end; `set_runway(None)` makes both roles
  automatic.
- A request that breaks a hard rule is refused with its reasons and nothing changes.
- With one role manual, the automatic role keeps its usual number of runways. It prefers runways the
  controller did not take, and shares the controller's runways only when nothing else fits.
- Manual selections persist through weather changes and demand reviews. Weather problems only add warnings.
- `close_runway(id)` is refused while the runway is busy (occupied, or reserved by a crossing, line-up or
  take-off clearance), or when it is the last open runway. If the closure would make another busy runway lose
  a role, only the closed runway leaves at once and the rest waits; if that would leave a role empty, the
  closure is refused for now and nothing changes. A manual
  selection that loses runways keeps the rest; a role left empty returns to automatic with a notice.
  `reopen_runway(id)` lets automatic roles recover.

## Applying a change; aircraft already committed

- A change waits (`pending_configuration`) while a runway in use that would leave use, change direction or
  lose a role is busy: occupied, or reserved by a crossing, line-up or take-off clearance (`_runway_user`,
  the same check every runway clearance uses). This generalises the existing rule from one runway. A role
  added to a busy runway does not hold the change. The pending change is retried every second and applies
  as soon as no affected runway is busy.
- New flights are assigned only to runways in use for their operation:
  - Tower arrivals spawn on an arrival runway long enough for the type, with the fewest arrivals.
  - Departures spawn with a departure runway reachable from their stand.
  - Approach clearances, ILS auto-follow and taxi clearances accept only arrival (respectively departure)
    runways in use.
  - The traffic generator chooses only types that fit a runway in use for their operation. It uses the
    traffic model's own length screen; when no type is excluded, its random draws are unchanged.
- Committed aircraft keep their runway:
  - an arrival established on final may still be cleared to land unless that runway is closed;
  - an aircraft lined up or rolling holds the runway, so the change waits.
- Departures still taxiing or holding short of a runway that is no longer a departure runway are listed in
  an alert. ATC re-taxis them, because aircraft are never re-routed automatically on the ground. Take-off from
  a non-departure runway is refused.
- At Approach, aircraft cleared but not yet established are re-cleared to an arrival runway in use, with a
  message.
- Closing a runway sends Tower arrivals on it around and re-clears Approach arrivals.
- Separation is unchanged. Occupancy, crossings, the runway-path intruder check, the short-final check and
  ground separation are shared airport-wide, whatever a runway's role.

## Persistence

Real-layout saves carry `session.runway_roles`: departure, arrival, manual per role, closures, pending and
next review. They are validated on load, and a configuration breaking a hard rule is refused (including the
same role on both close parallels). Every save written by the previous build loads unchanged: its
configurations never contained a close-parallel pair, which was refused then. Saves written
before this change have no `runway_roles`: their single runway serves both roles and a saved selection stays
manual. There is no schema change (14).
