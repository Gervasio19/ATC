"""User-interface tests run on Qt's offscreen platform: navigation, setup, settings, themes, zoom, help."""
import math
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_HOME = tempfile.mkdtemp(prefix="atc-ui-test-")
os.environ["ATC_SIMULATOR_HOME"] = _HOME

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from atc.audio import NullBackend  # noqa: E402
from atc.config import SessionConfig  # noqa: E402
from atc.persistence import save_session  # noqa: E402
from atc.session import PositionSession  # noqa: E402
from atc.settings import RADAR_THEMES, Settings  # noqa: E402
from atc.simulation import Simulation  # noqa: E402
from atc.ui import MainWindow  # noqa: E402
from atc.ui.help_content import TOPICS, topic_html  # noqa: E402
from atc.ui.theme import THEMES, TRACK_STATES, stylesheet  # noqa: E402
from atc.ui.tutorial import STEPS  # noqa: E402
from atc.ui.workstation import Workstation  # noqa: E402
from atc.viewmath import colour_distance, contrast_ratio, step_range, zoom_label, zoom_ladder, zoom_percent  # noqa: E402

APP = QApplication.instance() or QApplication([])


def make_window(name: str = "settings.json") -> MainWindow:
    Workstation.show_briefing = lambda self: None       # the modal briefing would block a headless run
    window = MainWindow(Settings(Path(_HOME) / name), NullBackend())
    window._confirm_replace = lambda: True
    window.resize(1400, 880)
    window.show()
    APP.processEvents()
    return window


class ViewMathTests(unittest.TestCase):
    def test_zoom_labels_are_integers_and_distinct_for_every_step(self):
        for default in (10, 40, 45, 120, 150, 170):
            ladder = zoom_ladder(default)
            self.assertIn(default, ladder)
            self.assertEqual(ladder, sorted(set(ladder)))
            self.assertTrue(all(isinstance(step, int) for step in ladder))
            labels = [zoom_label(default, step) for step in ladder]
            self.assertEqual(len(labels), len(set(labels)), f"ambiguous zoom labels for {default}")
            percents = [zoom_percent(default, step) for step in ladder]
            self.assertEqual(len(percents), len(set(percents)))
            for text in labels:
                self.assertNotIn(".", text)
                self.assertRegex(text, r"^RANGE \d+ NM · \d+%$")
            self.assertEqual(zoom_label(default, default), f"RANGE {default} NM · 100%")

    def test_zoom_steps_move_one_ladder_position_and_clamp(self):
        ladder = zoom_ladder(40)
        index = ladder.index(40)
        self.assertEqual(step_range(40, 1, ladder), ladder[index - 1])
        self.assertEqual(step_range(40, -1, ladder), ladder[index + 1])
        self.assertEqual(step_range(40, 99, ladder), ladder[0])
        self.assertEqual(step_range(40, -99, ladder), ladder[-1])


class ThemeTests(unittest.TestCase):
    def test_three_complete_themes_with_readable_and_distinct_track_colours(self):
        self.assertEqual(set(THEMES), set(RADAR_THEMES))
        self.assertEqual(len(THEMES), 3)
        keys = set(THEMES["dark"]["radar"])
        for name, palette in THEMES.items():
            with self.subTest(theme=name):
                radar, chrome = palette["radar"], palette["chrome"]
                self.assertEqual(set(radar), keys)
                self.assertEqual(set(chrome), set(THEMES["dark"]["chrome"]))
                for state in (*TRACK_STATES, "label", "route"):
                    self.assertGreaterEqual(contrast_ratio(radar[state], radar["bg"]), 4.5, state)
                for state in ("grid_text", "fix_text", "label_dim"):
                    self.assertGreaterEqual(contrast_ratio(radar[state], radar["bg"]), 3.0, state)
                self.assertGreaterEqual(contrast_ratio(chrome["text"], chrome["panel"]), 7.0)
                self.assertGreaterEqual(contrast_ratio(chrome["accent_text"], chrome["accent"]), 4.5)
                important = ("arrival", "departure", "overflight", "selected", "conflict", "loss", "emergency", "handoff")
                for index, first in enumerate(important):
                    for second in important[index + 1:]:
                        if {first, second} == {"selected", "conflict"}:
                            continue    # both warm on purpose; shape (ring vs dashed line) separates them
                        self.assertGreater(colour_distance(radar[first], radar[second]), 60, f"{first}/{second}")
                self.assertIn(chrome["window"], stylesheet(name))
        backgrounds = {palette["radar"]["bg"] for palette in THEMES.values()}
        self.assertEqual(len(backgrounds), 3)
        self.assertNotEqual(THEMES["dark"]["radar"]["arrival"], THEMES["green"]["radar"]["arrival"])


