# Approach integration with real runway geometry — 2026-11-20 (milestone 2, increment 4)

The Approach position now works on the runways where they really are: the same `AirportSurface` runway
geometry that Tower uses (increment 3) replaces the single schematic runway placed at the airport
reference point. No separate runway model was introduced.

## Data finding: there is no ILS data

The bundled data contains **no navigation-aid records** at all: no ILS or localizer frequencies,
courses or positions, no glide-slope angles, no threshold crossing heights. `data/navigation_points.json`
holds gameplay fixes; the OurAirports snapshot has airport and runway tables only. The previous "ILS" was a
gameplay capture rule (centreline within 1 NM, 60° intercept, a 318 ft/NM ≈ 3° descent profile).

Following the approved rules (never derive ILS parameters from runway geometry; never report an
unavailable ILS as operational), on real runway geometry:

* no runway is reported as having an ILS; clearances and pilot calls say "straight-in approach" /
  "established on final" instead of "ILS";
* no glide path and no glide-slope deviation are displayed;
* the scope shows: "No ILS data for runway …: approaches are runway-aligned straight-in approaches; no
  glide path or glide-slope deviation is shown."

The ILS integration itself is implemented and tested end to end against `navigation.IlsRecord`: records
come only from `navigation.bundled_ils_records(icao)` (today: `[]` for every airport), are bound to a
runway end only if that end is usable and its heading matches the localizer course within 5°, and only
then enable "ILS" phraseology and (with a glide-slope angle and threshold crossing height in the record)
the glide path and deviation. **Blocker for an operational ILS display:** a sourced ILS dataset (with a
compatible licence and per-record provenance) is needed; importing one is outside this increment and was
not done.

## Which runway geometry is used

Per-runway data quality comes from the layout's existing `validation.runway_comparisons` (OSM vs
reference; nothing re-classified):

| Airport | Approach geometry | Runways excluded (failed geometry checks) |
| --- | --- | --- |
| VVTS, VVNB, WSSS, RJTT, VIDP, EGLL, EDDF, YSSY, FAOR, SBGR | real (approximate) | none |
| VTBS | real (critical-failure layout) | none (its critical finding is a runway missing from OSM) |
| VHHH | real (critical-failure layout) | 07C/25C, 07L/25R |
| KJFK | real (critical-failure layout) | 04L/22R |
| KATL | real (critical-failure layout) | 09L/27R |
| OMDB | **schematic runway, warning shown** | both runways failed: real geometry not used |

Usable ends: runway passed every check, and the validator found the end usable for arrivals and
departures (YSSY 34R, arrival-only on this layout, is not offered). OMDB keeps the original schematic
runway, which is what Approach used before, with the explicit notice "No runway of OMDB passed the runway
geometry checks … the Approach scope shows the schematic runway (position unverified)" (Product Owner
decision of increment 1: Approach stays available at the critical airports with an unverified notice).

## Geometry consumed from AirportSurface

| Use | Source |
| --- | --- |
| Threshold reference | mapped centreline end of the runway end (`RunwayEnd` x, y); displaced thresholds are not in the data |
| Runway heading / final course | `RunwayEnd.true_heading` |
| Centreline, final approach alignment, along-track / cross-track position | `AirportSurface.final_geometry` / `final_point` |
| Runway length (departure release, spawns) | `Runway.length_nm` |
| Touchdown reference | threshold + standard aiming-point distance by runway length (ICAO Annex 14 rule: < 800 m 150 m, < 1,200 m 250 m, < 2,400 m 300 m, else 400 m); a rule, not surveyed markings |
| FAF / IF | gameplay fixes at 6 and 12 NM, now on the real extended centreline of each usable end |

The radar and the simulation use the same projected coordinates (the scope test checks runway pixels
against `to_screen` at VVTS and KJFK).

## Runway selection

* **Automatic proposal**: the existing rule, unchanged in kind: the end with the largest headwind
  component for the current weather preset, over the usable ends; headwind fractions within 0.01 tie
  (parallel runways) and the previous primary runway wins, then the longest, then the designator.
  Weather comes from the existing presets; nothing is fabricated.
