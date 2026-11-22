"""Menu-side pages: main menu, session setup, settings, help and about."""
from __future__ import annotations

import random
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget,
    QScrollArea, QSlider, QSpinBox, QTextBrowser, QVBoxLayout, QWidget,
)

from atc import __version__
from atc.config import DENSITIES, DIFFICULTIES, DURATIONS, MODES, POSITIONS, TIMES, WEATHER, SessionConfig, hubs, profiles
from atc.session import tower_layout_status
from atc.settings import ALERT_TOGGLES, RADAR_THEMES
from atc.ui.help_content import TOPICS, topic_html
from atc.ui.radar import RadarView
from atc.ui.theme import THEMES, theme
from atc.ui.widgets import button, caption, card, column, label, line

_DEMO = {}


def demo_simulation():
    """A small live session used as the menu backdrop and the theme preview."""
    if "sim" not in _DEMO:
        from atc.session import PositionSession

        sim = PositionSession(SessionConfig(position="approach", airport="VVTS", mode="arcade", difficulty="easy",
                                            density="medium", seed=11))
        sim.tick(240)
        sim.drain_events()
        _DEMO["sim"] = sim
    return _DEMO["sim"]


class Page(QWidget):
    """Base page with a title row and a Back button."""
    back_requested = Signal()

    def header(self, title: str, subtitle: str = "") -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(button("←  Back", self.back_requested.emit, tooltip="Return to the previous screen (Esc)"))
        texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addWidget(label(title, "heading"))
        if subtitle:
            texts.addWidget(label(subtitle, "muted"))
        row.addSpacing(10)
        row.addLayout(texts, 1)
        return row

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.back_requested.emit()
        else:
            super().keyPressEvent(event)


