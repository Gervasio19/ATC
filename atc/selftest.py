"""Packaged-application self-test.

`ATC-Simulator.exe --self-test report.json` starts the real application objects without user
interaction, exercises the menu -> setup -> session flow, plays one alert tone and one spoken
transmission, and writes what it observed. It reports what the audio stack did (files loaded,
playback and speech state changes); it cannot confirm that sound was audible to a person.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time
import traceback


def run(report_path: str) -> int:
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    report: dict = {"ok": False, "frozen": bool(getattr(sys, "frozen", False)), "steps": []}
    try:
        app = QApplication.instance() or QApplication(sys.argv[:1])
        from atc import __version__
        from atc.config import SessionConfig
        from atc.ui import MainWindow

        report["version"] = __version__
        window = MainWindow()
        window.show()
        report["steps"].append("main window created")
        report["start_page"] = type(window.stack.currentWidget()).__name__
        status = window.director.backend.status()
        report["audio"] = dict(status)

        def wait(milliseconds: int) -> None:
            loop = QEventLoop()
            QTimer.singleShot(milliseconds, loop.quit)
            loop.exec()

        backend = window.director.backend
        effects = getattr(backend, "effects", {})
        wait(600)
        report["tone_files_loaded"] = sorted(name for name, effect in effects.items() if effect.isLoaded())
        tone_played = False
        if effects:
            backend.play_tone("conflict", 0.2)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not tone_played:
                wait(40)
                tone_played = backend.tone_busy()
        report["tone_playback_started"] = tone_played
        speech_started = False
        if backend.voice_available() and status.get("voice"):
            backend.speak("Radio check.", "TEST1", 0.2)
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and not speech_started:
                wait(50)
                speech_started = backend.speech_busy()
            backend.stop()
        report["speech_started"] = speech_started

        sessions = {}
        for position in ("tower", "approach", "enroute"):
            window.setup.position.select(position)
            window.setup._fill_airports()
            config = SessionConfig(position=position, airport="VVTS", seed=5)
            window.workstation.end() if window.workstation.active else None
            from atc.session import PositionSession

            simulation = PositionSession(config)
            window._enter(simulation, {}, None)
            for _ in range(20):
                window.workstation._tick()
            wait(150)
            sessions[position] = {"aircraft": len(simulation.aircraft), "clock": simulation.clock.strip(),
                                  "page": type(window.stack.currentWidget()).__name__,
                                  "log_entries": len(simulation.communication_log)}
        report["sessions"] = sessions
        report["steps"].append("three positions started and ticked")
        window.workstation.end()
        window.close()
        report["ok"] = bool(report["start_page"] == "MainMenuPage" and len(sessions) == 3)
    except Exception:  # noqa: BLE001 - the report must capture any failure
        report["error"] = traceback.format_exc()
    try:
        Path(report_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    except OSError:
        return 2
    return 0 if report["ok"] else 1
