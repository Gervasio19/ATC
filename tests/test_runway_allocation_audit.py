"""Global runway allocation audit (2026-11-25): physical runway identification, runway relationships, DEP/ARR
selection rules, automatic/manual switching, the configuration panel and close-parallel operations at every
playable airport (the 14 with real runway geometry at Tower). Data-driven: the expected relationships come from
the validated runway geometry and are checked against it, never derived from designators.
"""
import itertools
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

from atc import runway_config as rc
from atc.config import SessionConfig, hubs
from atc.persistence import load_session, save_session
from atc.session import PositionSession, tower_layout_status

SETTINGS = rc.DEFAULT_SETTINGS

# Physical runway pairs that are not independent, from the audit (docs/reports/2026-11-25-runway-allocation-audit.md).
# Every other pair of usable runways at these airports is independent (>= 760 m).
CLOSE_PARALLEL = {
    "VVTS": {("07L/25R", "07R/25L")},
    "VVNB": {("11L/29R", "11R/29L")},
    "SBGR": {("10L/28R", "10R/28L")},
    "VIDP": {("11L/29R", "11R/29L")},
    "KATL": {("08L/26R", "08R/26L")},
    "EDDF": {("07C/25C", "07R/25L")},
}
DEPENDENT = {
    "RJTT": {("04/22", "16R/34L")},                                  # crossing
    "VIDP": {("09/27", "10/28")},                                    # converging, 437 m
    "EDDF": {("07C/25C", "18/36"), ("07R/25L", "18/36")},            # 620 m / 584 m, 70 degrees
    "KJFK": {("04R/22L", "13L/31R"), ("04R/22L", "13R/31L")},        # about 240 m, perpendicular
    "YSSY": {("07/25", "16R/34L")},                                  # crossing
}
PLAYABLE = ["VVTS", "VVNB", "WSSS", "VTBS", "VHHH", "RJTT", "VIDP", "EGLL", "EDDF", "KJFK", "KATL", "YSSY", "FAOR",
            "SBGR"]


def tower(icao, **values):
    return PositionSession(SessionConfig(position="tower", airport=icao, seed=values.pop("seed", 5), **values))


def quiet(sim):
    sim.aircraft.clear()
    sim.pending_readbacks.clear()
    sim.next_supplemental_seconds = 10**9
    sim.emergency_at = sim.weather_shift_at = -1
    if sim.real_layout:
        sim.ground.states.clear()
    return sim


_SESSIONS: dict = {}


def session(icao):
    if icao not in _SESSIONS:
        _SESSIONS[icao] = tower(icao)
    return _SESSIONS[icao]


def number(end):
    return int("".join(c for c in end if c.isdigit()))


def suffix(end):
    return end.lstrip("0123456789")


class PlayableAirportsTests(unittest.TestCase):
    def test_the_fourteen_playable_airports(self):
        playable = [hub["icao"] for hub in hubs() if tower_layout_status(hub["icao"])[0]]
        self.assertEqual(sorted(playable), sorted(PLAYABLE))


