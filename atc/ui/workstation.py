"""The in-session controller workstation: radar, traffic lists, commands and communications."""
from __future__ import annotations

import html
import math
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMessageBox, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from atc.config import profiles
from atc.persistence import save_session
from atc.ui.comms import CommsLog
from atc.ui.radar import RadarView
from atc.ui.runway_panel import RunwayPanel
from atc.ui.theme import theme
from atc.ui.widgets import button, caption, card, column, label, line, restyle

STATE_COLOURS = {"PENDING": "handoff", "RELEASED": "unowned"}


def ils_rows(guidance: dict) -> list[str]:
    """Selected-aircraft panel rows for ILS guidance. The provider is named on every row that shows a
    value, so simulated guidance can never be read as real ILS data; a simulated ILS shows no frequency."""
    from atc.ils import STATE_TEXT
    runway, label = guidance["runway"], guidance["label"]
    if guidance["provider"] in ("unavailable", "legacy"):
        return [f"{label} runway {runway}: {html.escape(guidance['reason'])}"]
    g = guidance["guidance"]
    head = f"<b>{label}</b> {runway}"
    if guidance["provider"] == "real":
        head += f" · {g.frequency_mhz:.2f} MHz · course {g.course_deg:03.0f}°"
        if g.glide_slope_deg is not None:
            head += f" · GS {g.glide_slope_deg:.1f}°"
    else:
        head += f" · simulated {g.glide_slope_deg:.1f}° glide path (not navigation data)"
    rows = [head + f" · {STATE_TEXT[guidance['state']]}"]
    dev = guidance["deviations"]
    if dev is not None:
        side = "right" if dev["loc_deg"] >= 0 else "left"
        loc = (f"LOC {abs(dev['loc_deg']):.2f}° {side} ({abs(dev['loc_dots']):.1f} dot)" if dev["in_localizer"]
               else "LOC out of coverage")
        if dev["gs_dev_ft"] is None:
            gs = "no glide path"
        elif dev["in_glide_path"]:
            gs = f"GS {abs(dev['gs_dev_ft']):.0f} ft {'above' if dev['gs_dev_ft'] >= 0 else 'below'} ({abs(dev['gs_dots']):.1f} dot)"
        else:
            gs = "GS out of coverage"
        prefix = "Simulated " if guidance["provider"] == "simulated" else ""
        rows.append(f"{prefix}{loc} · {gs}")
    return rows
COMMAND_LABELS = {
    "accept": "Accept handoff", "resume_route": "Resume route", "approach": "Cleared ILS approach",
    "cancel_approach": "Cancel approach", "handoff": "Handoff", "unable": "Unable", "taxi": "Taxi",
    "lineup": "Line up and wait", "takeoff": "Cleared for take-off", "land": "Cleared to land",
    "go_around": "Go around", "cross": "Cross runway", "hold_position": "Hold position",
    "continue_taxi": "Continue taxi", "ils_auto": "ILS auto-follow", "ils_disengage": "Disengage auto-follow",
}
COMMAND_TIPS = {
    "accept": "Take this aircraft onto your frequency", "resume_route": "Return to the planned route",
    "approach": ("Clear the arrival for the approach to the runway in use: the pilot flies the straight-in "
                 "approach as before (REAL ILS only where validated navigation data has one)"),
    "cancel_approach": "Cancel the approach clearance and keep the aircraft on vectors",
    "handoff": "Transfer the aircraft to the next unit", "unable": "Decline the pilot's request",
    "taxi": "Taxi clearance for this aircraft", "lineup": "Enter the runway and wait",
    "takeoff": "Take-off clearance", "land": "Landing clearance", "go_around": "Instruct a missed approach",
    "cross": "Clear the aircraft to cross the runway ahead (the runway must be free)",
    "hold_position": "Stop the aircraft where it is", "continue_taxi": "Cancel the hold and continue the taxi clearance",
    "ils_auto": ("Clear the arrival for an ILS approach with auto-follow: it arms the localizer and glide path and "
                 "follows each once captured (REAL ILS from navigation data, or SIMULATED ILS from the runway "
                 "geometry). Not an autoland. Until capture you keep heading and altitude control."),
    "ils_disengage": "End ILS auto-follow: the aircraft keeps its heading and altitude and you resume control",
}


def level_text(altitude: float) -> str:
    return f"FL{altitude / 100:03.0f}" if altitude >= 15000 else f"{altitude:,.0f} ft"


