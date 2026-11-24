"""FIR registry and boundaries, basemap projection, scale bands, zoom limits, track ownership and the
display-only traffic rule. Qt-free and deterministic."""
import gzip
import json
import math
import tempfile
import unittest
from pathlib import Path

from atc import radarmodel
from atc.airspace import (AirspaceData, interior_overlap_fraction, load_airspace, load_registry,
                          point_in_polygons, shared_boundary_nm, validate_polygons)
from atc.aviation_data import AirportDatabase
from atc.basemap import SIMPLIFY_NM, Projector, build_scene, clip_ring, label_point, load_basemap, simplify
from atc.config import SessionConfig, hubs
from atc.session import PositionSession
from atc.world import build_world

DATA = load_airspace()
REGISTRY = json.loads(Path("data/airspace/fir_registry.json").read_text(encoding="utf-8"))
# Polygon lists in (lon, lat): [polygon [ring [point]]].
SQUARE = [[[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]]]
EAST = [[[[1.0, 0.0], [2.0, 0.0], [2.0, 1.0], [1.0, 1.0], [1.0, 0.0]]]]
FAR = [[[[5.0, 5.0], [6.0, 5.0], [6.0, 6.0], [5.0, 5.0]]]]
COVER = [[[[-0.5, -0.5], [0.6, -0.5], [0.6, 1.5], [-0.5, 1.5], [-0.5, -0.5]]]]

# Expected identity of every hub's FIR: the audit result (docs/reports/2026-11-24-radar-airspace.md).
HUB_FIRS = {"VVTS": ("VVHM", "Ho Chi Minh FIR"), "VVNB": ("VVHN", "Hanoi FIR"), "WSSS": ("WSJC", "Singapore FIR"),
            "VTBS": ("VTBB", "Bangkok FIR"), "VHHH": ("VHHK", "Hong Kong FIR"), "RJTT": ("RJJJ", "Fukuoka FIR"),
            "VIDP": ("VIDF", "Delhi FIR"), "OMDB": ("OMAE", "Emirates FIR"), "EGLL": ("EGTT", "London FIR"),
            "EDDF": ("EDGG", "Langen FIR"), "KJFK": ("KZNY", "New York ARTCC"), "KATL": ("KZTL", "Atlanta ARTCC"),
            "YSSY": ("YMMM", "Melbourne FIR"), "FAOR": ("FAJA", "Johannesburg FIR"), "SBGR": (None, None)}


def session(**overrides):
    values = dict(position="enroute", airport="VVTS", mode="standard", difficulty="normal", density="medium", seed=5)
    values.update(overrides)
    return PositionSession(SessionConfig(**values))


