# Airspace data

Two separate layers. They are never merged into one file.

| File | What | Licence |
|---|---|---|
| `fir_registry.json` | Authored FIR identity registry: ICAO identifier, name, kind (FIR, or ARTCC for US domestic centres), how far the name was checked (`name_status`), which boundary record draws it, the FIR of each playable hub, and the source records that were rejected and why. | MIT (project) |
| `fir_boundaries.json.gz` | Boundary polygons for registry FIRs only, the adjacency computed between them, validation results and provenance. Derived from the [VAT-Spy data project](https://github.com/vatsimnetwork/vatspy-data-project) at commit `aeeaa19a976c018d819d7ea12066711504e153b4`. | CC BY-SA 4.0 (`LICENSE-CC-BY-SA-4.0.txt`) |

## Status of the boundary data

The boundaries are community data maintained by volunteers for the VATSIM flight-simulation network,
updated per AIRAC cycle. They are **approximate and not official** (not State AIP ENR 2.1 or ICAO data) and
are not for operational use. The source mixes real FIRs with network ACC sectors, TMAs and groupings. Only
the records the registry names are used, and only when exactly one non-oceanic record matches.

Not available, and not drawn:

- Fukuoka FIR (RJJJ). The source splits Japan into network sectors and has an oceanic-only RJJJ record.
- Melbourne FIR (YMMM). The source splits Australia into network sectors.
- Chinese FIRs. The source has ACC areas, not the FIRs.
- Canadian Gander and Moncton. The records overlap ambiguously.
- UIRs. The source's "UIRs" are network groupings, not real UIRs.
- ATC sectors, TMAs, CTRs, airways and waypoints.

## Name status

- `cross_checked` (the 14 hub FIRs): identifier and name agree across the project's hub data, the source
  identifier and general aviation references. For Melbourne, Airservices Australia confirms it.
- `unverified` (neighbour FIRs): the name comes from general aviation knowledge. Neither status means the
  name was checked against ICAO Doc 7910 or the State AIP.

## Rebuild

```
python tools/import_geodata.py SOURCE_DIR --download
```

This fetches the pinned upstream files and rewrites `fir_boundaries.json.gz` (and `data/geo/basemap.json.gz`)
deterministically. Edit `fir_registry.json` to add a FIR, then rebuild. Report:
`docs/reports/2026-11-24-radar-airspace.md`.