class Workstation(QWidget):
    menu_requested = Signal()
    help_requested = Signal()
    session_ended = Signal()

    def __init__(self, settings, director, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.director = director
        self.sim = None
        self.selected: str | None = None
        self.session_path: str | None = None
        self.last_command = ""
        self.command_count = 0
        self.accept_count = 0
        self.coach = None
        self._controls_for = None
        self._strip_cache: dict[int, tuple] = {}
        self._was_paused = False
        self._build()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.audio_timer = QTimer(self)
        self.audio_timer.timeout.connect(self._pump_audio)
        self._shortcuts()
        self.apply_settings()

    # ------------------------------------------------------------------ construction
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._top_bar())
        body = QHBoxLayout()
        body.setContentsMargins(10, 10, 10, 10)
        body.setSpacing(10)
        self.left_panel = self._left_panel()
        self.right_panel = self._right_panel()
        body.addWidget(self.left_panel)
        body.addWidget(self._radar_card(), 1)
        body.addWidget(self.right_panel)
        root.addLayout(body, 1)

    def _top_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("bar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(10)
        row.addWidget(button("☰  Menu", self.menu_requested.emit, tooltip="Return to the main menu (the session is kept)"))
        names = QVBoxLayout()
        names.setSpacing(0)
        self.station_label = label("", "station")
        self.sub_label = label("", "muted")
        names.addWidget(self.station_label)
        names.addWidget(self.sub_label)
        row.addLayout(names)
        self.mode_chip = label("", "chip")
        self.difficulty_chip = label("", "chip")
        row.addWidget(self.mode_chip)
        row.addWidget(self.difficulty_chip)
        self.environment_label = label("", "muted")
        row.addWidget(self.environment_label)
        self.runway_select = QComboBox()
        self.runway_select.setToolTip("Runway in use: automatic from the wind, or chosen by you")
        self.runway_select.activated.connect(self._runway_selected)
        row.addWidget(self.runway_select)
        self.runway_panel_button = button("Runways…", self.show_runway_panel, name="tool",
                                          tooltip="Departure and arrival runways, automatic or chosen by you; "
                                                  "runway closures")
        row.addWidget(self.runway_panel_button)
        self.runway_panel: RunwayPanel | None = None
        row.addStretch(1)
        self.score_label = label("SCORE 0", "score")
        self.score_label.setToolTip("Points for aircraft handled minus penalties. Open Debrief for the breakdown.")
        row.addWidget(self.score_label)
        self.clock_label = label("00:00:00", "clock")
        row.addWidget(self.clock_label)
        self.speed_group = QButtonGroup(self)
        for factor in (1, 2, 4):
            speed = button(f"{factor}×", name="tool", checkable=True, tooltip=f"Run the simulation at {factor}× speed")
            self.speed_group.addButton(speed, factor)
            row.addWidget(speed)
        self.speed_group.idClicked.connect(self._set_speed)
        self.pause_button = button("Pause", self.toggle_pause, name="tool", tooltip="Pause or resume (Space)")
        row.addWidget(self.pause_button)
        self.mute_button = button("Sound on", self.toggle_mute, name="tool", tooltip="Mute or unmute all audio (M)")
        row.addWidget(self.mute_button)
        row.addWidget(button("Briefing", self.show_briefing, name="tool", tooltip="Your responsibilities and the rules of this shift"))
        row.addWidget(button("Debrief", self.show_debrief, name="tool", tooltip="Score breakdown; end the session"))
        row.addWidget(button("Help", self.help_requested.emit, name="tool", tooltip="Open help (F1)"))
        return bar

    def _left_panel(self) -> QFrame:
        panel = card()
        panel.setFixedWidth(250)
        layout = column(panel)
        layout.addWidget(caption("Needs attention"))
        self.attention_box = QVBoxLayout()
        self.attention_box.setSpacing(4)
        layout.addLayout(self.attention_box)
        self.attention_buttons = []
        self.attention_empty = label("Nothing waiting", "muted")
        layout.addWidget(self.attention_empty)
        layout.addWidget(line())
        self.strip_caption = caption("Traffic")
        layout.addWidget(self.strip_caption)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        self.strip_box = QVBoxLayout(holder)
        self.strip_box.setContentsMargins(0, 0, 4, 0)
        self.strip_box.setSpacing(4)
        self.strip_box.addStretch(1)
        scroll.setWidget(holder)
        layout.addWidget(scroll, 1)
        self.strip_buttons = []
        self.sequence_label = label("", "mono")
        self.sequence_label.setObjectName("mono")
        layout.addWidget(self.sequence_label)
        return panel

    def _radar_card(self) -> QFrame:
        panel = card()
        layout = column(panel, 6, 4)
        tools = QHBoxLayout()
        self.left_toggle = button("Strips", self._toggle_left, name="tool", checkable=True, tooltip="Show or hide the traffic panel")
        self.right_toggle = button("Panel", self._toggle_right, name="tool", checkable=True, tooltip="Show or hide the command panel")
        self.left_toggle.setChecked(True)
        self.right_toggle.setChecked(True)
        tools.addWidget(self.left_toggle)
        self.responsibility_label = label("", "muted")
        tools.addWidget(self.responsibility_label, 1)
        tools.addWidget(button("−", lambda: self.radar.zoom(-1), name="tool", tooltip="Zoom out (-)"))
        self.zoom_label = label("", "mono")
        tools.addWidget(self.zoom_label)
        tools.addWidget(button("+", lambda: self.radar.zoom(1), name="tool", tooltip="Zoom in (+)"))
        tools.addWidget(button("Reset view", lambda: self.radar.reset_view(), name="tool", tooltip="Recentre and restore the normal range (Home)"))
        tools.addWidget(self.right_toggle)
        layout.addLayout(tools)
        self.radar = RadarView(theme_name=self.settings["radar_theme"])
        self.radar.aircraft_clicked.connect(self.select)
        self.radar.view_changed.connect(self._view_changed)
        layout.addWidget(self.radar, 1)
        self.status = label("Select an aircraft to give instructions.", "muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        return panel

    def _right_panel(self) -> QFrame:
        holder = QFrame()
        holder.setFixedWidth(320)
        outer = QVBoxLayout(holder)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        selected = card()
        layout = column(selected, 12, 6)
        layout.addWidget(caption("Selected aircraft"))
        self.callsign_label = label("—", "callsign")
        layout.addWidget(self.callsign_label)
        self.detail_label = label("Click an aircraft on the radar or in the traffic list.", "muted", wrap=True)
        self.detail_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.detail_label)
        layout.addWidget(line())
        self.command_caption = caption("Instructions")
        layout.addWidget(self.command_caption)
        self.command_hint = label("", "muted", wrap=True)
        layout.addWidget(self.command_hint)
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)
        self.heading = QSpinBox()
        self.heading.setRange(0, 359)
        self.heading.setSingleStep(5)
        self.heading.setWrapping(True)
        self.heading.setSuffix("°")
        self.altitude = QComboBox()
        self.speed = QSpinBox()
        self.speed.setSingleStep(10)
        self.speed.setSuffix(" kt")
        self.direct = QComboBox()
        self.taxi_target = QComboBox()
        self.taxi_target.setToolTip("Runway or stand for the taxi clearance (real airport layout)")
        self._taxi_target_key = None
        self.rows = {}
        for index, (name, title, editor, verb, handler) in enumerate((
                ("heading", "Heading", self.heading, "Turn", self._issue_heading),
                ("altitude", "Level", self.altitude, "Assign", self._issue_altitude),
                ("speed", "Speed", self.speed, "Assign", self._issue_speed),
                ("direct", "Direct to", self.direct, "Direct", self._issue_direct),
                ("taxi_to", "Taxi to", self.taxi_target, "Taxi", self._taxi))):
            title_label = label(title)
            send = button(verb, handler)
            grid.addWidget(title_label, index, 0)
            grid.addWidget(editor, index, 1)
            grid.addWidget(send, index, 2)
            self.rows[name] = (title_label, editor, send)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self.heading.lineEdit().returnPressed.connect(self._issue_heading)
        self.heading.valueChanged.connect(self._heading_edited)
        self._syncing_heading = False
        self.speed.lineEdit().returnPressed.connect(self._issue_speed)
        self.action_box = QVBoxLayout()
        self.action_box.setSpacing(6)
        self.actions = {}
        handlers = {
            "accept": self._accept, "resume_route": lambda: self._run("resume_route", lambda: self.sim.follow_route(self.selected)),
            "approach": lambda: self._run("approach", lambda: self.sim.clear_approach(self.selected)),
            "cancel_approach": lambda: self._run("cancel_approach", lambda: self.sim.cancel_approach(self.selected)),
            "handoff": lambda: self._run("handoff", lambda: self.sim.handoff(self.selected)),
            "unable": lambda: self._run("unable", lambda: self.sim.unable(self.selected)),
            "taxi": self._taxi, "lineup": lambda: self._run("lineup", lambda: self.sim.line_up(self.selected)),
            "takeoff": lambda: self._run("takeoff", lambda: self.sim.clear_takeoff(self.selected)),
            "land": lambda: self._run("land", lambda: self.sim.clear_landing(self.selected)),
            "go_around": lambda: self._run("go_around", lambda: self.sim.go_around(self.selected)),
            "cross": lambda: self._run("cross", lambda: self.sim.clear_crossing(self.selected)),
            "hold_position": lambda: self._run("hold_position", lambda: self.sim.hold_position(self.selected)),
            "continue_taxi": lambda: self._run("continue_taxi", lambda: self.sim.continue_taxi(self.selected)),
            "ils_auto": lambda: self._run("ils_auto", lambda: self.sim.engage_ils_auto(self.selected)),
            "ils_disengage": lambda: self._run("ils_disengage", lambda: self.sim.disengage_ils(self.selected)),
        }
        for name, handler in handlers.items():
            action = button(COMMAND_LABELS[name], handler, tooltip=COMMAND_TIPS[name])
            self.action_box.addWidget(action)
            self.actions[name] = action
        layout.addLayout(self.action_box)
        outer.addWidget(selected)

        comms = card()
        comms_layout = column(comms, 12, 6)
        header = QHBoxLayout()
        self.comms_caption = caption("Communications")
        header.addWidget(self.comms_caption, 1)
        self.action_filter = QCheckBox("Needs action")
        self.action_filter.setToolTip("Show only transmissions that are still waiting for your reply")
        self.action_filter.toggled.connect(self._render_log)
        header.addWidget(self.action_filter)
        comms_layout.addLayout(header)
        self.comms = CommsLog()
        self.comms.callsign_clicked.connect(self.select)
        comms_layout.addWidget(self.comms, 1)
        outer.addWidget(comms, 1)
        return holder

    def _shortcuts(self) -> None:
        def bind(keys: str, handler) -> None:
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(handler)

        bind("Space", self.toggle_pause)
        bind("Escape", self._escape)
        bind("Tab", self._next_attention)
        bind("H", lambda: self._focus(self.heading))
        bind("A", lambda: self._focus(self.altitude))
        bind("S", lambda: self._focus(self.speed))
        bind("+", lambda: self.radar.zoom(1))
        bind("=", lambda: self.radar.zoom(1))
        bind("-", lambda: self.radar.zoom(-1))
        bind("Home", lambda: self.radar.reset_view())
        bind("M", self.toggle_mute)
        bind("F1", self.help_requested.emit)
        bind("Ctrl+S", self.save_dialog)

    # ------------------------------------------------------------------ session lifecycle
    @property
    def active(self) -> bool:
        return self.sim is not None

    def start(self, simulation, view: dict | None = None, session_path: str | None = None) -> None:
        self.sim = simulation
        self.session_path = session_path
        self.selected = None
        self.last_command, self.command_count, self.accept_count = "", 0, 0
        self._controls_for = None
        self._taxi_target_key = None
        self.comms.reset()
        simulation.drain_events()                 # the opening picture should not replay as a burst of sounds
        self.director.clear()
        self.radar.set_simulation(simulation)
        view = view or {}
        radar_range = view.get("radar_range_nm")
        if isinstance(radar_range, (int, float)) and 1 <= radar_range <= 2000:
            self.radar.set_range(radar_range)
        chosen = view.get("selected_callsign")
        self.speed_group.button(simulation.speed_multiplier).setChecked(True)
        self._populate_static()
        self.select(chosen if isinstance(chosen, str) and simulation.get(chosen) else "")
        self.resume()

    def resume(self) -> None:
        if self.sim is None:
            return
        self.timer.start(1000)
        self.audio_timer.start(100)
        self._refresh()

    def suspend(self) -> None:
        """Leaving the workstation: stop the clock and silence audio, keep the session."""
        self.timer.stop()
        self.audio_timer.stop()
        self.director.clear()

    def end(self) -> None:
        self.suspend()
        self.sim = None
        self.radar.simulation = None
        if self.coach is not None:
            self.coach.finish(mark=False)

    def view_state(self) -> dict:
        return {"selected_callsign": self.selected, "radar_range_nm": float(self.radar.target_range)}

    def apply_settings(self) -> None:
        self.radar.set_theme(self.settings["radar_theme"])
        self.radar.set_display(self.settings["display"])
        self._strip_cache.clear()
        palette = theme(self.settings["radar_theme"])
        self.comms.set_palette(palette["chrome"], palette["radar"])
        muted = self.settings["audio"]["muted"]
        self.mute_button.setText("Muted" if muted else "Sound on")
        if self.sim is not None:
            self._refresh()

    def _populate_static(self) -> None:
        sim = self.sim
        self.station_label.setText(sim.station_name.upper())
        data = profiles()
        if sim.is_position_session:
            config = sim.config
            self.sub_label.setText(f"{sim.profile['label']} · {sim.world.icao} {sim.world.city}")
            self.mode_chip.setText(data["modes"][config.mode]["label"])
            self.difficulty_chip.setText(f"{data['difficulties'][config.difficulty]['label']} · "
                                         f"{data['densities'][config.density]['label']} traffic")
            self.responsibility_label.setText(f"You control: {sim.profile['summary']}")
        else:
            self.sub_label.setText("Legacy authored scenario")
            self.mode_chip.setText(sim.difficulty)
            self.difficulty_chip.setText(sim.mode_config["responsibility"].title())
            self.responsibility_label.setText("Legacy scenario loaded from an older save.")
        self.altitude.clear()
        for value in sim.altitude_options():
            self.altitude.addItem(level_text(value), value)
        self._fill_runway_select()

    MANUAL_ROLES = "__manual_roles__"      # selector entry standing for a per-role manual configuration

    def _runway_select_items(self) -> list[tuple[str, object]]:
        """Selector entries (real runway geometry only): "auto" while both roles are automatic, one entry per
        runway end (both roles on it), and, while the roles are set separately with at least one manual, an
        entry showing that configuration so the selector never claims "auto" when it is not."""
        sim = self.sim
        choices = sim.runway_choices() if hasattr(sim, "runway_choices") else []
        if not choices:
            return []
        items = [(f"RWY auto (wind: {sim.proposed_runway()})", None)]
        if sim.runway_override is None and any(sim.runway_mode(role) == "manual" for role in ("departure", "arrival")):
            config = sim.runway_configuration()
            modes = {role: "auto" if sim.runway_mode(role) == "automatic" else "manual"
                     for role in ("departure", "arrival")}
            items.append((f"DEP {' '.join(config.departure)} {modes['departure']} · "
                          f"ARR {' '.join(config.arrival)} {modes['arrival']}", self.MANUAL_ROLES))
        items += [(f"RWY {end}", end) for end in choices]
        return items

    def _fill_runway_select(self) -> None:
        sim = self.sim
        items = self._runway_select_items()
        self.runway_select.blockSignals(True)
        self.runway_select.clear()
        self.runway_select.setVisible(bool(items))
        self.runway_panel_button.setVisible(bool(items))
        for text, data in items:
            self.runway_select.addItem(text, data)
        if items:
            current = sim.runway_override if sim.runway_override is not None else (
                self.MANUAL_ROLES if self.runway_select.findData(self.MANUAL_ROLES) >= 0 else None)
            self.runway_select.setCurrentIndex(max(0, self.runway_select.findData(current)))
        self.runway_select.blockSignals(False)

    def show_runway_panel(self) -> None:
        if self.runway_panel is None or self.runway_panel.sim is not self.sim:
            if self.runway_panel is not None:
                self.runway_panel.close()
            self.runway_panel = RunwayPanel(self.sim, self)
            self.runway_panel.changed.connect(self._runway_panel_changed)
        self.runway_panel.refresh()
        self.runway_panel.show()
        self.runway_panel.raise_()

    def _runway_panel_changed(self, text: str) -> None:
        self._status(text)
        self._fill_runway_select()
        self._taxi_target_key = None
        self.radar.update()

    def _runway_selected(self, index: int) -> None:
        """Runway choice is not tied to a selected aircraft, so it does not go through _run."""
        end = self.runway_select.itemData(index)
        if end == self.MANUAL_ROLES:              # the configuration already in use: nothing to change
            return
        try:
            self._status(self.sim.set_runway(end))
        except ValueError as error:
            self._status(str(error), error=True)
        self._fill_runway_select()
        self._controls_for = None
        self._refresh()

    # ------------------------------------------------------------------ clock
    def _tick(self) -> None:
        sim = self.sim
        if sim is None:
            return
        was_finished = sim.finished
        sim.tick()
        now = time.monotonic()
        for event in sim.drain_events():
            self.director.submit(event, now)
        self._refresh()
        if sim.finished and not was_finished:
            self.show_debrief()

    def _pump_audio(self) -> None:
        self.director.update(time.monotonic())

    def _set_speed(self, factor: int) -> None:
        if self.sim is not None:
            self.sim.speed_multiplier = factor
            self._status(f"Simulation speed {factor}×")

    def toggle_pause(self) -> None:
        if self.sim is None:
            return
        self.sim.paused = not self.sim.paused
        self._status("Simulation paused. Commands can still be prepared." if self.sim.paused else "Simulation running.")
        self._refresh()

    def toggle_mute(self) -> None:
        audio = self.settings["audio"]
        audio["muted"] = not audio["muted"]
        if audio["muted"]:
            self.director.clear()
        self.settings.save()
        self.mute_button.setText("Muted" if audio["muted"] else "Sound on")

    # ------------------------------------------------------------------ selection and commands
    def select(self, callsign: str) -> None:
        if self.sim is None:
            return
        self.selected = callsign if callsign and self.sim.get(callsign) else None
        self.radar.heading_preview = None          # a prepared heading never carries over to another aircraft
        self.sim.select(self.selected)
        self.radar.selected = self.selected
        self._controls_for = None
        self._refresh()

    def _next_attention(self) -> None:
        if self.sim is None:
            return
        callsigns = list(dict.fromkeys(callsign for callsign, _ in self.sim.attention()))
        if not callsigns:
            callsigns = [plane.callsign for plane in self.sim.aircraft if plane.control == "OWNED"]
        if not callsigns:
            return
        index = callsigns.index(self.selected) + 1 if self.selected in callsigns else 0
        self.select(callsigns[index % len(callsigns)])

    @staticmethod
    def _focus(widget) -> None:
        if widget.isVisible() and widget.isEnabled():
            widget.setFocus(Qt.FocusReason.ShortcutFocusReason)
            if isinstance(widget, QSpinBox):
                widget.selectAll()

    def _status(self, text: str, error: bool = False) -> None:
        colours = theme(self.settings["radar_theme"])["chrome"]
        self.status.setStyleSheet(f"color: {colours['danger' if error else 'muted']}; background: transparent;")
        self.status.setText(text)

    def _run(self, name: str, action, transmit: bool = True) -> None:
        if self.sim is None or not self.selected:
            self._status("Select an aircraft first.", error=True)
            return
        callsign = self.selected
        try:
            text = action()
        except (ValueError, KeyError) as error:
            self._status(str(error).strip("'\""), error=True)
            return
        if transmit:
            self.sim.transmit_clearance(callsign, text)
        self.director.interface(time.monotonic())
        self.last_command = name
        self.command_count += 1
        self._status(text)
        self._controls_for = None
        self._refresh()

    def _issue_heading(self) -> None:
        before = self.command_count
        self._run("heading", lambda: self.sim.issue_heading(self.selected, self.heading.value()))
        if self.command_count != before:
            self._set_heading_preview(None)        # the instruction is now shown as the assigned vector

    def _heading_edited(self, value: int) -> None:
        """Preview a heading the player is preparing; programmatic syncs never create a preview."""
        if self._syncing_heading or self.sim is None:
            return
        plane = self.sim.get(self.selected) if self.selected else None
        allowed = plane is not None and "heading" in self.sim.commands_for(plane)
        self._set_heading_preview(value % 360 if allowed else None)

    def _escape(self) -> None:
        """First Escape cancels a prepared heading; the next one deselects the aircraft."""
        plane = self.sim.get(self.selected) if self.sim is not None and self.selected else None
        if plane is not None and self.radar.heading_preview is not None:
            self._syncing_heading = True
            self.heading.setValue(round(self.radar.instructed_heading(plane)) % 360)
            self._syncing_heading = False
            self._set_heading_preview(None)
            self._status("Heading change cancelled.")
            return
        self.select("")

    def _set_heading_preview(self, value: int | None) -> None:
        if self.radar.heading_preview != value:
            self.radar.heading_preview = value
            self.radar.update()

    def _issue_altitude(self) -> None:
        value = self.altitude.currentData()
        if value is not None:
            self._run("altitude", lambda: self.sim.issue_altitude(self.selected, int(value)))

    def _issue_speed(self) -> None:
        self._run("speed", lambda: self.sim.issue_speed(self.selected, self.speed.value()))

    def _issue_direct(self) -> None:
        if self.direct.currentText():
            self._run("direct", lambda: self.sim.direct_to(self.selected, self.direct.currentText()))

    def _accept(self) -> None:
        before = self.command_count
        self._run("accept", lambda: self.sim.accept_handoff(self.selected), transmit=False)
        if self.command_count != before:
            self.accept_count += 1

    def _taxi(self) -> None:
        def action() -> str:
            plane = self.sim.get(self.selected)
            options = self.sim.taxi_options(plane)
            if getattr(self.sim, "real_layout", False):
                return self.sim.issue_taxi(self.selected, self.taxi_target.currentData() or None)
            if self.sim.is_position_session:
                return self.sim.issue_taxi(self.selected)
            # Legacy scenario: use the first authored route that starts where the aircraft is.
            for route_id in options:
                try:
                    return self.sim.issue_taxi(self.selected, route_id)
                except ValueError:
                    continue
            raise ValueError("No taxi route is available from this position.")

        self._run("taxi", action)

    # ------------------------------------------------------------------ panels
    def _toggle_left(self) -> None:
        self.left_panel.setVisible(self.left_toggle.isChecked())

    def _toggle_right(self) -> None:
        self.right_panel.setVisible(self.right_toggle.isChecked())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        narrow = self.width() < 1120
        if narrow and self.left_toggle.isChecked() and not getattr(self, "_auto_hidden", False):
            self._auto_hidden = True
            self.left_toggle.setChecked(False)
            self._toggle_left()
        elif not narrow and getattr(self, "_auto_hidden", False):
            self._auto_hidden = False
            self.left_toggle.setChecked(True)
            self._toggle_left()
        if self.coach is not None:
            self.coach.reposition()

    def _view_changed(self) -> None:
        self.zoom_label.setText(self.radar.zoom_text())

    # ------------------------------------------------------------------ refresh
    def _colour(self, key: str) -> str:
        return theme(self.settings["radar_theme"])["radar"][key]

    def _plane_colour(self, plane) -> str:
        if plane.emergency:
            return self._colour("emergency")
        if plane.control in STATE_COLOURS:
            return self._colour(STATE_COLOURS[plane.control])
        if plane.movement_domain == "SURFACE":
            return self._colour("surface")
        if plane.flow == "OVF" or plane.phase == "ENROUTE":
            return self._colour("overflight")
        return self._colour("arrival" if plane.arrival else "departure")

    def _refresh(self) -> None:
        sim = self.sim
        if sim is None:
            return
        if self.selected and sim.get(self.selected) is None:
            self.selected = None
            self.radar.selected = None
            self._controls_for = None
        conflicts = sim.conflicts()
        self.radar.conflicts = conflicts
        self.radar.selected = self.selected
        self.radar.update()
        now = time.monotonic()
        self.director.set_condition("loss", any(item.severity == "LOSS" and item.minutes <= 0 for item in conflicts), now)
        self.clock_label.setText(sim.clock.strip())
        self.pause_button.setText("Resume" if sim.paused else "Pause")
        self.zoom_label.setText(self.radar.zoom_text())
        summary = sim.summary()
        self.score_label.setText(f"SCORE {summary['score']}")
        if sim.position == "enroute" and sim.is_position_session:
            self.environment_label.setText(sim.hub["fir_label"])
        else:
            occupied = f" · occupied by {sim.runway_occupied_by}" if sim.runway_occupied_by else ""
            if getattr(sim, "real_runways", False):
                runway = sim.configuration_text()
                pending = (f" → {sim.configuration_text(sim.pending_configuration)} when vacated"
                           if sim.pending_configuration else "")
                warn = " ⚠" if sim.runway_warnings else ""
                self.environment_label.setText(f"{runway}{pending}{warn}{occupied} · wind {sim.weather['wind']} · "
                                               f"{sim.weather['conditions']}")
                self.environment_label.setToolTip(chr(10).join(sim.runway_warnings))
                if self.runway_panel is not None and self.runway_panel.isVisible():
                    self.runway_panel.refresh()
            else:
                runway = " / ".join(sim.active_runways)
                pending = f" → {sim.pending_runways[0]} when vacated" if sim.pending_runways else ""
                self.environment_label.setText(f"RWY {runway}{pending}{occupied} · wind {sim.weather['wind']} · {sim.weather['conditions']}")
            if self.runway_select.isVisible() and hasattr(sim, "proposed_runway"):
                shown = [self.runway_select.itemText(i) for i in range(self.runway_select.count())]
                if shown != [text for text, _ in self._runway_select_items()]:
                    self._fill_runway_select()
        self._refresh_attention()
        self._refresh_strips()
        self._refresh_selected()
        self._render_log()
        if self.coach is not None:
            self.coach.poll()

    def _refresh_attention(self) -> None:
        items = self.sim.attention()
        while len(self.attention_buttons) < len(items):
            entry = button("", name="attention")
            entry.clicked.connect(lambda checked=False, b=entry: self.select(b.property("callsign")))
            self.attention_box.addWidget(entry)
            self.attention_buttons.append(entry)
        for index, entry in enumerate(self.attention_buttons):
            if index < len(items) and index < 8:
                callsign, reason = items[index]
                entry.setProperty("callsign", callsign)
                entry.setText(f"{callsign}  {reason}")
                entry.setToolTip(f"{callsign}: {reason}")
                entry.show()
            else:
                entry.hide()
        self.attention_empty.setVisible(not items)
        if len(items) > 8:
            self.attention_empty.setText(f"+{len(items) - 8} more waiting")
            self.attention_empty.show()
        else:
            self.attention_empty.setText("Nothing waiting")

    def _refresh_strips(self) -> None:
        sim = self.sim
        order = {"OWNED": 0, "PENDING": 1, "RELEASED": 2}
        planes = sorted((plane for plane in sim.aircraft if plane.control != "RELEASED"),
                        key=lambda plane: (order[plane.control], plane.callsign))
        owned = sum(1 for plane in planes if plane.control == "OWNED")
        self.strip_caption.setText(f"TRAFFIC · {owned} ON FREQUENCY")
        while len(self.strip_buttons) < len(planes):
            strip = button("", name="strip", checkable=True)
            strip.clicked.connect(lambda checked=False, b=strip: self.select(b.property("callsign")))
            self.strip_box.insertWidget(self.strip_box.count() - 1, strip)
            self.strip_buttons.append(strip)
        chrome = theme(self.settings["radar_theme"])["chrome"]
        for index, strip in enumerate(self.strip_buttons):
            if index >= len(planes):
                strip.hide()
                continue
            plane = planes[index]
            if plane.movement_domain == "SURFACE":
                state = plane.phase
            else:
                state = f"{plane.altitude / 100:03.0f}"
                if abs(plane.assigned_altitude - plane.altitude) > 150:
                    state += ("↑" if plane.assigned_altitude > plane.altitude else "↓") + f"{plane.assigned_altitude / 100:03.0f}"
            flag = "HANDOFF" if plane.control == "PENDING" else plane.emergency or ("REQUEST" if plane.request else "")
            text = f"{plane.callsign:<8}{plane.aircraft_type:<5}{state}\n{plane.origin}→{plane.destination}  {flag}"
            colour = self._plane_colour(plane)
            selected = plane.callsign == self.selected
            key = (text, colour, selected)
            strip.setProperty("callsign", plane.callsign)
            if self._strip_cache.get(index) != key:
                self._strip_cache[index] = key
                strip.setText(text)
                strip.setChecked(selected)
                strip.setStyleSheet(f"border-left: 4px solid {colour};"
                                    + (f" color: {chrome['muted']};" if plane.control == "PENDING" else ""))
            strip.show()
        if sim.position != "enroute" and (not sim.is_position_session or sim.rules["show_sequence"]):
            slots = sim.arrival_sequence()[:4]
            if slots:
                rows = "\n".join(f"{index + 1}  {slot.callsign:<8}{slot.sequence_eta_min:4.1f} min"
                                 for index, slot in enumerate(slots))
                self.sequence_label.setText("ARRIVAL SEQUENCE (estimate)\n" + rows)
                self.sequence_label.show()
                return
        self.sequence_label.hide()

    def _refresh_selected(self) -> None:
        sim = self.sim
        plane = sim.get(self.selected) if self.selected else None
        chrome = theme(self.settings["radar_theme"])["chrome"]
        if plane is None:
            self._set_heading_preview(None)
            self.callsign_label.setText("—")
            self.detail_label.setText("Click an aircraft on the radar or in the traffic list.")
            self.command_hint.setText("")
            for widgets in self.rows.values():
                for widget in widgets:
                    widget.hide()
            for action in self.actions.values():
                action.hide()
            self.command_caption.hide()
            return
        self.command_caption.show()
        variant = sim.aircraft_variants.get(plane.aircraft_variant_id, {})
        model = f"{variant.get('manufacturer', '')} {variant.get('model', plane.aircraft_type)}".strip()
        self.callsign_label.setText(plane.callsign)
        self.callsign_label.setStyleSheet(f"color: {self._plane_colour(plane)}; background: transparent;")
        rows = [f"<b>{html.escape(plane.airline)}</b> · {html.escape(model)} ({plane.aircraft_type}) · wake {plane.wake}",
                f"{plane.origin} → {plane.destination}"]
        if plane.movement_domain == "AIR":
            target = "" if abs(plane.assigned_altitude - plane.altitude) <= 150 else f" → {level_text(plane.assigned_altitude)}"
            rows.append(f"<span style='font-family:Consolas'>{level_text(plane.altitude)}{target} · "
                        f"{plane.speed:.0f} kt · HDG {plane.heading:03.0f}°</span>")
            if plane.navigation_mode == "ROUTE" and plane.route_index < len(plane.flight_plan):
                navigation = f"Direct {plane.flight_plan[plane.route_index].identifier}"
            elif plane.established:
                kind = sim.approach_label(plane.approach_runway) if hasattr(sim, "approach_label") else "ILS"
                navigation = f"Established {kind} {plane.approach_runway}"
            elif plane.approach_runway:
                kind = sim.approach_label(plane.approach_runway) if hasattr(sim, "approach_label") else "ILS"
                navigation = f"Cleared {kind} {plane.approach_runway}, not yet established"
            else:
                navigation = f"On heading {plane.assigned_heading:03.0f}°"
            rows.append(f"{navigation} · {math.hypot(plane.x, plane.y):.0f} NM from field")
            guidance = sim.ils_guidance(plane) if hasattr(sim, "ils_guidance") else None
            if guidance is not None:
                rows += ils_rows(guidance)
            glide = sim.glide_path(plane) if hasattr(sim, "glide_path") and plane.approach_runway else None
            if glide is not None:
                side = "above" if glide["deviation_ft"] >= 0 else "below"
                rows.append(f"Glide path {glide['angle_deg']:.1f}° (ILS data): {abs(glide['deviation_ft']):.0f} ft {side}")
            elif plane.approach_runway and getattr(sim, "real_runways", False) and (
                    guidance is None or guidance["provider"] != "simulated"):
                rows.append("No glide-path data for this runway")
            if plane.exit_fix and plane.flow in ("DEP", "OVF") and sim.position != "tower":
                rows.append(f"Exit: <b>{plane.exit_fix}</b>"
                            + (f" at or above {level_text(plane.exit_altitude)}" if plane.flow == "DEP" and sim.position == "approach" else ""))
            elif plane.flow == "ARR" and sim.position == "enroute":
                rows.append(f"Deliver to Approach at {level_text(plane.exit_altitude)} or below FL170")
        else:
            rows.append(f"On the ground · {plane.phase.title()}" + (f" · {plane.speed:.0f} kt" if plane.speed >= 1 else ""))
            ground = sim.ground_status(plane) if hasattr(sim, "ground_status") else ""
            if ground:
                rows.append(html.escape(ground))
        if plane.control == "PENDING":
            rows.append(f"<span style='color:{self._colour('handoff')}'>Offered by {html.escape(plane.unit_from)}: accept to take control</span>")
        elif plane.control == "RELEASED":
            rows.append(f"<span style='color:{chrome['muted']}'>Transferred to {html.escape(plane.unit_to)}</span>")
        if plane.emergency:
            rows.append(f"<span style='color:{self._colour('emergency')}'><b>{plane.emergency} emergency: give priority</b></span>")
        if plane.pending_error:
            rows.append(f"<span style='color:{chrome['warning']}'><b>Incorrect readback: repeat the instruction</b></span>")
        if plane.request and plane.control == "OWNED":
            request = sim.request_text(plane) if sim.is_position_session else plane.request
            rows.append(f"<span style='color:{chrome['warning']}'><b>{html.escape(request)}</b></span>")
        self.detail_label.setText("<br>".join(rows))
        commands = sim.commands_for(plane)
        if "heading" not in commands:
            self._set_heading_preview(None)
        real_taxi = "taxi" in commands and getattr(sim, "real_layout", False)
        for name, widgets in self.rows.items():
            for widget in widgets:
                widget.setVisible(real_taxi if name == "taxi_to" else name in commands)
        if real_taxi:
            self.rows["taxi_to"][2].hide()        # the Taxi button below issues the clearance
            self._fill_taxi_targets(plane)
        primary = self._primary_command(plane, commands)
        for name, action in self.actions.items():
            action.setVisible(name in commands)
            wanted = "primary" if name == primary else "danger" if name == "go_around" else ""
            if action.objectName() != wanted:
                action.setObjectName(wanted)
                restyle(action)
        if "handoff" in commands:
            self.actions["handoff"].setText(f"Handoff to {plane.unit_to}" if plane.unit_to else "Handoff")
        if "approach" in commands and hasattr(sim, "approach_label"):
            runway = sim.arrival_runway_for(plane) if hasattr(sim, "arrival_runway_for") else sim.active_runways[0]
            self.actions["approach"].setText(f"Cleared {sim.approach_label(runway)} approach {runway}")
        if "ils_auto" in commands and hasattr(sim, "ils_selection"):
            runway = plane.approach_runway or (sim.arrival_runway_for(plane) if hasattr(sim, "arrival_runway_for")
                                               else sim.active_runways[0])
            self.actions["ils_auto"].setText(f"{sim.ils_selection(runway).label} auto-follow {runway}")
        if real_taxi:
            self.actions["taxi"].setText("Taxi (re-route)" if plane.phase == "TAXIING" else "Taxi")
        elif "taxi" in commands and sim.is_position_session:
            self.actions["taxi"].setText("Taxi to stand" if plane.phase == "VACATED" else f"Taxi to runway {sim.active_runways[0]}")
        if not commands:
            self.command_hint.setText("This aircraft is not under your control." if plane.control != "OWNED"
                                      else "No instructions apply right now.")
        else:
            self.command_hint.setText("")
        if self._controls_for != plane.callsign:
            self._controls_for = plane.callsign
            self._syncing_heading = True
            self.heading.setValue(round(self.radar.instructed_heading(plane)) % 360)
            self._syncing_heading = False
            low, high = sim.speed_limits(plane)
            self.speed.setRange(low, high)
            self.speed.setValue(int(round((plane.assigned_speed or plane.speed) / 10.0) * 10))
            options = sim.altitude_options()
            nearest = min(range(len(options)), key=lambda index: abs(options[index] - plane.assigned_altitude))
            if plane.request.startswith("ALT:") and int(plane.request[4:]) in options:
                nearest = options.index(int(plane.request[4:]))
            self.altitude.setCurrentIndex(nearest)
            self.direct.clear()
            self.direct.addItems(sim.direct_options(plane))

    def _fill_taxi_targets(self, plane) -> None:
        """Refill the taxi-target list when the aircraft, its phase or its route changes (not every tick)."""
        state = self.sim.ground.states.get(plane.callsign)
        key = (plane.callsign, plane.phase, id(state.route) if state else None, state.stand if state else "",
               tuple(self.sim.active_runways), tuple(getattr(self.sim, "departure_runways", ())))
        if key == self._taxi_target_key:
            return
        self._taxi_target_key = key
        current = self.taxi_target.currentData()
        self.taxi_target.blockSignals(True)
        self.taxi_target.clear()
        for option in self.sim.taxi_options(plane):
            self.taxi_target.addItem(self.sim.taxi_option_label(option), option)
        index = self.taxi_target.findData(current)
        self.taxi_target.setCurrentIndex(index if index >= 0 else 0)
        self.taxi_target.blockSignals(False)

    @staticmethod
    def _primary_command(plane, commands: list[str]) -> str:
        """The single most likely next action, highlighted for the player."""
        if "accept" in commands:
            return "accept"
        for request, command in (("LANDING", "land"), ("TAXI", "taxi"), ("TAKEOFF", "takeoff"), ("VECTORS", "approach"),
                                 ("CROSS", "cross")):
            if plane.request.startswith(request) and command in commands:
                return command
        return ""

    # ------------------------------------------------------------------ communications log
    def _render_log(self) -> None:
        """Mirror the simulation's chronological radio log; see atc/ui/comms.py for the scroll rules."""
        sim = self.sim
        if sim is None:
            return
        waiting = {callsign for callsign, _ in sim.attention()}
        count = self.comms.sync(sim.communication_log, waiting, self.action_filter.isChecked())
        self.comms_caption.setText(f"COMMS · {count} WAITING" if count else "COMMUNICATIONS")

    # ------------------------------------------------------------------ dialogs
    def _dialog(self, title: str, body: str, buttons: list[tuple[str, str]]) -> str:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setMinimumWidth(560)
        layout = column(dialog, 18, 12)
        text = QLabel(body)
        text.setTextFormat(Qt.TextFormat.RichText)
        text.setWordWrap(True)
        layout.addWidget(text)
        row = QHBoxLayout()
        row.addStretch(1)
        result = {"value": buttons[-1][0]}
        for key, caption_text in buttons:
            choice = button(caption_text, name="primary" if key == buttons[-1][0] else "")

            def pick(checked: bool = False, value: str = key) -> None:
                result["value"] = value
                dialog.accept()

            choice.clicked.connect(pick)
            row.addWidget(choice)
        layout.addLayout(row)
        dialog.exec()
        return result["value"]

    def briefing_html(self) -> str:
        sim = self.sim
        if not sim.is_position_session:
            return "<h2>Legacy scenario</h2><p>This session was loaded from an older save file.</p>"
        rules, profile = sim.rules, sim.profile

        def items(values) -> str:
            return "".join(f"<li>{html.escape(value)}</li>" for value in values)

        handoffs = ("automatic in both directions" if rules["auto_accept_handoff"] and rules["auto_transfer"]
                    else "you accept incoming aircraft; outgoing transfers are automatic" if rules["auto_transfer"]
                    else "you accept incoming aircraft and hand off outgoing aircraft yourself")
        extras = [name for flag, name in ((rules["pilot_requests"], "pilot requests"),
                                          (rules["readback_errors"], "readback errors"),
                                          (rules["emergencies"], "emergencies"), (rules["wake_rules"], "wake spacing"),
                                          (rules["weather_shift"], "wind shifts")) if flag]
        return (f"<h2>{html.escape(sim.station_name)}</h2>"
                f"<p><b>{profile['label']}</b> at {html.escape(sim.world.name)} ({sim.world.icao}). {sim.runway_text()}</p>"
                f"<p>{html.escape(sim.layout_text())}</p>"
                f"<p><b>You are responsible for</b></p><ul>{items(profile['responsibilities'])}</ul>"
                f"<p><b>Not your job at this position</b></p><ul>{items(profile['not_responsible'])}</ul>"
                f"<p><b>Objectives</b></p><ul>{items(profile['objectives'])}</ul>"
                f"<p><b>Rules for this shift</b></p><ul>"
                f"<li>Separation: {rules['horizontal_separation_nm']:g} NM or {rules['vertical_separation_ft']:,} ft</li>"
                f"<li>Conflict look-ahead: {rules['prediction_horizon_min']:g} minutes"
                f"{'' if rules['show_predictions'] else ' (alerts only, no predicted-conflict lines)'}</li>"
                f"<li>Handoffs: {handoffs}</li>"
                f"<li>Traffic: about {rules['traffic_target']} aircraft at a time, "
                f"{rules['flights_per_hour'] * rules['traffic_rate']:.0f} new flights per hour</li>"
                f"<li>Active: {', '.join(extras) if extras else 'no pilot requests, errors or emergencies'}</li></ul>")

    def _modal(self, show) -> str:
        """Pause the simulation while a dialog is open, then restore the previous state."""
        was_paused = self.sim.paused
        self.sim.paused = True
        try:
            return show()
        finally:
            if self.sim is not None:
                self.sim.paused = was_paused
                self._refresh()

    def show_briefing(self) -> None:
        if self.sim is not None:
            self._modal(lambda: self._dialog("Position briefing", self.briefing_html(), [("ok", "Start controlling")]))

    def show_debrief(self) -> None:
        if self.sim is None:
            return
        summary = self.sim.summary()
        minutes = summary["elapsed_seconds"] // 60
        rows = "".join(f"<tr><td style='padding:2px 18px 2px 0'>{html.escape(name)}</td><td align='right'><b>{value}</b></td></tr>"
                       for name, value in summary["lines"])
        body = (f"<h2>Shift debrief · {html.escape(self.sim.station_name)}</h2>"
                f"<p>{minutes} minutes on position · <b>Score {summary['score']}</b>"
                + (f" · Grade <b>{summary['grade']}</b>" if summary["grade"] else "") + "</p>"
                + (f"<table>{rows}</table>" if rows else "<p>No statistics are recorded for legacy scenarios.</p>"))
        finished = self.sim.finished
        buttons = [("end", "End session")] if finished else [("end", "End session"), ("continue", "Keep controlling")]
        if self._modal(lambda: self._dialog("Debrief", body, buttons)) == "end":
            self.session_ended.emit()

    def save_dialog(self) -> None:
        if self.sim is None:
            return
        path = self.session_path

        def ask() -> str:
            return QFileDialog.getSaveFileName(self, "Save ATC session", "ATC Session.atc", "ATC Session (*.atc)")[0]

        if not path:
            path = self._modal(ask)
        if not path:
            return
        if not path.lower().endswith(".atc"):
            path += ".atc"
        try:
            save_session(self.sim, path, self.view_state())
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Save failed", str(error))
            return
        self.session_path = path
        self._status(f"Session saved to {path}")
