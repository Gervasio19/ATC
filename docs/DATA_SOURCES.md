# Data Sources, Provenance and Limits

Data records distinguish operator-published facts from dated fleet snapshots, gameplay estimates and scenario-authored content. Sources are references only; copyrighted manuals and airline publications are not redistributed.

## Evidence tiers (version 0.2.0)

The content now has two clearly separated tiers.

1. **Cited**: OurAirports airports and runways; 28 fleet rows for Vietnam Airlines, VietJet, Singapore Airlines, Emirates, Ryanair and THAI; 14 route records in `airline_routes.json`. Each carries its source.
2. **Estimated**: 28 added aircraft variants, 40 added airlines, 363 fleet rows marked `estimated_public_knowledge`, and `airline_networks.json` (2,899 base–destination pairs, trunk weights, A380-capable airport list). These were authored from general public knowledge of each airline around 2025, with rounded counts. They were **not** checked against a source and will contain errors: individual routes may be seasonal, suspended or wrong, and fleet counts are approximate. They exist to give plausible variety and must not be quoted as facts.

`tools/author_estimated_content.py` is the editable source of the estimated tier and regenerates those files without touching cited rows. It also screens every authored pair and records the 67 pairs it leaves out (`excluded_pairs`) because no aircraft in the operator's modelled fleet passes the range or runway screen; the usual causes are ultra-long-range sub-variants and payload-limited freighter legs that are not modelled.

Other generated or synthetic content: flight numbers and registrations (`SIMnnnn`), session timing, taxi layouts and stands, compass gates and exit points, the 40 NM terminal ring, circular en-route areas, weather presets, separation values and all scoring. FIR names in `hubs.json` label the real region a hub sits in and match the FIR registry (`data/airspace/fir_registry.json`); the São Paulo area is deliberately not given an FIR name because it was not confirmed (re-checked 2026-11-24: ICAO material places São Paulo terminal flows in both the Brasília and Curitiba FIRs). The circular en-route area is not a FIR.

Subsidiaries and partners are kept distinct: Scoot and Jetstar are their own carriers, SkyWest flies under its own callsign on behalf of three majors, Atlas Air is modelled as an ACMI operator, and Lauda Europe is listed but generates no traffic. Regional subsidiaries' aircraft (for example CityLine, Cityhopper, ANA Wings) are not merged into the parent fleet.

## Bundled sources