class PhysicalIdentificationTests(unittest.TestCase):
    """Runway ends pair into physical runways by geometry; designators agree with that geometry."""

    def test_reciprocal_ends_and_left_right_sides(self):
        for icao in PLAYABLE:
            sim = session(icao)
            infos = sim.runway_end_infos()
            with self.subTest(icao=icao):
                for info in infos:
                    opposite = sim.opposite_end(info.end)
                    # Reciprocal: designators 18 apart, L<->R, C<->C; the far end is the opposite threshold.
                    self.assertEqual((number(info.end) + 17) % 36 + 1, number(opposite), info.end)
                    self.assertEqual({"L": "R", "R": "L", "C": "C", "": ""}[suffix(info.end)], suffix(opposite))
                    self.assertEqual(sim.runway_id(opposite), info.runway)
                    self.assertEqual(info.far_end, sim.surface.threshold_xy(opposite))
                    self.assertAlmostEqual(abs((sim.runway_headings[opposite] - info.heading + 180) % 360 - 180),
                                           180.0, delta=1.0)
                for a, b in itertools.combinations(infos, 2):
                    if a.runway == b.runway or not rc.parallel(a, b, SETTINGS):
                        continue
                    if abs((a.heading - b.heading + 180) % 360 - 180) > 90:
                        continue                                 # compare ends pointing the same way
                    sa, sb = suffix(a.end), suffix(b.end)
                    if not sa or not sb or sa == sb:
                        continue
                    # b lies to the right of a (looking along a's heading) exactly when its letter says so.
                    h = math.radians(a.heading)
                    right = (math.cos(h), -math.sin(h))
                    mid = lambda e: ((e.threshold[0] + e.far_end[0]) / 2, (e.threshold[1] + e.far_end[1]) / 2)
                    side = (mid(b)[0] - mid(a)[0]) * right[0] + (mid(b)[1] - mid(a)[1]) * right[1]
                    self.assertEqual(side > 0, "LCR".index(sb) > "LCR".index(sa), (a.end, b.end))

    def test_runway_relationships_match_the_audit(self):
        for icao in PLAYABLE:
            sim = session(icao)
            by_runway = {}
            for info in sim.runway_end_infos():
                by_runway.setdefault(info.runway, info)
            for first, second in itertools.combinations(sorted(by_runway), 2):
                pair = (first, second)
                expected = (rc.CLOSE_PARALLEL if pair in CLOSE_PARALLEL.get(icao, set())
                            else rc.DEPENDENT if pair in DEPENDENT.get(icao, set()) else rc.INDEPENDENT)
                with self.subTest(icao=icao, pair=pair):
                    self.assertEqual(rc.relation(by_runway[first], by_runway[second], SETTINGS), expected)


class SelectionRulesTests(unittest.TestCase):
    """Every DEP/ARR pairing at every airport is allowed or refused according to the runway relationship."""

    def test_every_departure_arrival_pairing_at_every_airport(self):
        for icao in PLAYABLE:
            sim = session(icao)
            infos = sim.runway_end_infos()
            for dep, arr in itertools.product(infos, infos):
                result = sim._validate_roles([dep.end], [arr.end])
                relation = rc.relation(dep, arr, SETTINGS)
                if dep.end == arr.end:
                    allowed = True                                   # mixed operations on one runway end
                elif relation == rc.SAME_RUNWAY:
                    allowed = False                                  # reciprocal ends: one direction per runway
                elif rc.opposed(dep, arr, SETTINGS) or relation == rc.DEPENDENT:
                    allowed = False
                else:
                    allowed = True                                   # independent, or close parallel segregated
                with self.subTest(icao=icao, dep=dep.end, arr=arr.end):
                    self.assertEqual(result.configuration is not None, allowed, result.errors)

    def test_close_parallels_never_carry_the_same_role_on_both(self):
        for icao, pairs in CLOSE_PARALLEL.items():
            sim = session(icao)
            infos = sim.runway_end_infos()
            for first, second in pairs:
                a = next(i for i in infos if i.runway == first)
                b = next(i for i in infos if i.runway == second and not rc.opposed(a, i, SETTINGS))
                with self.subTest(icao=icao, pair=(a.end, b.end)):
                    for departure, arrival in (([a.end, b.end], [a.end]), ([a.end], [a.end, b.end]),
                                               ([a.end, b.end], [b.end])):
                        result = sim._validate_roles(departure, arrival)
                        self.assertIsNone(result.configuration)
                        self.assertIn("segregated", " ".join(result.errors))
                    self.assertIsNotNone(sim._validate_roles([a.end], [b.end]).configuration)
                    self.assertIsNotNone(sim._validate_roles([b.end], [a.end]).configuration)

    def test_vvts_examples(self):
        sim = quiet(tower("VVTS"))
        sim.set_runway_configuration(["25L"], ["25R"])
        self.assertEqual((sim.departure_runways, sim.arrival_runways), (["25L"], ["25R"]))
        sim.set_runway_configuration(["25L"], ["25L"])
        self.assertEqual((sim.departure_runways, sim.arrival_runways), (["25L"], ["25L"]))
        for arrival, text in ((["07R"], "both directions"), (["07L"], "opposite directions")):
            with self.assertRaisesRegex(ValueError, text):
                sim.set_runway_configuration(["25L"], arrival)
        self.assertEqual((sim.departure_runways, sim.arrival_runways), (["25L"], ["25L"]))   # unchanged

    def test_panel_reasons_follow_the_configuration_in_use(self):
        sim = quiet(tower("VVTS"))
        sim.set_runway_configuration(["25L"], ["25R"])
        rows = {row["end"]: row for row in sim.runway_status()}
        self.assertIn("segregated", rows["25L"]["reasons"]["arrival"])        # ARR on both: refused
        self.assertIn("both directions", rows["07R"]["reasons"]["departure"])
        self.assertIn("both directions", rows["07L"]["reasons"]["arrival"])           # 25R's runway, reversed
        sim.set_runway_configuration(["25L"], ["25L"])
        rows = {row["end"]: row for row in sim.runway_status()}
        # 25L serves both roles, so 25R cannot be added to either role: the reason explains segregated use.
        self.assertIn("segregated", rows["25R"]["reasons"]["arrival"])
        self.assertIn("segregated", rows["25R"]["reasons"]["departure"])


