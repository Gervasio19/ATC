"""Validate a layout document and classify it.

Findings are kept in three separate lists:

* critical  - operational geometry or topology that cannot be trusted. Any critical finding makes the
              layout `critical_failure` and Tower play is disabled for that airport.
* warnings  - operational limitations that do not invalidate the layout (a runway end without a
              full-length entry, unreachable stands, disconnected network pieces, extra runways).
* missing   - descriptive details that are absent (stand or holding-point names, gates, terminals,
              taxiway names, an official reference). They never affect operational validity.

Status, most severe first: critical_failure > approximate (any inferred operational element) >
incomplete (warnings or missing details) > verified. `verified` additionally requires that runway
geometry was checked against an official reference; a secondary reference alone records a missing
detail, so a layout checked only against OurAirports is at best `incomplete`.

Every runway comparison records the value, the reference value, the tolerance and the reference
source (tier, publication, date, URL).
"""
from __future__ import annotations

import heapq
from collections import Counter, defaultdict
from datetime import datetime, timezone

from atc.airportdata.geo import LocalPlane, angle_diff, bearing, dist
from atc.airportdata.schema import check_document

VALIDATOR_VERSION = "1.0.0"
END_TOLERANCE_M = 150.0
HEADING_TOLERANCE_DEG = 2.0
LENGTH_TOLERANCE = 0.05
MIN_OPERATIONAL_STANDS = 8
DEPARTURE_ENTRY_MAX_M = 400.0         # or 15 % of the runway length, whichever is larger
EXIT_MIN_FRACTION = 0.35
APPROXIMATION_TYPES = ("inferred_junction", "inferred_runway_crossing", "inferred_runway_intersection",
                       "dangling_end_joined", "runway_link_inferred", "hold_snapped", "hold_synthesised",
                       "stand_link_inferred", "stand_apron_link", "runway_centreline_from_area",
                       "runway_segment_merged")
TRAVERSABLE = ("taxiway", "taxilane", "stand")


def _finding(code: str, message: str, **extra) -> dict:
    return {"code": code, "message": message, **extra}


