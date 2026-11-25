"""Runway configuration panel: departure and arrival runways, each automatic or chosen by the controller.

Opened from the workstation's top bar beside the quick runway selector. Every runway end is listed under
DEPARTURE and under ARRIVAL with its status; ends that cannot be chosen are disabled and say why. Physical
runways can be closed and reopened. All rules live in the session (atc/runway_config.py); this panel only
collects the choice and shows the result or the refusal.

The panel holds the controller's edits as a draft: the workstation refreshes it every second, and a refresh
updates the status texts but never overwrites an unapplied choice (the Automatic switches and the runway
boxes). Apply puts the draft in use (or shows the refusal and keeps it); Revert discards it.
"""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout)

from atc import runway_config as rc
from atc.ui.widgets import button, label

ROLE_TITLES = {rc.DEPARTURE: "DEPARTURE", rc.ARRIVAL: "ARRIVAL"}


class RunwayPanel(QDialog):
    changed = Signal(str)          # status text after an applied change

    def __init__(self, simulation, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Runway configuration")
        self.setModal(False)
        self.sim = simulation
        self.automatic: dict[str, QCheckBox] = {}
        self.boxes: dict[str, dict[str, QCheckBox]] = {}
        self.status: dict[str, dict[str, QLabel]] = {}
        self.close_buttons: dict[str, QPushButton] = {}
        self.draft = False             # unapplied edits: refresh() leaves the switches and boxes alone
        root = QVBoxLayout(self)
        root.addWidget(label("RUNWAY CONFIGURATION", "station"))
        self.summary = label("", "mono")
        root.addWidget(self.summary)
        roles = QHBoxLayout()
        for role in rc.ROLES:
            group = QGroupBox(ROLE_TITLES[role])
            grid = QGridLayout(group)
            auto = QCheckBox("Automatic (wind, weather, demand)")
            auto.toggled.connect(lambda checked, r=role: self._mode_toggled(r, checked))
            self.automatic[role] = auto
            grid.addWidget(auto, 0, 0, 1, 2)
            self.boxes[role], self.status[role] = {}, {}
            for row, item in enumerate(self._rows(), start=1):
                box = QCheckBox(f"RWY {item['end']}")
                box.toggled.connect(self._box_toggled)
                state = label("", "muted")
                self.boxes[role][item["end"]] = box
                self.status[role][item["end"]] = state
                grid.addWidget(box, row, 0)
                grid.addWidget(state, row, 1)
            roles.addWidget(group)
        root.addLayout(roles)
        closures = QGroupBox("RUNWAYS")
        grid = QGridLayout(closures)
        for row, runway in enumerate(sorted({item["runway"] for item in self._rows()})):
            grid.addWidget(label(runway, "mono"), row, 0)
            close = button("Close", lambda _=False, r=runway: self._toggle_closed(r), name="tool",
                           tooltip="Close this runway to take-off and landing, or reopen it")
            self.close_buttons[runway] = close
            grid.addWidget(close, row, 1)
        excluded = [item for item in self.sim.runway_status() if item.get("excluded")]
        for offset, item in enumerate(excluded, start=len(self.close_buttons)):
            note = label(f"{item['end']}: not used for take-off or landing ({item['excluded']})", "muted", wrap=True)
            grid.addWidget(note, offset, 0, 1, 2)
        root.addWidget(closures)
        self.warnings = label("", "muted", wrap=True)
        root.addWidget(self.warnings)
        self.message = label("", "muted", wrap=True)
        root.addWidget(self.message)
        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(button("Apply", self.apply, name="primary", tooltip="Put this configuration in use"))
        actions.addWidget(button("Revert", self.revert, name="tool",
                                 tooltip="Discard unapplied changes and show the configuration in use"))
        actions.addWidget(button("Close panel", self.close, name="tool"))
        root.addLayout(actions)
        self.refresh()

    def _rows(self) -> list[dict]:
        return [item for item in self.sim.runway_status() if not item.get("excluded")]

    # ------------------------------------------------------------------ state <-> widgets
    def refresh(self) -> None:
        sim = self.sim
        pending = sim.pending_configuration
        self.summary.setText(f"In use: {sim.configuration_text()}"
                             + (f"   →   {sim.configuration_text(pending)} once vacated" if pending else ""))
        rows = {item["end"]: item for item in self._rows()}
        for role in rc.ROLES:
            if not self.draft:
                self.automatic[role].blockSignals(True)
                self.automatic[role].setChecked(sim.runway_mode(role) == "automatic")
                self.automatic[role].blockSignals(False)
            auto = self.automatic[role].isChecked()
            for end, box in self.boxes[role].items():
                item = rows[end]
                if not self.draft:
                    box.blockSignals(True)
                    box.setChecked(item[role])
                    box.blockSignals(False)
                reason = item["reasons"][role]
                box.setEnabled(not auto and not item["closed"])
                both = item[rc.DEPARTURE] and item[rc.ARRIVAL]
                if item["closed"]:
                    text = "Closed"
                elif item[role]:
                    text = "Active" + (" · DEP + ARR" if both else "")
                else:
                    text = "Inactive" + (f" · {reason}" if reason else "")
                self.status[role][end].setText(text if len(text) <= 64 else text[:61] + "…")
                self.status[role][end].setToolTip(reason)
                box.setToolTip(reason or ("Serves departures and arrivals" if both else ""))
        for runway, close in self.close_buttons.items():
            close.setText("Reopen" if runway in sim.closed_runways else "Close")
        notes = [f"⚠ {warning}" for warning in sim.runway_warnings]
        if self.draft:
            notes.append("Unapplied changes: Apply to put them in use, Revert to discard.")
        self.warnings.setText("\n".join(notes))

    def _mode_toggled(self, role: str, auto: bool) -> None:
        """Automatic on or off for one role. Turning it off starts a manual choice from the runways that role
        uses now; nothing changes in the simulation until Apply."""
        self.draft = True
        closed = self._closed_ends()
        in_use = set(self.sim.runway_configuration().role(role))
        for end, box in self.boxes[role].items():
            if not auto:
                box.blockSignals(True)
                box.setChecked(end in in_use)
                box.blockSignals(False)
            box.setEnabled(not auto and end not in closed)
        self.refresh()

    def _box_toggled(self, _checked: bool) -> None:
        self.draft = True
        self.refresh()

    def _closed_ends(self) -> set[str]:
        return {item["end"] for item in self._rows() if item["closed"]}

    def selection(self) -> tuple[list[str] | None, list[str] | None]:
        chosen = []
        for role in rc.ROLES:
            if self.automatic[role].isChecked():
                chosen.append(None)
            else:
                chosen.append([end for end, box in self.boxes[role].items() if box.isChecked()])
        return chosen[0], chosen[1]

    # ------------------------------------------------------------------ actions
    def apply(self) -> None:
        departure, arrival = self.selection()
        try:
            text = self.sim.set_runway_configuration(departure, arrival)
        except ValueError as error:
            self.message.setText(str(error))      # the draft stays, so the choice can be corrected
            self.refresh()
            return
        self.draft = False
        self.message.setText(text)
        self.refresh()
        self.changed.emit(text)

    def revert(self) -> None:
        self.draft = False
        self.message.setText("")
        self.refresh()

    def _toggle_closed(self, runway: str) -> None:
        try:
            text = (self.sim.reopen_runway(runway) if runway in self.sim.closed_runways
                    else self.sim.close_runway(runway))
        except ValueError as error:
            self.message.setText(str(error))
            return
        self.draft = False                       # a closure changes the configuration in use: show it
        self.message.setText(text)
        self.refresh()
        self.changed.emit(text)
