"""Radar themes and application styling.

Each theme is a complete palette: radar background, grid, map, every track state, alerts and the
surrounding interface chrome, so switching theme recolours the whole workstation coherently.
"""
from __future__ import annotations

THEMES = {
    "dark": {
        "name": "Black Radar", "description": "Neutral black scope with green arrivals and cyan departures.",
        "radar": {
            "bg": "#05080b", "ring": "#16222a", "ring_major": "#26373f", "grid_text": "#6d838c",
            "map_line": "#3d5560", "map_fill": "#101b21", "runway": "#c3d2d6", "centerline": "#2f4a55",
            "fix": "#5f8794", "fix_text": "#7f9aa3", "boundary": "#3a6475",
            "arrival": "#7fe3b0", "departure": "#6fd3e6", "overflight": "#d5dee1", "surface": "#e8c98a",
            "unowned": "#7b8d95", "selected": "#ffd166", "label": "#e6eef0", "label_dim": "#8fa1a8",
            "route": "#ffd166", "conflict": "#ff9f43", "loss": "#ff5d5d", "emergency": "#ff5fd2",
            "handoff": "#b9a3ff", "request": "#ffe08a", "banner_bg": "#1a0f10", "vector": "#ffffff",
            "apron": "#121c22", "terminal": "#26343c", "taxiway": "#3a4d56", "hold": "#ffd166", "stand": "#8fb7c6",
            "inferred": "#ff9f43",
            "land": "#0a1217", "coast": "#1d2c34", "border": "#2b3b44", "fir": "#a08f55", "fir_neighbour": "#6b6244",
            "fir_text": "#b3a473", "airport_ref": "#55707b",
        },
        "chrome": {
            "window": "#0a0f13", "panel": "#111a20", "panel_alt": "#16222a", "border": "#25343d",
            "text": "#e3ecee", "muted": "#8a9ca4", "accent": "#6fd3e6", "accent_text": "#04161b",
            "ok": "#7fe3b0", "warning": "#ffb454", "danger": "#ff6b6b", "input": "#0b1318", "hover": "#1c2c35",
        },
    },
    "ocean": {
        "name": "Ocean Blue Radar", "description": "Deep blue scope with bright aqua and white tracks.",
        "radar": {
            "bg": "#061c33", "ring": "#113656", "ring_major": "#1c4f7d", "grid_text": "#7fa9cc",
            "map_line": "#3f78a8", "map_fill": "#0b2a47", "runway": "#dcecf9", "centerline": "#2a5d8b",
            "fix": "#6aa5d6", "fix_text": "#8dbbe0", "boundary": "#3b83bd",
            "arrival": "#9ff3d3", "departure": "#8fd4ff", "overflight": "#f0f6fb", "surface": "#ffd9a0",
            "unowned": "#7f9fbe", "selected": "#ffe27a", "label": "#f1f7fc", "label_dim": "#9dbad4",
            "route": "#ffe27a", "conflict": "#ffab5e", "loss": "#ff7373", "emergency": "#ff86e3",
            "handoff": "#cdbcff", "request": "#fff0a8", "banner_bg": "#2a1320", "vector": "#ffffff",
            "apron": "#0d2740", "terminal": "#1d3d5c", "taxiway": "#2f5f88", "hold": "#ffe27a", "stand": "#9cc7ea",
            "inferred": "#ffab5e",
            "land": "#0a2238", "coast": "#1d4565", "border": "#2c5577", "fir": "#c2a865", "fir_neighbour": "#7d6f4b",
            "fir_text": "#d1bb85", "airport_ref": "#6295c0",
        },
        "chrome": {
            "window": "#071726", "panel": "#0c2238", "panel_alt": "#113050", "border": "#1d4468",
            "text": "#eaf3fa", "muted": "#8fb0cc", "accent": "#8fd4ff", "accent_text": "#04192b",
            "ok": "#9ff3d3", "warning": "#ffc266", "danger": "#ff7c7c", "input": "#08192b", "hover": "#17395c",
        },
    },
    "green": {
        "name": "Green Radar", "description": "Classic phosphor-green scope with amber selection and red alerts.",
        "radar": {
            "bg": "#020a04", "ring": "#0e2f17", "ring_major": "#1a5026", "grid_text": "#4da862",
            "map_line": "#2c7a3d", "map_fill": "#051a0a", "runway": "#b9f5c4", "centerline": "#1d5c2b",
            "fix": "#3f9a52", "fix_text": "#5bb96e", "boundary": "#2f8a44",
            "arrival": "#6dff8a", "departure": "#d2ff6b", "overflight": "#3fd9b1", "surface": "#f2e08a",
            "unowned": "#4f9a60", "selected": "#ffd24a", "label": "#c9ffd2", "label_dim": "#62b775",
            "route": "#ffd24a", "conflict": "#ffad29", "loss": "#ff6152", "emergency": "#ff78dc",
            "handoff": "#f1ffd0", "request": "#fff3a0", "banner_bg": "#1f0d08", "vector": "#7fe8ff",
            "apron": "#06200d", "terminal": "#0f3519", "taxiway": "#1f6130", "hold": "#ffd24a", "stand": "#7fd18f",
            "inferred": "#ffad29",
            "land": "#04120a", "coast": "#0f3519", "border": "#17461f", "fir": "#b0ac4f", "fir_neighbour": "#6a6830",
            "fir_text": "#c4c06a", "airport_ref": "#3a8a4b",
        },
        "chrome": {
            "window": "#040c06", "panel": "#08160c", "panel_alt": "#0d2213", "border": "#17401f",
            "text": "#d3f8da", "muted": "#6fae7d", "accent": "#6dff8a", "accent_text": "#02130a",
            "ok": "#6dff8a", "warning": "#ffc04d", "danger": "#ff6e60", "input": "#051009", "hover": "#123019",
        },
    },
}

