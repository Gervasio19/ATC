"""Small shared widget helpers."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget


def card(parent: QWidget | None = None) -> QFrame:
    frame = QFrame(parent)
    frame.setObjectName("card")
    return frame


def label(text: str = "", name: str = "", wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def caption(text: str) -> QLabel:
    return label(text.upper(), "caption")


def button(text: str, handler=None, name: str = "", tooltip: str = "", checkable: bool = False) -> QPushButton:
    widget = QPushButton(text)
    if name:
        widget.setObjectName(name)
    if tooltip:
        widget.setToolTip(tooltip)
    widget.setCheckable(checkable)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if handler is not None:
        widget.clicked.connect(handler)
    return widget


def line() -> QFrame:
    widget = QFrame()
    widget.setFrameShape(QFrame.Shape.HLine)
    widget.setStyleSheet("color: rgba(128,128,128,60);")
    return widget


def column(parent: QWidget, margins: int = 12, spacing: int = 8) -> QVBoxLayout:
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(margins, margins, margins, margins)
    layout.setSpacing(spacing)
    return layout


def restyle(widget: QWidget) -> None:
    """Re-apply the stylesheet after an objectName or property change."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)