class Validator:
    def __init__(self, document: dict, reference: dict) -> None:
        self.doc = document
        self.reference = reference
        ref = document["reference_point"]
        self.plane = LocalPlane(ref["lat"], ref["lon"])
        self.critical: list[dict] = []
        self.warnings: list[dict] = []
        self.missing: list[dict] = []
        self.comparisons: list[dict] = []
        self.nodes = {node["id"]: node for node in document["nodes"]}
        self.xy = {nid: self.plane.to_xy(node["lat"], node["lon"]) for nid, node in self.nodes.items()}
        self.runway_nodes = {nid: set(node.get("runways", ())) for nid, node in self.nodes.items() if node.get("runways")}

    # ------------------------------------------------------------------ runway geometry
    def _record(self, comparison: dict) -> None:
        """Store a comparison. Values from official publications stay in their own data layer
        (data/airport_references); the ODbL layout file keeps only the outcome and the source."""
        if comparison["reference_source"].get("tier") == "official":
            comparison["reference"] = None
            comparison["reference_withheld"] = "official source; value kept in data/airport_references"
        self.comparisons.append(comparison)

    def check_runways(self) -> None:
        layout = {tuple(sorted(runway["designators"])): runway for runway in self.doc["runways"]}
        self.operational_runways = []
        self.matched_runways = []      # present in OSM and the reference, whatever their geometry result
        matched = set()
        for ref_runway in self.reference["runways"]:
            key = tuple(sorted(ref_runway["designators"]))
            source = ref_runway["source"]
            label = "/".join(ref_runway["designators"])
            runway = layout.get(key)
            if runway is None:
                self.critical.append(_finding("runway_missing", f"Runway {label} exists in the reference "
                                              f"({source['name']}) but not in the OSM layout.", runway=label,
                                              reference=source))
                continue
            matched.add(key)
            ok = True
            displaced = ref_runway.get("displaced_m", {})
            for designator in ref_runway["designators"]:
                if designator not in ref_runway["ends"]:
                    continue
                expected = self.plane.to_xy(*ref_runway["ends"][designator])
                end = runway["ends"][designator]
                actual = self.plane.to_xy(end["lat"], end["lon"])
                tolerance = END_TOLERANCE_M + float(displaced.get(designator, 0) or 0)
                delta = dist(expected, actual)
                self._record({"runway": runway["id"], "check": f"end {designator} position",
                                         "value": [end["lat"], end["lon"]], "reference": list(ref_runway["ends"][designator]),
                                         "delta": round(delta, 1), "unit": "m", "tolerance": tolerance,
                                         "pass": delta <= tolerance, "reference_source": source})
                ok &= delta <= tolerance
            if len(ref_runway["ends"]) == 2:
                low, high = ref_runway["designators"]
                ref_heading = bearing(self.plane.to_xy(*ref_runway["ends"][low]), self.plane.to_xy(*ref_runway["ends"][high]))
                delta = angle_diff(ref_heading, runway["ends"][low]["true_heading"])
                self._record({"runway": runway["id"], "check": f"true heading {low}",
                                         "value": runway["ends"][low]["true_heading"], "reference": round(ref_heading, 2),
                                         "delta": round(delta, 2), "unit": "deg", "tolerance": HEADING_TOLERANCE_DEG,
                                         "pass": delta <= HEADING_TOLERANCE_DEG, "reference_source": source})
                ok &= delta <= HEADING_TOLERANCE_DEG
            else:
                self.warnings.append(_finding("runway_reference_without_ends",
                                              f"Reference for {label} has no end coordinates; position and heading not checked.",
                                              runway=label, reference=source))
            inconsistent = False
            if ref_runway.get("length_m"):
                reference_length, note = ref_runway["length_m"], ""
                if len(ref_runway["ends"]) == 2:
                    low, high = ref_runway["designators"]
                    span = dist(self.plane.to_xy(*ref_runway["ends"][low]), self.plane.to_xy(*ref_runway["ends"][high]))
                    if abs(span - reference_length) / reference_length > LENGTH_TOLERANCE:
                        # The reference contradicts itself: accept agreement with either figure, say which,
                        # and leave the end-position checks above to decide independently.
                        inconsistent = True
                        stated = abs(runway["length_m"] - reference_length) / reference_length
                        spanned = abs(runway["length_m"] - span) / span
                        if spanned < stated:
                            reference_length = span
                        note = (f"reference states {ref_runway['length_m']:.0f} m but its own end coordinates are "
                                f"{span:.0f} m apart; layout compared with the "
                                f"{'coordinate distance' if spanned < stated else 'stated length'}, which it is closer to")
                        self.warnings.append(_finding("reference_inconsistent", f"Runway {label}: {note} "
                                                      f"({source['name']}).", runway=label, reference=source))
                delta = abs(runway["length_m"] - reference_length) / reference_length
                comparison = {"runway": runway["id"], "check": "length", "value": runway["length_m"],
                              "reference": round(reference_length, 1), "delta": round(delta * 100, 2),
                              "unit": "%", "tolerance": LENGTH_TOLERANCE * 100,
                              "pass": delta <= LENGTH_TOLERANCE, "reference_source": source}
                if note:
                    comparison["note"] = note
                self._record(comparison)
                ok &= delta <= LENGTH_TOLERANCE
            if not ok:
                failed = [c["check"] for c in self.comparisons if c["runway"] == runway["id"] and not c["pass"]]
                extra = (" The reference contradicts itself (stated length versus its own end coordinates), so this "
                         "cannot be settled without an official reference.") if inconsistent else ""
                self.critical.append(_finding("runway_geometry", f"Runway {runway['id']} does not match the reference "
                                              f"({source['name']}): {', '.join(failed)} out of tolerance.{extra}",
                                              runway=runway["id"], reference=source))
            else:
                self.operational_runways.append(runway["id"])
            self.matched_runways.append(runway["id"])
        for key, runway in layout.items():
            if key not in matched:
                self.warnings.append(_finding("runway_not_in_reference",
                                              f"Runway {runway['id']} is mapped in OSM but absent from the reference; "
                                              f"excluded from operations until confirmed.", runway=runway["id"]))

    # ------------------------------------------------------------------ connectivity
    def _adjacency(self):
        adjacency = defaultdict(list)
        for edge in self.doc["edges"]:
            if edge["kind"] in TRAVERSABLE:
                adjacency[edge["a"]].append((edge["b"], edge["length_m"], edge["id"]))
                adjacency[edge["b"]].append((edge["a"], edge["length_m"], edge["id"]))
        return adjacency

    def _components(self, adjacency) -> list[set[str]]:
        seen, components = set(), []
        for start in adjacency:
            if start in seen:
                continue
            component, stack = set(), [start]
            while stack:
                nid = stack.pop()
                if nid in component:
                    continue
                component.add(nid)
                stack.extend(neighbour for neighbour, _, _ in adjacency[nid] if neighbour not in component)
            seen |= component
            components.append(component)
        return components

    def _search(self, adjacency, sources: list[str]):
        """Shortest taxi distance from any source, with the number of runway nodes passed on the way."""
        best = {}
        heap = [(0.0, 0, nid, ()) for nid in sources]
        heapq.heapify(heap)
        while heap:
            d, crossings, nid, runways = heapq.heappop(heap)
            if nid in best:
                continue
            best[nid] = (d, crossings, runways)
            passing = self.runway_nodes.get(nid)
            for neighbour, length, _ in adjacency[nid]:
                if neighbour in best:
                    continue
                extra = tuple(sorted(passing)) if passing and d > 0 else ()
                heapq.heappush(heap, (d + length, crossings + (1 if extra else 0), neighbour, runways + extra))
        return best

    def check_connectivity(self) -> None:
        doc = self.doc
        adjacency = self._adjacency()
        components = self._components(adjacency)
        stand_nodes = {stand["node"]: stand for stand in doc["stands"] if stand["node"]}
        main = max(components, key=lambda component: (len(stand_nodes.keys() & component), len(component)), default=set())
        self.main_component = main
        for component in components:
            if component is main:
                continue
            length = sum(edge["length_m"] for edge in doc["edges"]
                         if edge["kind"] in TRAVERSABLE and edge["a"] in component)
            names = sorted({edge["ref"] for edge in doc["edges"] if edge["a"] in component and edge["ref"]})[:6]
            stands = len(stand_nodes.keys() & component)
            touches_runway = any(nid in self.runway_nodes for nid in component)
            self.warnings.append(_finding("disconnected_component",
                                          f"Taxi network piece of {length:.0f} m ({', '.join(names) or 'unnamed'}; "
                                          f"{stands} stands{', touches a runway' if touches_runway else ''}) is not "
                                          f"connected to the main network.", length_m=round(length), stands=stands,
                                          names=names, touches_runway=touches_runway))
        unconnected = [stand for stand in doc["stands"] if not stand["node"]]
        if unconnected:
            reasons = Counter(stand["connection"] for stand in unconnected)
            self.warnings.append(_finding("stands_not_connected",
                                          f"{len(unconnected)} of {len(doc['stands'])} stands have no plausible connection to "
                                          f"the taxi network ({dict(reasons)}); excluded from operations.",
                                          count=len(unconnected), stands=[stand["id"] for stand in unconnected][:40]))
        # Runway ends: which entries and exits are reachable from stands in the main network.
        access_by_runway = defaultdict(list)
        for access in doc["runway_access"]:
            access_by_runway[access["runway"]].append(access)
        main_stands = [nid for nid in stand_nodes if nid in main]
        reach = self._search(adjacency, main_stands)
        self.capabilities = {}
        runways = {runway["id"]: runway for runway in doc["runways"]}
        for identifier in self.matched_runways:
            runway = runways[identifier]
            length = runway["length_m"]
            reachable = [access for access in access_by_runway[identifier] if access["node"] in reach]
            if not reachable:
                self.critical.append(_finding("runway_unreachable", f"Runway {identifier} has no entry or exit "
                                              f"connected to the stands' taxi network.", runway=identifier))
            for designator in runway["designators"]:
                entries = [a for a in reachable if a["along_m"][designator] <= max(DEPARTURE_ENTRY_MAX_M, 0.15 * length)]
                exits = [a for a in reachable if EXIT_MIN_FRACTION * length <= a["along_m"][designator] <= length]
                best_entry = min(entries, key=lambda a: a["along_m"][designator], default=None)
                crossings = reach[best_entry["node"]][2] if best_entry else ()
                self.capabilities[designator] = {
                    "runway": identifier, "departure": bool(entries), "arrival": bool(exits),
                    "entries": len(entries), "exits": len(exits),
                    "full_length_entry_m": round(best_entry["along_m"][designator]) if best_entry else None,
                    "runways_crossed_to_entry": sorted(set(crossings) - {identifier})}
                if not entries:
                    self.warnings.append(_finding("end_without_departure_entry",
                                                  f"Runway end {designator}: no reachable entry within "
                                                  f"{max(DEPARTURE_ENTRY_MAX_M, 0.15 * length):.0f} m of the threshold; "
                                                  f"departures from {designator} disabled.", runway=identifier, end=designator))
                if not exits:
                    self.warnings.append(_finding("end_without_exit", f"Runway end {designator}: no reachable exit beyond "
                                                  f"{EXIT_MIN_FRACTION:.0%} of the runway; arrivals on {designator} disabled.",
                                                  runway=identifier, end=designator))
        if self.matched_runways and not any(c["departure"] for c in self.capabilities.values()):
            self.critical.append(_finding("no_departure_end", "No runway end can be reached for departure."))
        if self.matched_runways and not any(c["arrival"] for c in self.capabilities.values()):
            self.critical.append(_finding("no_arrival_end", "No runway end has a reachable exit for arrivals."))
        # Stands that reach at least one departure-capable entry are operational.
        departure_nodes = {a["node"] for identifier in self.matched_runways for a in access_by_runway[identifier]
                           if any(a["along_m"][d] <= max(DEPARTURE_ENTRY_MAX_M, 0.15 * runways[identifier]["length_m"])
                                  for d in runways[identifier]["designators"])}
        self.operational_stands = []
        for nid in main_stands:
            stand_reach = self._search(adjacency, [nid])
            if departure_nodes & stand_reach.keys():
                self.operational_stands.append(stand_nodes[nid]["id"])
        unreachable = len(main_stands) - len(self.operational_stands)
        if unreachable:
            self.warnings.append(_finding("stands_without_runway_route", f"{unreachable} connected stands cannot reach "
                                          f"any departure entry.", count=unreachable))
        if len(self.operational_stands) < MIN_OPERATIONAL_STANDS:
            self.critical.append(_finding("too_few_stands", f"Only {len(self.operational_stands)} operational stands "
                                          f"(minimum {MIN_OPERATIONAL_STANDS}).", count=len(self.operational_stands)))
        self.runway_crossings = [{"node": a["node"], "runway": a["runway"],
                                  "along_m": a["along_m"]} for a in doc["runway_access"] if a["crossing"]]
        self.runway_intersections = sorted({tuple(sorted(r)) for r in self.runway_nodes.values() if len(r) > 1})

    # ------------------------------------------------------------------ runway protection
    def check_protection(self) -> None:
        for entry in self.doc["runway_protection"]:
            if entry["runway"] not in self.matched_runways:
                continue
            if entry["status"] in ("unprotected", "unprotectable", "partial"):
                node = self.nodes[entry["access"]]
                self.critical.append(_finding("runway_access_unprotected",
                                              f"Runway {entry['runway']}: a taxi route reaches the runway at "
                                              f"{node['lat']:.5f},{node['lon']:.5f} without a runway holding point, and none "
                                              f"could be placed at a plausible distance.", runway=entry["runway"],
                                              node=entry["access"]))

    # ------------------------------------------------------------------ descriptive completeness
    def check_details(self) -> None:
        doc = self.doc
        tiers = {runway["source"]["tier"] for runway in self.reference["runways"]}
        if "official" not in tiers or len(tiers) > 1:
            covered = sum(1 for runway in self.reference["runways"] if runway["source"]["tier"] == "official")
            self.missing.append(_finding("no_official_reference",
                                         f"Runway geometry checked against an official publication for {covered} of "
                                         f"{len(self.reference['runways'])} runways; the rest against OurAirports (secondary)."))
        stands = doc["stands"]
        unnamed = sum(1 for stand in stands if not stand["ref"])
        if unnamed:
            self.missing.append(_finding("stands_without_ref", f"{unnamed} of {len(stands)} stands have no stand number "
                                         f"in OSM (synthetic ids used).", count=unnamed))
        if not doc["gates"]:
            self.missing.append(_finding("no_gates", "No terminal gates are mapped."))
        else:
            linked = sum(1 for stand in stands if stand["gate"])
            if linked < len(doc["gates"]) / 2:
                self.missing.append(_finding("gates_unlinked", f"Only {linked} of {len(doc['gates'])} mapped gates could be "
                                             f"associated with a stand.", count=len(doc["gates"]) - linked))
        if not doc["terminals"]:
            self.missing.append(_finding("no_terminals", "No terminal buildings are mapped."))
        if not doc["aprons"]:
            self.missing.append(_finding("no_aprons", "No aprons are mapped."))
        taxi = [edge for edge in doc["edges"] if edge["kind"] in ("taxiway", "taxilane")]
        total = sum(edge["length_m"] for edge in taxi) or 1.0
        unnamed_taxi = sum(edge["length_m"] for edge in taxi if edge["kind"] == "taxiway" and not edge["ref"])
        if unnamed_taxi / total > 0.1:
            self.missing.append(_finding("taxiways_without_name", f"{unnamed_taxi / total:.0%} of taxiway length has no "
                                         f"taxiway designator.", fraction=round(unnamed_taxi / total, 3)))
        unnamed_holds = sum(1 for hold in doc["holding_points"] if not hold["ref"] and hold["source"] != "synthesised")
        if unnamed_holds:
            self.missing.append(_finding("holds_without_ref", f"{unnamed_holds} mapped holding points have no designator.",
                                         count=unnamed_holds))

    # ------------------------------------------------------------------ run
    def run(self) -> dict:
        problems = check_document(self.doc) if "validation" in self.doc else []
        for problem in problems:
            if not problem.startswith("layout_version"):
                self.critical.append(_finding("malformed_document", problem))
        self.check_runways()
        self.check_connectivity()
        self.check_protection()
        self.check_details()
        for issue in self.doc.get("build_issues", []):
            if issue["severity"] == "warning":
                self.warnings.append(_finding(issue["code"], issue["message"]))
        approximations = Counter(item["type"] for item in self.doc["inferred"])
        approximation_total = sum(approximations.values())
        if self.critical:
            status = "critical_failure"
        elif approximation_total:
            status = "approximate"
        elif self.warnings or self.missing:
            status = "incomplete"
        else:
            status = "verified"
        holds = self.doc["holding_points"]
        return {
            "status": status,
            "tower_playable": status != "critical_failure",
            "validator_version": VALIDATOR_VERSION,
            "validated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "reference_sources": self.reference["sources"],
            "critical": self.critical, "warnings": self.warnings, "missing": self.missing,
            "approximation_counts": {key: approximations.get(key, 0) for key in APPROXIMATION_TYPES},
            "approximation_total": approximation_total,
            "runway_comparisons": self.comparisons,
            "inventory": {
                "runways": [runway["id"] for runway in self.doc["runways"]],
                "operational_runways": self.operational_runways,
                "runway_end_capabilities": self.capabilities,
                "runway_crossings": len(self.runway_crossings),
                "runway_access_branches": dict(Counter(entry["status"] for entry in self.doc["runway_protection"])),
                "runway_intersections": [list(pair) for pair in self.runway_intersections],
                "taxi_edges": sum(1 for edge in self.doc["edges"] if edge["kind"] in ("taxiway", "taxilane")),
                "taxi_length_m": round(sum(edge["length_m"] for edge in self.doc["edges"] if edge["kind"] in ("taxiway", "taxilane"))),
                "holding_points": {"mapped": sum(1 for h in holds if h["source"] in ("osm", "osm_line")),
                                   "snapped": sum(1 for h in holds if h["source"] == "osm_snapped"),
                                   "synthesised": sum(1 for h in holds if h["source"] == "synthesised")},
                "stands": {"total": len(self.doc["stands"]), "operational": len(self.operational_stands),
                           "mapped_lead_in": sum(1 for s in self.doc["stands"] if s["connection"] == "mapped_lead_in"),
                           "inferred_link": sum(1 for s in self.doc["stands"] if s["connection"] == "inferred_link"),
                           "apron_link": sum(1 for s in self.doc["stands"] if s["connection"] == "apron_link"),
                           "unconnected": sum(1 for s in self.doc["stands"] if not s["node"])},
                "gates": len(self.doc["gates"]), "terminals": len(self.doc["terminals"]), "aprons": len(self.doc["aprons"]),
            },
        }


def validate(document: dict, reference: dict) -> dict:
    return Validator(document, reference).run()