class MainWindowTests(unittest.TestCase):
    def setUp(self):
        self.window = make_window(f"{self.id().rsplit('.', 1)[-1]}.json")

    def tearDown(self):
        if self.window.workstation.active:
            self.window.workstation.end()
        self.window.close()
        APP.processEvents()

    def page(self):
        return self.window.stack.currentWidget()

    def test_application_starts_on_the_main_menu_with_working_navigation(self):
        window = self.window
        self.assertIs(self.page(), window.menu)
        self.assertFalse(window.menu.continue_button.isVisible())
        self.assertTrue(window.menu.first_run.isVisible())
        labels = {button.text() for button in window.menu.findChildren(QPushButton)}
        for expected in ("New session", "Load session…", "Guided tutorial", "Help", "Settings", "About", "Exit"):
            self.assertIn(expected, labels)
        for signal, target in ((window.menu.new_requested, window.setup),
                               (window.menu.settings_requested, window.settings_page),
                               (window.menu.help_requested, window.help),
                               (window.menu.about_requested, window.about)):
            signal.emit()
            self.assertIs(self.page(), target)
            target.back_requested.emit()
            self.assertIs(self.page(), window.menu)

    def test_setup_selections_become_the_running_simulation_configuration(self):
        window = self.window
        window.menu.new_requested.emit()
        setup = window.setup
        setup.mode.select("realistic")
        setup.position.select("enroute")
        setup._fill_airports()
        setup.airport.setCurrentIndex(setup.airport.findData("EGLL"))
        setup.difficulty.select("hard")
        setup.density.select("very_high")
        setup.weather.setCurrentIndex(setup.weather.findData("rain"))
        setup.time_of_day.setCurrentIndex(setup.time_of_day.findData("night"))
        setup.duration.setCurrentIndex(setup.duration.findData(30))
        setup.random_seed.setChecked(False)
        setup.seed.setValue(4242)
        setup.switches["emergencies"].setCurrentIndex(2)       # Off
        setup.numbers["traffic_rate"][0].setChecked(True)
        setup.numbers["traffic_rate"][1].setValue(1.5)
        setup._update_summary()
        self.assertIn("London Control", setup.summary_title.text())
        self.assertIn("all manual", setup.summary_text.text())
        setup.start_button.click()
        APP.processEvents()
        self.assertIs(self.page(), window.workstation)
        sim = window.workstation.sim
        self.assertIsInstance(sim, PositionSession)
        self.assertEqual(sim.config, SessionConfig(position="enroute", airport="EGLL", mode="realistic", difficulty="hard",
                                                   density="very_high", seed=4242, weather="rain", time_of_day="night",
                                                   duration_min=30, overrides={"emergencies": False, "traffic_rate": 1.5}))
        self.assertEqual(sim.rules["traffic_rate"], 1.5)
        self.assertFalse(sim.rules["emergencies"])
        self.assertEqual(sim.settings["horizontal_separation_nm"], 5.0)
        self.assertEqual(window.workstation.station_label.text(), "LONDON CONTROL")
        self.assertEqual(window.settings["last_setup"]["airport"], "EGLL")
        self.assertIn("Separation: 5 NM", window.workstation.briefing_html())

    def test_last_setup_is_remembered_and_random_seeds_differ(self):
        window = self.window
        window.setup.position.select("tower")
        window.setup._fill_airports()
        window.setup.airport.setCurrentIndex(window.setup.airport.findData("VVNB"))
        window.setup.start_button.click()
        first_seed = window.workstation.sim.seed
        self.assertEqual(window.workstation.sim.config.airport, "VVNB")
        window.end_session()
        reopened = make_window(window.settings.path.name)
        try:
            self.assertEqual(reopened.setup.position.value(), "tower")
            self.assertEqual(reopened.setup.airport.currentData(), "VVNB")
            reopened.setup.start_button.click()
            self.assertNotEqual(reopened.workstation.sim.seed, first_seed)
        finally:
            reopened.workstation.end()
            reopened.close()

    def test_returning_to_the_menu_keeps_the_session_and_continue_resumes_it(self):
        window = self.window
        window.start_session(SessionConfig(position="approach", seed=3))
        workstation = window.workstation
        for _ in range(5):
            workstation._tick()
        elapsed = workstation.sim.elapsed_seconds
        workstation.menu_requested.emit()
        self.assertIs(self.page(), window.menu)
        self.assertFalse(workstation.timer.isActive())
        self.assertTrue(window.menu.continue_button.isVisible())
        self.assertIn("Ho Chi Minh Approach", window.menu.continue_detail.text())
        self.assertTrue(window.settings.autosave_path.is_file())
        window.menu.continue_requested.emit()
        self.assertIs(self.page(), workstation)
        self.assertTrue(workstation.timer.isActive())
        self.assertEqual(workstation.sim.elapsed_seconds, elapsed)
        workstation.session_ended.emit()
        self.assertIs(self.page(), window.menu)
        self.assertFalse(workstation.active)
        self.assertFalse(window.settings.autosave_path.exists())

    def test_autosave_is_offered_as_continue_after_a_restart(self):
        window = self.window
        window.start_session(SessionConfig(position="tower", airport="WSSS", seed=8))
        for _ in range(12):
            window.workstation._tick()
        snapshot = window.workstation.sim.snapshot()
        window.close()
        reopened = make_window(window.settings.path.name)
        try:
            self.assertTrue(reopened.menu.continue_button.isVisible())
            reopened.menu.continue_requested.emit()
            self.assertIs(reopened.stack.currentWidget(), reopened.workstation)
            self.assertEqual(reopened.workstation.sim.snapshot(), snapshot)
        finally:
            reopened.end_session()
            reopened.close()

    def test_theme_selection_applies_everywhere_and_persists(self):
        window = self.window
        window.menu.settings_requested.emit()
        page = window.settings_page
        for name in ("ocean", "green", "dark", "ocean"):
            page.theme_group.group.button(RADAR_THEMES.index(name)).click()
            self.assertEqual(window.settings["radar_theme"], name)
            self.assertEqual(page.radar.colours, THEMES[name]["radar"])
            self.assertEqual(window.workstation.radar.colours, THEMES[name]["radar"])
            self.assertIn(THEMES[name]["chrome"]["window"], window.styleSheet())
        self.assertIsNotNone(page.radar.simulation)       # live preview shows real traffic
        self.assertFalse(page.radar.grab().toImage().isNull())
        self.assertEqual(Settings(window.settings.path)["radar_theme"], "ocean")

    def test_audio_and_display_settings_persist_and_drive_the_director(self):
        window = self.window
        window.menu.settings_requested.emit()
        page = window.settings_page
        page.sliders["master"].setValue(35)
        page.sliders["alerts"].setValue(60)
        page.toggle_checks["readback"].setChecked(False)
        page.voice_check.setChecked(False)
        page.display_checks["show_trails"].setChecked(False)
        page.label_size.setValue(11)
        stored = Settings(window.settings.path)
        self.assertEqual((stored["audio"]["master"], stored["audio"]["alerts"]), (35, 60))
        self.assertFalse(stored["audio"]["toggles"]["readback"])
        self.assertFalse(stored["audio"]["voice_enabled"])
        self.assertEqual((stored["display"]["show_trails"], stored["display"]["label_size"]), (False, 11))
        self.assertAlmostEqual(window.director.volume("alerts"), 0.35 * 0.6)
        self.assertFalse(window.workstation.radar.display["show_trails"])
        backend = window.director.backend
        page._test("conflict")
        window._pump_audio()
        self.assertEqual(backend.tones[-1][0], "conflict")
        page.mute_check.setChecked(True)
        self.assertEqual(window.director.volume("alerts"), 0.0)

    def test_damaged_settings_file_falls_back_to_defaults(self):
        path = Path(_HOME) / "broken.json"
        path.write_text('{"radar_theme": "purple", "audio": {"master": "loud", "toggles": 5}, "display": []}', encoding="utf-8")
        settings = Settings(path)
        self.assertEqual(settings["radar_theme"], "dark")
        self.assertEqual(settings["audio"]["master"], 80)
        self.assertTrue(settings["audio"]["toggles"]["conflict"])
        self.assertTrue(settings["display"]["show_trails"])

    def test_help_is_reachable_from_the_menu_and_from_a_session(self):
        window = self.window
        window.menu.help_requested.emit()
        self.assertIs(self.page(), window.help)
        self.assertEqual(window.help.topics.count(), len(TOPICS))
        titles = [title for title, _ in TOPICS]
        for needed in ("The screen", "Reading the radar", "Mouse and keyboard", "Commands", "Tower",
                       "Approach / Departure", "En-route / FIR", "Conflicts and separation", "Radio, alerts and sounds"):
            self.assertIn(needed, titles)
        for index in range(len(TOPICS)):
            window.help.topics.setCurrentRow(index)
            self.assertGreater(len(window.help.viewer.toPlainText()), 150)
            self.assertIn("<h2>", topic_html(index, THEMES["dark"]["chrome"]))
        window.help.back_requested.emit()
        window.start_session(SessionConfig(position="tower", seed=2))
        window.workstation.help_requested.emit()
        self.assertIs(self.page(), window.help)
        self.assertEqual(window.help.topics.currentItem().text(), "Tower")
        self.assertFalse(window.workstation.timer.isActive())
        window.help.back_requested.emit()
        self.assertIs(self.page(), window.workstation)
        self.assertTrue(window.workstation.timer.isActive())

    def test_tutorial_starts_can_be_followed_skipped_and_restarted(self):
        window = self.window
        self.assertFalse(window.settings["tutorial_completed"])
        window.menu.tutorial_requested.emit()
        workstation = window.workstation
        coach = workstation.coach
        self.assertIsNotNone(coach)
        self.assertTrue(coach.isVisible())
        self.assertEqual(workstation.sim.config.position, "approach")
        self.assertIn("STEP 1 OF", coach.step_label.text())
        coach.advance()
        coach.advance()
        self.assertEqual(STEPS[coach.index][2], "selected")
        self.assertFalse(coach.completed())
        workstation.select(workstation.sim.aircraft[0].callsign)
        self.assertTrue(coach.completed())
        coach.advance()
        self.assertEqual(STEPS[coach.index][2], "zoomed")
        workstation.radar.zoom(1)
        self.assertTrue(coach.completed())
        coach.back()
        self.assertEqual(STEPS[coach.index][2], "selected")
        coach.finish(mark=True)
        self.assertIsNone(workstation.coach)
        self.assertTrue(Settings(window.settings.path)["tutorial_completed"])
        self.assertTrue(workstation.active)                  # skipping keeps the session playable
        window.leave_workstation()
        self.assertFalse(window.menu.first_run.isVisible())
        window.help.tutorial_requested.emit()                # accessible again later
        self.assertIsNotNone(window.workstation.coach)
        for _ in range(len(STEPS)):
            window.workstation.coach and window.workstation.coach.advance()
        self.assertIsNone(window.workstation.coach)

    def test_legacy_save_files_open_in_the_new_workstation(self):
        path = Path(_HOME) / "legacy.atc"
        legacy = Simulation(game_mode_id="airport")
        save_session(legacy, path, {"selected_callsign": "HVN214"})
        self.window._open(str(path), remember_path=True)
        workstation = self.window.workstation
        self.assertIs(self.page(), workstation)
        self.assertEqual(workstation.selected, "HVN214")
        workstation._tick()
        self.assertEqual(workstation.station_label.text(), "VVTS TOWER")


