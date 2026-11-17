"""Application shell: owns settings, audio and the active session, and switches between pages."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QMainWindow, QMessageBox, QStackedWidget

from atc.audio import AudioDirector, create_backend
from atc.config import SessionConfig
from atc.persistence import SaveFormatError, open_session, save_session
from atc.session import PositionSession
from atc.settings import Settings, user_data_dir
from atc.ui.pages import AboutPage, HelpPage, MainMenuPage, SettingsPage, SetupPage
from atc.ui.theme import stylesheet
from atc.ui.tutorial import TutorialCoach, tutorial_config
from atc.ui.workstation import Workstation


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings | None = None, audio_backend=None) -> None:
        super().__init__()
        self.settings = settings or Settings()
        backend = audio_backend or create_backend(user_data_dir() / "audio", self)
        self.director = AudioDirector(backend, self.settings["audio"])
        self.setWindowTitle("ATC Simulator")
        self.setMinimumSize(1100, 700)
        window = self.settings["window"]
        self.resize(max(1100, window["width"]), max(700, window["height"]))
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.menu = MainMenuPage(self.settings)
        self.setup = SetupPage(self.settings)
        self.settings_page = SettingsPage(self.settings, self.director)
        self.help = HelpPage(self.settings)
        self.about = AboutPage(self.settings)
        self.workstation = Workstation(self.settings, self.director)
        for page in (self.menu, self.setup, self.settings_page, self.help, self.about, self.workstation):
            self.stack.addWidget(page)
        self._return_to = self.menu

        self.menu.continue_requested.connect(self.continue_session)
        self.menu.new_requested.connect(lambda: self.show_page(self.setup))
        self.menu.load_requested.connect(self.load_dialog)
        self.menu.tutorial_requested.connect(self.start_tutorial)
        self.menu.help_requested.connect(lambda: self.open_side_page(self.help))
        self.menu.settings_requested.connect(lambda: self.open_side_page(self.settings_page))
        self.menu.about_requested.connect(lambda: self.open_side_page(self.about))
        self.menu.exit_requested.connect(self.close)
        self.setup.back_requested.connect(self.show_menu)
        self.setup.start_requested.connect(self.start_session)
        for page in (self.settings_page, self.help, self.about):
            page.back_requested.connect(self.close_side_page)
        self.settings_page.changed.connect(self.apply_settings)
        self.help.tutorial_requested.connect(self.start_tutorial)
        self.workstation.menu_requested.connect(self.leave_workstation)
        self.workstation.help_requested.connect(self.help_from_workstation)
        self.workstation.session_ended.connect(self.end_session)

        self.audio_timer = QTimer(self)
        self.audio_timer.timeout.connect(self._pump_audio)
        self.audio_timer.start(100)
        self.apply_settings()
        self.show_menu()

    # ------------------------------------------------------------------ shared
    def _pump_audio(self) -> None:
        import time

        self.director.update(time.monotonic())

    def apply_settings(self) -> None:
        self.setStyleSheet(stylesheet(self.settings["radar_theme"]))
        self.workstation.apply_settings()
        self.menu.apply_settings()
        self.help.apply_settings()
        self.about.apply_settings()

    def show_page(self, page) -> None:
        self.stack.setCurrentWidget(page)
        page.setFocus()

    def has_autosave(self) -> bool:
        return self.settings.autosave_path.is_file()

    def show_menu(self) -> None:
        if self.workstation.active:
            sim = self.workstation.sim
            detail = f"{sim.station_name} · {sim.clock.strip()} · score {sim.summary()['score']}"
            self.menu.set_state(detail, True)
        elif self.has_autosave():
            self.menu.set_state("Resume the session that was open when you last left.", True)
        else:
            self.menu.set_state("", False)
        self.show_page(self.menu)

    # ------------------------------------------------------------------ side pages (settings, help, about)
    def open_side_page(self, page, return_to=None) -> None:
        self._return_to = return_to or self.menu
        self.show_page(page)

    def close_side_page(self) -> None:
        if self._return_to is self.workstation and self.workstation.active:
            self.show_page(self.workstation)
            self.workstation.resume()
        else:
            self.show_menu()

    def help_from_workstation(self) -> None:
        self.workstation.suspend()
        position = self.workstation.sim.position
        self.help.open_topic({"tower": "Tower", "approach": "Approach / Departure", "enroute": "En-route / FIR"}[position])
        self.open_side_page(self.help, return_to=self.workstation)

    # ------------------------------------------------------------------ sessions
    def _confirm_replace(self) -> bool:
        if not self.workstation.active:
            return True
        answer = QMessageBox.question(self, "Replace the current session?",
                                      "A session is in progress. Starting another one ends it.\n\n"
                                      "Use Ctrl+S in the session first if you want to keep it.",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def start_session(self, config: SessionConfig, tutorial: bool = False) -> bool:
        if not self._confirm_replace():
            return False
        try:
            simulation = PositionSession(config)
        except (ValueError, RuntimeError) as error:
            QMessageBox.critical(self, "Could not start the session", str(error))
            return False
        self._enter(simulation, {}, None)
        if tutorial:
            self.workstation.coach = TutorialCoach(self.workstation, self.settings)
        else:
            self.workstation.show_briefing()
        return True

    def start_tutorial(self) -> None:
        self.start_session(tutorial_config(), tutorial=True)

    def _enter(self, simulation, view: dict, path: str | None) -> None:
        if self.workstation.active:
            self.workstation.end()
        self.workstation.start(simulation, view, path)
        self.show_page(self.workstation)
        if self.workstation.coach is not None:
            self.workstation.coach.reposition()

    def continue_session(self) -> None:
        if self.workstation.active:
            self.show_page(self.workstation)
            self.workstation.resume()
        elif self.has_autosave():
            self._open(str(self.settings.autosave_path), remember_path=False)

    def load_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load ATC session", "", "ATC Session (*.atc)")
        if path and self._confirm_replace():
            self._open(path, remember_path=True)

    def _open(self, path: str, remember_path: bool) -> None:
        try:
            simulation, view = open_session(path)
        except SaveFormatError as error:
            QMessageBox.critical(self, "Load failed", str(error))
            return
        self._enter(simulation, view, path if remember_path else None)

    def autosave(self) -> None:
        if not self.workstation.active or self.workstation.sim.finished:
            return
        try:
            save_session(self.workstation.sim, self.settings.autosave_path, self.workstation.view_state())
        except (OSError, ValueError):
            pass    # autosave is a convenience; an unwritable profile must not interrupt play

    def leave_workstation(self) -> None:
        self.workstation.suspend()
        self.autosave()
        self.show_menu()

    def end_session(self) -> None:
        self.workstation.end()
        try:
            self.settings.autosave_path.unlink(missing_ok=True)
        except OSError:
            pass
        self.show_menu()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.autosave()
        if not self.isMaximized():
            self.settings["window"]["width"], self.settings["window"]["height"] = self.width(), self.height()
        self.settings.save()
        self.director.clear()
        super().closeEvent(event)
