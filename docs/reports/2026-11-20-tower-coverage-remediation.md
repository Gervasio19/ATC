# Tower airport coverage remediation — 2026-11-22 (baseline `f180175`)

Workstream 1 of 4. Restores Tower at the airports refused in increment 3 wherever the layout and the
safety rules allow it, with an explicit per-mode capability model. No layout file, validation record or
classification was changed.

## Scope note: which airports

The project has **15 playable hubs**. Before increment 3 Tower was playable at all 15, on the schematic
(constructed) layout. Increment 3 moved Tower onto the real airport layout and offered it only at the 10
hubs whose layout the importer classified `tower_playable` (VVTS, VVNB, WSSS, RJTT, VIDP, EGLL, EDDF, YSSY,
FAOR, SBGR). It refused the other 5 (VTBS, VHHH, OMDB, KJFK, KATL). The brief speaks of "all 10 Tower
airports" but lists these 5 as refused. This report treats the requirement as: Tower at every hub, i.e.
restore the 5 refused airports where possible. All 15 were audited.

## Original coverage (`f180175`)

| | Airports | Tower |
| --- | --- | --- |
| Importer status `approximate` | VVTS, VVNB, WSSS, RJTT, VIDP, EGLL, EDDF, YSSY, FAOR, SBGR | real layout |
| Importer status `critical_failure` | VTBS, VHHH, OMDB, KJFK, KATL | refused: "its airport layout failed validation (critical failure)" |

The refusal came from one rule: `tower_playable = status != "critical_failure"` (validator), read by
`session.tower_layout_status`. Any critical finding disabled Tower for the whole airport.

## Diagnostic (before any change)

Every critical finding at the five airports is a comparison of one runway against the secondary
reference (OurAirports). Every taxi-network check passed at all five: connectivity, reachability of every
runway, holding-point protection of every runway access, operational stands, and departure and arrival
ends. Values come from each layout's `validation` record.

| Airport | Exact refusal reason (critical findings) | Runways that pass | Network checks |
| --- | --- | --- | --- |
| VTBS | `runway_missing`: 02L/20R is in OurAirports but not in the OSM layout (OSM data 2026-11-19) | 01/19, 02R/20L (all 4 ends usable) | all pass; 192/192 stands; 26 runway accesses, all protected by synthesised holds; 5 small disconnected pieces (warnings, no stands) |
| VHHH | `runway_geometry`: 07C/25C end 07C 266 m off and length 11 % off; 07L/25R end 25R 173 m off (tolerances 150 m, 5 %) | 07R/25L | all pass; 231/231 stands; 80 accesses protected |
| OMDB | `runway_geometry`: 12R/30L end 12R 717 m off; 12L/30R ends 448 m and 297 m off. The reference contradicts itself: its end coordinates are 3,599 m apart, but it states 4,447 m and 4,351 m. The layout agrees with the stated lengths (0.3 %, 0.15 %) and headings (0.01°, 0.02°). | none | all pass; 293/296 stands; 143 accesses protected |
| KJFK | `runway_geometry`: 04L/22R end 22R 223 m off. Reference self-contradictory (3,462 m between its ends, 3,682 m stated); layout length agrees with the stated value (0.01 %) | 04R/22L, 13L/31R, 13R/31L | all pass; 380/380 stands; 96 accesses protected |
| KATL | `runway_geometry`: 09L/27R end 27R 151.9 m off (tolerance 150 m). Heading 0.0° and length 0.17 % agree | 08L/26R, 08R/26L, 09R/27L, 10/28 | all pass; 576/576 stands; 109 accesses protected |

Classified against the requested failure types:

| Failure type | VTBS | VHHH | OMDB | KJFK | KATL |
| --- | --- | --- | --- | --- | --- |
| Missing geometry | one runway (02L/20R) | — | — | — | — |
| Invalid / unverified geometry | — | 2 runways disagree with the reference | 2 runways; the reference itself is inconsistent | 1 runway; reference inconsistent | 1 runway, 1.9 m beyond tolerance |
| Disconnected taxiway networks | small pieces without stands (warning only) | — | — | — | — |
| Incorrect holding positions | none found by validation; all holds synthesised (approximate) | — | — | — | — |
| Invalid runway/taxiway relationships | — | — | — | — | — |
| Missing capabilities | — | — | — | — | — |
| Genuine operational safety limitation | — | — | no runway with confirmed geometry | — | — |
| Overly broad validation logic | **yes**: one runway-local finding disabled the whole airport. Approach (increment 4) already excluded the same runways one by one. | **yes** | — (no runway left) | **yes** | **yes** |