class WorkstationTests(unittest.TestCase):
    def setUp(self):
        self.window = make_window(f"{self.id().rsplit('.', 1)[-1]}.json")
        self.workstation = self.window.workstation

    def tearDown(self):
        self.workstation.end()
        self.window.close()
        APP.processEvents()

    def start(self, **config):
        values = dict(position="approach", seed=6)
        values.update(config)
        self.window.start_session(SessionConfig(**values))
        APP.processEvents()
        return self.workstation.sim

    def visible_actions(self):
        return {name for name, action in self.workstation.actions.items() if action.isVisible()}

    def test_radar_renders_and_zoom_stays_anchored_under_the_cursor(self):
        sim = self.start()
        radar = self.workstation.radar
        image = radar.grab().toImage()
        colours = {image.pixelColor(x, y).name() for x in range(0, image.width(), 7) for y in range(0, image.height(), 7)}
        self.assertGreater(len(colours), 8)
        self.assertEqual(radar.zoom_text(), "RANGE 45 NM · 100%")
        anchor = QPointF(radar.width() * 0.75, radar.height() * 0.3)
        before = radar.to_world(anchor)
        radar.zoom(2, anchor)
        radar._animation.setCurrentTime(radar._animation.duration())
        after = radar.to_world(anchor)
        self.assertAlmostEqual(before[0], after[0], places=6)
        self.assertAlmostEqual(before[1], after[1], places=6)
        self.assertEqual(radar.target_range, 30)
        self.assertEqual(self.workstation.zoom_label.text(), "RANGE 30 NM · 150%")
        radar.reset_view()
        self.assertEqual((radar.center, radar.target_range), ([0.0, 0.0], 45))
        plane = sim.aircraft[0]
        point = radar.to_screen(plane.x, plane.y)
        radar.grab()
        self.assertEqual(radar._hit(point), plane.callsign)
        self.assertIn(plane.airline, radar._tooltip(plane.callsign))

    def test_selecting_and_instructing_an_aircraft_updates_simulation_log_and_audio(self):
        sim = self.start()
        plane = next(p for p in sim.aircraft if p.control == "OWNED" and p.flow == "ARR")
        self.workstation.radar.aircraft_clicked.emit(plane.callsign)
        self.assertEqual(self.workstation.selected, plane.callsign)
        self.assertEqual(self.workstation.callsign_label.text(), plane.callsign)
        self.assertTrue(self.workstation.heading.isVisible())
        # The straight-in clearance, and (hybrid ILS) the explicit ILS auto-follow clearance.
        self.assertEqual(self.visible_actions(), {"approach", "ils_auto"})
        self.workstation.heading.setValue(275)
        self.workstation._issue_heading()
        self.assertEqual(plane.assigned_heading, 275)
        self.assertEqual(sim.communication_log[-1]["speaker"], "ATC")
        self.assertIn("heading 275", self.workstation.status.text())
        index = self.workstation.altitude.findData(4000)
        self.workstation.altitude.setCurrentIndex(index)
        self.workstation._issue_altitude()
        self.assertEqual(plane.assigned_altitude, 4000)
        for _ in range(8):
            self.workstation._tick()
        self.assertIn("YOU", self.workstation.comms.plain_text())
        self.assertIn(plane.callsign, self.workstation.comms.plain_text())
        backend = self.window.director.backend
        for _ in range(10):
            self.window._pump_audio()
        self.assertTrue(any(callsign == plane.callsign for callsign, _ in backend.spoken))
        self.assertIn("click", [name for name, _ in backend.tones])
        self.workstation.radar.aircraft_clicked.emit("")
        self.assertIsNone(self.workstation.selected)
        self.assertFalse(self.workstation.heading.isVisible())

    def test_invalid_commands_are_explained_instead_of_failing(self):
        sim = self.start(position="tower")
        parked = next(p for p in sim.aircraft if p.phase == "PARKED")
        self.workstation.select(parked.callsign)
        self.assertEqual(self.visible_actions(), {"taxi"})
        self.assertFalse(self.workstation.heading.isVisible())
        self.workstation._run("takeoff", lambda: sim.clear_takeoff(parked.callsign))
        self.assertIn("holding short", self.workstation.status.text())
        self.workstation.actions["taxi"].click()
        self.assertEqual(parked.phase, "TAXIING")

    def test_handoff_offers_appear_in_attention_list_and_can_be_accepted(self):
        sim = self.start(position="enroute")
        sim.next_supplemental_seconds = 10**9
        offered = None
        for _ in range(30):
            offered = sim.spawn("overflight")
            if offered is not None:
                break
        self.workstation._tick()
        texts = [b.text() for b in self.workstation.attention_buttons if b.isVisible()]
        self.assertTrue(any(offered.callsign in text and "Handoff" in text for text in texts))
        self.assertIn("reply needed", self.workstation.comms.plain_text())
        self.workstation._next_attention()
        self.workstation.select(offered.callsign)
        self.assertEqual(self.visible_actions(), {"accept"})
        self.assertEqual(self.workstation.actions["accept"].objectName(), "primary")
        self.workstation.actions["accept"].click()
        self.assertEqual(offered.control, "OWNED")
        self.assertEqual(self.workstation.accept_count, 1)
        self.assertIn("handoff", self.visible_actions())
        backend = self.window.director.backend
        for _ in range(5):
            self.window._pump_audio()
        self.assertIn("handoff", [name for name, _ in backend.tones])

    def test_real_layout_tower_offers_taxi_targets_crossings_and_holds(self):
        sim = self.start(position="tower", airport="VVNB", seed=4)
        sim.set_runway_configuration(["11L"], None)       # departures from 11L: taxi routes cross runway 11R
        self.assertIsNotNone(self.workstation.radar.airport_layer)
        self.assertIs(self.workstation.radar.airport_layer.surface, sim.surface)
        parked = next(p for p in sim.aircraft if p.phase == "PARKED")
        self.workstation.select(parked.callsign)
        self.assertTrue(self.workstation.taxi_target.isVisibleTo(self.workstation))
        labels = [self.workstation.taxi_target.itemText(i) for i in range(self.workstation.taxi_target.count())]
        self.assertTrue(labels[0].startswith(f"Runway {sim.departure_runways[0]}"))
        self.workstation.taxi_target.setCurrentIndex(self.workstation.taxi_target.findData("RWY:11L"))
        self.workstation.actions["taxi"].click()
        self.assertEqual((parked.phase, parked.surface_runway), ("TAXIING", "11L"))
        self.assertIn("hold_position", self.visible_actions())
        for _ in range(2000):
            if parked.request == "CROSS":
                break
            sim.tick()
        self.workstation._refresh_selected()
        self.assertIn("cross", self.visible_actions())
        self.assertIn("holding short runway", self.workstation.detail_label.text())
        self.workstation.actions["cross"].click()
        self.assertEqual(parked.request, "")

    def test_runway_selector_overrides_the_wind_proposal(self):
        sim = self.start(position="approach", airport="YSSY", seed=4)
        select = self.workstation.runway_select
        self.assertTrue(select.isVisibleTo(self.workstation))
        self.assertIn(f"auto (wind: {sim.proposed_runway()})", select.itemText(0))
        other = next(end for end in sim.usable_ends if end != sim.active_runways[0])
        index = select.findData(other)
        select.setCurrentIndex(index)
        select.activated.emit(index)
        self.assertEqual((sim.runway_override, sim.active_runways[0]), (other, other))
        plane = next(p for p in sim.aircraft if p.flow == "ARR" and p.control == "OWNED")
        self.workstation.select(plane.callsign)
        if "approach" in sim.commands_for(plane):
            self.assertEqual(self.workstation.actions["approach"].text(), f"Cleared straight-in approach {other}")
        select.activated.emit(0)
        self.assertIsNone(sim.runway_override)
        # The departure/arrival configuration panel opens from the same bar and acts on this session.
        self.assertTrue(self.workstation.runway_panel_button.isVisibleTo(self.workstation))
        self.workstation.show_runway_panel()
        self.assertIs(self.workstation.runway_panel.sim, sim)
        self.assertTrue(self.workstation.runway_panel.isVisible())
        self.workstation.runway_panel.close()
        schematic = self.start(position="enroute", seed=4)
        self.assertFalse(self.workstation.runway_select.isVisibleTo(self.workstation))
        self.assertFalse(self.workstation.runway_panel_button.isVisibleTo(self.workstation))
        self.assertEqual(schematic.runway_choices(), [])

    def test_each_position_shows_only_its_own_controls(self):
        expectations = {"tower": {"taxi", "lineup", "takeoff", "land", "go_around", "cross", "hold_position",
                                  "continue_taxi"},
                        "approach": {"approach", "cancel_approach", "resume_route", "handoff", "unable", "accept",
                                     "ils_auto", "ils_disengage"},
                        "enroute": {"resume_route", "handoff", "unable", "accept"}}
        for position, allowed in expectations.items():
            with self.subTest(position=position):
                sim = self.start(position=position, density="high")
                for _ in range(40):
                    self.workstation._tick()
                shown = set()
                for plane in list(sim.aircraft):
                    self.workstation.select(plane.callsign)
                    shown |= self.visible_actions()
                self.assertTrue(shown)
                self.assertLessEqual(shown, allowed)
                self.assertEqual(self.workstation.heading.isVisibleTo(self.workstation), False) if position == "tower" else None
                self.assertIn(sim.profile["summary"], self.workstation.responsibility_label.text())

    def test_pause_speed_mute_and_debrief(self):
        sim = self.start()
        self.workstation.toggle_pause()
        elapsed = sim.elapsed_seconds
        self.workstation._tick()
        self.assertEqual(sim.elapsed_seconds, elapsed)
        self.assertEqual(self.workstation.pause_button.text(), "Resume")
        self.workstation.toggle_pause()
        self.workstation.speed_group.button(4).click()
        self.workstation._tick()
        self.assertEqual(sim.elapsed_seconds, elapsed + 4)
        self.workstation.toggle_mute()
        self.assertTrue(self.window.settings["audio"]["muted"])
        self.assertEqual(self.workstation.mute_button.text(), "Muted")
        self.workstation.toggle_mute()
        self.assertIn("SCORE", self.workstation.score_label.text())
        self.assertIn("Ho Chi Minh Approach", self.workstation.briefing_html())

    def test_narrow_windows_hide_the_traffic_panel_and_keep_the_radar_usable(self):
        self.start()
        self.window.resize(1100, 700)
        APP.processEvents()
        self.assertFalse(self.workstation.left_panel.isVisible())
        self.assertGreaterEqual(self.workstation.radar.width(), 420)
        self.window.resize(1500, 900)
        APP.processEvents()
        self.assertTrue(self.workstation.left_panel.isVisible())