* **ATC override**: top-bar selector "RWY auto (wind: X)" + every usable end (`set_runway`). An override
  is kept through wind changes until "auto" is chosen again. A change waits while the runway in use is
  occupied (as wind changes always did) and the bar shows "→ X when vacated". Excluded runways and
  unknown ends are refused with the reason. The same code runs in Tower and Approach, so both positions
  propose and select identically (tested).
* Approach clearances may also name another usable runway (`clear_approach(callsign, runway)`); the panel
  button uses the runway in use.

## Display

Approach scope on real geometry: every mapped runway (excluded runways dotted), the extended centreline of
each usable end (long and marked for the runway in use), FAF/IF and the touchdown reference of the runway
in use, the runway designator. Notices at the top left (below the conflict banner): layout status
(approximate / critical failure, not checked against an official publication), excluded runways, missing
or rejected ILS data. Selected-arrival panel: "Established straight-in 25L", and "No glide-path data for
this runway" (or the glide path and deviation when ILS data with a glide slope exists). Existing UI
conventions (colours, centreline styling, banners) are reused.

## Missing-data behaviour

| Missing / unreliable | Disabled | Still available |
| --- | --- | --- |
| No ILS record (all airports) | "ILS" wording, glide path, glide-slope deviation | approach clearance, capture on the real centreline, vectors, speed, level, direct, handoffs |
| ILS record inconsistent with the runway | that record (warning) | as above |
| Runway failed geometry checks | selecting it, approaches to it | other runways |
| No runway passed (OMDB) | real runway geometry | everything, on the schematic runway, with the warning |

## Persistence

Schema 14 unchanged in version; real-runway Approach saves record `airport_layout` `{"mode": "real",
...}` and `runway_override`, validated on load (an override that is not a usable end is refused).
Approach saves written by increment 3 (`{"mode": "schematic"}`) and all schema-13 saves stay schematic
(the schema-13 Approach EDDF fixture from b9bee29 still continues bit-identically).

## Verification

`tests/test_approach.py` (18 tests, 55 subtests): runway geometry equals the layout's projected ends,
headings and lengths; final course and opposite end orientation at VVTS, YSSY, RJTT, FAOR, EDDF, VIDP
(crossing runways); FAF on the centreline at 6 NM; touchdown reference rule; wind proposal is the most
into-wind usable end for every preset at three airports; override kept through wind changes, cancelled
by auto, unknown end refused; override pending while occupied; Tower and Approach selections identical;
arrivals vectored onto a 30° intercept capture the real centreline (offset < 0.3 NM, heading within 20°
inside 10 NM) and transfer to Tower at VVTS, YSSY, FAOR; approach to another (crossing) runway; no ILS in
the bundled data, no "ILS" wording, no glide path, notice present, other commands preserved; ILS record
passed through unchanged, glide path and deviation computed from its angle and threshold crossing height,
localizer-only record gives no glide path; inconsistent or unknown-runway records rejected with warnings;
excluded runways at KJFK, KATL, VHHH refused for selection and approach, with notices; OMDB schematic with
the warning and real mode refused; layout versions unchanged; schematic Approach and En-route regressions;
real Approach save round trip with an override and deterministic continuation, invalid override refused.
`tests/test_airport_rendering.py`: Approach scope draws the real runways at VVTS and KJFK and has notices.
`tests/test_ui.py`: runway selector override and return to auto, straight-in button label, hidden for
En-route (found and fixed: the selector went through the per-aircraft command path and was refused when
no aircraft was selected).

Full suite: `python -m pytest -q tests`: 276 passed, 1,140 subtests (6 min 34 s).

## Known limitations

* No ILS anywhere (no data). The capture rule and the 318 ft/NM descent profile on final are gameplay
  rules, not navigation data, and are not displayed as a glide path.
* Thresholds are mapped runway ends; displaced thresholds and published threshold elevations are not
  available; the touchdown reference is a standard rule, not the airport's markings.
* One runway end in use at a time; no mixed-mode or segregated parallel operations, no automatic
  per-flight runway assignment. Approach clearances to a runway other than the one in use are possible
  through the API, not from the panel.
* OMDB Approach still uses the schematic runway (warned); VTBS, VHHH, KJFK and KATL use the geometry of
  the runways that passed, from a layout classified critical failure (warned).
* Runway geometry is OpenStreetMap validated against OurAirports, not an official publication.
* No STAR/IAP procedures; FAF/IF are gameplay fixes at fixed distances.
