# Hybrid real and simulated ILS — 2026-11-22 (baseline `3cff6c2`)

Workstream "Prompt 4". This adds ILS guidance from two clearly separated providers: real ILS from sourced
navigation data, and simulated ILS generated from validated runway geometry. Behaviour is guidance-only by
default; auto-follow is optional and explicit. No external dataset was imported, and no real-world ILS
value was invented.

## 1. Existing implementation (audit)

| Item | Before | Kept |
| --- | --- | --- |
| `navigation.IlsRecord` | record type for a sourced ILS: frequency, localizer course, glide slope and threshold crossing height (both optional), source | yes; `provenance` field added |
| `navigation.bundled_ils_records()` | returns `[]` for every airport: the bundled data has no ILS | unchanged |
| `session._classify_runways` | binds a record to a usable end whose heading matches within 5°; otherwise `ils_rejected` with the reason | unchanged |
| `session.glide_path()` | glide path and deviation from a record's own angle and threshold crossing height | unchanged (real data only) |
| Approach clearance (`clear_approach`, `_fly_approach`) | gameplay procedure: capture within 1 NM and 60° of the course, 2.5–24 NM, 318 ft/NM profile; then flies the centreline itself | unchanged; still called "straight-in approach" on real geometry |
| Radar Approach scope | real runways, centrelines, FAF/IF, touchdown reference; no glide path | the ILS provider label added |
| Aircraft panel | "No glide-path data for this runway" | ILS provider, state and deviations added |

The previous gameplay approximation is not presented as real ILS: on real geometry it was already labelled
"straight-in", and it still is. Schematic sessions are the exception (section 9).

## 2. Provider architecture (`atc/ils.py`, Qt-free)

| | REAL | SIMULATED |
| --- | --- | --- |
| Source | an `IlsRecord` from `navigation.bundled_ils_records(icao)` | the validated runway geometry (`AirportSurface`) |
| Frequency | the record's | none (never shown) |
| Localizer course | the record's | the runway end's true heading |
| Glide slope, TCH | the record's, or none: localizer only, never filled in | `simulated_ils.glide_slope_deg` 3.0°, `threshold_crossing_height_ft` 50 ft (simulation settings) |
| Label everywhere | REAL ILS | SIMULATED ILS |

Two further presentation classes carry no guidance at all:
* **ILS UNAVAILABLE**: an invalid real record, or no validated geometry.
* **ILS UNVERIFIED (LEGACY)**: an ILS record without source information, and every schematic (legacy)
  runway.

`IlsSelection(runway_end, kind, guidance, reason)` is computed per runway end at session start
(`PositionSession.ils_selections`) and exposed by `ils_selection(end)`. It is observable and tested.

**Provider selection**:

1. **A real record exists.** It is checked by `validate_real`:
   * a source is given;
   * the frequency is an ILS localizer channel (108.10–111.95 MHz, odd tenths);
   * the localizer course is within 5° of the runway heading;
   * the glide slope is between 2° and 6°, and the crossing height between 20 and 100 ft, where given;
   * the runway end is usable.

   Valid: REAL. A record with no source information is ILS UNVERIFIED (LEGACY) and is not used. Otherwise
   invalid: UNAVAILABLE, with every problem listed. Neither ever falls back to a simulated ILS.
2. **No record.** SIMULATED if the geometry check passes (`geometry_problems`):
   * the end is usable (its runway passed validation, arrivals and departures possible);
   * the threshold-to-far-end bearing agrees with the true heading within 1°;
   * the runway is at least 800 m.

   Otherwise: UNAVAILABLE, with the reason.
