"""Guided first-session tutorial: a small coach card that walks through the essentials step by step."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout

from atc.config import SessionConfig
from atc.ui.widgets import button, column, label

TUTORIAL_CONFIG = dict(position="approach", airport="VVTS", mode="standard", difficulty="easy", density="low",
                       seed=7, weather="fair", time_of_day="midday")


def tutorial_config() -> SessionConfig:
    return SessionConfig(**TUTORIAL_CONFIG)


# (title, text, completion check name or "" for a plain Next step)
STEPS = [
    ("Welcome to the radar",
     "This is your scope. The airport is in the centre, the rings mark distance in nautical miles and north is up. "
     "You are <b>Ho Chi Minh Approach</b>: you sequence arrivals onto the runway and climb departures out.", ""),
    ("Aircraft and their labels",
     "Each symbol is an aircraft: <b>circles are arrivals</b>, <b>triangles are departures</b>. The label shows the "
     "callsign, then level and speed (<code>080↓050 23</code> = 8,000 ft descending to 5,000 ft, 230 knots), then the "
     "aircraft type and where it is going. Filled symbols are yours; hollow ones are not on your frequency.", ""),
    ("Select an aircraft",
     "<b>Click any aircraft</b> on the radar, or its strip in the traffic list on the left. Its details and the "
     "instructions you can give appear on the right.", "selected"),
    ("Zoom",
     "<b>Roll the mouse wheel</b> over the radar to zoom in or out one step. The zoom is centred on the cursor and the "
     "range is shown at the bottom left.", "zoomed"),
    ("Pan and reset",
     "<b>Drag</b> the radar to move the view. <b>Double-click</b> empty radar (or press Home) to return to the normal "
     "view. Try dragging now.", "panned"),
    ("Accept a handoff",
     "New arrivals are <b>offered</b> to you by Control: you hear a descending chime, the aircraft shows <b>HO</b> and it "
     "appears under <i>Needs attention</i>. Select it and press <b>Accept handoff</b>. Press Tab to jump to the next "
     "aircraft that is waiting. If none is waiting yet, press Next.", "accepted"),
    ("Give a heading",
     "Select one of your aircraft, set a value in <b>Heading</b> and press <b>Turn</b>. The pilot reads the instruction "
     "back in the communications panel and you hear it on the radio.", "heading"),
    ("Change a level",
     "Choose a level in <b>Level</b> and press <b>Assign</b>. Arrivals need to come down to about 4,000 ft before the "
     "final approach; departures need to climb to 10,000 ft before they leave your area.", "altitude"),
    ("Onto the approach",
     "To land an arrival: steer it towards the dashed centreline that extends from the runway, on a heading within "
     "about 30 degrees of the runway direction, then press <b>Cleared ILS approach</b>. It captures the approach, shows "
     "<code>ILS</code> and goes to Tower by itself. Departures are sent <b>Direct</b> to their exit gate.", ""),
    ("Separation and conflicts",
     "Keep aircraft <b>3 NM or 1,000 ft</b> apart. An amber dashed line and a two-tone alert mean a conflict is "
     "predicted; red with rapid beeps means separation is already lost. Change a level, a heading or a speed to fix it.", ""),
    ("Radio and requests",
     "Everything said on frequency is in the <b>Communications</b> panel. Entries marked <b>reply needed</b> are waiting "
     "for you. Each kind of event has its own sound, and pilots are spoken aloud with the computer's built-in voice. "
     "Volumes are in Settings.", ""),
    ("You have the frequency",
     "That is the core of it. <b>Briefing</b> shows your responsibilities, <b>Debrief</b> shows your score, and "
     "<b>Help</b> (F1) explains every position. Carry on with this session, or go back to the menu and set up your own.", ""),
]


class TutorialCoach(QFrame):
    def __init__(self, workstation, settings) -> None:
        super().__init__(workstation)
        self.workstation = workstation
        self.settings = settings
        self.index = 0
        self.setObjectName("coach")
        self.setFixedWidth(470)
        layout = column(self, 14, 8)
        self.step_label = label("", "caption")
        self.title_label = label("", "heading")
        self.text_label = label("", wrap=True)
        self.text_label.setTextFormat(Qt.TextFormat.RichText)
        self.done_label = label("", "muted")
        layout.addWidget(self.step_label)
        layout.addWidget(self.title_label)
        layout.addWidget(self.text_label)
        layout.addWidget(self.done_label)
        row = QHBoxLayout()
        self.skip_button = button("Skip tutorial", lambda: self.finish(mark=True))
        self.back_button = button("Back", self.back)
        self.next_button = button("Next", self.advance, name="primary")
        row.addWidget(self.skip_button)
        row.addStretch(1)
        row.addWidget(self.back_button)
        row.addWidget(self.next_button)
        layout.addLayout(row)
        self._baseline = {}
        self._show()

    # ------------------------------------------------------------------ flow
    def _snapshot(self) -> dict:
        ws = self.workstation
        return {"range": ws.radar.target_range, "center": tuple(ws.radar.center), "accepts": ws.accept_count,
                "commands": ws.command_count}

    def _show(self) -> None:
        title, text, check = STEPS[self.index]
        self.step_label.setText(f"TUTORIAL · STEP {self.index + 1} OF {len(STEPS)}")
        self.title_label.setText(title)
        self.text_label.setText(text)
        self.back_button.setEnabled(self.index > 0)
        self.next_button.setText("Finish" if self.index == len(STEPS) - 1 else "Next")
        self.done_label.setText("Try it now, or press Next to continue." if check else "")
        self._baseline = self._snapshot()
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()

    def advance(self) -> None:
        if self.index >= len(STEPS) - 1:
            self.finish(mark=True)
            return
        self.index += 1
        self._show()

    def back(self) -> None:
        if self.index > 0:
            self.index -= 1
            self._show()

    def completed(self) -> bool:
        """Has the player performed the action this step asks for?"""
        check = STEPS[self.index][2]
        ws = self.workstation
        if check == "selected":
            return ws.selected is not None
        if check == "zoomed":
            return ws.radar.target_range != self._baseline["range"]
        if check == "panned":
            return tuple(ws.radar.center) != self._baseline["center"]
        if check == "accepted":
            return ws.accept_count > self._baseline["accepts"]
        if check in ("heading", "altitude"):
            return ws.command_count > self._baseline["commands"] and ws.last_command == check
        return False

    def poll(self) -> None:
        if self.isVisible() and STEPS[self.index][2] and self.completed():
            self.done_label.setText("✓ Done. Press Next.")
            self.next_button.setFocus()

    def finish(self, mark: bool) -> None:
        if mark:
            self.settings["tutorial_completed"] = True
            self.settings.save()
        self.hide()
        self.workstation.coach = None
        self.deleteLater()

    def reposition(self) -> None:
        radar = self.workstation.radar
        origin = radar.mapTo(self.workstation, radar.rect().topLeft())
        self.move(origin.x() + max(8, radar.width() - self.width() - 14),
                  origin.y() + max(8, radar.height() - self.height() - 34))