class AutomaticAllocationTests(unittest.TestCase):
    def test_lone_runway_airports_pair_with_a_close_parallel(self):
        for icao in ("VVTS", "VVNB", "SBGR"):
            for density in ("low", "medium", "high", "very_high"):
                sim = tower(icao, density=density)
                config = sim.runway_configuration()
                infos = {info.end: info for info in sim.runway_end_infos()}
                with self.subTest(icao=icao, density=density):
                    self.assertEqual((len(config.departure), len(config.arrival)), (1, 1))
                    dep, arr = infos[config.departure[0]], infos[config.arrival[0]]
                    self.assertEqual(rc.relation(dep, arr, SETTINGS), rc.CLOSE_PARALLEL)
                    self.assertGreaterEqual(dep.length_m, arr.length_m)            # departures on the longer runway
        self.assertEqual(tower("VVTS").configuration_text(), "DEP 25L · ARR 25R")

    def test_close_parallel_pairing_respects_the_wind(self):
        sim = quiet(tower("VVTS"))
        for preset in ("fair_a", "fair_b", "rain", "fog"):
            sim.set_weather(preset)
            config = sim.runway_configuration()
            heading = {round(sim.runway_headings[end]) for end in config.ends}
            with self.subTest(preset=preset):
                self.assertEqual(len(heading), 1)                                    # one flow
                self.assertTrue(set(config.departure).isdisjoint(config.arrival))

    def test_single_runway_airport_unchanged(self):
        sim = tower("VHHH")
        self.assertEqual(sim.runway_configuration().departure, sim.runway_configuration().arrival)