3. **Schematic runway** (OMDB, and legacy sessions): UNAVAILABLE ("schematic runway: position
   unverified").

## 3. Data provenance

* **Real.** No real ILS data exists in the project; none was imported or invented. Every record carries
  `source` (required) and `provenance` (publication or cycle, optional). The selection carries the
  validation outcome.
* **Simulated.** Every parameter is in `data/gameplay_profiles.json` → `simulated_ils`, whose note begins
  "SIMULATION SETTINGS, not aviation data". The guidance object's `source` reads "simulated from the
  runway geometry (simulation settings, not navigation data)".

**Resulting coverage**: every usable runway end of the 14 real-geometry airports has a SIMULATED ILS.
Excluded runways (VHHH 07C/25C and 07L/25R, KJFK 04L/22R, KATL 09L/27R), arrival-only YSSY 34R, and OMDB
(schematic) have none.

## 4. Simulated geometry

Positions are world NM (the radar projection). `along` is the distance before the threshold on the final
approach; `offset` is cross-track, positive to the right. Both come from `AirportSurface.final_geometry`,
as for the approach logic. Heights are feet above the threshold: the layouts have no threshold elevations,
and the existing approach logic treats altitude on final the same way.

* **Localizer deviation**: `atan2(offset, along + d_loc)`, where `d_loc` is the runway length (the
  localizer reference at the far end).
* **Coverage**: ±10° to 18 NM, ±35° to 10 NM.
* **Glide path height**: `TCH + tan(θ) × along_ft`. Its origin, where the height is zero, lies
  `TCH / tan θ` beyond the threshold (about 290 m for 3° and 50 ft, abeam the touchdown zone). So the
  angular deviation is `atan2(height, along_ft + TCH / tan θ) − θ`, consistent with the height deviation
  (tested).
* **Glide-path coverage**: ±8° of the course, 10 NM, elevation 0.45θ–1.75θ.
* **Display scaling**: 0.5° per dot on the localizer and 0.35° per dot on the glide path. These are
  simulation display settings.

## 5. Capture and tracking state machine

`IlsTrack(runway, mode, loc, gs, outside_s, reason)` per aircraft. `mode` is `guidance` (default), `auto`
or `disengaged`.

| State | When |
| --- | --- |
| unavailable | no provider for the runway |
| available | guidance only (default): deviations shown, nothing moves |
| armed | auto-follow engaged, nothing captured: ATC keeps heading and altitude |
| loc_captured | localizer captured only: lateral following |
| gs_captured | glide path captured only: vertical following |
| tracking | both captured: established |
| disengaged | ended by ATC, or by a heading, altitude or cancel instruction |
| lost | ended because valid guidance was lost |

**Localizer capture** (`localizer_capture_ok`) requires all of:
* inside localizer coverage and before the threshold;
* intercept angle at most 45°;
* converging on the course;
* at most 2.5 dots;
* cross-track distance within the turn lead (the distance a 3°/s turn from the present intercept angle
  needs to roll out on the course).

Being near the centreline is not enough (tested: flying away, or diverging, never captures).

**Glide-path capture** (`glide_path_capture_ok`) requires all of:
* inside glide-path coverage;
* heading within 90° of the course;
* not climbing;
* the path within the capture window (0.10° below to 0.15° above).

So there is no capture that would need a steep descent (tested: 9,000 ft at 9 NM never captures).

The two are evaluated independently and tested independently: localizer without glide path from above,
glide path without localizer at a 60° intercept.

**Following**:
* After localizer capture, the heading steers onto the course with the existing correction law.
* After glide-path capture, the assigned altitude follows the path height.
* The aircraft's own turn and vertical rates still limit the motion (tested: no step above the profile
  rates).

**Loss of guidance**: a captured signal outside its coverage for 3 s, or the provider becoming
unavailable. Auto-follow then ends: the aircraft maintains its present heading and altitude, the approach
clearance is cancelled, and the pilot reports "ILS guidance runway X lost" (tested both ways).

## 6. Auto-follow behaviour

* **Engaging.** ATC engages it explicitly: the **ILS auto-follow** command, `engage_ils_auto`. The command
  is offered only in Approach, for an owned airborne arrival that is not yet established, on a runway whose
  provider has a glide path. Phraseology: "cleared simulated ILS approach runway 25L, report established".