class FirRegistryTests(unittest.TestCase):
    def test_every_hub_has_its_audited_fir_identity(self):
        self.assertEqual(set(HUB_FIRS), {hub["icao"] for hub in hubs()})
        for icao, (fir_id, name) in HUB_FIRS.items():
            record = DATA.fir_for_hub(icao)
            if fir_id is None:
                self.assertIsNone(record, icao)
                self.assertIn("Not confirmed", DATA.hubs[icao].note)
                continue
            self.assertEqual((record.id, record.name), (fir_id, name), icao)
            self.assertEqual(record.name_status, "cross_checked")

    def test_identifiers_names_and_kinds_follow_conventions(self):
        for fir_id, record in DATA.firs.items():
            self.assertRegex(fir_id, r"^[A-Z]{4}$")
            if record.kind == "ARTCC":
                self.assertTrue(fir_id.startswith("KZ") and record.name.endswith(" ARTCC"), fir_id)
            else:
                self.assertTrue(record.name.endswith(" FIR"), fir_id)
            # A FIR is named after its region, not its country (no record is just a State name).
            self.assertNotIn(record.name.replace(" FIR", ""), {"Vietnam", "Thailand", "Japan", "Germany", "India"})
            self.assertEqual(record.label, f"{record.name} ({fir_id})")

    def test_hub_labels_match_the_registry(self):
        for hub in hubs():
            record = DATA.fir_for_hub(hub["icao"])
            if record is not None:
                self.assertTrue(hub["fir_label"].startswith(record.label), hub["fir_label"])
            else:
                self.assertNotIn("FIR", hub["fir_label"])

    def test_uirs_and_network_groupings_are_not_registered_as_firs(self):
        for rejected in ("XVCL", "EGTL", "EGVV", "EDXX", "FASA", "TTZO"):
            self.assertNotIn(rejected, DATA.firs)
        self.assertIn("XVCL", REGISTRY["rejected_source_records"])

    def test_registry_refuses_unknown_kind_status_and_dangling_hub(self):
        for mutate in (lambda r: r["firs"]["VVHM"].update(kind="UIR"),
                       lambda r: r["firs"]["VVHM"].update(name_status="official"),
                       lambda r: r["hubs"]["VVTS"].update(fir="ZZZZ")):
            raw = json.loads(json.dumps(REGISTRY))
            mutate(raw)
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "registry.json"
                path.write_text(json.dumps(raw), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_registry(path)


class FirBoundaryTests(unittest.TestCase):
    def test_boundaries_load_valid_and_unavailable_ones_are_explicit(self):
        self.assertEqual(DATA.problems, [])
        self.assertGreaterEqual(len(DATA.polygons), 50)
        for fir_id, polygons in DATA.polygons.items():
            self.assertEqual(validate_polygons(polygons), [], fir_id)
        for fir_id in ("RJJJ", "YMMM"):
            self.assertIsNone(DATA.boundary(fir_id))
            self.assertIsNone(DATA.firs[fir_id].boundary)
            self.assertTrue(DATA.firs[fir_id].boundary_note)

    def test_each_hub_lies_inside_its_fir_boundary(self):
        database = AirportDatabase()
        for icao, (fir_id, _) in HUB_FIRS.items():
            if fir_id is None or DATA.boundary(fir_id) is None:
                continue
            row = database.lookup(icao)
            self.assertTrue(point_in_polygons(row["longitude"], row["latitude"], DATA.boundary(fir_id)), icao)
            self.assertEqual(DATA.fir_at(row["latitude"], row["longitude"]).id, fir_id, icao)

    def test_adjacency_is_symmetric_and_matches_known_neighbours(self):
        for fir_id, others in DATA.adjacency.items():
            for other in others:
                self.assertIn(fir_id, DATA.adjacency[other], (fir_id, other))
        expected = {"VVHM": {"VVHN", "VTBB", "WSJC", "VDPF", "VLVT", "RPHI"},
                    "EGTT": {"EGPX", "EISN", "LFRR", "LFFF", "LFEE", "EBBU", "EHAA"},
                    "EDGG": {"EDWW", "EDMM", "EHAA", "EBBU", "LFEE", "LFFF", "LSAS"},
                    "KZTL": {"KZDC", "KZJX", "KZME", "KZID", "KZHU"}}
        for fir_id, neighbours in expected.items():
            self.assertEqual({fir.id for fir in DATA.neighbours(fir_id)}, neighbours, fir_id)
        self.assertNotIn("EGTT", {fir.id for fir in DATA.neighbours("VVHM")})

    def test_neighbouring_boundaries_meet_and_overlaps_are_recorded(self):
        with gzip.open("data/airspace/fir_boundaries.json.gz", "rt", encoding="utf-8") as handle:
            raw = json.load(handle)
        pairs = {tuple(item["pair"]): item for item in raw["validation"]["pairs"]}
        self.assertEqual(len(pairs), sum(len(v) for v in raw["adjacency"].values()) // 2)
        for item in pairs.values():
            self.assertGreaterEqual(item["shared_nm"], raw["validation"]["adjacent_min_nm"])
        # Most borders are clean; the largest source overlap is bounded and documented in the report.
        self.assertLess(max(item["vertex_overlap"] for item in pairs.values()), 0.25)
        self.assertEqual(raw["provenance"]["licence"], "CC BY-SA 4.0")
        self.assertIn("not official", raw["provenance"]["status"])

    def test_missing_or_corrupt_boundary_file_degrades_to_identity_only(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = load_airspace(boundaries_path=Path(folder) / "none.json.gz")
            self.assertEqual(missing.polygons, {})
            self.assertEqual(missing.fir_for_hub("VVTS").id, "VVHM")
            self.assertTrue(missing.problems)
            broken = Path(folder) / "broken.json.gz"
            with gzip.open(broken, "wt", encoding="utf-8") as handle:
                json.dump({"boundaries": {"VVHM": [[[[0, 0], [1, 1]]]]}, "adjacency": {"VVHM": ["VTBB"]}}, handle)
            data = load_airspace(boundaries_path=broken)
            self.assertNotIn("VVHM", data.polygons)
            self.assertTrue(any("VVHM: boundary rejected" in problem for problem in data.problems))
            self.assertEqual(data.neighbours("VVHM"), [])

    def test_geometry_helpers(self):
        self.assertGreater(shared_boundary_nm(SQUARE, EAST), 55)       # one degree of shared edge
        self.assertEqual(shared_boundary_nm(SQUARE, FAR), 0.0)
        self.assertLess(interior_overlap_fraction(EAST, SQUARE), 0.01)
        self.assertGreater(interior_overlap_fraction(SQUARE, COVER), 0.2)
        self.assertIn("not closed", validate_polygons([[[[0, 0], [1, 0], [1, 1], [0, 1]]]])[0])
        self.assertTrue(validate_polygons([]))


class BasemapTests(unittest.TestCase):
    def test_projection_matches_the_radar_world(self):
        database = AirportDatabase()
        for hub in hubs():
            world = build_world(database, hub)
            project = Projector(world.latitude, world.longitude)
            for dlat, dlon in ((2.0, -3.0), (-15.0, 20.0), (0.0, 0.0)):
                a = world.project(world.latitude + dlat, world.longitude + dlon)
                b = project(world.longitude + dlon, world.latitude + dlat)
                self.assertAlmostEqual(a[0], b[0], places=6)
                self.assertAlmostEqual(a[1], b[1], places=6)

    def test_scene_layers_are_separate_and_fir_roles_are_marked(self):
        scene = build_scene("VVTS", 10.8188, 106.652)
        self.assertTrue(scene.available and scene.land_detail and scene.borders)
        self.assertEqual(scene.controlling_fir, "VVHM")
        roles = {fir.id: (fir.controlling, fir.neighbour) for fir in scene.firs}
        self.assertEqual(roles["VVHM"], (True, False))
        self.assertTrue(all(neighbour for fir_id, (own, neighbour) in roles.items() if fir_id != "VVHM"))
        # FIR boundaries are FIR records only: no gameplay sector or terminal area is in this layer.
        self.assertTrue(all(fir.kind in ("FIR", "ARTCC") for fir in scene.firs))
        self.assertEqual(scene.provenance["basemap"]["licence"], "Public domain")

    def test_unconfirmed_or_unavailable_fir_is_reported_not_guessed(self):
        for icao, lat, lon, text in (("SBGR", -23.43, -46.47, "Not confirmed"),
                                     ("RJTT", 35.55, 139.78, "boundary unavailable")):
            scene = build_scene(icao, lat, lon)
            self.assertEqual(scene.firs, [], icao)
            self.assertIn(text, scene.fir_note)

    def test_missing_basemap_is_an_empty_layer_with_a_problem(self):
        data, problem = load_basemap(Path(tempfile.gettempdir()) / "no-such-basemap.json.gz")
        self.assertIsNone(data)
        self.assertIn("unavailable", problem)
        scene = build_scene("VVTS", 10.8188, 106.652, basemap={"land": [], "borders": [], "lakes": []},
                            airspace_data=AirspaceData({}, {}))
        self.assertFalse(scene.available)
        self.assertEqual(scene.firs, [])
        self.assertIn("not in the FIR registry", scene.fir_note)

    def test_clipping_simplification_and_label_point(self):
        ring = [[-2, -2], [2, -2], [2, 2], [-2, 2], [-2, -2]]
        clipped = clip_ring(ring, (-1, -1, 1, 1))
        self.assertEqual(sorted(set(clipped)), [(-1, -1), (-1, 1), (1, -1), (1, 1)])
        self.assertIsNone(clip_ring(ring, (5, 5, 6, 6)))
        line = [(float(i) * 0.1, 0.0) for i in range(101)]
        self.assertEqual(len(simplify(line, 0.0, False)), 101)
        coarse = simplify(line, 4.0, False)
        self.assertEqual((coarse[0], coarse[-1]), (line[0], line[-1]))
        self.assertLess(len(coarse), 5)
        self.assertEqual(simplify([(0, 0), (0.1, 0), (0, 0.1), (0, 0)], 5.0, True), [])
        x, y = label_point([[[(0, 0), (4, 0), (4, 2), (0, 2), (0, 0)]]])
        self.assertAlmostEqual(x, 2.0)
        self.assertAlmostEqual(y, 1.0)
        self.assertEqual(SIMPLIFY_NM[0], 0.0)


class ScaleAndZoomTests(unittest.TestCase):
    def test_bands_and_layer_visibility(self):
        self.assertEqual([radarmodel.band_for(r) for r in (2, 15, 16, 80, 81, 400, 401, 1500)],
                         ["airport", "airport", "terminal", "terminal", "area", "area", "regional", "regional"])
        self.assertTrue(radarmodel.layer_visible("land", 2))
        self.assertTrue(radarmodel.layer_visible("land_detail", 250))
        self.assertFalse(radarmodel.layer_visible("land_detail", 301))
        self.assertTrue(radarmodel.layer_visible("gameplay_fixes", 100))
        self.assertFalse(radarmodel.layer_visible("gameplay_fixes", 1000))
        self.assertFalse(radarmodel.layer_visible("neighbour_fir_labels", 40))
        self.assertTrue(radarmodel.layer_visible("neighbour_fir_labels", 300))
        for band_range in (5, 40, 200, 1000):
            self.assertTrue(radarmodel.layer_visible("fir_controlling", band_range))
            self.assertTrue(radarmodel.layer_visible("control_area", band_range))
        with self.assertRaises(ValueError):
            radarmodel.layer_visible("sectors", 10)
        self.assertEqual(radarmodel.simplify_level(2, 800), 0)
        levels = [radarmodel.simplify_level(r, 800) for r in (2, 40, 170, 400, 1500)]
        self.assertEqual(levels, sorted(levels))                    # coarser as the view widens
        self.assertEqual(levels[-1], 2)                             # 1500 NM on 368 px: ~4 NM per pixel
        self.assertEqual(radarmodel.simplify_level(1500, 200), len(SIMPLIFY_NM) - 1)

    def test_scope_zoom_limits_come_from_the_scope_extent(self):
        tower = radarmodel.zoom_limits("tower", 10, 14.0, minimum_nm=1)
        approach = radarmodel.zoom_limits("approach", 45, 40.0)
        enroute = radarmodel.zoom_limits("enroute", 170, 150.0)
        fir = radarmodel.zoom_limits("enroute", 170, 150.0, fir_extent_nm=480.0)
        self.assertEqual((tower.minimum_nm, tower.maximum_nm), (1, 56))
        self.assertEqual((approach.minimum_nm, approach.maximum_nm), (3, 200))
        self.assertEqual(enroute.maximum_nm, 400)                   # floor: a circle alone is small
        self.assertEqual(fir.maximum_nm, 1200)
        self.assertIn("controlling FIR", fir.basis)
        self.assertEqual(radarmodel.zoom_limits("enroute", 170, 150.0, fir_extent_nm=5000.0).maximum_nm, 1500)
        legacy = radarmodel.zoom_limits(None, 40)
        self.assertEqual((legacy.minimum_nm, legacy.maximum_nm), (5, 120))

    def test_fir_extent(self):
        self.assertAlmostEqual(radarmodel.fir_extent_nm([[[(3.0, 4.0), (0.0, 1.0)]]]), 5.0)


class OwnershipTests(unittest.TestCase):
    def test_classes_tags_and_label_detail(self):
        own = radarmodel.ownership
        self.assertEqual(own("OWNED", 500, 150), radarmodel.CONTROLLED)
        self.assertEqual(own("PENDING", 170, 150), radarmodel.INBOUND)
        self.assertEqual(own("RELEASED", 140, 150), radarmodel.TRANSFERRED)
        self.assertEqual(own("RELEASED", 200, 150), radarmodel.OUTSIDE)
        self.assertEqual(set(radarmodel.OWNERSHIP_TAGS.values()), {"", "HO", "XFR", "OUT"})
        detail = radarmodel.label_detail
        self.assertEqual(detail("area", radarmodel.CONTROLLED, False), "full")
        self.assertEqual(detail("area", radarmodel.OUTSIDE, False), "short")
        self.assertEqual(detail("regional", radarmodel.CONTROLLED, False), "callsign")
        self.assertEqual(detail("regional", radarmodel.OUTSIDE, False), "none")
        self.assertEqual(detail("regional", radarmodel.OUTSIDE, True), "full")

    def test_display_only_traffic_is_visible_but_not_controllable_or_counted(self):
        sim = session()
        sim.aircraft.clear()
        sim.next_supplemental_seconds = 10**9
        sim.emergency_at = -1
        plane = sim.spawn("departure", prefill=0.5)
        self.assertIsNotNone(plane)
        sim._transfer(plane, plane.unit_to, kind=None, manual=True)
        radius = sim.area_radius
        bearing = math.atan2(plane.x, plane.y)
        plane.x, plane.y = math.sin(bearing) * (radius + 60), math.cos(bearing) * (radius + 60)
        plane.heading = plane.assigned_heading = math.degrees(bearing) % 360
        self.assertTrue(sim.display_only(plane))
        self.assertNotIn(plane, sim.separation_traffic())
        for command in (lambda: sim.issue_heading(plane.callsign, 90), lambda: sim.issue_altitude(plane.callsign, 20000),
                        lambda: sim.issue_speed(plane.callsign, 250), lambda: sim.accept_handoff(plane.callsign)):
            with self.assertRaises(ValueError):
                command()
        sim.elapsed_seconds += 3 - sim.elapsed_seconds % 3
        sim._cleanup()
        self.assertIn(plane, sim.aircraft)                     # kept on the display while it flies away
        plane.x, plane.y = math.sin(bearing) * (sim.radar_coverage_nm + 5), math.cos(bearing) * (sim.radar_coverage_nm + 5)
        sim._cleanup()
        self.assertNotIn(plane, sim.aircraft)                  # beyond the radar coverage it is dropped

    def test_inbound_released_aircraft_is_still_removed_as_before(self):
        sim = session()
        sim.aircraft.clear()
        plane = sim.spawn("departure", prefill=0.5)
        sim._transfer(plane, plane.unit_to, kind=None, manual=True)
        bearing = math.atan2(plane.x, plane.y)
        plane.x, plane.y = math.sin(bearing) * (sim.area_radius + 60), math.cos(bearing) * (sim.area_radius + 60)
        plane.heading = (math.degrees(bearing) + 180) % 360           # flying back towards the area
        sim.elapsed_seconds += 3 - sim.elapsed_seconds % 3
        sim._cleanup()
        self.assertNotIn(plane, sim.aircraft)

    def test_session_exposes_data_driven_fir_context(self):
        sim = session(airport="EGLL")
        self.assertEqual(sim.controlling_fir.id, "EGTT")
        self.assertEqual({fir.id for fir in sim.neighbour_firs}, {fir.id for fir in DATA.neighbours("EGTT")})
        self.assertEqual(session(airport="SBGR").neighbour_firs, [])


if __name__ == "__main__":
    unittest.main()
