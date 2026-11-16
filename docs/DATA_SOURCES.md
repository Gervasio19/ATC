# Data Sources and Licensing

## Current bundled samples

- `data/airlines.json`: the airline examples and radiotelephony callsigns come from the Product Owner's supplied brief. Sample ICAO designators are included as prototype identifiers; confirm against an authoritative source before treating them as a validated reference dataset.
- `data/aircraft_profiles.json`: hand-authored illustrative values used only to make aircraft types turn and climb differently. They are not manufacturer performance data.
- `data/scenario_vvts_morning.json`: authored test traffic, positions, routes, flight numbers and registrations. It is fictional scenario content, not a verified timetable or a claim that these flights operate.
- `data/airport_vvts.json`: authored prototype weather, runway configuration and taxi routing; not verified current airport information. Local radar positions and airport geometry are illustrative.
- `data/navigation_points.json`: locally authored waypoint names and coordinates in a synthetic NM grid. They do not represent verified navigation fixes or procedure data.
- `data/airports.json`: regional airport names/codes used to illustrate the FIR traffic picture, placed on a synthetic coordinate grid centered at VVTS. Coordinates are not geographic positions and the sample is not a global airport database.
- `data/airspace_fir.json`: hand-authored rectangular sector bounds used for prototype ownership and handoff gameplay. The boundaries are synthetic and do not describe real Ho Chi Minh FIR sectors.
- `data/game_modes.json` and the three `scenario_*.json` files: authored gameplay presets and traffic. They are not operational configurations or verified flight schedules.

No external airport, navigation, timetable or aircraft-performance dataset is currently bundled, so no external dataset license is redistributed by this prototype. Before adding external sources, record source URL, retrieval date, license, attribution requirements, redistribution rights, geographic coverage, update cadence and validation status here. Public availability does not itself grant redistribution rights.

## Future data import requirements

Importers should retain provenance per dataset/version, validate identifiers and geometry, flag missing operational detail, and distinguish verified source data from generated or scenario-authored content. Do not advertise global coverage until coverage and field completeness have been measured.