# --------------------------------------------------------------------------- main menu
class MainMenuPage(QWidget):
    continue_requested = Signal()
    new_requested = Signal()
    load_requested = Signal()
    tutorial_requested = Signal()
    help_requested = Signal()
    settings_requested = Signal()
    about_requested = Signal()
    exit_requested = Signal()

    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        root = QHBoxLayout(self)
        root.setContentsMargins(28, 28, 28, 28)
        root.setSpacing(24)
        left = QVBoxLayout()
        left.setSpacing(8)
        left.addWidget(label("ATC SIMULATOR", "title"))
        left.addWidget(label("Tower · Approach · En-route control at 15 world hubs", "subtitle"))
        left.addSpacing(18)
        self.continue_button = button("Continue session", self.continue_requested.emit, "menu")
        self.continue_detail = label("", "muted", wrap=True)
        left.addWidget(self.continue_button)
        left.addWidget(self.continue_detail)
        self.new_button = button("New session", self.new_requested.emit, "menu",
                                 "Choose a mode, position, airport, difficulty and traffic density")
        left.addWidget(self.new_button)
        left.addWidget(button("Load session…", self.load_requested.emit, "menu", "Open a saved .atc session file"))
        left.addWidget(button("Guided tutorial", self.tutorial_requested.emit, "menu",
                              "A short, skippable walkthrough of the radar and the basic commands"))
        left.addWidget(button("Help", self.help_requested.emit, "menu", "How to read the radar and work each position"))
        left.addWidget(button("Settings", self.settings_requested.emit, "menu", "Radar theme, display and audio"))
        left.addWidget(button("About", self.about_requested.emit, "menu", "Version, credits and data sources"))
        left.addWidget(button("Exit", self.exit_requested.emit, "menu"))
        left.addStretch(1)
        self.first_run = card()
        first_layout = column(self.first_run)
        first_layout.addWidget(label("New here?", "heading"))
        first_layout.addWidget(label("The guided tutorial shows the radar, how to select aircraft and how to give your "
                                     "first instructions. It takes a few minutes and you can skip it at any step.",
                                     wrap=True))
        first_layout.addWidget(button("Start the tutorial", self.tutorial_requested.emit, "primary"))
        left.addWidget(self.first_run)
        left.addWidget(label(f"Version {__version__} · For entertainment and training only, not for real-world use.", "muted"))
        holder = QWidget()
        holder.setObjectName("plain")
        holder.setLayout(left)
        holder.setFixedWidth(400)
        root.addWidget(holder)
        preview = card()
        preview_layout = column(preview, 8, 4)
        preview_layout.addWidget(caption("Live preview · Ho Chi Minh Approach"))
        self.radar = RadarView(theme_name=settings["radar_theme"], interactive=False)
        preview_layout.addWidget(self.radar, 1)
        root.addWidget(preview, 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.set_state("", False)

    def set_state(self, description: str, can_continue: bool) -> None:
        self.continue_button.setVisible(can_continue)
        self.continue_detail.setVisible(can_continue)
        self.continue_detail.setText(description)
        self.continue_button.setObjectName("menuprimary" if can_continue else "menu")
        self.new_button.setObjectName("menu" if can_continue else "menuprimary")
        for widget in (self.continue_button, self.new_button):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self.first_run.setVisible(not self.settings["tutorial_completed"])

    def apply_settings(self) -> None:
        self.radar.set_theme(self.settings["radar_theme"])
        self.radar.set_display(self.settings["display"])

    def _tick(self) -> None:
        sim = demo_simulation()
        sim.tick()
        sim.drain_events()
        self.radar.conflicts = []
        self.radar.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.radar.simulation is None:
            self.radar.set_simulation(demo_simulation())
        self.apply_settings()
        self.timer.start(1000)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.timer.stop()


# --------------------------------------------------------------------------- setup
class OptionGroup(QWidget):
    """A row of mutually exclusive choices with a description of the selected one."""
    changed = Signal()

    def __init__(self, options: list[tuple[str, str, str]], columns: int = 4) -> None:
        super().__init__()
        self.options = options
        self.setObjectName("plain")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        grid = QGridLayout()
        grid.setSpacing(8)
        self.group = QButtonGroup(self)
        for index, (_, title, _) in enumerate(options):
            choice = button(title, name="option", checkable=True)
            choice.setMinimumHeight(40)
            self.group.addButton(choice, index)
            grid.addWidget(choice, index // columns, index % columns)
        layout.addLayout(grid)
        self.detail = label("", "muted", wrap=True)
        layout.addWidget(self.detail)
        self.group.idClicked.connect(self._picked)
        self.select(options[0][0])

    def _picked(self, index: int) -> None:
        self.detail.setText(self.options[index][2])
        self.changed.emit()

    def value(self) -> str:
        return self.options[max(0, self.group.checkedId())][0]

    def select(self, key: str) -> None:
        for index, (option, _, detail) in enumerate(self.options):
            if option == key:
                self.group.button(index).setChecked(True)
                self.detail.setText(detail)
                return


class SetupPage(Page):
    start_requested = Signal(object)

    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        data = profiles()
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)
        root.addLayout(self.header("New session", "Work down the steps, then start your shift."))
        body = QHBoxLayout()
        body.setSpacing(16)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        steps = QVBoxLayout(holder)
        steps.setContentsMargins(0, 0, 8, 0)
        steps.setSpacing(12)

        def section(number: int, title: str, widget: QWidget) -> None:
            frame = card()
            layout = column(frame)
            layout.addWidget(caption(f"{number} · {title}"))
            layout.addWidget(widget)
            steps.addWidget(frame)

        defaults = {"mode": "standard", "position": "approach", "difficulty": "normal", "density": "medium"}
        self.mode = OptionGroup([(key, data["modes"][key]["label"], data["modes"][key]["summary"]) for key in MODES], 3)
        section(1, "Game mode", self.mode)
        self.position = OptionGroup([(key, data["positions"][key]["label"], data["positions"][key]["summary"])
                                     for key in POSITIONS], 3)
        section(2, "Operational position", self.position)
        self.airport = QComboBox()
        airport_holder = QWidget()
        airport_holder.setObjectName("plain")
        self.airport.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.airport.setMinimumContentsLength(30)
        airport_layout = QVBoxLayout(airport_holder)
        airport_layout.setContentsMargins(0, 0, 0, 0)
        airport_layout.addWidget(self.airport)
        self.airport_detail = label("", "muted", wrap=True)
        airport_layout.addWidget(self.airport_detail)
        self.airport_caption_index = steps.count()
        section(3, "Airport or sector", airport_holder)
        self.difficulty = OptionGroup([(key, data["difficulties"][key]["label"], data["difficulties"][key]["summary"])
                                       for key in DIFFICULTIES], 4)
        section(4, "Difficulty", self.difficulty)
        density_text = {"low": "A quiet shift with time to think.", "medium": "A steady, continuous flow.",
                        "high": "Busy: several aircraft need you at once.",
                        "very_high": "Peak traffic close to what one position can hold."}
        self.density = OptionGroup([(key, data["densities"][key]["label"], density_text[key]) for key in DENSITIES], 4)
        section(5, "Traffic density", self.density)

        options = QWidget()
        options.setObjectName("plain")
        grid = QGridLayout(options)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        self.weather = QComboBox()
        for key, text in zip(WEATHER, ("Fair weather", "Rain (reduced flow)", "Fog (low visibility, reduced flow)")):
            self.weather.addItem(text, key)
        self.time_of_day = QComboBox()
        for key in TIMES:
            self.time_of_day.addItem(data["time_of_day"][key]["label"], key)
        self.duration = QComboBox()
        for minutes in DURATIONS:
            self.duration.addItem("No time limit" if minutes == 0 else f"{minutes} minutes", minutes)
        self.random_seed = QCheckBox("Different traffic every session")
        self.random_seed.setChecked(True)
        self.seed = QSpinBox()
        self.seed.setRange(0, 999999)
        self.seed.setToolTip("The same seed with the same setup reproduces the same traffic")
        self.random_seed.toggled.connect(lambda checked: self.seed.setEnabled(not checked))
        self.seed.setEnabled(False)
        for row, (title, widget) in enumerate((("Weather", self.weather), ("Time of day", self.time_of_day),
                                               ("Session length", self.duration), ("Traffic seed", self.seed))):
            grid.addWidget(label(title), row, 0)
            grid.addWidget(widget, row, 1)
        grid.addWidget(self.random_seed, 4, 1)
        grid.setColumnStretch(2, 1)
        section(6, "Options", options)

        advanced = QWidget()
        advanced.setObjectName("plain")
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        self.advanced_toggle = button("Show advanced settings", self._toggle_advanced, checkable=True,
                                      tooltip="Override individual simulation rules. Leave on Default to follow the mode and difficulty.")
        advanced_layout.addWidget(self.advanced_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self.advanced_frame = QFrame()
        self.advanced_frame.setObjectName("plain")
        advanced_grid = QGridLayout(self.advanced_frame)
        advanced_grid.setContentsMargins(0, 6, 0, 0)
        self.switches: dict[str, QComboBox] = {}
        switch_titles = (("auto_accept_handoff", "Accept incoming handoffs automatically"),
                         ("auto_transfer", "Hand off outgoing aircraft automatically"),
                         ("pilot_requests", "Pilot requests"), ("readback_errors", "Readback errors"),
                         ("emergencies", "Emergencies"), ("weather_shift", "Wind shifts and runway changes"))
        for row, (key, title) in enumerate(switch_titles):
            combo = QComboBox()
            combo.addItem("Default", None)
            combo.addItem("On", True)
            combo.addItem("Off", False)
            combo.currentIndexChanged.connect(self._update_summary)
            self.switches[key] = combo
            advanced_grid.addWidget(label(title), row, 0)
            advanced_grid.addWidget(combo, row, 1)
        self.numbers: dict[str, tuple[QCheckBox, QDoubleSpinBox]] = {}
        number_specs = (("traffic_rate", "Traffic rate multiplier", 0.4, 2.0, 0.1, 1.0, 1),
                        ("horizontal_separation_nm", "Horizontal separation (NM)", 1.0, 20.0, 0.5, 5.0, 1),
                        ("vertical_separation_ft", "Vertical separation (ft)", 100, 10000, 100, 1000, 0),
                        ("prediction_horizon_min", "Conflict look-ahead (min)", 1.0, 60.0, 1.0, 10.0, 0))
        for row, (key, title, low, high, step, default, decimals) in enumerate(number_specs, start=len(switch_titles)):
            check = QCheckBox(title)
            spin = QDoubleSpinBox()
            spin.setRange(low, high)
            spin.setSingleStep(step)
            spin.setDecimals(decimals)
            spin.setValue(default)
            spin.setEnabled(False)
            check.toggled.connect(spin.setEnabled)
            check.toggled.connect(self._update_summary)
            spin.valueChanged.connect(self._update_summary)
            self.numbers[key] = (check, spin)
            advanced_grid.addWidget(check, row, 0)
            advanced_grid.addWidget(spin, row, 1)
        advanced_grid.setColumnStretch(2, 1)
        self.advanced_frame.hide()
        advanced_layout.addWidget(self.advanced_frame)
        section(7, "Advanced (optional)", advanced)
        steps.addStretch(1)
        scroll.setWidget(holder)
        body.addWidget(scroll, 1)

        summary = card()
        summary.setFixedWidth(360)
        summary_layout = column(summary, 14, 10)
        summary_layout.addWidget(caption("Your shift"))
        self.summary_title = label("", "heading", wrap=True)
        summary_layout.addWidget(self.summary_title)
        self.summary_text = label("", wrap=True)
        self.summary_text.setTextFormat(Qt.TextFormat.RichText)
        self.summary_text.setAlignment(Qt.AlignmentFlag.AlignTop)
        summary_layout.addWidget(self.summary_text, 1)
        self.error_label = label("", wrap=True)
        summary_layout.addWidget(self.error_label)
        self.start_button = button("Start session", self._start, "primary")
        self.start_button.setMinimumHeight(44)
        summary_layout.addWidget(self.start_button)
        body.addWidget(summary)
        root.addLayout(body, 1)

        for group in (self.mode, self.position, self.difficulty, self.density):
            group.changed.connect(self._update_summary)
        self.position.changed.connect(self._fill_airports)
        self.airport.currentIndexChanged.connect(self._update_summary)
        for combo in (self.weather, self.time_of_day, self.duration):
            combo.currentIndexChanged.connect(self._update_summary)
        self._fill_airports()
        self.restore({**defaults, **settings["last_setup"]})
        self._update_summary()

    # ------------------------------------------------------------------ state
    def _toggle_advanced(self) -> None:
        shown = self.advanced_toggle.isChecked()
        self.advanced_frame.setVisible(shown)
        self.advanced_toggle.setText("Hide advanced settings" if shown else "Show advanced settings")

    def _fill_airports(self) -> None:
        position = self.position.value()
        current = self.airport.currentData()
        self.airport.blockSignals(True)
        self.airport.clear()
        key = {"tower": "tower_name", "approach": "approach_name", "enroute": "control_name"}[position]
        model = self.airport.model()
        for hub in hubs():
            available, _, reason = tower_layout_status(hub["icao"]) if position == "tower" else (True, "", "")
            restricted = available and bool(reason)
            suffix = ("" if available and not restricted else " (Tower: some runways not used — layout validation)"
                      if restricted else " (Tower unavailable: airport layout failed validation)")
            self.airport.addItem(f"{hub['icao']} · {hub['city']} — {hub[key]}{suffix}", hub["icao"])
            item = model.item(self.airport.count() - 1)
            if reason:
                item.setToolTip(reason)
            if not available:
                item.setEnabled(False)
        index = self.airport.findData(current)
        if index < 0 or not model.item(index).isEnabled():
            index = next(i for i in range(self.airport.count()) if model.item(i).isEnabled())
        self.airport.setCurrentIndex(max(0, index))
        self.airport.blockSignals(False)
        self._update_summary()

    def restore(self, saved: dict) -> None:
        if not isinstance(saved, dict):
            return
        for group, key in ((self.mode, "mode"), (self.position, "position"), (self.difficulty, "difficulty"),
                           (self.density, "density")):
            if isinstance(saved.get(key), str):
                group.select(saved[key])
        self._fill_airports()
        for combo, key in ((self.airport, "airport"), (self.weather, "weather"), (self.time_of_day, "time_of_day"),
                           (self.duration, "duration_min")):
            index = combo.findData(saved.get(key))
            if index >= 0:
                combo.setCurrentIndex(index)

    def overrides(self) -> dict:
        values = {key: combo.currentData() for key, combo in self.switches.items() if combo.currentData() is not None}
        for key, (check, spin) in self.numbers.items():
            if check.isChecked():
                values[key] = int(spin.value()) if key == "vertical_separation_ft" else float(spin.value())
        return values

    def build_config(self, seed: int | None = None) -> SessionConfig:
        if seed is None:
            seed = random.randrange(1, 1_000_000) if self.random_seed.isChecked() else self.seed.value()
        return SessionConfig(position=self.position.value(), airport=self.airport.currentData(), mode=self.mode.value(),
                             difficulty=self.difficulty.value(), density=self.density.value(), seed=seed,
                             weather=self.weather.currentData(), time_of_day=self.time_of_day.currentData(),
                             duration_min=self.duration.currentData(), overrides=self.overrides())

    def _update_summary(self, *_args) -> None:
        if self.airport.count() == 0:
            return
        try:
            config = self.build_config(seed=0)
            if config.position == "tower" and not tower_layout_status(config.airport)[0]:
                raise ValueError(tower_layout_status(config.airport)[2])
        except ValueError as error:
            self.error_label.setText(str(error))
            self.start_button.setEnabled(False)
            return
        self.error_label.setText("")
        self.start_button.setEnabled(True)
        rules = config.rules()
        hub = config.hub
        position = profiles()["positions"][config.position]
        self.summary_title.setText(config.station_name)
        if config.position == "enroute":
            self.airport_detail.setText(f"Simplified circular control area of {hub['enroute_radius_nm']} NM centred on "
                                        f"{hub['icao']}, in the {hub['fir_label']}.")
        elif config.position == "tower":
            self.airport_detail.setText(f"{hub['city']} ({hub['icao']}). Real airport layout from OpenStreetMap "
                                        "(runways, taxiways, holding points and stands; validated, approximate).")
        else:
            self.airport_detail.setText(f"{hub['city']} ({hub['icao']}). Runway direction and length come from the "
                                        "airport database; the approach geometry around it is schematic.")
        handoffs = ("automatic" if rules["auto_accept_handoff"] and rules["auto_transfer"]
                    else "accept manually, transfer automatic" if rules["auto_transfer"]
                    else "automatic acceptance, manual transfer" if rules["auto_accept_handoff"] else "all manual")
        extras = [name for flag, name in ((rules["pilot_requests"], "pilot requests"),
                                          (rules["readback_errors"], "readback errors"),
                                          (rules["emergencies"], "emergencies"), (rules["wake_rules"], "wake spacing"),
                                          (rules["weather_shift"] and config.position != "enroute", "wind shifts")) if flag]
        duties = "".join(f"<li>{item}</li>" for item in position["responsibilities"])
        self.summary_text.setText(
            f"<p>{position['summary']}</p><ul>{duties}</ul>"
            f"<p><b>Traffic</b>: about {rules['traffic_target']} aircraft at once, "
            f"{rules['flights_per_hour'] * rules['traffic_rate']:.0f} new flights per hour<br>"
            f"<b>Separation</b>: {rules['horizontal_separation_nm']:g} NM or {rules['vertical_separation_ft']:,} ft<br>"
            f"<b>Conflict look-ahead</b>: {rules['prediction_horizon_min']:g} min"
            f"{'' if rules['show_predictions'] else ' (no prediction lines)'}<br>"
            f"<b>Handoffs</b>: {handoffs}<br>"
            f"<b>Also active</b>: {', '.join(extras) if extras else 'nothing extra'}<br>"
            f"<b>Penalties</b>: ×{rules['penalty_factor']:g}</p>")

    def _start(self) -> None:
        try:
            config = self.build_config()
        except ValueError as error:
            self.error_label.setText(str(error))
            return
        saved = config.to_dict()
        saved.pop("overrides")
        saved.pop("seed")
        self.settings["last_setup"] = saved
        self.settings.save()
        self.start_requested.emit(config)


# --------------------------------------------------------------------------- settings
class SettingsPage(Page):
    changed = Signal()

    def __init__(self, settings, director, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.director = director
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)
        root.addLayout(self.header("Settings", "Changes apply immediately and are remembered."))
        body = QHBoxLayout()
        body.setSpacing(16)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        left = QVBoxLayout(holder)
        left.setContentsMargins(0, 0, 8, 0)
        left.setSpacing(12)

        theme_card = card()
        theme_layout = column(theme_card)
        theme_layout.addWidget(caption("Radar theme"))
        self.theme_group = OptionGroup([(key, THEMES[key]["name"], THEMES[key]["description"]) for key in RADAR_THEMES], 3)
        self.theme_group.select(settings["radar_theme"])
        self.theme_group.changed.connect(self._theme_changed)
        theme_layout.addWidget(self.theme_group)
        left.addWidget(theme_card)

        display_card = card()
        display_layout = column(display_card)
        display_layout.addWidget(caption("Radar display"))
        self.display_checks = {}
        for key, title in (("show_trails", "Show track history dots"), ("show_vectors", "Show one-minute speed vectors"),
                           ("show_fixes", "Show fixes, gates and airport labels"),
                           ("show_all_heading_vectors", "Show assigned heading vectors for all turning aircraft"),
                           ("highlight_inferred", "Highlight airport-layout elements inferred by the importer")):
            check = QCheckBox(title)
            check.setChecked(settings["display"][key])
            check.toggled.connect(self._display_changed)
            self.display_checks[key] = check
            display_layout.addWidget(check)
        size_row = QHBoxLayout()
        size_row.addWidget(label("Data block text size"))
        self.label_size = QSpinBox()
        self.label_size.setRange(7, 14)
        self.label_size.setSuffix(" pt")
        self.label_size.setValue(settings["display"]["label_size"])
        self.label_size.valueChanged.connect(self._display_changed)
        size_row.addWidget(self.label_size)
        size_row.addStretch(1)
        display_layout.addLayout(size_row)
        vector_row = QHBoxLayout()
        vector_row.addWidget(label("Heading vector length"))
        self.vector_minutes = QSpinBox()
        self.vector_minutes.setRange(1, 5)
        self.vector_minutes.setSuffix(" min")
        self.vector_minutes.setToolTip("How far ahead the assigned-heading line projects at the aircraft's speed")
        self.vector_minutes.setValue(settings["display"]["heading_vector_minutes"])
        self.vector_minutes.valueChanged.connect(self._display_changed)
        vector_row.addWidget(self.vector_minutes)
        vector_row.addStretch(1)
        display_layout.addLayout(vector_row)
        left.addWidget(display_card)

        audio_card = card()
        audio_layout = column(audio_card)
        audio_layout.addWidget(caption("Audio"))
        self.audio_status = label("", "muted", wrap=True)
        audio_layout.addWidget(self.audio_status)
        self.sliders = {}
        grid = QGridLayout()
        tests = {"master": "system", "radio": "initial_contact", "alerts": "conflict", "interface": "ui"}
        for row, (key, title) in enumerate((("master", "Master volume"), ("radio", "Radio and voice"),
                                            ("alerts", "Alerts and warnings"), ("interface", "Interface sounds"))):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, 100)
            slider.setValue(settings["audio"][key])
            value = label(f"{settings['audio'][key]}%", "mono")
            value.setMinimumWidth(44)
            slider.valueChanged.connect(lambda number, name=key, target=value: self._volume_changed(name, number, target))
            self.sliders[key] = slider
            grid.addWidget(label(title), row, 0)
            grid.addWidget(slider, row, 1)
            grid.addWidget(value, row, 2)
            grid.addWidget(button("Test", lambda checked=False, category=tests[key]: self._test(category), name="tool"), row, 3)
        grid.setColumnStretch(1, 1)
        audio_layout.addLayout(grid)
        self.mute_check = QCheckBox("Mute all audio")
        self.mute_check.setChecked(settings["audio"]["muted"])
        self.mute_check.toggled.connect(lambda checked: self._audio_flag("muted", checked))
        audio_layout.addWidget(self.mute_check)
        self.voice_check = QCheckBox("Speak pilot transmissions (computer text-to-speech voice)")
        self.voice_check.setChecked(settings["audio"]["voice_enabled"])
        self.voice_check.toggled.connect(lambda checked: self._audio_flag("voice_enabled", checked))
        audio_layout.addWidget(self.voice_check)
        audio_layout.addWidget(line())
        audio_layout.addWidget(caption("Individual sounds"))
        toggle_titles = {"initial_contact": "New aircraft calling", "request": "Pilot requests and go-arounds",
                         "handoff_request": "Handoff offered", "readback": "Readbacks and radio clicks",
                         "conflict": "Conflict alert", "loss": "Separation lost", "emergency": "Emergency",
                         "system": "System notices and penalties"}
        toggle_grid = QGridLayout()
        self.toggle_checks = {}
        for row, key in enumerate(ALERT_TOGGLES):
            check = QCheckBox(toggle_titles[key])
            check.setChecked(settings["audio"]["toggles"][key])
            check.toggled.connect(lambda checked, name=key: self._toggle_changed(name, checked))
            self.toggle_checks[key] = check
            toggle_grid.addWidget(check, row, 0)
            toggle_grid.addWidget(button("Test", lambda checked=False, category=key: self._test(category), name="tool"), row, 1)
        toggle_grid.setColumnStretch(0, 1)
        audio_layout.addLayout(toggle_grid)
        left.addWidget(audio_card)
        left.addStretch(1)
        scroll.setWidget(holder)
        body.addWidget(scroll, 1)

        preview = card()
        preview_layout = column(preview, 8, 4)
        preview_layout.addWidget(caption("Live preview"))
        self.radar = RadarView(theme_name=settings["radar_theme"], interactive=False)
        preview_layout.addWidget(self.radar, 1)
        self.legend = label("", wrap=True)
        self.legend.setTextFormat(Qt.TextFormat.RichText)
        preview_layout.addWidget(self.legend)
        body.addWidget(preview, 1)
        root.addLayout(body, 1)
        self._legend()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.radar.simulation is None:
            sim = demo_simulation()
            self.radar.set_simulation(sim)
            owned = next((plane.callsign for plane in sim.aircraft if plane.control == "OWNED"), None)
            self.radar.selected = owned
        self.radar.conflicts = demo_simulation().conflicts()
        self.radar.set_display(self.settings["display"])
        status = self.director.backend.status()
        tones = f"Alert tones ready on {status['device']}." if status["tones"] else "Alert tones unavailable."
        voice = (f"Voices: {', '.join(status['voices'][:4])}." if status["voice"]
                 else "No text-to-speech voice found: transmissions use tones and the written transcript only.")
        self.audio_status.setText(" ".join(part for part in (tones, voice, status["detail"]) if part))

    def _legend(self) -> None:
        colours = theme(self.settings["radar_theme"])["radar"]
        names = (("arrival", "Arrival"), ("departure", "Departure"), ("overflight", "Overflight"),
                 ("surface", "On the ground"), ("selected", "Selected"), ("handoff", "Handoff offered"),
                 ("unowned", "Not yours"), ("conflict", "Conflict alert"), ("loss", "Separation lost"),
                 ("emergency", "Emergency"))
        self.legend.setText(" &nbsp; ".join(f"<span style='color:{colours[key]}'>■ {title}</span>" for key, title in names))

    def _theme_changed(self) -> None:
        self.settings["radar_theme"] = self.theme_group.value()
        self.radar.set_theme(self.settings["radar_theme"])
        self._legend()
        self._commit()

    def _display_changed(self, *_args) -> None:
        display = self.settings["display"]
        for key, check in self.display_checks.items():
            display[key] = check.isChecked()
        display["label_size"] = self.label_size.value()
        display["heading_vector_minutes"] = self.vector_minutes.value()
        self.radar.set_display(display)
        self._commit()

    def _volume_changed(self, key: str, value: int, target: QLabel) -> None:
        self.settings["audio"][key] = value
        target.setText(f"{value}%")
        self._commit()

    def _audio_flag(self, key: str, value: bool) -> None:
        self.settings["audio"][key] = value
        if key == "muted" and value:
            self.director.clear()
        self._commit()

    def _toggle_changed(self, key: str, value: bool) -> None:
        self.settings["audio"]["toggles"][key] = value
        self._commit()

    def _test(self, category: str) -> None:
        self.director.test(category, time.monotonic())

    def _commit(self) -> None:
        self.settings.save()
        self.changed.emit()


# --------------------------------------------------------------------------- help and about
class HelpPage(Page):
    tutorial_requested = Signal()

    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)
        header = self.header("Help", "Everything you need to work a position, without leaving the game.")
        header.addWidget(button("Start guided tutorial", self.tutorial_requested.emit, "primary"))
        root.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(12)
        self.topics = QListWidget()
        self.topics.setFixedWidth(250)
        self.topics.addItems([title for title, _ in TOPICS])
        self.viewer = QTextBrowser()
        self.viewer.setOpenExternalLinks(False)
        body.addWidget(self.topics)
        body.addWidget(self.viewer, 1)
        root.addLayout(body, 1)
        self.topics.currentRowChanged.connect(self._show)
        self.topics.setCurrentRow(0)

    def _show(self, row: int) -> None:
        if row >= 0:
            self.viewer.setHtml(topic_html(row, theme(self.settings["radar_theme"])["chrome"]))

    def open_topic(self, title: str) -> None:
        for index, (name, _) in enumerate(TOPICS):
            if name == title:
                self.topics.setCurrentRow(index)
                return

    def apply_settings(self) -> None:
        self._show(self.topics.currentRow())


