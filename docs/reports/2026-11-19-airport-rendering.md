# Airport rendering — 2026-11-19 (milestone 2, increment 2)

The radar's airport layer draws the shipped AirportSurface (the same object the taxi router uses) through
the radar's own world-to-screen transform. Screenshots were captured offscreen with system fonts by
`tools/render_airport_radar.py` at 1200 × 900 px in the dark theme, from a Tower session with aircraft
removed: the whole airport, 2 NM over the stands (taxiway names), and 1 NM over the densest stand area
(stand and gate numbers). The 2 NM and 1 NM views are steps of the radar's real zoom ladder.

**Not yet visible in live Tower sessions.** Aircraft in Tower still move on the schematic layout until
gameplay integration (increment 3); drawing the real airport under them would put aircraft on grass and
buildings. The layer is attached with `RadarView.set_surface()` and will be switched on together with
real-layout movement.

## What is drawn

| Element | Source | Shown from |
| --- | --- | --- |
| Runways to mapped width, designators at each threshold, outline of runways in use (red while occupied) | `surface.runways` | always |
| Taxiways and taxilanes (centreline stroke, nominal 23 m width when zoomed in) | `surface.edges` | always |
| Aprons and terminals | `surface.polygons` | always |
| Stands (dimmed if not operational) | `surface.stands` | 0.05 px/m (about 4 NM on an 800 px radar) |
| Holding bars across the taxiway at the hold node | `surface.holds` | 0.07 px/m (about 3 NM) |
| Taxiway names along the taxiway | edge `ref` | 0.085 px/m (about 2 NM) |
| Stand numbers, with the gate as `stand·G<gate>` | stand `ref`, `gate` | 0.17 px/m (about 1 NM) |
| Inferred edges, holds and stand links in the inferred colour | `approximate` flags | display setting `highlight_inferred` |
| Approximate-data notice (top left) | `surface.status` | whenever not `verified` |
| "Map data © OpenStreetMap contributors · ODbL" (bottom left) | layout licence block | always |

Labels are placed greedily without overlaps, so dense aprons show a subset of stand numbers at 1 NM.
When a real layout is shown, the Tower zoom ladder gains a 1 NM step.

## Screenshots

| Airport | Whole airport | 2 NM | 1 NM |
| --- | --- | --- | --- |
| VVTS | ![VVTS overview](assets/airport-rendering/VVTS-overview.png) | ![VVTS 2 NM](assets/airport-rendering/VVTS-2nm.png) | ![VVTS 1 NM](assets/airport-rendering/VVTS-1nm.png) |
| VVNB | ![VVNB overview](assets/airport-rendering/VVNB-overview.png) | ![VVNB 2 NM](assets/airport-rendering/VVNB-2nm.png) | ![VVNB 1 NM](assets/airport-rendering/VVNB-1nm.png) |
| WSSS | ![WSSS overview](assets/airport-rendering/WSSS-overview.png) | ![WSSS 2 NM](assets/airport-rendering/WSSS-2nm.png) | ![WSSS 1 NM](assets/airport-rendering/WSSS-1nm.png) |
| RJTT | ![RJTT overview](assets/airport-rendering/RJTT-overview.png) | ![RJTT 2 NM](assets/airport-rendering/RJTT-2nm.png) | ![RJTT 1 NM](assets/airport-rendering/RJTT-1nm.png) |
| VIDP | ![VIDP overview](assets/airport-rendering/VIDP-overview.png) | ![VIDP 2 NM](assets/airport-rendering/VIDP-2nm.png) | ![VIDP 1 NM](assets/airport-rendering/VIDP-1nm.png) |
| EGLL | ![EGLL overview](assets/airport-rendering/EGLL-overview.png) | ![EGLL 2 NM](assets/airport-rendering/EGLL-2nm.png) | ![EGLL 1 NM](assets/airport-rendering/EGLL-1nm.png) |
| EDDF | ![EDDF overview](assets/airport-rendering/EDDF-overview.png) | ![EDDF 2 NM](assets/airport-rendering/EDDF-2nm.png) | ![EDDF 1 NM](assets/airport-rendering/EDDF-1nm.png) |
| YSSY | ![YSSY overview](assets/airport-rendering/YSSY-overview.png) | ![YSSY 2 NM](assets/airport-rendering/YSSY-2nm.png) | ![YSSY 1 NM](assets/airport-rendering/YSSY-1nm.png) |
| FAOR | ![FAOR overview](assets/airport-rendering/FAOR-overview.png) | ![FAOR 2 NM](assets/airport-rendering/FAOR-2nm.png) | ![FAOR 1 NM](assets/airport-rendering/FAOR-1nm.png) |
| SBGR | ![SBGR overview](assets/airport-rendering/SBGR-overview.png) | ![SBGR 2 NM](assets/airport-rendering/SBGR-2nm.png) | ![SBGR 1 NM](assets/airport-rendering/SBGR-1nm.png) |

Variants: inferred elements highlighted at EGLL and the ocean theme at RJTT.

![EGLL inferred](assets/airport-rendering/EGLL-1nm-inferred.png)
![RJTT ocean](assets/airport-rendering/RJTT-1nm-ocean.png)

FAOR's overview shows the lens-shaped crossings of 03L/21R that make 03R/21L unreachable for departures
(known data limitation, `docs/OSM_CORRECTIONS.md`).

## Alignment

`tests/test_airport_rendering.py` renders every Tower-playable airport and checks, at 30 %, 50 % and 70 %
along every runway on screen, that the runway colour is where `RadarView.to_screen` maps the centreline;
it also checks that the layer's transform equals `to_screen` for surface nodes to 1e-6 px.

## Performance (EDDF, 1200 × 900, this machine, three runs)

| View | Static layer redraw (median) | Cached frame (median) | 40 small pan steps |
| --- | --- | --- | --- |
| 2 NM, whole airport | 115–130 ms | 4–5 ms | 0 redraws, frames 4–6 ms |
| 2 NM, stands | 115–135 ms | 4–7 ms | 0 redraws, frames 4–7 ms |
| 1 NM, densest apron | 190–265 ms | 7–14 ms | 0 redraws, frames 5–17 ms |

Geometry (painter paths and polylines) is built once per airport: 30–45 ms at EDDF, 5 ms at VVTS. The
static redraw covers the view plus half a view on every side, so panning inside that margin only shifts
the cached image; zooming, resizing, theme or display changes, or panning beyond the margin, redraw it.
While a zoom animates, the cached image is scaled; it is redrawn once when the zoom settles. A
simulation tick never redraws it (tested).

## Limitations

- Not shown in live Tower sessions until increment 3 (see above); the Approach scope still draws the
  schematic single runway (increment 4).
- No runway markings (threshold bars, centreline, touchdown zones), no stand orientation beyond the
  mapped lead-in, and a nominal taxiway width rather than mapped paved areas.
- Greedy label placement: at 1 NM some stand numbers at dense aprons are omitted; text is not curved
  along bending taxiways.
- A static redraw after a zoom step takes up to about 265 ms at EDDF at 1 NM (one frame, after the
  animation).
- The "highlight inferred elements" option exists as a display setting but is not yet on the Settings
  page; it will be exposed with increment 3, when the layer is live.