class AutomaticManualSwitchingTests(unittest.TestCase):
    def test_each_role_switches_independently_at_every_airport(self):
        for icao in PLAYABLE:
            sim = quiet(tower(icao))
            auto = sim.runway_configuration()
            with self.subTest(icao=icao):
                dep = auto.departure[0]
                sim.set_runway_roles("departure", [dep])
                self.assertEqual((sim.runway_mode("departure"), sim.runway_mode("arrival")), ("manual", "automatic"))
                arr = sim.arrival_runways[0]
                sim.set_runway_roles("arrival", [arr])
                self.assertEqual((sim.runway_mode("departure"), sim.runway_mode("arrival")), ("manual", "manual"))
                manual = sim.runway_configuration()
                for preset in ("fair_b", "rain", "fog", "fair_a"):              # manual persists through weather
                    sim.set_weather(preset)
                    self.assertEqual(sim.runway_configuration(), manual)
                    self.assertEqual(sim.runway_manual, {"departure": [dep], "arrival": [arr]})
                sim.set_runway_roles("departure", None)                           # DEP back to automatic only
                self.assertEqual((sim.runway_mode("departure"), sim.runway_mode("arrival")), ("automatic", "manual"))
                self.assertEqual(sim.arrival_runways, [arr])
                sim.set_runway_roles("arrival", None)
                self.assertEqual((sim.runway_mode("departure"), sim.runway_mode("arrival")), ("automatic", "automatic"))
                self.assertEqual(sim.runway_configuration(), sim._desired_configuration()[0])

    def test_modes_survive_save_and_load_at_close_parallel_airports(self):
        for icao in ("VVTS", "VVNB", "SBGR", "KATL", "EDDF", "VIDP"):
            sim = quiet(tower(icao))
            auto = sim.runway_configuration()
            infos = {info.end: info for info in sim.runway_end_infos()}
            # A segregated close-parallel pair, chosen manually for both roles (arrivals on the partner).
            dep = auto.departure[0]
            partner = next((e for e in sim.close_parallel_ends(dep)
                            if not rc.opposed(infos[dep], infos[e], SETTINGS)), None)
            arrival = [partner] if partner else list(auto.arrival)
            sim.set_runway_configuration([dep], arrival)
            with self.subTest(icao=icao), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "roles.atc"
                save_session(sim, path, {})
                restored = quiet(tower(icao))
                load_session(restored, path)
                self.assertEqual(restored.runway_configuration(), sim.runway_configuration())
                self.assertEqual(restored.runway_manual, sim.runway_manual)
                # One role manual, one automatic.
                sim.set_runway_roles("arrival", None)
                save_session(sim, path, {})
                restored = quiet(tower(icao))
                load_session(restored, path)
                self.assertEqual((restored.runway_mode("departure"), restored.runway_mode("arrival")),
                                 ("manual", "automatic"))
                self.assertEqual(restored.runway_configuration(), sim.runway_configuration())

    def test_saved_same_role_on_close_parallels_is_refused(self):
        sim = quiet(tower("VVTS"))
        sim.set_runway_configuration(["25L"], ["25R"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "roles.atc"
            save_session(sim, path, {})
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["simulation"]["session"]["runway_roles"]["arrival"] = ["25R", "25L"]
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(Exception):
                load_session(quiet(tower("VVTS")), path)

    def test_closure_of_one_close_parallel_falls_back_and_reopening_recovers(self):
        sim = quiet(tower("VVTS"))
        auto = sim.runway_configuration()
        self.assertEqual((auto.departure, auto.arrival), (("25L",), ("25R",)))
        sim.close_runway("07L/25R")
        self.assertEqual((sim.departure_runways, sim.arrival_runways), (["25L"], ["25L"]))
        sim.reopen_runway("07L/25R")
        self.assertEqual(sim.runway_configuration(), auto)
        sim.set_runway_configuration(["25L"], ["25R"])
        sim.close_runway("07L/25R")                                  # manual ARR lost its runway: automatic again
        self.assertEqual(sim.runway_mode("arrival"), "automatic")
        self.assertEqual(sim.arrival_runways, ["25L"])


class DependentDepartureTests(unittest.TestCase):
    """Close parallels in segregated use: take-off waits while an arrival to the parallel is on short final."""

    def _setup(self):
        sim = quiet(tower("VVTS", seed=6))
        sim.set_runway_configuration(["25L"], ["25R"])
        arrival = None
        while arrival is None:
            arrival = sim.spawn("arrival", prefill=0.2)
        departure = None
        while departure is None:
            departure = sim.spawn("departure", prefill=0.5)
        arrival.control = departure.control = "OWNED"
        return sim, arrival, departure

    def test_take_off_waits_for_a_close_parallel_arrival_on_short_final(self):
        sim, arrival, departure = self._setup()
        self.assertEqual(arrival.approach_runway, "25R")
        departure.surface_runway, departure.phase = "25L", "HOLD SHORT"
        sim.ground.states.pop(departure.callsign, None)
        hold = SETTINGS["close_parallel_departure_hold_nm"]
        arrival.x, arrival.y = sim.final_point("25R", hold - 0.5)
        arrival.established = True
        with self.assertRaisesRegex(ValueError, "close parallel runway 25R"):
            sim._runway_checks(departure, "clear for take-off")
        sim._runway_checks(departure, "line up")                        # line-up and wait is still allowed
        arrival.x, arrival.y = sim.final_point("25R", hold + 1.5)          # further out: take-off allowed
        self.assertEqual(sim._runway_checks(departure, "clear for take-off"), "25L")

    def test_independent_runways_have_no_departure_hold(self):
        sim = quiet(tower("EGLL"))
        dep, arr = sim.departure_runways[0], sim.arrival_runways[0]
        self.assertEqual(sim.close_parallel_ends(dep), [])
        self.assertEqual(sim.close_parallel_ends(arr), [])

    def test_segregated_close_parallels_end_to_end(self):
        """VVTS DEP 25L / ARR 25R for 15 minutes with a controller that grants every request: take-offs only from
        25L, landings only on 25R, no take-off cleared with a 25R arrival inside the hold distance, no ground
        separation infringement."""
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import measure_tower
        sim = PositionSession(SessionConfig(position="tower", airport="VVTS", seed=7, density="high", mode="arcade"))
        sim.set_runway_configuration(["25L"], ["25R"])
        hold = SETTINGS["close_parallel_departure_hold_nm"]
        takeoffs, landings, rolling, landed, final = [], [], set(), set(), {}
        original = sim.clear_takeoff

        def checked(callsign):
            text = original(callsign)
            for plane in sim.aircraft:
                if plane.movement_domain == "AIR" and plane.established and plane.approach_runway == "25R":
                    self.assertGreater(sim.final_geometry("25R", plane.x, plane.y)[0], hold)
            return text
        sim.clear_takeoff = checked
        for _ in range(900):
            measure_tower.controller(sim)
            sim.tick()
            for plane in sim.aircraft:
                if plane.movement_domain == "AIR" and plane.approach_runway:
                    final[plane.callsign] = plane.approach_runway
                if plane.phase == "TAKEOFF ROLL" and plane.callsign not in rolling:
                    rolling.add(plane.callsign)
                    takeoffs.append(plane.surface_runway)
                if plane.phase == "ROLLOUT" and plane.callsign not in landed:
                    landed.add(plane.callsign)
                    landings.append(final.get(plane.callsign))
        self.assertTrue(takeoffs and landings, (takeoffs, landings))
        self.assertEqual(set(takeoffs), {"25L"})
        self.assertEqual(set(landings), {"25R"})


class StandSpawnTests(unittest.TestCase):
    """Found by the SBGR benchmark of this audit: a departure was spawned at a stand 32 m from an aircraft that
    had just left the neighbouring stand (pre-existing gap, exposed by the new segregated traffic)."""

    def test_departure_is_not_spawned_inside_a_moving_aircraft_envelope(self):
        sim = quiet(tower("SBGR", seed=7))
        leaver = None
        while leaver is None:
            leaver = sim.spawn("departure")
        leaver.control = "OWNED"
        sim.issue_taxi(leaver.callsign)
        state = sim.ground.states[leaver.callsign]
        for _ in range(120):
            sim.tick()
            if state.progress_nm * 1852 > 25:
                break
        self.assertGreater(state.progress_nm * 1852, 25)
        rules = sim.ground.separation
        pose, fp = sim.ground.pose_of(leaver), sim._footprint(leaver)
        variant = sim.aircraft_variants[leaver.aircraft_variant_id]
        blocked = clear = 0
        for stand in sim.surface.operational_stands():
            node = sim.surface.nodes[stand.node]
            heading = sim._stand_heading(stand.id, sim.departure_runways[0])
            mine = sim.ground._pose_straight(node.x, node.y, heading)
            inside = rules.margin_m(mine, rules.footprint(variant), pose, fp) < 0
            self.assertEqual(sim._stand_clear_of_traffic(stand.id, variant, heading), not inside, stand.id)
            blocked += inside
            clear += not inside
        self.assertGreater(clear, 0)
        # Every departure spawned now keeps the separation minimum from the moving aircraft.
        for _ in range(12):
            plane = sim.spawn("departure")
            if plane is not None:
                margin = rules.margin_m(sim.ground._pose_straight(plane.x, plane.y, plane.heading),
                                        sim._footprint(plane), sim.ground.pose_of(leaver), fp)
                self.assertGreaterEqual(margin, 0, plane.callsign)


class PanelAndSelectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_automatic_can_be_switched_off_and_survives_the_periodic_refresh(self):
        from atc.ui.runway_panel import RunwayPanel
        sim = quiet(tower("VVTS"))
        panel = RunwayPanel(sim)
        self.assertTrue(panel.automatic["departure"].isChecked())
        panel.automatic["departure"].setChecked(False)
        for _ in range(3):
            panel.refresh()                                              # the workstation's 1 s refresh
        self.assertFalse(panel.automatic["departure"].isChecked())
        self.assertTrue(panel.boxes["departure"]["25L"].isEnabled())
        self.assertTrue(panel.boxes["departure"]["25L"].isChecked())        # starts from the runway in use
        self.assertEqual(sim.runway_mode("departure"), "automatic")        # nothing applied yet
        panel.apply()
        self.assertFalse(panel.draft)
        self.assertEqual((sim.runway_mode("departure"), sim.runway_mode("arrival")), ("manual", "automatic"))
        panel.refresh()
        self.assertFalse(panel.automatic["departure"].isChecked())
        self.assertTrue(panel.automatic["arrival"].isChecked())
        # Back to automatic for departures only.
        panel.automatic["departure"].setChecked(True)
        panel.apply()
        self.assertEqual((sim.runway_mode("departure"), sim.runway_mode("arrival")), ("automatic", "automatic"))

    def test_manual_segregated_selection_through_the_panel(self):
        from atc.ui.runway_panel import RunwayPanel
        sim = quiet(tower("VVTS"))
        sim.set_runway("25L")
        panel = RunwayPanel(sim)
        panel.automatic["departure"].setChecked(False)
        panel.automatic["arrival"].setChecked(False)
        panel.boxes["arrival"]["25L"].setChecked(False)
        panel.boxes["arrival"]["25R"].setChecked(True)
        panel.refresh()
        self.assertTrue(panel.boxes["arrival"]["25R"].isChecked())       # the draft survives a refresh
        panel.apply()
        self.assertEqual((sim.departure_runways, sim.arrival_runways), (["25L"], ["25R"]))
        # A refused draft is kept for correction; Revert discards it.
        panel.boxes["arrival"]["25L"].setChecked(True)
        panel.apply()
        self.assertIn("segregated", panel.message.text())
        self.assertTrue(panel.draft and panel.boxes["arrival"]["25L"].isChecked())
        self.assertEqual(sim.arrival_runways, ["25R"])
        panel.revert()
        self.assertFalse(panel.boxes["arrival"]["25L"].isChecked())

    def test_top_bar_selector_matches_the_role_modes(self):
        sim = quiet(tower("VVTS"))
        self._selector_check(sim)

    def _selector_check(self, sim):
        from PySide6.QtWidgets import QComboBox
        from atc.ui import workstation as ws

        class Stub:                                      # the selector logic only needs these attributes
            MANUAL_ROLES = ws.Workstation.MANUAL_ROLES
            _runway_select_items = ws.Workstation._runway_select_items
            _fill_runway_select = ws.Workstation._fill_runway_select

            def __init__(self, simulation):
                from PySide6.QtWidgets import QPushButton
                self.sim, self.runway_select, self.runway_panel_button = simulation, QComboBox(), QPushButton()
        stub = Stub(sim)
        stub._fill_runway_select()
        self.assertIsNone(stub.runway_select.currentData())                          # automatic
        sim.set_runway_roles("departure", ["25L"])
        stub._fill_runway_select()
        self.assertEqual(stub.runway_select.currentData(), Stub.MANUAL_ROLES)
        self.assertIn("DEP 25L manual", stub.runway_select.currentText())
        self.assertIn("ARR 25R auto", stub.runway_select.currentText())
        sim.set_runway("25L")
        stub._fill_runway_select()
        self.assertEqual(stub.runway_select.currentData(), "25L")
        sim.set_runway(None)
        stub._fill_runway_select()
        self.assertIsNone(stub.runway_select.currentData())


if __name__ == "__main__":
    unittest.main()
