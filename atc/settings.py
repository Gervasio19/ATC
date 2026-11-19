"""Player settings that persist between sessions (theme, audio, last setup, tutorial state)."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import tempfile

RADAR_THEMES = ("dark", "ocean", "green")
ALERT_TOGGLES = ("initial_contact", "request", "handoff_request", "readback", "conflict", "loss", "emergency", "system")

DEFAULTS = {
    "radar_theme": "dark",
    "audio": {
        "master": 80, "radio": 85, "alerts": 90, "interface": 50, "muted": False, "voice_enabled": True,
        "toggles": {name: True for name in ALERT_TOGGLES},
    },
    "display": {"show_trails": True, "show_vectors": True, "show_fixes": True, "label_size": 9,
                "heading_vector_minutes": 2, "show_all_heading_vectors": False, "highlight_inferred": False},
    "tutorial_completed": False,
    "last_setup": {},
    "window": {"width": 1480, "height": 920, "maximized": False},
}


def user_data_dir() -> Path:
    base = os.environ.get("ATC_SIMULATOR_HOME")
    if base:
        return Path(base)
    root = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(root) / "ATC Simulator"


def _merge(defaults, stored):
    """Keep only known keys with the expected type so a damaged file cannot break startup."""
    if isinstance(defaults, dict):
        result = {}
        source = stored if isinstance(stored, dict) else {}
        for key, default in defaults.items():
            result[key] = _merge(default, source.get(key)) if key in source else copy.deepcopy(default)
        if not defaults and isinstance(stored, dict):   # free-form dictionaries such as last_setup
            return copy.deepcopy(stored)
        return result
    if type(stored) is type(defaults):
        return stored
    return copy.deepcopy(defaults)


class Settings:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else user_data_dir() / "settings.json"
        self.values = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        self.values = _merge(DEFAULTS, stored)
        if self.values["radar_theme"] not in RADAR_THEMES:
            self.values["radar_theme"] = DEFAULTS["radar_theme"]
        audio = self.values["audio"]
        for key in ("master", "radio", "alerts", "interface"):
            audio[key] = max(0, min(100, audio[key]))
        self.values["display"]["label_size"] = max(7, min(14, self.values["display"]["label_size"]))

    def save(self) -> bool:
        """Write atomically; a failure (read-only profile) is reported, not raised."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, suffix=".tmp",
                                             delete=False) as stream:
                json.dump(self.values, stream, indent=2)
                temporary = stream.name
            os.replace(temporary, self.path)
            return True
        except OSError:
            return False

    def __getitem__(self, key: str):
        return self.values[key]

    def __setitem__(self, key: str, value) -> None:
        self.values[key] = value

    @property
    def autosave_path(self) -> Path:
        return self.path.parent / "autosave.atc"
