# Official airport references

Runway values transcribed from official publications (State AIP AD 2.12 / AD 2.13, aerodrome charts,
FAA NASR) to validate the OpenStreetMap-derived layouts in `data/airports/`. **No reference has been
added yet.** Priority order agreed on 2026-11-19: VHHH, VTBS, OMDB, KJFK, KATL (the five airports
with critical validation failures), then the remaining ten.

## Rules

* This folder is a separate data layer. Its values are never copied into the ODbL layout files: for
  official sources the validation block keeps only the difference, the tolerance, the pass/fail result
  and the source, with the reference value withheld (`reference_withheld`). Even so, storing only
  differences or extracted numbers is **not** assumed to avoid copyright or database rights; every
  publication's terms need review before its file ships.
* Add a file only when the publication's terms permit storing and redistributing the values. If the
  terms are unclear, record the reference locally for review and set `licence_reviewed` to false;
  such files must not ship in a public release until the question is resolved.
* Never copy charts or images. Record numbers only, with the exact publication they came from.
* Every file must carry the publication block below; the loader refuses a file with any field missing.

```json
{
  "icao": "VHHH",
  "publication": {
    "title": "Hong Kong AIP AD 2 VHHH",
    "publisher": "Civil Aviation Department, Hong Kong",
    "version": "AIRAC AMDT 12/26, effective 2026-12-24",
    "url": "https://...",
    "retrieved": "2026-11-20",
    "licence": "terms as published by the issuing authority (quote or link)",
    "licence_reviewed": false
  },
  "runways": [
    {"designators": ["07C", "25C"], "length_m": 3800, "width_m": 60,
     "thresholds": {"07C": [22.0, 113.0], "25C": [22.0, 113.0]},
     "displaced_threshold_m": {"07C": 0, "25C": 0}}
  ]
}
```

A reference may cover only some runways; the rest fall back to OurAirports (secondary). Validation
records the source of every comparison. An airport becomes `verified` only when all its runways were
checked against an official reference and nothing in the layout is inferred or missing.

## OSM discrepancies

When an official reference shows OSM is outdated or wrong, do not edit OSM to make validation pass.
Record the discrepancy (airport, OSM element, official value, publication) in the validation report's
follow-up list and propose the correction through the normal OSM contribution process (changeset with
the source cited, respecting the publication's terms).
