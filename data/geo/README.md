# Radar geography

`basemap.json.gz` comes from [Natural Earth](https://www.naturalearthdata.com/) v5.1.2, which is public
domain. The files are fetched from the `nvkelso/natural-earth-vector` repository at commit
`f1890d9f152c896d250a77557a5751a93d494776`. The SHA-256 of each source file is recorded in the file's
`provenance`.

| Layer | Source | Coverage |
|---|---|---|
| `land` | `ne_50m_land` (outer rings) | global, coordinates rounded to 3 decimals |
| `lakes` | `ne_50m_lakes`, scalerank ≤ 4 | global |
| `borders` | `ne_50m_admin_0_boundary_lines_land` | global |
| `regional.<ICAO>` | `ne_10m_land`, `ne_10m_admin_0_boundary_lines_land` | clipped to ±420 NM around each playable hub, 4 decimals |

Country boundary lines follow Natural Earth's de facto policy. They are for orientation only and are not a
statement on any boundary.

The game projects these layers onto each hub's radar plane with the radar's own projection (`atc/basemap.py`).
Rebuild them with `python tools/import_geodata.py SOURCE_DIR --download`.