class CommunicationsPanelTests(unittest.TestCase):
    """Chronological order, append-only updates and scroll behaviour of the comms transcript."""

    def setUp(self):
        self.window = make_window(f"{self.id().rsplit('.', 1)[-1]}.json")
        self.workstation = self.window.workstation
        self.window.start_session(SessionConfig(position="approach", seed=6))
        self.sim = self.workstation.sim
        self.sim.paused = True
        self.comms = self.workstation.comms
        self.bar = self.comms.scroll.verticalScrollBar()
        APP.processEvents()

    def tearDown(self):
        self.workstation.end()
        self.window.close()
        APP.processEvents()

    def push(self, count, tag):
        for index in range(count):
            self.sim.log("SYSTEM", "", f"{tag} {index}")
        self.workstation._render_log()
        APP.processEvents()
        APP.processEvents()

    def test_rows_mirror_the_log_oldest_first_and_new_entries_are_appended(self):
        self.push(5, "first")
        rows_before = list(self.comms.rows)
        self.push(3, "second")
        self.assertEqual([row.entry for row in self.comms.rows[:len(rows_before)]], [r.entry for r in rows_before])
        self.assertTrue(all(a is b for a, b in zip(self.comms.rows, rows_before)), "existing rows were rebuilt")
        self.assertEqual([row.entry["text"] for row in self.comms.rows],
                         [entry["text"] for entry in self.sim.communication_log])
        self.assertTrue(self.comms.visible_text()[-1].endswith("second 2"))

    def test_view_follows_newest_message_while_reader_is_at_the_bottom(self):
        self.push(40, "fill")
        self.assertEqual(self.bar.value(), self.bar.maximum())
        self.push(2, "live")
        self.assertEqual(self.bar.value(), self.bar.maximum())
        self.assertFalse(self.comms.jump.isVisible())

    def test_reader_who_scrolled_up_keeps_their_place_and_is_told_about_new_messages(self):
        self.push(40, "fill")
        self.bar.setValue(self.bar.maximum() // 3)
        APP.processEvents()
        value = self.bar.value()
        anchor = next(row for row in self.comms.rows if row.y() + row.height() > value)
        offset = value - anchor.y()
        self.push(4, "while reading")
        self.assertEqual(self.bar.value() - anchor.y(), offset)
        self.assertLess(self.bar.value(), self.bar.maximum())
        self.assertEqual(self.comms.unread, 4)
        self.assertTrue(self.comms.jump.isVisible())
        self.assertIn("4 new", self.comms.jump.text())
        self.comms.jump.click()
        APP.processEvents()
        self.assertEqual(self.bar.value(), self.bar.maximum())
        self.assertEqual(self.comms.unread, 0)
        self.assertFalse(self.comms.jump.isVisible())

    def test_trimmed_entries_leave_from_the_top_without_moving_the_reader(self):
        self.push(95, "fill")
        self.bar.setValue(self.bar.maximum() // 2)
        APP.processEvents()
        value = self.bar.value()
        anchor = next(row for row in self.comms.rows if row.y() + row.height() > value)
        offset = value - anchor.y()
        self.push(6, "overflow")
        self.assertEqual(len(self.comms.rows), len(self.sim.communication_log))
        self.assertIs(self.comms.rows[0].entry, self.sim.communication_log[0])
        self.assertIn(anchor, self.comms.rows)
        self.assertEqual(self.bar.value() - anchor.y(), offset)

    def test_reply_needed_filter_and_markers_update_in_place(self):
        self.push(3, "fill")
        self.sim.log("PILOT", "TEST1", "request higher.", "request", True)
        self.workstation._render_log()
        self.assertNotIn("reply needed", self.comms.plain_text())      # TEST1 is not waiting in attention()
        self.comms.sync(self.sim.communication_log, {"TEST1"})
        self.assertIn("reply needed", self.comms.plain_text())
        self.comms.sync(self.sim.communication_log, {"TEST1"}, only_open=True)
        self.assertEqual(len(self.comms.visible_text()), 1)
        self.comms.sync(self.sim.communication_log, set(), only_open=False)
        self.assertNotIn("reply needed", self.comms.plain_text())
        self.assertEqual(len(self.comms.visible_text()), len(self.sim.communication_log))

    def test_new_session_replaces_the_transcript(self):
        self.push(5, "old")
        self.workstation.end()
        self.window.start_session(SessionConfig(position="tower", seed=3))
        APP.processEvents()
        self.assertEqual([row.entry["text"] for row in self.workstation.comms.rows],
                         [entry["text"] for entry in self.workstation.sim.communication_log])
        self.assertFalse(any("old" in text for text in self.workstation.comms.visible_text()))
        # Nothing from the previous session may still be painted inside the panel.
        from atc.ui.comms import _Row
        painted = [row for row in self.workstation.comms.body.findChildren(_Row) if row.isVisible()]
        self.assertEqual(set(painted), {row for row in self.workstation.comms.rows if row.isVisible()})


class HeadingVectorTests(unittest.TestCase):
    """Assigned-heading projection: exact direction, readable length, preview lifecycle."""

    def test_vector_points_exactly_along_the_heading(self):
        from atc.viewmath import heading_vector
        for heading in range(0, 360, 15):
            ex, ey, length = heading_vector(3.0, -2.0, heading, 240, 2, 10.0, 800)
            bearing = math.degrees(math.atan2(ex - 3.0, ey + 2.0)) % 360
            self.assertAlmostEqual((bearing - heading + 180) % 360 - 180, 0.0, places=6)
            self.assertAlmostEqual(length, 8.0)          # 240 kt for 2 minutes

    def test_vector_length_stays_readable_at_every_zoom(self):
        from atc.viewmath import HEADING_VECTOR_MIN_PX, heading_vector
        for scale in (0.5, 2, 10, 60, 400):
            _, _, length = heading_vector(0, 0, 90, 250, 2, scale, 700)
            self.assertGreaterEqual(length * scale + 1e-9, HEADING_VECTOR_MIN_PX)
            self.assertLessEqual(length * scale, 700 * 0.4 + 1e-9)

    def test_turn_direction_rule_is_shared_by_dynamics_and_phraseology(self):
        from atc.navigation import turn_delta, turn_direction
        self.assertEqual(turn_direction(10, 350), "left")
        self.assertEqual(turn_direction(350, 10), "right")
        self.assertEqual(turn_direction(90, 270), "left")     # exact reversal
        sim = PositionSession(SessionConfig(position="approach", seed=6))
        plane = next(p for p in sim.aircraft if p.control == "OWNED" and p.movement_domain == "AIR")
        target = round(plane.heading + 180) % 360
        text = sim.issue_heading(plane.callsign, target)
        before = plane.heading
        sim.tick()
        turned = turn_delta(before, plane.heading)
        self.assertIn("turn left" if turned < 0 else "turn right", text)

    def test_preview_follows_edits_then_becomes_the_assigned_vector(self):
        window = make_window("heading_vectors.json")
        workstation = window.workstation
        try:
            for position in ("approach", "enroute"):
                window.start_session(SessionConfig(position=position, seed=6))
                sim = workstation.sim
                sim.paused = True
                plane = next(p for p in sim.aircraft if p.control == "OWNED" and p.movement_domain == "AIR")
                workstation.select(plane.callsign)
                self.assertEqual(workstation.radar.heading_vectors(), [], "a route-following aircraft shows no vector")
                target = (round(plane.heading) + 90) % 360
                workstation.heading.setValue(target)
                kinds = [(kind, round(heading)) for _, heading, kind in workstation.radar.heading_vectors()]
                self.assertEqual(kinds, [("preview", target)])
                workstation.heading.setValue((target + 10) % 360)
                self.assertEqual(round(workstation.radar.heading_vectors()[0][1]), (target + 10) % 360)
                workstation._escape()                          # cancel: preview gone, aircraft still selected
                self.assertIsNone(workstation.radar.heading_preview)
                self.assertEqual(workstation.selected, plane.callsign)
                workstation.heading.setValue(target)
                workstation._issue_heading()
                kinds = [(kind, round(heading)) for _, heading, kind in workstation.radar.heading_vectors()]
                self.assertEqual(kinds, [("assigned", target)])
                workstation.select("")
                self.assertEqual(workstation.radar.heading_vectors(), [])
                workstation.end()
            window.start_session(SessionConfig(position="tower", seed=6))
            self.assertEqual(workstation.radar.heading_vectors(), [])
        finally:
            workstation.end()
            window.close()
            APP.processEvents()

    def test_vector_shows_the_instruction_not_a_misread_readback(self):
        sim = PositionSession(SessionConfig(position="approach", seed=6))
        plane = next(p for p in sim.aircraft if p.control == "OWNED" and p.movement_domain == "AIR")
        plane.navigation_mode, plane.assigned_heading, plane.pending_error = "VECTOR", 300, "HDG:270"
        from atc.ui.radar import RadarView
        radar = RadarView(sim, interactive=False)
        radar.selected = plane.callsign
        self.assertEqual([(kind, heading) for _, heading, kind in radar.heading_vectors()], [("assigned", 270.0)])


if __name__ == "__main__":
    unittest.main()