Root cause: the classification is correct as a data-quality verdict on the whole layout. Using it
directly as the Tower gate is too broad, because a runway-local reference disagreement says nothing
about the taxi network Tower depends on. Underneath, the disagreements themselves cannot be settled
without official runway data. OurAirports is the only reference available, and at OMDB and KJFK it
contradicts itself.

## Approach taken

Priority order from the brief:

1. **Repair real geometry**: not possible without an official source. Changing OSM-derived coordinates to
   match an inconsistent secondary reference would fabricate data. The official-reference layer
   (`data/airport_references/`) is still empty because its licence review is outstanding.
2. **Mapping and topology errors**: none found at these airports.
3. **Validation logic that rejects valid geometry**: corrected at the point of use, not in the
   validator. The validator, the files and the classification are unchanged. Tower now reads a per-mode
   capability. Runways that failed (or are missing) are excluded from take-off and landing. Every
   taxi-network check is still required.
4. **Schematic fallback**: evaluated for OMDB and rejected (see below).
5. **Retain refusal with a documented reason**: OMDB.

## Capability model (`atc/surface/capabilities.py`)

Derived read-only from each layout's validation record (`session.airport_capabilities`):

| Field | Meaning |
| --- | --- |
| `classification` | the importer's status, unchanged (`critical_failure` stays `critical_failure`) |
| `geometry` | `verified_real` (status verified and an official comparison exists), `unverified_real` (OpenStreetMap, checked against the secondary reference only) or `schematic` (no layout) |
| `runway_status` | per runway: `passed` / `failed_reference` |
| `missing_runways`, `excluded_runways` | runways in the reference but not the layout; runways not used for take-off or landing, with the reason |
| `ground` | taxiing on the layout: `available` only if no non-runway-local critical finding exists |
| `runway_operations` | `available` (all runways passed), `restricted` (some excluded), `unavailable` (none passed with an end usable both ways) |
| `tower` | `available` (no critical finding), `restricted` (only runway-local findings, ground available, at least one usable end), or `unavailable` with the blocking findings |
| `approach` | real runways where one passed, otherwise `schematic` with the existing warning text |

Runway-local findings are exactly `runway_geometry` and `runway_missing`. Any other critical finding
(unreachable runway, unprotected runway access, too few stands, no departure or arrival end, malformed
document) still makes Tower unavailable.

An excluded runway is still a runway. It is drawn, protected by its holding points, and crossing it needs
a clearance. Its occupancy is tracked. It is never offered for take-off, landing or the runway selector.
Schematic geometry is never presented as real: OMDB Tower stays refused, and OMDB Approach keeps its
existing "schematic runway (position unverified)" notice.

## Per-runway model (2026-11-22 clarification, approved policy)

The Product Owner approved restricted Tower on condition that three things are kept apart, and that an
excluded runway takes part in crossings and occupancy only if its physical position is reliable.
Each runway now has a `RunwayCapability`:

| Field | Values |
| --- | --- |
| `geometry` (verification status) | `passed`, `failed_reference`, `not_in_layout` |
| `position` | `confirmed` (geometry passed); `position_confirmed_extent_disputed` (comparison failed, but every reference end lies within half the mapped width of the mapped centreline and within the mapped length + 10 m, so the mapped runway covers the reference runway); `unreliable` (anything else, including reference ends not available); `not_in_layout` |
| `takeoff_landing` | only when geometry passed (and on ends usable both ways) |
| `crossing_occupancy` | only when position is `confirmed` or `position_confirmed_extent_disputed` |
| `position_uncertainty_m` | the largest lateral reference discrepancy; added to that runway's separation envelope (protected holding points) |

Tower availability is separate from all of these, and is linked to them by fixed rules:

* Tower is `unavailable` if any mapped runway's position is `unreliable`. A runway whose real position
  is unknown makes crossings, occupancy and taxiing near it impossible to model.
* Every runway with `crossing_occupancy = false` is a runway taxi routes never enter. The router never
  steps onto its nodes, and `GroundControl.assign` independently rejects any route that does.
* For a runway missing from the layout, the reference gives its position. Every taxi edge that comes
  within its separation envelope (max(60 m, half width + largest half wingspan + 15 m) from the reference
  centreline) is closed, by the router and by `assign`, with a notice to the player.

