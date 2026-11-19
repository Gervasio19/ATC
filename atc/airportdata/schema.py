"""Layout document format, versioning and loading (data/airports/<ICAO>.json).

* `schema_version` is the document format. Loaders refuse versions they do not know.
* `layout_version` identifies the operational content: "<ICAO>-<OSM data date>-<12 hex of sha256>" over the
  canonical JSON of everything except provenance and validation. A save game records it; if the layout
  file later changes, the save is refused for Tower instead of placing aircraft on different taxiways.
* `validation` is written by atc.airportdata.validate and decides whether Tower play is allowed.

Licensing: these files are a derivative database of OpenStreetMap (ODbL 1.0). Each document carries
its licence block; see data/airports/README.md and docs/DATA_SOURCES.md for the obligations.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from atc.config import data_root

SCHEMA_VERSION = 1
CONTENT_KEYS = ("runways", "nodes", "edges", "runway_access", "holding_points", "runway_protection",
                "stands", "gates", "aprons", "terminals", "inferred")
LICENCE = {
    "data_licence": "ODbL-1.0",
    "data_licence_url": "https://opendatacommons.org/licenses/odbl/1-0/",
    "attribution": "© OpenStreetMap contributors",
    "attribution_url": "https://www.openstreetmap.org/copyright",
    "notice": ("Derived from OpenStreetMap data. This layout file is a Derivative Database under the Open "
               "Database License 1.0 and is made available under the same licence."),
}


def layout_dir() -> Path:
    return data_root() / "airports"


def layout_path(icao: str) -> Path:
    return layout_dir() / f"{icao.upper()}.json"


def content_hash(document: dict) -> str:
    content = {key: document.get(key) for key in CONTENT_KEYS}
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def layout_version(document: dict) -> str:
    base = document.get("provenance", {}).get("osm_base", "")[:10].replace("-", "") or "unknown"
    return f"{document['icao']}-{base}-{content_hash(document)[:12]}"


def check_document(document: dict) -> list[str]:
    """Structural and referential problems; an empty list means the document is well formed."""
    problems = []
    if document.get("schema_version") != SCHEMA_VERSION:
        return [f"unsupported schema_version {document.get('schema_version')!r} (expected {SCHEMA_VERSION})"]
    for key in ("icao", "layout_version", "reference_point", "provenance", "licence", "validation", *CONTENT_KEYS):
        if key not in document:
            problems.append(f"missing key {key}")
    if problems:
        return problems
    if document["layout_version"] != layout_version(document):
        problems.append("layout_version does not match the content (file edited without re-versioning)")
    nodes = {node["id"] for node in document["nodes"]}
    if len(nodes) != len(document["nodes"]):
        problems.append("duplicate node ids")
    edges = {edge["id"] for edge in document["edges"]}
    for edge in document["edges"]:
        if edge["a"] not in nodes or edge["b"] not in nodes:
            problems.append(f"edge {edge['id']} references a missing node")
        if edge["kind"] not in ("runway", "taxiway", "taxilane", "stand"):
            problems.append(f"edge {edge['id']} has unknown kind {edge['kind']}")
        if len(edge["geometry"]) < 2:
            problems.append(f"edge {edge['id']} has no geometry")
    runway_ids = {runway["id"] for runway in document["runways"]}
    for runway in document["runways"]:
        if len(runway["designators"]) != 2 or set(runway["ends"]) != set(runway["designators"]):
            problems.append(f"runway {runway['id']} ends do not match its designators")
    taxi_at = {}
    for edge in document["edges"]:
        if edge["kind"] in ("taxiway", "taxilane"):
            taxi_at.setdefault(edge["a"], set()).add(edge["id"])
            taxi_at.setdefault(edge["b"], set()).add(edge["id"])
    for access in document["runway_access"]:
        if access["node"] not in nodes or access["runway"] not in runway_ids:
            problems.append(f"runway access {access['node']} has a bad reference")
        listed = set()
        for branches in access["sides"].values():
            for branch in branches:
                if not branch["edge"]:
                    problems.append(f"runway access {access['node']} lists a branch without its edge")
                elif branch["edge"] not in edges:
                    problems.append(f"runway access {access['node']} references missing edge {branch['edge']}")
                listed.add(branch["edge"])
        # Every taxiway at a runway access needs its side, or crossings there cannot be judged.
        if taxi_at.get(access["node"], set()) - listed:
            problems.append(f"runway access {access['node']} does not give the side of every taxiway there")
    for hold in document["holding_points"]:
        if hold["node"] not in nodes:
            problems.append(f"holding point {hold['id']} references a missing node")
    stand_ids = set()
    for stand in document["stands"]:
        if stand["id"] in stand_ids:
            problems.append(f"duplicate stand id {stand['id']}")
        stand_ids.add(stand["id"])
        if stand["node"] is not None and stand["node"] not in nodes:
            problems.append(f"stand {stand['id']} references a missing node")
    return problems


def dump_document(document: dict) -> str:
    """Serialise with one top-level key per line and one list item per line.

    About half the size of indented JSON, still readable, and a re-import changes only the lines of
    the elements that actually changed, so reviews of data updates stay meaningful.
    """
    def compact(value) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    lines = ["{"]
    keys = list(document)
    for index, key in enumerate(keys):
        value = document[key]
        tail = "," if index < len(keys) - 1 else ""
        if isinstance(value, list) and value:
            lines.append(f"{compact(key)}:[")
            lines += [f"{compact(item)}{',' if i < len(value) - 1 else ''}" for i, item in enumerate(value)]
            lines.append(f"]{tail}")
        else:
            lines.append(f"{compact(key)}:{compact(value)}{tail}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def load_layout(icao: str) -> dict | None:
    """The shipped layout for an airport, or None. Raises ValueError for a malformed document."""
    path = layout_path(icao)
    if not path.exists():
        return None
    document = json.loads(path.read_text(encoding="utf-8"))
    problems = check_document(document)
    if problems:
        raise ValueError(f"{path.name}: " + "; ".join(problems[:5]))
    return document
