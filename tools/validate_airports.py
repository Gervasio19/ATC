"""Re-validate every layout in data/airports/ and write the validation report.

    python tools/validate_airports.py                  # all layouts, report dated today
    python tools/validate_airports.py VVTS VVNB        # a subset
    python tools/validate_airports.py --write-back     # also refresh the validation block in each file

The report (Markdown + JSON) goes to docs/reports/<date>-airport-validation.*, diagnostic plots to
docs/reports/assets/airport-validation/. Validation never edits layout content, so layout_version is unchanged.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from atc.airportdata.build import BUILDER_VERSION  # noqa: E402
from atc.airportdata.references import load_reference  # noqa: E402
from atc.airportdata.schema import check_document, dump_document, layout_dir  # noqa: E402
from atc.airportdata.validate import (  # noqa: E402
    APPROXIMATION_TYPES, END_TOLERANCE_M, HEADING_TOLERANCE_DEG, LENGTH_TOLERANCE, MIN_OPERATIONAL_STANDS,
    VALIDATOR_VERSION, validate,
)

STATUS_TEXT = {
    "verified": "Verified",
    "incomplete": "Incomplete",
    "approximate": "Approximate",
    "critical_failure": "Critical failure",
}
APPROX_TEXT = {
    "inferred_junction": "junctions inferred where taxiways cross without a shared node",
    "inferred_runway_crossing": "runway crossings inferred where a taxiway crosses a runway without a shared node",
    "inferred_runway_intersection": "runway intersections inferred without a shared node",
    "dangling_end_joined": "taxiway ends joined across a gap of 5 m or less",
    "runway_link_inferred": "taxiway ends at a runway edge linked to the centreline",
    "hold_snapped": "mapped holding points snapped onto a taxiway",
    "hold_synthesised": "runway holding points synthesised where none is mapped",
    "stand_link_inferred": "stands linked to the nearest taxilane/taxiway (no mapped lead-in)",
    "stand_apron_link": "stands linked across their apron",
    "runway_centreline_from_area": "runway centrelines derived from an area outline",
    "runway_segment_merged": "undesignated runway pieces merged into the runway they continue",
}


def _md_escape(text: str) -> str:
    return str(text).replace("|", "\\|")


def airport_section(document: dict, validation: dict, image: str, detail_images: dict | None = None) -> list[str]:
    inventory = validation["inventory"]
    lines = [f"### {document['icao']} — {document['name']}", "",
             f"**Status: {STATUS_TEXT[validation['status']]}** · Tower play "
             f"{'allowed' if validation['tower_playable'] else '**disabled**'} · layout `{document['layout_version']}` · "
             f"OSM data {document['provenance']['osm_base']} · selection `{document['provenance']['selection']}`", ""]
    lines.append(f"![{document['icao']} layout]({image})")
    lines.append("")
    for title, key in (("Critical", "critical"), ("Warnings", "warnings"), ("Missing details", "missing")):
        items = validation[key]
        lines.append(f"**{title} ({len(items)})**" + (":" if items else ": none"))
        for index, item in enumerate(items):
            lines.append(f"- `{item['code']}` {_md_escape(item['message'])}")
            if key == "critical" and detail_images and index in detail_images:
                lines.append(f"  <br>![{document['icao']} critical {index + 1}]({detail_images[index]})")
        lines.append("")
    counts = {k: v for k, v in validation["approximation_counts"].items() if v}
    lines.append(f"**Approximations ({validation['approximation_total']})**" + (":" if counts else ": none"))
    lines += [f"- {value} {APPROX_TEXT[key]}" for key, value in counts.items()]
    lines.append("")
    stands, holds = inventory["stands"], inventory["holding_points"]
    lines += ["**Inventory**", "",
              f"- Runways in OSM: {', '.join(inventory['runways'])}; operational (match the reference): "
              f"{', '.join(inventory['operational_runways']) or 'none'}",
              f"- Runway intersections: {', '.join(' × '.join(pair) for pair in inventory['runway_intersections']) or 'none'}; "
              f"taxiway–runway crossing points: {inventory['runway_crossings']}",
              f"- Taxi network: {inventory['taxi_edges']} edges, {inventory['taxi_length_m'] / 1000:.1f} km",
              "- Runway access branches: " + ", ".join(f"{count} {status.replace('_', ' ')}" for status, count in
                                                      sorted(inventory.get('runway_access_branches', {}).items())),
              f"- Holding points: {holds['mapped']} mapped, {holds['snapped']} snapped, {holds['synthesised']} synthesised",
              f"- Stands: {stands['operational']} operational of {stands['total']} "
              f"({stands['mapped_lead_in']} mapped lead-in, {stands['inferred_link']} inferred link, "
              f"{stands['apron_link']} apron link, {stands['unconnected']} unconnected); gates {inventory['gates']}, "
              f"terminals {inventory['terminals']}, aprons {inventory['aprons']}", ""]
    caps = inventory["runway_end_capabilities"]
    if caps:
        lines += ["| Runway end | Departures | Arrivals | Entries near threshold | Exits | Nearest entry from threshold | Runways crossed from stands |",
                  "| --- | --- | --- | --- | --- | --- | --- |"]
        for end, cap in sorted(caps.items()):
            lines.append(f"| {end} | {'yes' if cap['departure'] else 'NO'} | {'yes' if cap['arrival'] else 'NO'} | "
                         f"{cap['entries']} | {cap['exits']} | "
                         f"{'' if cap['full_length_entry_m'] is None else str(cap['full_length_entry_m']) + ' m'} | "
                         f"{', '.join(cap['runways_crossed_to_entry']) or '—'} |")
        lines.append("")
    if validation["runway_comparisons"]:
        lines += ["| Runway | Check | Layout | Reference | Δ | Tolerance | Result | Reference source |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for item in validation["runway_comparisons"]:
            source = item["reference_source"]
            fmt = (lambda v: "withheld" if v is None else f"{v[0]:.5f}, {v[1]:.5f}") if isinstance(item["value"], list)                 else (lambda v: "withheld" if v is None else f"{v}")
            lines.append(f"| {item['runway']} | {item['check']} | {fmt(item['value'])} | {fmt(item['reference'])} | "
                         f"{item['delta']} {item['unit']} | {item['tolerance']:g} {item['unit']} | "
                         f"{'pass' if item['pass'] else '**FAIL**'} | {source['tier']}: {_md_escape(source['name'])} |")
        lines.append("")
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("icao", nargs="*")
    parser.add_argument("--write-back", action="store_true")
    parser.add_argument("--no-plots", action="store_true")
    parser.add_argument("--date", default=date.today().isoformat())
    args = parser.parse_args()
    paths = sorted(layout_dir().glob("*.json")) if not args.icao else [layout_dir() / f"{c.upper()}.json" for c in args.icao]
    hubs = [hub["icao"] for hub in json.loads((ROOT / "data" / "hubs.json").read_text(encoding="utf-8"))["hubs"]]
    reports = ROOT / "docs" / "reports"
    images = reports / "assets" / "airport-validation"
    if not args.no_plots:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtGui import QGuiApplication
        from plot_airport_layout import render
        QGuiApplication.instance() or QGuiApplication([])
    if not args.no_plots and not args.icao:
        for stale in images.glob("*-critical-*.png"):
            stale.unlink()                   # plots of findings that no longer exist
    results, sections = [], []
    for path in paths:
        document = json.loads(path.read_text(encoding="utf-8"))
        structural = [p for p in check_document(document)]
        validation = validate(document, load_reference(document["icao"]))
        for problem in structural:
            validation["critical"].append({"code": "malformed_document", "message": problem})
        if structural:
            validation["status"], validation["tower_playable"] = "critical_failure", False
        if args.write_back and not structural:
            document["validation"] = validation
            path.write_text(dump_document(document), encoding="utf-8")
        image = f"assets/airport-validation/{document['icao']}.png"
        details = {}
        nodes = {node["id"]: node for node in document["nodes"]}
        for index, item in enumerate(validation["critical"]):
            if item.get("node") in nodes:
                details[index] = f"assets/airport-validation/{document['icao']}-critical-{index + 1}.png"
        if not args.no_plots:
            render(document, images / f"{document['icao']}.png", 1400,
                   title=f"{document['icao']}  {STATUS_TEXT[validation['status']]}  {document['layout_version']}")
            for index, name in details.items():
                node = nodes[validation["critical"][index]["node"]]
                render(document, images / Path(name).name, 900, focus=(node["lat"], node["lon"], 300.0),
                       title=f"{document['icao']} critical {index + 1}: {validation['critical'][index]['code']}")
        results.append((document, validation))
        sections += airport_section(document, validation, image, details)
        print(f"{document['icao']}: {validation['status']}")
    missing_hubs = [code for code in hubs if code not in {doc["icao"] for doc, _ in results}]
    summary = ["| Airport | Status | Tower | Runways OSM / reference | Critical | Warnings | Missing | Approximations | Stands operational / mapped | Holds mapped / snapped / synthesised | Reference |",
               "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for document, validation in results:
        inv = validation["inventory"]
        holds, stands = inv["holding_points"], inv["stands"]
        tiers = sorted({source["tier"] for source in validation["reference_sources"]})
        summary.append(f"| {document['icao']} | {STATUS_TEXT[validation['status']]} | "
                       f"{'yes' if validation['tower_playable'] else '**no**'} | {len(inv['runways'])} / "
                       f"{len(load_reference(document['icao'])['runways'])} | {len(validation['critical'])} | "
                       f"{len(validation['warnings'])} | {len(validation['missing'])} | {validation['approximation_total']} | "
                       f"{stands['operational']} / {stands['total']} | {holds['mapped']} / {holds['snapped']} / {holds['synthesised']} | "
                       f"{', '.join(tiers)} |")
    for code in missing_hubs:
        summary.append(f"| {code} | Not imported | **no** | — | — | — | — | — | — | — | — |")
    counts = {status: sum(1 for _, v in results if v["status"] == status) for status in STATUS_TEXT}
    text = [f"# Airport surface layout validation — {args.date}", "",
            f"Builder {BUILDER_VERSION}, validator {VALIDATOR_VERSION}. Source: OpenStreetMap (ODbL 1.0, "
            f"© OpenStreetMap contributors) via the Overpass API. Generated by `tools/validate_airports.py`; "
            f"layouts by `tools/import_osm_airport.py`. Method and rules: `docs/AIRPORT_DATA.md`.", "",
            f"**{len(results)} airports:** " + ", ".join(f"{counts[s]} {STATUS_TEXT[s].lower()}" for s in STATUS_TEXT)
            + (f"; not imported: {', '.join(missing_hubs)}" if missing_hubs else "") + ".", "",
            "Status definitions: **critical failure**: operational geometry or topology could not be validated, so "
            "Tower play is disabled. **Approximate**: passes every critical check, but contains inferred operational "
            "elements (listed per airport). **Incomplete**: no inferred operational elements, but has warnings or "
            "missing descriptive details. **Verified**: none of the above, and runway geometry was checked against an "
            "official publication.", "",
            f"Tolerances: runway end position {END_TOLERANCE_M:g} m (+ displaced threshold where published), true heading "
            f"{HEADING_TOLERANCE_DEG:g}°, length {LENGTH_TOLERANCE:.0%}; at least {MIN_OPERATIONAL_STANDS} operational stands.", "",
            "## Summary", "", *summary, "",
            "Plot legend: runways white; taxiways grey, inferred segments orange; stand links blue (dashed = inferred); "
            "holding points green = mapped, yellow = snapped, magenta = synthesised; red crosses = stands not connected; "
            "orange/red rings = runway accesses without protection.", "",
            "## Airports", "", *sections]
    reports.mkdir(parents=True, exist_ok=True)
    (reports / f"{args.date}-airport-validation.md").write_text("\n".join(text) + "\n", encoding="utf-8")
    payload = {"date": args.date, "builder_version": BUILDER_VERSION, "validator_version": VALIDATOR_VERSION,
               "airports": {doc["icao"]: {"layout_version": doc["layout_version"], "osm_base": doc["provenance"]["osm_base"],
                                          **{k: v for k, v in val.items() if k != "runway_comparisons"},
                                          "runway_comparisons": val["runway_comparisons"]}
                            for doc, val in results},
               "not_imported": missing_hubs,
               "approximation_types": list(APPROXIMATION_TYPES)}
    (reports / f"{args.date}-airport-validation.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                                                    encoding="utf-8")
    print(f"report: {reports / (args.date + '-airport-validation.md')}")


if __name__ == "__main__":
    main()