Result for the shipped airports (measured from the reference ends recorded in each layout's validation):

| Runway | Geometry | Reference ends vs mapped runway | Position | Take-off/landing | Crossing/occupancy |
| --- | --- | --- | --- | --- | --- |
| VHHH 07C/25C | failed | ≤ 12.4 m lateral (width 60 m), inside the mapped length | extent disputed, +12.4 m margin | no | yes |
| VHHH 07L/25R | failed | ≤ 0.6 m lateral, inside | extent disputed, +0.6 m | no | yes |
| KJFK 04L/22R | failed | ≤ 2.8 m lateral, inside (04L end 4 m beyond, within the 10 m slack) | extent disputed, +2.8 m | no | yes |
| KATL 09L/27R | failed | ≤ 1.1 m lateral, inside (09L end 2 m beyond) | extent disputed, +1.1 m | no | yes |
| VTBS 02L/20R | not in layout | — | not in layout | no | no; taxiways F8 and F9 (reachable from the stands) and F2, F10 (disconnected) are closed: they lead onto where the reference places this runway |
| OMDB 12L/30R, 12R/30L | failed | ≤ 2.0 m lateral, inside | extent disputed | no | (Tower unavailable: no runway for take-off or landing) |

Found while doing this: at VTBS, F8 and F9 run onto the area of the unmapped third runway and could be
reached from the stands. No route used them (they are stubs towards that runway, so routing coverage is
unchanged), but nothing prevented it. They are now closed.

## OMDB: UAE AIP investigation and licensing review (2026-11-22)

* Publication: AIP United Arab Emirates, published by the General Civil Aviation Authority (GCAA) as an
  eAIP at <https://www.gcaa.gov.ae/en/ais>. AD 2 OMDB, section AD 2.12, would give the runway thresholds.
* Licensing:
  * The GCAA copyright page (<https://www.gcaa.gov.ae/en/copyright>) reserves all rights to the
    information on its website and prohibits unauthorised reproduction.
  * The GCAA open data policy (<https://www.gcaa.gov.ae/en/epublication/open-data-policy>, last updated
    7 January 2025) licenses "data published on the GCAA website" under CC BY 4.0, but does not
    mention the AIP.
  * Neither page says which prevails.
  * Under the reference-layer rules (`data/airport_references/README.md`), the licence is therefore
    **unresolved**, and no values were transcribed or committed.
* Access: the AD 2 OMDB PDF of AIRAC 2026-P06 and GEN 1.6 of 2026-P02 returned HTTP 404 when checked
  (their cycles have been superseded). The current cycle has to be located before transcription.
* Next step (Product Owner): ask GCAA AIS for written confirmation that AD 2.12 runway values may be
  stored and redistributed in the game, for example under the CC BY 4.0 open data policy. Then
  transcribe OMDB into `data/airport_references/OMDB.json` with `licence_reviewed: true` and re-validate.
* Until then OMDB Tower stays unavailable with its documented reason. The old schematic Tower is not
  restored.

## Changes made

* `atc/surface/capabilities.py` (new): the model above.
* `atc/session.py`: `airport_capabilities()`. `tower_layout_status()` and `approach_layout_status()`
  now come from it (same signatures; a restricted Tower is playable and returns the restriction text).
* **Defect found and fixed**: `_departure_ends()` offered every departure-capable end, including runways
  that failed validation. At a restricted airport a departure could have been taxied to an excluded
  runway, although line-up was then refused. It now offers only usable ends.
* **Defect found and fixed**: `layout_text()` labelled every non-verified layout "approximate"; it now
  shows the real status and, where relevant, the Tower restriction.
* Radar/briefing notices: excluded runways (existing) and runways missing from the layout (new, VTBS).
* Setup screen: restricted airports are selectable, labelled "Tower: some runways not used — layout
  validation", with the restriction as tooltip; OMDB stays disabled with its reason.
* Routing coverage (`tests/test_surface_coverage.py`, `tools/routing_baseline.py`): extended from the 10
  importer-playable airports to every airport where Tower may operate (14). The baseline gained the four
  airports. The 10 existing baselines are byte-identical.
* The holding-point protection added in workstream 2 applies here too (aircraft hold short of a runway
  outside its separation envelope); see `2026-11-20-aircraft-separation-remediation.md`.

No change to layout files, validator, importer, classifications, save schema or Approach behaviour.

## Results, airport by airport

| Airport | Tower | Runways used / excluded | Routing coverage (departure routes / pairs; exit routes) | End-to-end test | 30-min measurement (landings / departures / go-arounds) |
| --- | --- | --- | --- | --- | --- |
| VVTS, VVNB, WSSS, RJTT, VIDP, EGLL, EDDF, YSSY, FAOR, SBGR | available (unchanged) | all | unchanged baselines | pass | see workstream 2 report |
| VTBS | **restricted** | 01/19, 02R/20L / 02L/20R not in layout | 768/768; 4,608, 0 unsafe | pass | 4 / 9 / 5 |
| VHHH | **restricted** | 07R/25L / 07C/25C, 07L/25R | 1,386/1,386; 12,420, 0 unsafe, 54 exit misses (turn limit) | pass | 2 / 10 / 4 |
| KJFK | **restricted** | 04R/22L, 13L/31R, 13R/31L / 04L/22R | 3,040/3,040; 30,996, 0 unsafe, 164 exit misses (turn limit) | pass | 5 / 5 / 2 |
| KATL | **restricted** | 08L/26R, 08R/26L, 09R/27L, 10/28 / 09L/27R | 5,760/5,760; 48,960, 0 unsafe | pass | 4 / 12 / 3 |
| OMDB | **unavailable** (unchanged) | — | — | refusal asserted | — |

Coverage at the four restored airports: every operational stand was routed to every departure-capable
runway end (excluded runways included, so routing correctness is proven on the whole graph), and every
usable exit to every stand. Every route passed the independent `check_route`. Every gap disappears when
only the turn limit is lifted.

**Tower coverage: 14 of 15 hubs** (10 available, 4 restricted), up from 10.

## Real versus schematic geometry

| | Geometry used by Tower | Geometry used by Approach |
| --- | --- | --- |
| 10 available airports | real (OSM), unverified (secondary reference only) | real |
| VTBS, VHHH, KJFK, KATL | real (OSM), unverified; excluded runways not used for take-off or landing | real, same exclusions (unchanged since increment 4) |
| OMDB | none (Tower refused) | schematic runway, labelled "position unverified" (unchanged) |

No airport is verified: no official reference has been transcribed.

## OMDB: why it stays unavailable (scope exception, approval requested)

* No OMDB runway passed the comparison, so a restricted Tower has no runway to use.
* Repairing the geometry needs an official source. The OSM layout is probably right (it agrees with the
  reference's stated lengths and headings, and the reference's coordinates contradict its own lengths),
  but "probably right" is not validated.
* The existing schematic Tower does not meet the functional requirements. It has authored routes, no
  runway holding positions or crossings, no stand-size compatibility and no taxi separation. A new
  schematic OMDB layout would be an invented airport.
* Accepting the layout because the reference contradicts itself would weaken validation. Not done.

Options for the Product Owner:

1. **(Recommended)** Complete the licence review of the official-reference layer and transcribe OMDB
   runway data from the UAE AIP into `data/airport_references/`, then re-validate. Given the length and
   heading agreement, OMDB will probably pass, and Tower becomes available or restricted automatically.
2. Accept OMDB Tower as a documented scope exception.
3. Approve a validation rule for self-contradictory references (for example, a pass when the layout
   matches the stated length and heading within tolerance). Not recommended: it is a relaxation decided
   without an independent source.

**Decision (approved 2026-11-22, with the per-runway conditions above):** restricted Tower replaces the documented rule "any critical finding
disables Tower" (docs/AIRPORT_DATA.md) with a per-runway rule for runway-local findings. The
classification itself is unchanged.

## Tests

* `tests/test_ground.py`:
  * all 14 Tower airports run a departure (stand to holding point to take-off) and an arrival (landing, exit, compatible stand); runway use stays on usable ends.
  * the classification of all 15 layouts is unchanged, and the Tower capability is per runway (restricted set exactly the four, excluded runways exactly the failing ones, OMDB refused with its reason, Approach still available there).
  * restricted airports never offer an excluded runway for taxi, take-off, landing or the selector, and say so in the notices; VTBS reports its missing runway.
  * KATL departures to 09R must hold short of, and be cleared across, the excluded 09L/27R, which is occupied during the crossing.
* `tests/test_surface_coverage.py`: 14 airports, against the reviewed baseline.
* `tests/test_session.py`, `tests/test_airport_rendering.py`: refusal and live-Tower rendering on the capability (14 airports).
* Full suite (both workstreams): **304 passed, 1,275 subtests** (was 276 / 1,140). Save compatibility:
  schema-13 fixtures continue bit-identically, and the schema-14 round trip is exact. The save schema is
  unchanged.

## Remaining limitations

* All Tower layouts remain unverified OSM geometry; restricted airports have known reference disagreements.
* An excluded runway's mapped extent is what is protected for crossings. If the real runway extends
  further than the OSM mapping, that part is not protected. At KATL the layout end lies beyond the
  reference end, which is conservative; at the other airports it is not known.
* VTBS 02L/20R is absent from the layout. Taxiways that cross it in reality may be plain taxiways in
  the layout, and this cannot be checked without newer OSM data or an official chart.
* VHHH Tower is single-runway (07R/25L).
* The restricted-Tower policy and OMDB are open decisions (above).
