"""Import airport surface layouts from OpenStreetMap, validate them and write data/airports/<ICAO>.json.

    python tools/import_osm_airport.py VVTS EGLL          # any ICAO codes
    python tools/import_osm_airport.py --hubs             # every playable hub in data/hubs.json
    python tools/import_osm_airport.py VVTS --refresh     # re-download instead of using the cache
    python tools/import_osm_airport.py VVTS --replay      # re-download the OSM state recorded in the shipped file

Raw Overpass responses are cached in build/osm_cache/ (not committed). The output document records
the OSM data timestamp, query and its hash, the builder/validator versions, every inferred element
and the validation result. Re-run tools/validate_airports.py afterwards to regenerate the report.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atc.airportdata import overpass  # noqa: E402
from atc.airportdata.build import BUILDER_VERSION, LayoutBuilder  # noqa: E402
from atc.airportdata.references import load_reference  # noqa: E402
from atc.airportdata.schema import LICENCE, SCHEMA_VERSION, dump_document, layout_dir, layout_version  # noqa: E402
from atc.airportdata.validate import validate  # noqa: E402

CACHE = ROOT / "build" / "osm_cache"


def build_document(icao: str, raw: dict, reference: dict) -> dict:
    airport = reference["airport"]
    content = LayoutBuilder(raw, airport, reference["runways"]).build()
    aeroways = Counter(element.get("tags", {}).get("aeroway") for element in raw["elements"]
                       if element.get("tags", {}).get("aeroway"))
    document = {
        "schema_version": SCHEMA_VERSION,
        "layout_version": "",
        "icao": icao.upper(),
        "name": airport["name"],
        "reference_point": {"lat": airport["latitude"], "lon": airport["longitude"],
                            "source": "OurAirports aerodrome reference point (secondary)"},
        "licence": LICENCE,
        "provenance": {
            "source": "OpenStreetMap via the Overpass API",
            "endpoint": raw["endpoint"], "fetched_at": raw["fetched_at"], "osm_base": raw["osm_base"],
            "selection": raw["selection"], "query": raw["query"], "query_sha256": raw["query_sha256"],
            "element_count": len(raw["elements"]), "aeroway_feature_counts": dict(sorted(aeroways.items())),
            "builder_version": BUILDER_VERSION, "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "tool": "tools/import_osm_airport.py",
            "osm_ids": "every node, edge, stand, holding point and polygon carries the OSM element it came from "
                       "(n=node, w=way, r=relation); inferred items carry the OSM ways they were inferred from",
        },
        **content,
    }
    document["validation"] = validate(document, reference)
    document["layout_version"] = layout_version(document)
    return document


def import_airport(icao: str, *, refresh: bool = False, out: Path | None = None, replay: bool = False,
                   cache: Path = CACHE) -> dict:
    reference = load_reference(icao)
    if reference["airport"] is None:
        raise SystemExit(f"{icao}: not in the bundled airport database.")
    as_of = ""
    if replay:
        shipped = layout_dir() / f"{icao.upper()}.json"
        if not shipped.exists():
            raise SystemExit(f"{icao}: --replay needs an existing layout to take the OSM data state from.")
        as_of = json.loads(shipped.read_text(encoding="utf-8"))["provenance"]["osm_base"]
        print(f"{icao}: replaying OSM state {as_of}")
        refresh = True
    raw = overpass.fetch(icao, cache, refresh=refresh, as_of=as_of)
    if not any(element.get("tags", {}).get("aeroway") == "aerodrome" for element in raw["elements"]):
        airport = reference["airport"]
        d = 0.05
        print(f"{icao}: no OSM aerodrome tagged icao={icao}; selecting by bounding box around the reference point")
        raw = overpass.fetch(icao, cache, refresh=True, as_of=as_of,
                             bbox=(airport["latitude"] - d, airport["longitude"] - d * 1.3,
                                   airport["latitude"] + d, airport["longitude"] + d * 1.3))
    document = build_document(icao, raw, reference)
    out = out or layout_dir()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{icao.upper()}.json"
    path.write_text(dump_document(document), encoding="utf-8")
    validation = document["validation"]
    print(f"{icao}: {validation['status']} | critical {len(validation['critical'])}, warnings "
          f"{len(validation['warnings'])}, missing {len(validation['missing'])}, approximations "
          f"{validation['approximation_total']} | {document['layout_version']} -> "
          f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
    return document


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("icao", nargs="*")
    parser.add_argument("--hubs", action="store_true", help="import every hub listed in data/hubs.json")
    parser.add_argument("--refresh", action="store_true", help="download again instead of using the cache")
    parser.add_argument("--replay", action="store_true",
                        help="download the OSM data state recorded in the shipped layout (reproduce it)")
    parser.add_argument("--out", help="write layouts here instead of data/airports (e.g. to compare a replay)")
    args = parser.parse_args()
    codes = [code.upper() for code in args.icao]
    if args.hubs:
        codes += [hub["icao"] for hub in json.loads((ROOT / "data" / "hubs.json").read_text(encoding="utf-8"))["hubs"]]
    if not codes:
        parser.error("give ICAO codes or --hubs")
    failures = []
    for code in dict.fromkeys(codes):
        try:
            import_airport(code, refresh=args.refresh, replay=args.replay,
                           out=Path(args.out) if args.out else None,
                           cache=Path(args.out) / "osm_cache" if args.out else CACHE)
        except Exception as error:          # keep going; report every airport that could not be imported
            failures.append((code, error))
            print(f"{code}: IMPORT FAILED: {error}")
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
