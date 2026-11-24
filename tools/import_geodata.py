"""Build the bundled radar geography and FIR boundary files from pinned upstream sources.

    python tools/import_geodata.py SOURCE_DIR [--download]

SOURCE_DIR holds (or, with --download, receives) the upstream files listed in SOURCES. Outputs:

* data/geo/basemap.json.gz: Natural Earth v5.1.2 (public domain). Global 1:50m land, lakes and
  country boundary lines, plus 1:10m land and boundary lines clipped to a box around each playable hub.
* data/airspace/fir_boundaries.json.gz: VAT-Spy data project (CC BY-SA 4.0). Only the boundary records
  named by data/airspace/fir_registry.json, the adjacency computed between them and validation results.

Nothing is invented: a registry FIR whose record is missing or ambiguous gets no boundary, and the reason
is written to the output's `rejected` list.
"""
from __future__ import annotations

import argparse
from datetime import date
import gzip
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import sys
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atc.airspace import interior_overlap_fraction, shared_boundary_nm, validate_polygons  # noqa: E402
from atc.basemap import clip_line, clip_ring  # noqa: E402

NE_COMMIT = "f1890d9f152c896d250a77557a5751a93d494776"          # tag v5.1.2
VATSPY_COMMIT = "aeeaa19a976c018d819d7ea12066711504e153b4"      # master on 2026-11-21
NE_URL = f"https://raw.githubusercontent.com/nvkelso/natural-earth-vector/{NE_COMMIT}/geojson/{{}}.geojson"
VATSPY_URL = f"https://raw.githubusercontent.com/vatsimnetwork/vatspy-data-project/{VATSPY_COMMIT}/{{}}"
SOURCES = {
    "ne_50m_land.geojson": NE_URL.format("ne_50m_land"),
    "ne_50m_lakes.geojson": NE_URL.format("ne_50m_lakes"),
    "ne_50m_admin_0_boundary_lines_land.geojson": NE_URL.format("ne_50m_admin_0_boundary_lines_land"),
    "ne_10m_land.geojson": NE_URL.format("ne_10m_land"),
    "ne_10m_admin_0_boundary_lines_land.geojson": NE_URL.format("ne_10m_admin_0_boundary_lines_land"),
    "Boundaries.geojson": VATSPY_URL.format("Boundaries.geojson"),
}
REGIONAL_HALF_NM = 420.0          # half-size of the detailed box around each hub
ADJACENT_MIN_NM = 5.0             # shared border needed for two FIRs to count as neighbours
TOLERANCE_NM = 2.0


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rnd(ring, digits):
    out = []
    for p in ring:
        q = [round(p[0], digits), round(p[1], digits)]
        if not out or out[-1] != q:
            out.append(q)
    return out


def polygons_of(geometry):
    if geometry["type"] == "Polygon":
        return [geometry["coordinates"]]
    if geometry["type"] == "MultiPolygon":
        return geometry["coordinates"]
    return []


def lines_of(geometry):
    if geometry["type"] == "LineString":
        return [geometry["coordinates"]]
    if geometry["type"] == "MultiLineString":
        return geometry["coordinates"]
    return []


def hub_box(latitude, longitude):
    dlat = REGIONAL_HALF_NM / 60.0
    dlon = min(179.0, REGIONAL_HALF_NM / 60.0 / max(0.15, math.cos(math.radians(latitude))))
    return longitude - dlon, latitude - dlat, longitude + dlon, latitude + dlat


# ---------------------------------------------------------------------- builders
def build_basemap(source: Path, hubs: list[dict], positions: dict) -> dict:
    def load(name):
        return json.loads((source / name).read_text(encoding="utf-8"))

    land = [[rnd(ring, 3) for ring in rings] for f in load("ne_50m_land.geojson")["features"]
            for rings in polygons_of(f["geometry"])]
    lakes = [[rnd(ring, 3) for ring in rings] for f in load("ne_50m_lakes.geojson")["features"]
             if (f["properties"].get("scalerank") or 0) <= 4 for rings in polygons_of(f["geometry"])]
    borders = [rnd(line, 3) for f in load("ne_50m_admin_0_boundary_lines_land.geojson")["features"]
               for line in lines_of(f["geometry"])]
    land10 = [rings for f in load("ne_10m_land.geojson")["features"] for rings in polygons_of(f["geometry"])]
    borders10 = [line for f in load("ne_10m_admin_0_boundary_lines_land.geojson")["features"]
                 for line in lines_of(f["geometry"])]
    regional = {}
    for hub in hubs:
        lat, lon = positions[hub["icao"]]
        box = hub_box(lat, lon)
        polys = []
        for rings in land10:
            xs = [p[0] for p in rings[0]]
            ys = [p[1] for p in rings[0]]
            if max(xs) < box[0] or min(xs) > box[2] or max(ys) < box[1] or min(ys) > box[3]:
                continue
            clipped = [clip_ring(ring, box) for ring in rings]
            if clipped[0] is None:
                continue
            polys.append([rnd(clipped[0], 4)] + [rnd(r, 4) for r in clipped[1:] if r is not None])
        lines = [rnd(piece, 4) for line in borders10 for piece in clip_line(line, box) if len(piece) >= 2]
        regional[hub["icao"]] = {"box": [round(v, 4) for v in box], "land": polys, "borders": lines}
    return {"land": land, "lakes": lakes, "borders": borders, "regional": regional}


