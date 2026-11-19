"""Airport layout import rules on small synthetic OSM fixtures, and checks on the shipped layout files.

Fixture coordinates are built in a local metre plane around (10.0, 106.0) and converted to lat/lon,
so every distance in a test reads directly in metres.
"""
import json
import unittest

from atc.airportdata.build import LayoutBuilder, normalise_runway_ref, reciprocal
from atc.airportdata.geo import LocalPlane, dist
from atc.airportdata.schema import (
    SCHEMA_VERSION, LICENCE, check_document, layout_dir, layout_version, load_layout,
)
from atc.airportdata.validate import validate

PLANE = LocalPlane(10.0, 106.0)
SOURCE = {"tier": "secondary", "name": "fixture", "detail": "", "url": ""}


class Fixture:
    """Build an Overpass-shaped response from metre coordinates."""

    def __init__(self) -> None:
        self.elements, self.next_id, self.by_xy = [], 1, {}

    def node(self, x, y, **tags):
        key = (round(x, 3), round(y, 3))
        if key in self.by_xy and not tags:
            return self.by_xy[key]
        lat, lon = PLANE.to_latlon(x, y)
        element = {"type": "node", "id": self.next_id, "lat": lat, "lon": lon}
        if tags:
            element["tags"] = tags
        self.elements.append(element)
        self.next_id += 1
        if not tags:
            self.by_xy[key] = element["id"]
        return element["id"]

    def way(self, points, **tags):
        ids = [p if isinstance(p, int) else self.node(*p) for p in points]
        self.elements.append({"type": "way", "id": self.next_id, "nodes": ids, "tags": tags})
        self.next_id += 1
        return ids

    def raw(self):
        # Mimic `out body; >; out skel`: tagged nodes are repeated afterwards as untagged skeletons.
        skeletons = [{"type": "node", "id": e["id"], "lat": e["lat"], "lon": e["lon"]}
                     for e in self.elements if e["type"] == "node" and e.get("tags")]
        return {"elements": self.elements + skeletons, "endpoint": "fixture", "fetched_at": "2026-11-19T00:00:00+00:00",
                "osm_base": "2026-11-19T00:00:00Z", "selection": "aerodrome_area", "query": "", "query_sha256": ""}


def reference(*runways):
    return {"airport": {"latitude": 10.0, "longitude": 106.0, "name": "Fixture", "ident": "ZZZZ"},
            "runways": [{"designators": list(designators), "ends": {d: PLANE.to_latlon(*xy) for d, xy in ends.items()},
                         "length_m": dist(*ends.values()), "width_m": 45.0, "source": SOURCE}
                        for designators, ends in runways],
            "sources": [SOURCE]}


def standard_airport(fixture: Fixture, *, hold_on_way=True, stands=10, stand_offset=60.0):
    """East-west runway 09/27 (3000 m), parallel taxiway 200 m south, two entries, a stand row."""
    fixture.way([(0, 0), (1500, 0), (3000, 0)], aeroway="runway", ref="09/27", width="45")
    fixture.way([(0, -200), (200, -200), (1500, -200), (3000, -200)], aeroway="taxiway", ref="A")
    for x, name in ((0, "A1"), (3000, "A5"), (1500, "A3")):
        if hold_on_way:
            hold = fixture.node(x, -90, aeroway="holding_position", ref=f"{name}-H")
            fixture.way([(x, -200), hold, (x, 0)], aeroway="taxiway", ref=name)
        else:
            fixture.way([(x, -200), (x, 0)], aeroway="taxiway", ref=name)
    fixture.way([(200, -400), (2800, -400)], aeroway="taxilane", ref="L")
    fixture.way([(200, -200), (200, -400)], aeroway="taxiway", ref="B1")
    for i in range(stands):
        fixture.node(400 + i * 200, -400 - stand_offset, aeroway="parking_position", ref=str(i + 1))
    return reference((("09", "27"), {"09": (0, 0), "27": (3000, 0)}))