ABOUT_HTML = """
<h2>ATC Simulator {version}</h2>
<p>An air traffic control game: work Tower, Approach/Departure or En-route at 15 world hubs with traffic drawn
from real airline fleets and route networks.</p>
<h3>Credits</h3>
<p>Design and development: the ATC Simulator project. Built with Python, Qt for Python (PySide6), PyInstaller and
Inno Setup. Source code is released under the MIT licence.</p>
<h3>Data</h3>
<ul>
<li><b>Airports and runways</b>: OurAirports open data (public domain).</li>
<li><b>Airport surface layouts</b> (runways, taxiways, holding points, stands, aprons, terminals; folder
<code>data/airports</code>): contains information from <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>,
© OpenStreetMap contributors, which is made available here under the
<a href="https://opendatacommons.org/licenses/odbl/1-0/">Open Database License (ODbL) 1.0</a>. The derived layout
files are offered under the same licence; elements the importer inferred are marked as approximate.</li>
<li><b>Aircraft profiles</b>: estimated planning values for gameplay, not certified performance data.</li>
<li><b>Airline fleets</b>: cited operator documents for six airlines; all other fleets are labelled estimates
from general public knowledge (about 2025).</li>
<li><b>Route networks</b>: mostly labelled estimates; a small set of routes is taken from operator sources.</li>
<li><b>Flight numbers, timings, taxi layouts, fixes, sectors</b>: generated for the game.</li>
</ul>
<h3>Audio</h3>
<p>Alert tones are generated by the program. Pilot voices use the text-to-speech voices installed on this
computer; they are synthetic and are not recordings of real pilots or controllers.</p>
<h3>Important</h3>
<p>This is a game. Its data, separation values and procedures are simplified and must never be used for real
flight planning, navigation or air traffic control. Airline names and callsigns are used only to identify
simulated flights; the project is not affiliated with any airline or air navigation service provider.</p>
"""


class AboutPage(Page):
    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)
        root.addLayout(self.header("About"))
        self.viewer = QTextBrowser()
        root.addWidget(self.viewer, 1)
        self.apply_settings()

    def apply_settings(self) -> None:
        colours = theme(self.settings["radar_theme"])["chrome"]
        style = (f"<style>h2,h3{{color:{colours['accent']}}} p,li{{color:{colours['text']};font-size:13px;"
                 f"line-height:150%}}</style>")
        self.viewer.setHtml(style + ABOUT_HTML.format(version=__version__))