def build_fir_boundaries(source: Path, registry: dict) -> dict:
    features = json.loads((source / "Boundaries.geojson").read_text(encoding="utf-8"))["features"]
    by_id: dict[str, list] = {}
    for feature in features:
        by_id.setdefault(feature["properties"]["id"], []).append(feature)
    boundaries, rejected, records = {}, [], {}
    for fir_id, row in sorted(registry["firs"].items()):
        ref = row.get("boundary")
        if ref is None:
            rejected.append({"fir": fir_id, "reason": row.get("boundary_note", "no boundary record named")})
            continue
        oceanic = "1" if row.get("oceanic") else "0"
        matches = [f for f in by_id.get(ref, []) if f["properties"].get("oceanic", "0") == oceanic]
        if len(matches) != 1:
            rejected.append({"fir": fir_id, "reason": f"{len(matches)} source records match {ref} (oceanic={oceanic})"})
            continue
        polygons = [[rnd(ring, 4) for ring in rings] for rings in polygons_of(matches[0]["geometry"])]
        for rings in polygons:
            for ring in rings:
                if ring[0] != ring[-1]:
                    ring.append(list(ring[0]))
        problems = validate_polygons(polygons)
        if problems:
            rejected.append({"fir": fir_id, "reason": "; ".join(problems[:3])})
            continue
        boundaries[ref] = polygons
        records[fir_id] = ref
    adjacency, overlaps = {}, []
    ids = sorted(records)
    for index, first in enumerate(ids):
        for second in ids[index + 1:]:
            a, b = boundaries[records[first]], boundaries[records[second]]
            shared = shared_boundary_nm(a, b, TOLERANCE_NM)
            if shared < ADJACENT_MIN_NM:
                continue
            adjacency.setdefault(first, []).append(second)
            adjacency.setdefault(second, []).append(first)
            overlap = max(interior_overlap_fraction(a, b, TOLERANCE_NM), interior_overlap_fraction(b, a, TOLERANCE_NM))
            overlaps.append({"pair": [first, second], "shared_nm": round(shared, 1), "vertex_overlap": round(overlap, 3)})
    return {"boundaries": boundaries, "adjacency": {k: sorted(v) for k, v in sorted(adjacency.items())},
            "validation": {"tolerance_nm": TOLERANCE_NM, "adjacent_min_nm": ADJACENT_MIN_NM, "pairs": overlaps},
            "rejected": rejected}


def write_gz(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    with open(path, "wb") as handle:
        # mtime=0 keeps the output byte-identical for identical input.
        with gzip.GzipFile(filename="", mode="wb", fileobj=handle, mtime=0, compresslevel=9) as gz:
            gz.write(raw)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path)
    parser.add_argument("--download", action="store_true", help="fetch the pinned upstream files into SOURCE")
    args = parser.parse_args()
    args.source.mkdir(parents=True, exist_ok=True)
    if args.download:
        for name, url in SOURCES.items():
            print("download", url)
            urllib.request.urlretrieve(url, args.source / name)
    missing = [name for name in SOURCES if not (args.source / name).exists()]
    if missing:
        print("missing source files:", ", ".join(missing))
        return 1
    hubs = json.loads((ROOT / "data" / "hubs.json").read_text(encoding="utf-8"))["hubs"]
    with sqlite3.connect(ROOT / "data" / "aviation.sqlite3") as db:
        positions = {hub["icao"]: db.execute("select latitude, longitude from airport where ident = ?",
                                             (hub["icao"],)).fetchone() for hub in hubs}
    registry = json.loads((ROOT / "data" / "airspace" / "fir_registry.json").read_text(encoding="utf-8"))
    today = date.today().isoformat()
    hashes = {name: sha256(args.source / name) for name in SOURCES}

    basemap = build_basemap(args.source, hubs, positions)
    basemap["provenance"] = {
        "source": "Natural Earth", "version": "5.1.2", "commit": NE_COMMIT, "licence": "Public domain",
        "url": "https://www.naturalearthdata.com/", "retrieved": today,
        "files": {name: {"url": SOURCES[name], "sha256": hashes[name]} for name in SOURCES if name.startswith("ne_")},
        "processing": (f"Coordinates rounded (1:50m to 3 decimals, 1:10m to 4); 1:50m lakes with scalerank <= 4; 1:10m "
                       f"layers clipped to a box of +/-{REGIONAL_HALF_NM:.0f} NM around each playable hub "
                       "(tools/import_geodata.py)."),
    }
    write_gz(ROOT / "data" / "geo" / "basemap.json.gz", basemap)

    firs = build_fir_boundaries(args.source, registry)
    firs["provenance"] = {
        "source": "VAT-Spy data project (VATSIM)", "commit": VATSPY_COMMIT,
        "url": "https://github.com/vatsimnetwork/vatspy-data-project", "licence": "CC BY-SA 4.0",
        "licence_url": "https://creativecommons.org/licenses/by-sa/4.0/", "retrieved": today,
        "files": {"Boundaries.geojson": {"url": SOURCES["Boundaries.geojson"], "sha256": hashes["Boundaries.geojson"]}},
        "status": ("Community-maintained boundaries for a flight-simulation network, updated per AIRAC by volunteers. "
                   "Approximate; not official AIP ENR 2.1 data. Not for operational use."),
        "processing": ("Only records named by data/airspace/fir_registry.json are kept; coordinates rounded to 4 "
                       "decimals; adjacency computed from shared borders (tools/import_geodata.py)."),
    }
    write_gz(ROOT / "data" / "airspace" / "fir_boundaries.json.gz", firs)
    print("FIR boundaries:", len(firs["boundaries"]), "rejected:", [r["fir"] for r in firs["rejected"]])
    print("adjacency:", json.dumps(firs["adjacency"]))
    worst = sorted(firs["validation"]["pairs"], key=lambda p: -p["vertex_overlap"])[:5]
    print("largest vertex overlaps:", worst)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