def build(fixture: Fixture, ref: dict) -> dict:
    content = LayoutBuilder(fixture.raw(), ref["airport"], ref["runways"]).build()
    document = {"schema_version": SCHEMA_VERSION, "layout_version": "", "icao": "ZZZZ", "name": "Fixture",
                "reference_point": {"lat": 10.0, "lon": 106.0, "source": "fixture"}, "licence": LICENCE,
                "provenance": {"osm_base": "2026-11-19T00:00:00Z"}, **content}
    document["validation"] = validate(document, ref)
    document["layout_version"] = layout_version(document)
    return document


def inferred(document, kind):
    return [item for item in document["inferred"] if item["type"] == kind]


class RunwayDesignatorTests(unittest.TestCase):
    def test_designators_are_normalised_and_reciprocals_completed(self):
        self.assertEqual(normalise_runway_ref("7L/25R"), ("07L", "25R"))
        self.assertEqual(normalise_runway_ref("25R/07L"), ("07L", "25R"))
        self.assertEqual(normalise_runway_ref("09"), ("09", "27"))
        self.assertEqual(reciprocal("16L"), "34R")
        self.assertEqual(reciprocal("36"), "18")
        self.assertIsNone(normalise_runway_ref("helipad"))


class BuilderRuleTests(unittest.TestCase):
    def test_clean_layout_passes_every_critical_check(self):
        fixture = Fixture()
        document = build(fixture, standard_airport(fixture))
        validation = document["validation"]
        self.assertEqual(validation["critical"], [], validation["critical"])
        self.assertTrue(validation["tower_playable"])
        self.assertEqual(validation["inventory"]["holding_points"]["mapped"], 3)
        self.assertEqual(validation["inventory"]["holding_points"]["synthesised"], 0)
        caps = validation["inventory"]["runway_end_capabilities"]
        self.assertTrue(all(caps[end]["departure"] and caps[end]["arrival"] for end in ("09", "27")))
        self.assertEqual(check_document(document), [])

    def test_synthesised_holds_keep_every_access_branch_and_its_side(self):
        fixture = Fixture()
        document = build(fixture, standard_airport(fixture, hold_on_way=False))
        self.assertEqual(check_document(document), [])
        for access in document["runway_access"]:
            for branches in access["sides"].values():
                self.assertTrue(all(branch["edge"] for branch in branches), access)

    def test_tagged_nodes_survive_the_untagged_skeleton_copies(self):
        fixture = Fixture()
        document = build(fixture, standard_airport(fixture))
        self.assertEqual(sorted(h["ref"] for h in document["holding_points"] if h["source"] == "osm"),
                         ["A1-H", "A3-H", "A5-H"])

    def test_missing_holding_points_are_synthesised_at_the_standard_distance_and_flagged(self):
        fixture = Fixture()
        document = build(fixture, standard_airport(fixture, hold_on_way=False))
        holds = [h for h in document["holding_points"] if h["source"] == "synthesised"]
        self.assertEqual(len(holds), 3)
        self.assertTrue(all(h["approximate"] for h in holds))
        for hold in holds:
            self.assertAlmostEqual(hold["centreline_offset_m"]["09/27"], 90.0, delta=0.5)
        self.assertEqual(len(inferred(document, "hold_synthesised")), 3)
        self.assertEqual(document["validation"]["status"], "approximate")
        self.assertTrue(document["validation"]["tower_playable"])

    def test_free_holding_node_is_snapped_only_where_it_makes_operational_sense(self):
        fixture = Fixture()
        ref = standard_airport(fixture, hold_on_way=False)
        fixture.node(3008, -95, aeroway="holding_position", ref="GOOD")      # 8 m beside A5, 95 m from runway
        fixture.node(2208, -400, aeroway="holding_position", ref="APRON")    # beside the apron taxilane, far from any runway
        document = build(fixture, ref)
        snapped = [h for h in document["holding_points"] if h["source"] == "osm_snapped"]
        self.assertEqual([h["ref"] for h in snapped], ["GOOD"])
        self.assertTrue(snapped[0]["approximate"])
        self.assertIn("hold_unplaced", {issue["code"] for issue in document["build_issues"]})

    def test_hold_near_one_runway_does_not_protect_the_other(self):
        fixture = Fixture()
        fixture.way([(0, 0), (3000, 0)], aeroway="runway", ref="09L/27R", width="45")
        fixture.way([(0, -400), (3000, -400)], aeroway="runway", ref="09R/27L", width="45")
        hold = fixture.node(1500, -310, aeroway="holding_position", ref="NEAR-SOUTH")
        fixture.way([(1500, 0), (1500, -200), hold, (1500, -400)], aeroway="taxiway", ref="C")
        ref = reference((("09L", "27R"), {"09L": (0, 0), "27R": (3000, 0)}),
                        (("09R", "27L"), {"09R": (0, -400), "27L": (3000, -400)}))
        builder = LayoutBuilder(fixture.raw(), ref["airport"], ref["runways"])
        builder.build()
        north = [e for e in builder.protection if e["runway"] == "09L/27R"]
        self.assertTrue(north and all(e["status"] == "synthesised" for e in north),
                        "a hold 90 m from the south runway must not count for the north runway")

    def test_lead_off_lines_forking_on_the_runway_get_a_hold_on_every_branch(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        # A rapid exit mapped as a lead-off line leaving the centreline at a shallow angle and forking
        # 15 m from the centreline (still on the 45 m runway), then two branches to the parallel taxiway.
        fork = fixture.node(2100, -15)
        fixture.way([(1900, 0), (2000, -6), fork], aeroway="taxiway", ref="R1")
        fixture.way([fork, (2150, -120), (2200, -200)], aeroway="taxiway", ref="R1")
        fixture.way([fork, (2250, -100), (2400, -200)], aeroway="taxiway", ref="R2")
        document = build(fixture, ref)
        self.assertEqual(document["validation"]["critical"], [], document["validation"]["critical"])
        entries = [e for e in document["runway_protection"]
                   if abs(PLANE.to_xy(*[(n["lat"], n["lon"]) for n in document["nodes"] if n["id"] == e["access"]][0])[0] - 1900) < 1]
        self.assertEqual([e["status"] for e in entries], ["synthesised"])
        self.assertEqual(len(entries[0]["holds"]), 2)

    def test_link_inside_a_runway_intersection_is_not_an_access_route(self):
        fixture = Fixture()
        fixture.way([(0, 0), (1500, 0), (3000, 0)], aeroway="runway", ref="09/27", width="45")
        fixture.way([(1530, 1500), (1530, 40), (1530, -1500)], aeroway="runway", ref="18/36", width="45")
        fixture.way([(1500, 0), (1530, 40)], aeroway="taxiway", ref="LINK")      # 50 m, inside both pavements
        ref = reference((("09", "27"), {"09": (0, 0), "27": (3000, 0)}),
                        (("18", "36"), {"18": (1530, 1500), "36": (1530, -1500)}))
        builder = LayoutBuilder(fixture.raw(), ref["airport"], ref["runways"])
        builder.build()
        statuses = {entry["status"] for entry in builder.protection}
        self.assertIn("runway_link", statuses)
        self.assertNotIn("unprotectable", statuses)

    def test_unshared_taxiway_crossing_gets_an_inferred_junction(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(1000, -300), (1000, -100)], aeroway="taxiway", ref="X")   # crosses A at (1000,-200) with no node
        document = build(fixture, ref)
        junctions = inferred(document, "inferred_junction")
        self.assertEqual(len(junctions), 1)
        x, y = PLANE.to_xy(junctions[0]["lat"], junctions[0]["lon"])
        self.assertAlmostEqual(x, 1000, delta=0.5)
        self.assertAlmostEqual(y, -200, delta=0.5)

    def test_bridge_crossing_is_never_connected(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(1000, -300), (1000, -100)], aeroway="taxiway", ref="BR", bridge="yes", layer="1")
        document = build(fixture, ref)
        self.assertEqual(inferred(document, "inferred_junction"), [])
        self.assertTrue(any(issue["code"] == "grade_separated" for issue in document["build_issues"]))

    def test_unshared_runway_crossing_is_inferred_and_then_protected_on_both_sides(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(2200, -200), (2200, 300)], aeroway="taxiway", ref="K")    # crosses the runway, no shared node
        fixture.way([(2000, 300), (2400, 300)], aeroway="taxiway", ref="N")
        document = build(fixture, ref)
        crossings = inferred(document, "inferred_runway_crossing")
        self.assertEqual(len(crossings), 1)
        access = next(a for a in document["runway_access"] if a["crossing"])
        sides = {e["side"]: e["status"] for e in document["runway_protection"] if e["access"] == access["node"]}
        self.assertEqual(set(sides), {"L", "R"})
        self.assertTrue(all(status in ("protected", "synthesised") for status in sides.values()))

    def test_taxiway_near_a_runway_is_never_snapped_onto_it(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(2600, -200), (2600, -60)], aeroway="taxiway", ref="SHORT")   # stops 60 m short of the centreline
        document = build(fixture, ref)
        self.assertEqual(inferred(document, "runway_link_inferred"), [])
        self.assertFalse(any(a["node"] in {n["id"] for n in document["nodes"] if dist(
            PLANE.to_xy(n["lat"], n["lon"]), (2600, 0)) < 5} for a in document["runway_access"]))

    def test_taxiway_mapped_to_the_runway_edge_is_linked_to_the_centreline(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(2600, -200), (2600, -22)], aeroway="taxiway", ref="EDGE")     # ends at the paved edge
        document = build(fixture, ref)
        links = inferred(document, "runway_link_inferred")
        self.assertEqual(len(links), 1)
        self.assertTrue(any(abs(PLANE.to_xy(n["lat"], n["lon"])[0] - 2600) < 1 and n.get("runways")
                            for n in document["nodes"]))

    def test_dangling_end_within_5_m_is_joined_and_flagged(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(900, -500), (900, -403)], aeroway="taxilane", ref="GAP")    # 3 m short of taxilane L
        document = build(fixture, ref)
        joined = inferred(document, "dangling_end_joined")
        self.assertEqual(len(joined), 1)
        self.assertAlmostEqual(joined[0]["gap_m"], 3.0, delta=0.05)

    def test_stand_links_avoid_runways_terminals_and_other_taxiways(self):
        fixture = Fixture()
        ref = standard_airport(fixture, stands=0)
        fixture.node(1000, -460, aeroway="parking_position", ref="OK")
        fixture.node(1000, -60, aeroway="parking_position", ref="NEAR-RUNWAY")   # runway 60 m away, taxiway A 140 m
        fixture.way([(1500, -600), (1700, -600), (1700, -700), (1500, -700), (1500, -600)], aeroway="terminal")
        fixture.node(1600, -740, aeroway="parking_position", ref="BEHIND")       # terminal between stand and taxilane
        fixture.node(2000, -900, aeroway="parking_position", ref="FAR")
        document = build(fixture, ref)
        stands = {s["id"]: s for s in document["stands"]}
        self.assertEqual(stands["OK"]["connection"], "inferred_link")
        self.assertTrue(stands["OK"]["approximate"])
        self.assertEqual(stands["BEHIND"]["connection"], "unconnected")
        self.assertEqual(stands["FAR"]["connection"], "unconnected")
        self.assertEqual(stands["NEAR-RUNWAY"]["connection"], "unconnected")     # never linked to a runway
        runway_nodes = {n["id"] for n in document["nodes"] if n.get("runways")}
        for edge in document["edges"]:
            if edge["kind"] == "stand":
                self.assertFalse({edge["a"], edge["b"]} & runway_nodes)

    def test_apron_link_only_inside_the_apron(self):
        fixture = Fixture()
        ref = standard_airport(fixture, stands=0)
        fixture.way([(300, -420), (2700, -420), (2700, -700), (300, -700), (300, -420)], aeroway="apron")
        fixture.node(1200, -560, aeroway="parking_position", ref="APRON")         # 160 m from L, inside the apron
        fixture.node(1200, -800, aeroway="parking_position", ref="OUTSIDE")       # outside every apron
        document = build(fixture, ref)
        stands = {s["id"]: s for s in document["stands"]}
        self.assertEqual(stands["APRON"]["connection"], "apron_link")
        self.assertEqual(stands["OUTSIDE"]["connection"], "unconnected")


