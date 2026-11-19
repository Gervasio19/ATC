# OpenStreetMap correction proposals

Data problems found by the airport importer that should be fixed in OpenStreetMap itself, not worked
around in this project. Policy (Product Owner, 2026-11-19): never edit OSM merely to make validation or
routing pass; propose a correction only with reliable evidence, through the normal OSM contribution
process (an OSM account, a changeset citing a source whose terms allow its use for OSM, and the local
mapping community's conventions). Until a correction is accepted and re-imported, the limitation stays
in the game and in the routing baseline.

Each entry lists the OSM data state it was observed in (`osm_base` of the layout file).

## FAOR — runway 03L/21R crossings mapped as lens-shaped fillet pairs

- Observed in: OSM data state 2026-11-19T10:53:09Z (layout `FAOR-20261119-04213b798017`).
- Effect in the game: runway 03R/21L cannot be reached for departure from the main (western) apron,
  because every crossing of 03L/21R is mapped as two short curved fillets meeting the runway centreline.
  Neither fillet continues across, so crossing would require a 172–178° turn on the centreline, which
  the routing rules forbid. 410 of 836 stand/runway-end pairs have no route (190 operational stands ×
  03R and 21L, plus 15 × 03L and 21R). Recorded in `tests/data/routing_baseline.json`.
- Crossings concerned (runway node, distance from the 03L threshold, OSM ways meeting it):

  | Runway node | Position | From 03L | OSM ways |
  | --- | --- | --- | --- |
  | n3328123766 | −26.140372, 28.236211 | 700 m | w1245820381, w326191483 |
  | n3328123792 | −26.139077, 28.236611 | 849 m | w1245820380, w326191475 |
  | n26454794 | −26.138270, 28.236860 | 942 m | w51729020, w51729024 |
  | n3328123778 | −26.137398, 28.237131 | 1,043 m | w1245820379, w51667740 |

- Likely correction (to be confirmed against evidence first): map each crossing taxiway as a
  continuous centreline across the runway (sharing one node with the runway centreline), keeping the
  fillets as separate ways if wanted.
- Evidence needed before proposing: the FAOR aerodrome chart (South African AIP, AD 2 FAOR) or
  imagery usable for OSM, showing the crossing taxiway designators and their alignment. Licence of the
  evidence must permit its use for OSM edits.
- Status: proposal prepared; not submitted. Submitting requires a contributor with an OSM account.
