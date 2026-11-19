"""Reference runway data used to validate imported layouts.

Preference order, recorded on every comparison:
1. `official`: values transcribed from an official publication (State AIP AD 2.12/2.13, aerodrome
   chart, FAA NASR) into data/airport_references/<ICAO>.json, with the publication, its effective
   date (AIRAC) and the URL.
2. `secondary`: the bundled OurAirports snapshot (community data, public domain). Used only when no
   official reference file exists for that airport or that runway.

A reference file may cover only some runways; the others fall back to the secondary source.
"""
from __future__ import annotations

import json
from pathlib import Path

from atc.aviation_data import AirportDatabase
from atc.config import data_root

FT = 0.3048


def reference_dir() -> Path:
    return data_root() / "airport_references"


def _ourairports(icao: str, database: AirportDatabase) -> tuple[dict | None, list[dict]]:
    record = database.lookup(icao)
    if record is None:
        return None, []
    meta = database.metadata()
    source = {"tier": "secondary", "name": "OurAirports",
              "detail": f"bundled snapshot retrieved {meta.get('retrieved_date', '?')} ({meta.get('license', '')})",
              "url": meta.get("source", "")}
    runways = []
    for row in record["runways"]:
        if not row.get("le_ident") or not row.get("he_ident"):
            continue
        ends = {}
        if None not in (row.get("le_latitude"), row.get("le_longitude"), row.get("he_latitude"), row.get("he_longitude")):
            ends = {row["le_ident"]: (row["le_latitude"], row["le_longitude"]),
                    row["he_ident"]: (row["he_latitude"], row["he_longitude"])}
        runways.append({"designators": [row["le_ident"], row["he_ident"]], "ends": ends,
                        "length_m": row["length_ft"] * FT if row.get("length_ft") else None,
                        "width_m": row["width_ft"] * FT if row.get("width_ft") else None,
                        "source": source})
    return record, runways


def load_reference(icao: str, database: AirportDatabase | None = None) -> dict:
    """{'airport': OurAirports record, 'runways': [...], 'sources': [...]} for one ICAO code."""
    database = database or AirportDatabase()
    record, runways = _ourairports(icao, database)
    sources = [runways[0]["source"]] if runways else []
    path = reference_dir() / f"{icao.upper()}.json"
    if path.exists():
        official = json.loads(path.read_text(encoding="utf-8"))
        source = {"tier": "official", "name": official["publication"]["title"],
                  "detail": f"{official['publication'].get('effective', '')}; transcribed {official['publication'].get('transcribed', '')}",
                  "url": official["publication"].get("url", "")}
        sources.insert(0, source)
        by_key = {tuple(sorted(runway["designators"])): runway for runway in runways}
        for entry in official["runways"]:
            key = tuple(sorted(entry["designators"]))
            by_key[key] = {"designators": entry["designators"],
                           "ends": {k: tuple(v) for k, v in entry.get("thresholds", {}).items()},
                           "length_m": entry.get("length_m"), "width_m": entry.get("width_m"), "source": source,
                           "displaced_m": entry.get("displaced_threshold_m", {})}
        runways = list(by_key.values())
    return {"airport": record, "runways": runways, "sources": sources}