* **Established.** Once both are captured, the aircraft is established ("established simulated ILS
  runway 25L"). The existing speed, spacing, Tower-transfer and threshold logic then applies unchanged.
* **Ending it**:
  * **Disengage auto-follow**;
  * **Cancel approach**;
  * a heading instruction after localizer capture;
  * an altitude instruction after glide-path capture.

  The aircraft keeps its heading and altitude, and ATC resumes control.
* **Guidance only.** Before capture, heading and altitude instructions keep it armed.
* **Not an autoland.** Below the 200 ft decision height auto-follow commands nothing more; the approach is
  completed as every established approach already is. No flare, touchdown or rollout automation was added.
  In Approach the aircraft goes to Tower and leaves the scope at the threshold, as before (tested: always
  airborne).
* **Runway safety.** The existing landing-clearance, runway-occupancy and go-around checks are untouched;
  auto-follow does not bypass them.
* **The plain approach clearance is unchanged.** It is the existing gameplay straight-in procedure.

## 7. Interface

* **Approach scope**: the runway in use is labelled at the end of its centreline:
  * `25L SIMULATED ILS 3.0°` for a simulated ILS;
  * `25L REAL ILS 110.30` for a real ILS (frequency shown);
  * `04L ILS UNAVAILABLE`;
  * `25L ILS UNVERIFIED (LEGACY)` on a schematic runway.
* **Notices**: "No real ILS data for runway …: … no real glide path is shown", and "SIMULATED ILS on
  runway …: generated from the runway geometry (3.0° simulated glide path); not real navigation data, no
  frequency."
* **Aircraft panel** (`ils_rows`):
  * Provider line: `SIMULATED ILS 25L · simulated 3.0° glide path (not navigation data) · guidance only`.
    A real ILS shows its frequency, course and glide slope instead.
  * Deviation line: `Simulated LOC 0.42° right (0.8 dot) · GS 120 ft below (0.3 dot)`, or "out of
    coverage".

  The provider is named on every row that shows a value.
* **Commands**: **SIMULATED ILS auto-follow 25L** (or REAL ILS …) and **Disengage auto-follow**, with
  tooltips. The straight-in clearance button reads "Cleared straight-in approach 25L" (REAL ILS where a
  validated record exists, ILS UNVERIFIED (LEGACY) on a schematic runway).
* **Legacy presentation** (`approach_label`, Product Owner decision 2026-11-22):
  * Sessions on the schematic runway (games saved before the real layouts, and OMDB Approach) are shown
    as ILS UNVERIFIED (LEGACY) in the aircraft panel ("Established ILS UNVERIFIED (LEGACY) 25L"), the
    clearance button, the scope label and an Approach notice.
  * Their radio phraseology ("cleared ILS approach", "established ILS runway …") is unchanged: it is part
    of the saved communication logs and of the committed schema-13 continuation fixtures, which therefore
    did not need regenerating.
  * Nothing reinterprets them as real or simulated, and the save schema is unchanged.
* **Help** (`help_content.py`) explains REAL, SIMULATED, UNAVAILABLE and UNVERIFIED (LEGACY),
  guidance-only versus auto-follow, how auto-follow ends, that it is not an autoland, and that taxi
  re-routes never turn an aircraft round.

## 8. Tests and results

`tests/test_ils.py` (22 tests):

* **Providers**:
  * simulated on validated geometry (course = heading, configured angle and TCH, no frequency);
  * real record passed through unchanged, while the other ends are simulated;
  * localizer-only real record with no simulated fill-in (auto-follow refused);
  * invalid real records UNAVAILABLE with no fallback (frequency, course, glide slope, crossing height);
  * a record without source information is ILS UNVERIFIED (LEGACY) and unused;
  * schematic sessions (OMDB Approach, a schema-13 legacy save) presented as ILS UNVERIFIED (LEGACY), with
    unchanged radio phraseology;
  * localizer channels;
  * invalid geometry (excluded runways, schematic runway, ends disagreeing with the heading, short
    runway);
  * provider identity on the scope, the panel and the notices, with no frequency for a simulated ILS.
* **Geometry**: zero deviations on the path; lateral angle from the localizer reference with signs and
  dots; height and angle glide-path deviations consistent; the session uses the same geometry; coverage
  limits.
* **Behaviour**:
  * guidance-only default (nothing moves in 60 s, straight-in clearance still offered);
  * localizer capture alone (from above the path), then tracking;
  * no capture without a valid intercept;
  * glide-path capture alone;
  * full tracking to the Tower transfer within turn and vertical-rate limits;
  * disengagement (no automatic movement afterwards; a heading instruction disengages);
  * loss of guidance (coverage, provider withdrawn);
  * not an autoland;
  * availability (not in Tower; not to an excluded runway).
* **Persistence**: tracking state round-trips and continues identically; a damaged state is refused; a
  save without ILS state opens.

**Existing tests updated** (behaviour intentionally changed):
* `test_approach.py::test_bundled_navigation_data_has_no_ils_so_none_is_reported`: the notice now says "No
  real ILS data … no real glide path" and announces the SIMULATED ILS.
* `test_ui.py::test_each_position_shows_only_its_own_controls`: Approach may show `ils_auto` and
  `ils_disengage`.

**Persistence**: real-geometry sessions save `session.ils_guidance` (per-aircraft tracks). It is absent in
older saves, which still load. Schematic saves must not carry it. The schema version is unchanged (14).
Legacy schema-13 fixtures continue byte for byte (no per-aircraft field was added).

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

## 9. Remaining limitations

* **There is no real ILS anywhere.** The bundled data has none, and importing a dataset needs separate
  approval and a licence review.
* **Legacy radio wording is unchanged.** Schematic sessions keep "ILS" in their radio phraseology. Every
  display labels it ILS UNVERIFIED (LEGACY), and no guidance is shown.
* **Heights are relative to the threshold.** There are no threshold elevations or displaced thresholds,
  and the localizer reference is placed at the mapped far end of the runway.
* **The capture is a gameplay model.** It is not an autopilot model (no mode logic, no false-capture
  lobes). Auto-follow uses the existing heading-correction law after capture.
* **Auto-follow is Approach only.** Tower arrivals are generated already established, as before.

## 10. Product Owner decisions (final, 2026-11-22)

1. **Guidance-only** means the ILS subsystem itself never moves an aircraft. The existing approach
   clearance, in which the pilot flies the straight-in final, is preserved unchanged. ILS auto-follow is
   the separate, explicit clearance that tracks the localizer and glide path. Three distinct things:
   * existing approach automation;
   * ILS guidance (display only);
   * explicit ILS auto-follow (not autoland).

   **Implemented as described; verified by tests.**
2. **Legacy ILS labels**: REAL ILS / SIMULATED ILS / ILS UNAVAILABLE / ILS UNVERIFIED (LEGACY), applied to
   saved games, OMDB Approach, panels, notices and help, with no schema change and no fixture regeneration.
   **Implemented** (section 7).
3. **Simulated parameters confirmed**: 3.0° glide path, 50 ft threshold crossing height, no frequency.
   Configurable in `simulated_ils`, labelled SIMULATED everywhere; an invalid real record never falls back
   to them. **Implemented.**
4. **Real ILS sourcing is deferred.** It needs authoritative sources, validation and redistribution
   rights. **Not done**; no data was searched for or transcribed.
