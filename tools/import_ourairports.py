"""Import OurAirports airport and runway CSVs into the game's read-only SQLite database.

Usage: python tools/import_ourairports.py airports.csv runways.csv data/aviation.sqlite3
The source files are public domain; see docs/DATA_SOURCES.md for limits and provenance.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

SOURCE = "https://ourairports.com/data/"


def rows(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def import_database(airports_csv: Path, runways_csv: Path, output: Path) -> dict:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    connection = sqlite3.connect(output)
    try:
        connection.executescript("""
            PRAGMA journal_mode=DELETE;
            PRAGMA synchronous=FULL;
            CREATE TABLE airport (
              id INTEGER PRIMARY KEY, ident TEXT NOT NULL UNIQUE, icao TEXT, iata TEXT,
              name TEXT NOT NULL, type TEXT NOT NULL, iso_country TEXT, iso_region TEXT,
              latitude REAL NOT NULL, longitude REAL NOT NULL, elevation_ft INTEGER,
              municipality TEXT
            );
            CREATE INDEX airport_icao_idx ON airport(icao);
            CREATE INDEX airport_iata_idx ON airport(iata);
            CREATE INDEX airport_country_idx ON airport(iso_country);
            CREATE TABLE runway (
              id INTEGER PRIMARY KEY, airport_ident TEXT NOT NULL, airport_ref INTEGER,
              length_ft INTEGER, width_ft INTEGER, surface TEXT, lighted INTEGER NOT NULL,
              closed INTEGER NOT NULL, le_ident TEXT, he_ident TEXT,
              le_latitude REAL, le_longitude REAL, he_latitude REAL, he_longitude REAL
            );
            CREATE INDEX runway_airport_idx ON runway(airport_ident);
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        airport_count = 0
        for r in rows(airports_csv):
            try:
                lat, lon = float(r["latitude_deg"]), float(r["longitude_deg"])
            except (ValueError, KeyError):
                continue
            ident = (r.get("ident") or "").strip().upper()
            name = (r.get("name") or "").strip()
            if not ident or not name or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            def integer(key):
                try:
                    return int(float(r[key])) if r.get(key) else None
                except ValueError:
                    return None
            connection.execute("INSERT OR IGNORE INTO airport VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                integer("id"), ident, r.get("gps_code") or None, r.get("iata_code") or None,
                name, r.get("type") or "unknown", r.get("iso_country") or None,
                r.get("iso_region") or None, lat, lon, integer("elevation_ft"),
                r.get("municipality") or None))
            airport_count += connection.execute("SELECT changes()").fetchone()[0]
        runway_count = 0
        for r in rows(runways_csv):
            try:
                airport_ref = int(r["airport_ref"])
                runway_id = int(r["id"])
            except (ValueError, KeyError):
                continue
            def number(key):
                try:
                    return float(r[key]) if r.get(key) else None
                except ValueError:
                    return None
            def flag(key):
                return int((r.get(key) or "").strip().lower() in ("1", "true", "yes"))
            airport = connection.execute("SELECT ident FROM airport WHERE id=?", (airport_ref,)).fetchone()
            if not airport:
                continue
            connection.execute("INSERT OR IGNORE INTO runway VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                runway_id, airport[0], airport_ref, number("length_ft"), number("width_ft"),
                r.get("surface") or None, flag("lighted"), flag("closed"),
                r.get("le_ident") or None, r.get("he_ident") or None,
                number("le_latitude_deg"), number("le_longitude_deg"),
                number("he_latitude_deg"), number("he_longitude_deg")))
            runway_count += connection.execute("SELECT changes()").fetchone()[0]
        def digest(path):
            hasher = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
            return hasher.hexdigest()
        metadata = {
            "source": SOURCE, "license": "Public domain (OurAirports)",
            "retrieved_date": date.today().isoformat(),
            "quality": "community-contributed; not guaranteed accurate or fit for operational use",
            "airports_csv_sha256": digest(airports_csv), "runways_csv_sha256": digest(runways_csv),
            "airport_count": str(airport_count), "runway_count": str(runway_count),
        }
        connection.executemany("INSERT INTO metadata VALUES (?,?)", metadata.items())
        connection.commit()
        connection.execute("VACUUM")
        return {"airports": airport_count, "runways": runway_count, **metadata}
    finally:
        connection.close()


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    print(json.dumps(import_database(*(Path(value) for value in sys.argv[1:])), indent=2))