TRACK_STATES = ("arrival", "departure", "overflight", "surface", "unowned", "selected", "conflict", "loss",
                "emergency", "handoff")
MONO = "Consolas"
SANS = "Segoe UI"


def theme(name: str) -> dict:
    return THEMES.get(name, THEMES["dark"])


def stylesheet(name: str) -> str:
    c = theme(name)["chrome"]
    return f"""
    QWidget {{ background: {c['window']}; color: {c['text']}; font-family: '{SANS}'; font-size: 13px; }}
    QToolTip {{ background: {c['panel_alt']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px; }}
    QFrame#card {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 8px; }}
    QFrame#bar {{ background: {c['panel']}; border: 0; border-bottom: 1px solid {c['border']}; }}
    QFrame#coach {{ background: {c['panel_alt']}; border: 2px solid {c['accent']}; border-radius: 10px; }}
    QFrame#card QLabel, QFrame#bar QLabel, QFrame#coach QLabel, QFrame#card QCheckBox, QFrame#card QRadioButton
        {{ background: transparent; }}
    QWidget#plain {{ background: transparent; }}
    QWidget#plain QLabel, QWidget#plain QCheckBox {{ background: transparent; }}
    QLabel#caption {{ color: {c['muted']}; font-size: 11px; font-weight: 700; letter-spacing: 1px; }}
    QLabel#muted {{ color: {c['muted']}; }}
    QLabel#title {{ font-size: 30px; font-weight: 800; letter-spacing: 1px; color: {c['text']}; background: transparent; }}
    QLabel#subtitle {{ font-size: 14px; color: {c['muted']}; background: transparent; }}
    QLabel#heading {{ font-size: 18px; font-weight: 700; }}
    QLabel#callsign {{ font-family: '{MONO}'; font-size: 22px; font-weight: 700; }}
    QLabel#station {{ font-size: 15px; font-weight: 700; }}
    QLabel#clock {{ font-family: '{MONO}'; font-size: 17px; font-weight: 700; }}
    QLabel#mono {{ font-family: '{MONO}'; }}
    QLabel#chip {{ color: {c['muted']}; border: 1px solid {c['border']}; border-radius: 9px; padding: 2px 8px; font-size: 11px; }}
    QLabel#score {{ font-family: '{MONO}'; font-size: 15px; font-weight: 700; color: {c['ok']}; }}
    QPushButton {{ background: {c['panel_alt']}; border: 1px solid {c['border']}; border-radius: 6px;
                  padding: 7px 12px; color: {c['text']}; }}
    QPushButton:hover {{ border-color: {c['accent']}; background: {c['hover']}; }}
    QPushButton:pressed {{ background: {c['border']}; }}
    QPushButton:disabled {{ color: {c['muted']}; border-color: {c['border']}; background: {c['panel']}; }}
    QPushButton:focus {{ border-color: {c['accent']}; }}
    QPushButton#primary {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; font-weight: 700; }}
    QPushButton#primary:hover {{ background: {c['text']}; border-color: {c['text']}; }}
    QPushButton#primary:disabled {{ background: {c['panel_alt']}; color: {c['muted']}; border-color: {c['border']}; }}
    QPushButton#danger {{ color: {c['danger']}; border-color: {c['danger']}; }}
    QPushButton#menu {{ text-align: left; padding: 12px 18px; font-size: 15px; font-weight: 600; }}
    QPushButton#menuprimary {{ text-align: left; padding: 12px 18px; font-size: 15px; font-weight: 700;
                  background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; }}
    QPushButton#menuprimary:hover {{ background: {c['text']}; }}
    QPushButton#option {{ text-align: left; padding: 10px 12px; }}
    QPushButton#option:checked {{ border: 2px solid {c['accent']}; background: {c['hover']}; }}
    QPushButton#strip {{ text-align: left; font-family: '{MONO}'; font-size: 12px; padding: 6px 8px; border-radius: 4px; }}
    QPushButton#strip:checked {{ border: 1px solid {c['accent']}; background: {c['hover']}; }}
    QPushButton#attention {{ text-align: left; padding: 6px 8px; border-color: {c['warning']}; color: {c['warning']}; }}
    QPushButton#tool {{ padding: 5px 9px; }}
    QPushButton#tool:checked {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; }}
    QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{ background: {c['input']}; border: 1px solid {c['border']};
                  border-radius: 5px; padding: 5px 6px; min-height: 20px; selection-background-color: {c['accent']};
                  selection-color: {c['accent_text']}; }}
    QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {{ border-color: {c['accent']}; }}
    QComboBox QAbstractItemView {{ background: {c['panel_alt']}; selection-background-color: {c['accent']};
                  selection-color: {c['accent_text']}; }}
    QListWidget {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 6px; outline: 0; }}
    QListWidget::item {{ padding: 8px 10px; }}
    QListWidget::item:selected {{ background: {c['hover']}; color: {c['text']}; border-left: 3px solid {c['accent']}; }}
    QTextBrowser {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 6px; padding: 6px; }}
    QScrollArea {{ border: 0; background: transparent; }}
    QScrollArea > QWidget > QWidget {{ background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {c['border']}; border-radius: 5px; min-height: 24px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; }}
    QScrollBar::handle:horizontal {{ background: {c['border']}; border-radius: 5px; min-width: 24px; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    QSlider::groove:horizontal {{ height: 4px; background: {c['border']}; border-radius: 2px; }}
    QSlider::handle:horizontal {{ background: {c['accent']}; width: 14px; margin: -6px 0; border-radius: 7px; }}
    QSlider::sub-page:horizontal {{ background: {c['accent']}; border-radius: 2px; }}
    QCheckBox::indicator {{ width: 15px; height: 15px; border: 1px solid {c['border']}; border-radius: 3px; background: {c['input']}; }}
    QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; }}
    QMessageBox, QDialog {{ background: {c['panel']}; }}
    QMessageBox QLabel, QDialog QLabel {{ background: transparent; }}
    """