class ValidationTests(unittest.TestCase):
    def test_missing_reference_runway_is_critical(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        ref["runways"].append({"designators": ["18", "36"], "ends": {"18": PLANE.to_latlon(500, 1500),
                                                                      "36": PLANE.to_latlon(500, -1500)},
                               "length_m": 3000, "width_m": 45, "source": SOURCE})
        document = build(fixture, ref)
        self.assertEqual(document["validation"]["status"], "critical_failure")
        self.assertFalse(document["validation"]["tower_playable"])
        self.assertIn("runway_missing", {item["code"] for item in document["validation"]["critical"]})

    def test_runway_geometry_out_of_tolerance_is_critical_and_cites_the_reference(self):
        fixture = Fixture()
        standard_airport(fixture)
        ref = reference((("09", "27"), {"09": (0, 400), "27": (3000, 400)}))   # reference 400 m north
        document = build(fixture, ref)
        failures = [c for c in document["validation"]["runway_comparisons"] if not c["pass"]]
        self.assertTrue(failures)
        self.assertTrue(all(c["reference_source"]["name"] == "fixture" for c in failures))
        self.assertIn("runway_geometry", {item["code"] for item in document["validation"]["critical"]})

    def test_self_contradictory_reference_length_is_flagged_not_trusted(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        ref["runways"][0]["length_m"] = 2700.0          # its own ends are 3000 m apart
        document = build(fixture, ref)
        self.assertEqual(document["validation"]["critical"], [])
        self.assertIn("reference_inconsistent", {w["code"] for w in document["validation"]["warnings"]})
        length = next(c for c in document["validation"]["runway_comparisons"] if c["check"] == "length")
        self.assertIn("note", length)

    def test_undesignated_runway_piece_is_merged_only_when_it_continues_the_runway(self):
        fixture = Fixture()
        fixture.way([(0, 0), (1500, 0)], aeroway="runway", ref="09/27", width="45")
        fixture.way([(1500, 0), (3000, 0)], aeroway="runway")                       # continues it, no ref
        fixture.way([(0, 600), (1500, 600)], aeroway="runway")                      # parallel, 600 m away
        fixture.way([(0, -200), (1500, -200), (3000, -200)], aeroway="taxiway", ref="A")
        ref = reference((("09", "27"), {"09": (0, 0), "27": (3000, 0)}))
        document = build(fixture, ref)
        runway = document["runways"][0]
        self.assertAlmostEqual(runway["length_m"], 3000, delta=1)
        self.assertEqual(len(inferred(document, "runway_segment_merged")), 1)
        self.assertIn("runway_without_ref", {issue["code"] for issue in document["build_issues"]})

    def test_extra_osm_runway_is_a_warning_and_not_operational(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(0, 1000), (2000, 1000)], aeroway="runway", ref="09R/27L")
        document = build(fixture, ref)
        self.assertIn("runway_not_in_reference", {item["code"] for item in document["validation"]["warnings"]})
        self.assertNotIn("09R/27L", document["validation"]["inventory"]["operational_runways"])

    def test_too_few_stands_is_critical(self):
        fixture = Fixture()
        document = build(fixture, standard_airport(fixture, stands=3))
        self.assertIn("too_few_stands", {item["code"] for item in document["validation"]["critical"]})

    def test_disconnected_network_piece_is_reported(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        fixture.way([(500, -1500), (900, -1500)], aeroway="taxilane", ref="ISLAND")
        document = build(fixture, ref)
        pieces = [w for w in document["validation"]["warnings"] if w["code"] == "disconnected_component"]
        self.assertEqual(len(pieces), 1)
        self.assertIn("ISLAND", pieces[0]["names"])

    def test_descriptive_gaps_never_become_critical(self):
        fixture = Fixture()
        ref = standard_airport(fixture)
        for element in fixture.elements:
            element.get("tags", {}).pop("ref", None) if element.get("tags", {}).get("aeroway") == "parking_position" else None
        document = build(fixture, ref)
        self.assertEqual(document["validation"]["critical"], [])
        self.assertIn("stands_without_ref", {item["code"] for item in document["validation"]["missing"]})

    def test_layout_version_tracks_content_and_edits_are_detected(self):
        fixture = Fixture()
        document = build(fixture, standard_airport(fixture))
        self.assertTrue(document["layout_version"].startswith("ZZZZ-20261119-"))
        document["stands"][0]["lat"] += 0.001
        self.assertTrue(any("layout_version" in problem for problem in check_document(document)))


class OfficialReferenceTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        self.folder = Path(tempfile.mkdtemp(prefix="atc-ref-"))
        patcher = mock.patch("atc.airportdata.references.reference_dir", return_value=self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, publication):
        (self.folder / "VVTS.json").write_text(json.dumps({
            "icao": "VVTS", "publication": publication,
            "runways": [{"designators": ["07L", "25R"], "length_m": 3048, "width_m": 45,
                         "thresholds": {"07L": [10.8150, 106.6440], "25R": [10.8250, 106.6700]}}]}), encoding="utf-8")

    def test_reference_without_full_provenance_and_licence_is_refused(self):
        from atc.airportdata.references import load_reference
        self.write({"title": "Viet Nam AIP AD 2 VVTS", "url": "https://example.invalid"})
        with self.assertRaisesRegex(ValueError, "licence"):
            load_reference("VVTS")

    def test_official_values_are_withheld_from_the_odbl_layout(self):
        from atc.airportdata.references import load_reference
        self.write({"title": "Viet Nam AIP AD 2 VVTS", "publisher": "VATM", "version": "test",
                    "url": "https://example.invalid", "retrieved": "2026-11-20", "licence": "under review"})
        ref = load_reference("VVTS")
        official = [r for r in ref["runways"] if r["source"]["tier"] == "official"]
        self.assertEqual(len(official), 1)
        document = json.loads(layout_dir().joinpath("VVTS.json").read_text(encoding="utf-8"))
        validation = validate(document, ref)
        rows = [c for c in validation["runway_comparisons"] if c["reference_source"]["tier"] == "official"]
        self.assertTrue(rows)
        self.assertTrue(all(c["reference"] is None and c.get("reference_withheld") for c in rows))
        self.assertTrue(all("delta" in c and "pass" in c for c in rows))


class CommittedReferenceTests(unittest.TestCase):
    def test_no_committed_official_reference_has_an_unreviewed_licence(self):
        from atc.airportdata.references import REQUIRED_PUBLICATION_FIELDS, reference_dir
        for path in sorted(reference_dir().glob("*.json")):
            with self.subTest(path.name):
                publication = json.loads(path.read_text(encoding="utf-8"))["publication"]
                self.assertTrue(all(publication.get(key) for key in REQUIRED_PUBLICATION_FIELDS))
                self.assertTrue(publication.get("licence_reviewed"),
                                "official references with unreviewed terms must stay local, not in the repository")


class DeterminismTests(unittest.TestCase):
    def test_layout_version_does_not_depend_on_the_python_hash_seed(self):
        import os
        import subprocess
        import sys
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        script = "\n".join([
            "import sys; sys.path.insert(0, 'tests'); from test_airport_data import *",
            "f = Fixture()",
            "f.way([(0, 0), (3000, 0)], aeroway='runway', ref='09L/27R', width='45')",
            "f.way([(0, -400), (3000, -400)], aeroway='runway', ref='09R/27L', width='45')",
            "f.way([(500, 600), (500, -900)], aeroway='runway', ref='18/36', width='45')",
            "f.way([(2500, 600), (2500, -900)], aeroway='runway', ref='17/35', width='45')",
            "f.way([(0, -800), (2800, 300)], aeroway='runway', ref='06/24', width='45')",
            "f.way([(0, -200), (3000, -200)], aeroway='taxiway', ref='A')",
            "f.way([(1500, 0), (1500, -400)], aeroway='taxiway', ref='C')",
            "ref = reference((('09L','27R'), {'09L': (0, 0), '27R': (3000, 0)}),"
            " (('09R','27L'), {'09R': (0, -400), '27L': (3000, -400)}),"
            " (('18','36'), {'18': (500, 600), '36': (500, -900)}),"
            " (('17','35'), {'17': (2500, 600), '35': (2500, -900)}),"
            " (('06','24'), {'06': (0, -800), '24': (2800, 300)}))",
            "print(build(f, ref)['layout_version'])"])
        versions = set()
        for seed in ("1", "2", "3", "77", "101", "4242", "9001", "31337"):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            result = subprocess.run([sys.executable, "-c", script], cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            versions.add(result.stdout.strip())
        self.assertEqual(len(versions), 1, versions)


class ShippedLayoutTests(unittest.TestCase):
    """The committed layout files: well formed, versioned, licensed and consistent with their validation."""

    def test_every_shipped_layout_is_well_formed_and_licensed(self):
        paths = sorted(layout_dir().glob("*.json"))
        self.assertTrue(paths, "no layout files shipped")
        for path in paths:
            with self.subTest(path.name):
                document = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(check_document(document), [])
                self.assertEqual(document["licence"]["data_licence"], "ODbL-1.0")
                self.assertIn("OpenStreetMap", document["licence"]["attribution"])
                self.assertTrue(document["provenance"]["osm_base"])
                validation = document["validation"]
                self.assertEqual(validation["tower_playable"], validation["status"] != "critical_failure")
                if validation["critical"]:
                    self.assertEqual(validation["status"], "critical_failure")
                if validation["approximation_total"]:
                    self.assertIn(validation["status"], ("approximate", "critical_failure"))
                self.assertEqual(load_layout(document["icao"])["layout_version"], document["layout_version"])

    def test_every_inferred_element_is_marked_approximate(self):
        for path in sorted(layout_dir().glob("*.json")):
            document = json.loads(path.read_text(encoding="utf-8"))
            with self.subTest(path.name):
                for edge in document["edges"]:
                    if edge.get("inference"):
                        self.assertTrue(edge["approximate"], edge["id"])
                for hold in document["holding_points"]:
                    if hold["source"] in ("synthesised", "osm_snapped"):
                        self.assertTrue(hold["approximate"], hold["id"])
                for stand in document["stands"]:
                    if stand["connection"] in ("inferred_link", "apron_link"):
                        self.assertTrue(stand["approximate"], stand["id"])
                inferred_nodes = {n["id"] for n in document["nodes"] if n.get("inferred")}
                self.assertTrue(all(not n["id"].startswith("n") for n in document["nodes"] if n.get("inferred")))
                self.assertTrue(inferred_nodes.isdisjoint({n["id"] for n in document["nodes"] if n["id"].startswith("n")}))


if __name__ == "__main__":
    unittest.main()