| Dataset | Source / license | Current coverage | Status and limits |
|---|---|---:|---|
| `data/aviation.sqlite3` | [OurAirports open data](https://ourairports.com/data/), public domain; imported 2026-11-16 | 86,368 airports, 47,359 open runways, 247 countries | Community-contributed; OurAirports disclaims accuracy/fitness. Airport and runway records only; no worldwide taxiway, stand, gate, procedure or capacity coverage. Hashes are in SQLite metadata. |
| `data/airports/<ICAO>.json` | [OpenStreetMap](https://www.openstreetmap.org/copyright) via the Overpass API, © OpenStreetMap contributors, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/); licence text in `data/airports/LICENSE-ODbL-1.0.txt` | Imported 2026-11-19 for the playable hubs (see the validation report) | Community-mapped. Each file records the OSM data timestamp, query and hash, and the OSM id of every element. Elements the importer inferred are flagged `approximate`; runway geometry is validated against OurAirports (secondary) until official references are transcribed. Drawn on the radar and used by Tower gameplay at the 10 Tower-playable airports; runway geometry used by Approach where the runway passed validation. Details: `docs/AIRPORT_DATA.md`. |
| `data/aircraft_profiles.json` | [Boeing airport planning manuals](https://www.boeing.com/commercial/airports/plan-manuals), [Airbus key documents](https://www.airbus.com/en/key-documents), including the [A320 airport planning characteristics manual](https://www.aircraft.airbus.com/sites/g/files/jlcbta126/files/2024-06/AC_A320_0624.pdf) | 72 variant-level profiles, 13 manufacturers, 31 families | Type designators are operational identifiers; performance, runway, dimension and range fields are explicitly `estimated` gameplay planning values. Not takeoff performance calculations. Some ICAO designators are shared by several commercial variants. |
| `data/airlines.json` | Operator and callsign references reviewed against airline sources and ICAO designator use | 55 operators | Includes parent/subsidiary identities separately where represented (Scoot, Lauda Europe). Airline list is broader than generator eligibility. |
| `data/airline_fleets.json` | Dated airline reports/pages listed on each assignment | 395 assignments: 28 cited, 363 estimated, 4 not eligible | Quantities are source-date snapshots. Uncertain subtype/group allocations and operators without usable quantity evidence are excluded from weighted generation, not guessed. Assignment-specific source and status fields are retained. |
| `data/airline_routes.json` | Operator route pages for Vietnam Airlines, [VietJet](https://www.vietjetair.com/en/flight-tickets/flights-to-ho-chi-minh-city), Singapore Airlines and [THAI's annual report](https://ir.thaiairways.com/wp-content/uploads/2026/03/TG-One-Report-2025-EN.pdf); [Emirates' 2026 Vietnam schedule announcement](https://www.emirates.com/media-centre/emirates-expands-a350-operations-in-vietnam/) | 14 directed route records, 5 airport pairs, 5 operators | Route connectivity is operator-published; THAI A320 route equipment/frequency is cross-checked to flight schedule aggregators. Sessions generate fictional flight numbers/times; they are not actual timetables. Frequencies are stored only where evidence is available; unknown frequencies use neutral scenario weight 1. |
| `data/scenario_*.json`, `data/traffic_schedule.json` | Authored game content | Three operation scopes | Positions, registrations, scenario timing, routes/fixes, and any identity/variant without an eligible fleet record are illustrative. The schedule is explicitly simulated. |
| `data/navigation_points.json`, `data/airport_vvts.json`, `data/airspace_fir.json` | Authored | Synthetic local radar map | Not operational charts, procedures, airport geometry, weather observations or FIR boundaries. `airspace_fir.json` holds the legacy VVTS scenario's illustrative WEST/CENTRAL/EAST sectors only. |
| `data/geo/basemap.json.gz` | [Natural Earth](https://www.naturalearthdata.com/) v5.1.2 (commit `f1890d9`), public domain; built 2026-11-24 by `tools/import_geodata.py` | Global 1:50m land, lakes and country boundary lines; 1:10m land and boundaries within ±420 NM of each hub | Small-scale cartography for orientation; boundary lines follow Natural Earth's de facto policy. Source hashes in the file's `provenance`. `data/geo/README.md`. |
| `data/airspace/fir_registry.json` | Authored | 58 FIR/ARTCC identities (14 hub FIRs `cross_checked`, 44 neighbours `unverified`), hub-to-FIR mapping, rejected source records | Names are not checked against ICAO Doc 7910 or State AIPs; `name_status` states how far each was checked. |
| `data/airspace/fir_boundaries.json.gz` | [VAT-Spy data project](https://github.com/vatsimnetwork/vatspy-data-project) (VATSIM), commit `aeeaa19`, **CC BY-SA 4.0** (licence text alongside); built 2026-11-24 | 56 boundaries (registry FIRs only), computed adjacency, validation | Community-maintained for a flight-simulation network: approximate, **not official AIP data**, not for operational use. Fukuoka (RJJJ) and Melbourne (YMMM) boundaries unavailable in the source and not reconstructed. Some neighbouring records overlap (largest: Paris/Brest 22 % of vertices; listed in the report). Share-alike: this file and anything derived from it stay CC BY-SA 4.0; it is kept separate from MIT and ODbL data. `data/airspace/README.md`. |

## Airline fleet evidence

- Vietnam Airlines 2024 annual report: A321ceo/neo, A350-900, 787-9/-10, A320neo and ATR72-500 counts. ATR72-500 is excluded from generated traffic until an exact profile is added.
- VietJet audited 2024 key highlights: A320, A321ceo/neo counts. A330 subtype is not stated in the cited fleet summary and is excluded from generation.
- Singapore Airlines 1H FY2026/27 report: active fleet quantities for A350-900, A380-800, 777-300ER, 787-10 and 737-8. Scoot is kept as a separate operating carrier.
- Emirates 2025 fleet/order release: active 2025 A380, A350-900, 777-300ER and 777-200LR counts; orderbook is not treated as active fleet.
- Emirates' October 2026 schedule announcement says Dubai–Ho Chi Minh City has twice-daily service from 1 November and that the services transition to A350 operations. The generated route is constrained to the A350-900 variant; synthetic flight numbers and times are not represented as the published EK timetable.
- VietJet's official route pages identify direct SGN–SIN/SIN–SGN service and publish two daily flights for the corridor. The generated traffic uses the eligible dated VietJet A320-family assignments; individual departure times remain simulated.
- THAI's 2025 annual report records an 80-aircraft year-end fleet with variant counts and confirms Ho Chi Minh City in its route network. The generated BKK–SGN service is restricted to A320-200 using current TG550/TG556 and TG551/TG557 schedule references; frequency and equipment references are dated and should be refreshed. THAI's first A321neo commercial service date (22 January 2026) is stored as an explicit validity start.
- Ryanair November 2026 fleet page: 737-800 and 737-8200. The group Airbus count is not assigned to Ryanair; Lauda Europe is separately represented and excluded until its subtype/allocation is confirmed.
- Qatar Airways, Thai Airways, Lufthansa Group, ANA, Delta, United, Qantas and Air France are listed but not currently assigned weighted traffic where dated operating-carrier variant quantities could not be reconciled consistently in this import.

## Import and validation

`python tools/import_ourairports.py airports.csv runways.csv data/aviation.sqlite3` replaces the embedded airport database and writes source hashes and provenance metadata. Do not bundle raw aviation CSVs without reviewing their current terms. The importer retains airport identifiers, coordinates, elevation, municipality/type and runway dimensions/surface/closure/ends. Missing taxiways, apron geometry, terminal stands, gates, navigation procedures and operational restrictions remain missing rather than fabricated.

`python tools/report_aviation_data.py` writes `docs/reports/2026-11-16-aviation-data-quality.json`, checks operator/airport/fleet/route compatibility, and samples 100 seeds. The report includes composition frequencies and repeated session signatures. The simulator applies explicit `valid_from`/`valid_to` and route service effective dates against the simulation calendar. Fleet `as_of` values remain snapshots, not inferred validity ranges; historical fleet accuracy is therefore incomplete. Compatibility is an approximate screening based on runway length, width, surface, airport pairs and estimated range. It does not compute weight-, temperature-, elevation-, wind- or configuration-dependent aircraft performance and is not operational guidance.

## Airport surface layouts (OpenStreetMap)

- Source: OpenStreetMap aeroway features (runways, taxiways, taxilanes, holding positions, parking positions, gates, aprons, terminals), fetched per airport from the Overpass API. Fetch date and the Overpass `timestamp_osm_base` (the OSM data state) are stored in each file's `provenance`, with the exact query and its SHA-256.
- Version: OSM has no releases; the data state is identified by `osm_base`. The layout itself is identified by `layout_version` (content hash).
- Derived, not copied: the files restructure OSM into a routable graph and add inferred elements. Every inferred element is listed in the file's `inferred` array with its OSM source ways and is flagged `approximate`.
- Validation reference: OurAirports snapshot 2026-11-16 (secondary). Preferred official references (State AIP AD 2.12/2.13, aerodrome charts, FAA NASR) are supported by `data/airport_references/` but none has been transcribed yet. Every comparison records its source.
- Quality: community data; completeness varies by airport (stand numbers, holding-point designators and taxiway names are often missing). The validation report lists every gap. Not for operational use.

## Licensing compliance checklist (review before any public release)

Status: **not reviewed by a lawyer.** The items below record how each obligation is currently met and which questions are open. Separating files into their own folder does not by itself settle ODbL share-alike questions.

ODbL 1.0 (OpenStreetMap-derived layouts in `data/airports/`):

| Clause | Obligation | Current handling | Open question |
| --- | --- | --- | --- |
| 4.2 | Licence (or its URI) with the Derivative Database and in relevant documentation; keep notices intact | Full text in `data/airports/LICENSE-ODbL-1.0.txt`; `licence` block in every file; `data/airports/README.md`; this document | — |
| 4.3 | Notice on any publicly used Produced Work (the rendered airport map) | About page credits OSM and ODbL | The in-game Tower display should also show "© OpenStreetMap contributors" near the map when layouts are rendered (OSMF attribution guidelines); add with the rendering increment. |
| 4.4 | Derivative Database only under ODbL (or compatible); no incompatible contents added | Layout files declared ODbL 1.0. Added contents: OurAirports reference point and comparison values (public domain), importer-generated elements | Official AIP values (often Crown copyright or similar) must not be copied into these files without checking compatibility; store differences only, or keep the values outside the layout files. Decide before transcribing official references. |
| 4.5 | Collective Database / Produced Work limits | Layouts are separate files; the game reads them to draw maps and route aircraft (Produced Work, 4.5b) | Any future file that merges layouts with other data (for example runway configurations written into the same database) becomes a Derivative Database under ODbL. Keep merged data outside or license it ODbL. Whether the game's saved sessions count as Produced Works or Derivative Databases has not been assessed. |
| 4.6 | Offer the Derivative Database (or the alteration method) in machine-readable form, free over the internet | Shipped as plain JSON in the onedir installation; the method is the importer source (MIT) in the repository | If the repository is not public, the installer is the only distribution channel; a public download location for the layout files (or the importer) should be provided with the release. A packaging change that hides files (for example a single-file executable) would break 4.6a. |
| — | Overpass API usage policy | Data is fetched once per import and cached; the game never contacts Overpass | — |

Official aerodrome publications (AIP, aerodrome charts, FAA NASR), decided 2026-11-19:

- Kept in a separate, identifiable data layer (`data/airport_references/`), never merged into the ODbL layout files. For official sources the layout's validation block stores only the difference, tolerance, result and source; the value is withheld.
- Each file records publication, publisher, version (AIRAC/effective date), URL, retrieval date and licence; the loader refuses incomplete files. A file whose terms have not been reviewed (`licence_reviewed: false`) may be used locally but must not be committed (a test enforces this).
- Storing only differences or extracted numbers is not assumed to avoid copyright or database rights. **Open for legal review:** the terms of each State AIP before its file ships (several are Crown copyright or carry reuse conditions); FAA NASR is a US Government work and likely public domain, to be confirmed.
- Charts and images are never copied.
- If an official source shows OSM is wrong or outdated, the discrepancy is documented and a correction proposed through the normal OSM contribution process; OSM is never edited just to make validation pass.

Priority: VHHH, VTBS, OMDB, KJFK, KATL (critical failures), then the other ten. None transcribed yet.

CC BY-SA 4.0 (VATSpy FIR boundaries, planned for the FIR increment): not yet imported. Attribution, licence link, indication of changes and share-alike for adapted material will be recorded here when it is.

Other: airline names and callsigns identify simulated flights only (see About). OurAirports is public domain. MIT covers the project's own code, not the datasets.

## Redistribution and use

OurAirports labels its database public domain. Airbus and Boeing planning documents and airline reports remain their respective owners' material; this project stores selected facts/estimates and source links only. The game's authored source code is MIT-licensed; that license does not replace dataset-specific terms. Do not use the prototype data for actual flight planning or ATC decisions.

## Navigation data and ILS (2026-11-20)

The bundled data has no navigation-aid records: no ILS or localizer frequencies, courses, positions,
glide-slope angles or threshold crossing heights (`data/navigation_points.json` holds gameplay fixes; the
OurAirports snapshot holds airports and runways only). The game therefore reports no ILS anywhere on real
runway geometry, shows no glide path, and never derives ILS parameters from runway geometry.
`atc.navigation.bundled_ils_records` is where a sourced ILS dataset would be connected; it needs a source
with a compatible licence and per-record provenance before it can be added. The 318 ft/NM (about 3°)
descent profile that aircraft fly on final is a gameplay rule, not ILS data, and is not displayed as a
glide path.
