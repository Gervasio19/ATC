"""Fetch raw OpenStreetMap aerodrome data from the Overpass API (developer tool; never used at runtime).

The game ships derived layout files only. Raw responses are cached under build/osm_cache (ignored by
Git) together with the exact query, endpoint and Overpass data timestamp, so a layout can always be
traced back to the OSM data state it was built from.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
USER_AGENT = "atc-simulator-airport-importer/1 (offline game data build)"

# Aeroway features that matter for surface operations. Descriptive features (terminals, aprons, gates)
# are fetched as well so completeness can be assessed, but they never decide operational validity.
AEROWAY_WAYS = "runway|taxiway|taxilane|apron|terminal|parking_position|holding_position|stopway"
AEROWAY_NODES = "parking_position|holding_position|gate"


def aerodrome_query(icao: str, bbox: tuple[float, float, float, float] | None = None, as_of: str = "") -> str:
    """Overpass QL selecting the aerodrome with this ICAO tag and the aeroway features inside it.

    `bbox` (south, west, north, east) is used instead of the aerodrome area when OSM has no aerodrome
    feature tagged with the ICAO code; the result records which selection was used. `as_of` (an ISO
    timestamp, normally a layout's recorded `osm_base`) asks Overpass for the OSM data as it was then,
    so a published layout can be rebuilt from the same data state.
    """
    icao = icao.upper()
    if bbox is None:
        scope = (f'(way["aeroway"="aerodrome"]["icao"="{icao}"];relation["aeroway"="aerodrome"]["icao"="{icao}"];)->.ad;'
                 ".ad map_to_area->.a;")
        where = "(area.a)"
        head = ".ad;"
    else:
        scope = ""
        where = "({:.6f},{:.6f},{:.6f},{:.6f})".format(*bbox)
        head = ""
    date = f'[date:"{as_of}"]' if as_of else ""
    return (f"[out:json][timeout:180]{date};" + scope + "("
            f'way{where}["aeroway"~"^({AEROWAY_WAYS})$"];'
            f'node{where}["aeroway"~"^({AEROWAY_NODES})$"];'
            f'relation{where}["aeroway"~"^(apron|terminal|runway)$"];'
            ")->.f;(" + head + ".f;);out body;>;out skel qt;")


def _post(endpoint: str, query: str, timeout: int) -> dict:
    request = urllib.request.Request(endpoint, data=urllib.parse.urlencode({"data": query}).encode(),
                                     headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def fetch(icao: str, cache_dir: Path, *, bbox=None, refresh: bool = False, retries: int = 4,
          timeout: int = 240, log=print, as_of: str = "") -> dict:
    """Return the cached or freshly fetched raw response wrapped with fetch provenance."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{icao.upper()}.json"
    if path.exists() and not refresh:
        return json.loads(path.read_text(encoding="utf-8"))
    query = aerodrome_query(icao, bbox, as_of)
    last_error = None
    for attempt in range(retries):
        endpoint = ENDPOINTS[attempt % len(ENDPOINTS)]
        try:
            log(f"{icao}: querying {endpoint} (attempt {attempt + 1})")
            data = _post(endpoint, query, timeout)
            break
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as error:
            last_error = error
            log(f"{icao}: {endpoint} failed: {error}")
            time.sleep(10 * (attempt + 1))
    else:
        raise RuntimeError(f"Overpass fetch failed for {icao}: {last_error}")
    wrapped = {
        "icao": icao.upper(),
        "fetched_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "endpoint": endpoint,
        "query": query,
        "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
        "selection": "aerodrome_area" if bbox is None else "bbox",
        # A replay returns the state at `as_of`; Overpass still reports its current base, so record as_of.
        "osm_base": as_of or (data.get("osm3s") or {}).get("timestamp_osm_base", ""),
        "replayed_from": as_of,
        "generator": data.get("generator", ""),
        "elements": data.get("elements", []),
    }
    path.write_text(json.dumps(wrapped), encoding="utf-8")
    return wrapped
