"""Communications panel: a chronological, append-only transcript of the radio log.

The simulation keeps `communication_log` oldest first and trims old entries from the front. This
widget mirrors that list with one row per entry and never rebuilds the whole transcript:

* new entries are appended at the bottom, entries that age out are removed from the top;
* the view follows the newest message only while the reader is already at the bottom;
* a reader who has scrolled up keeps their place (the row at the top of the view is used as an
  anchor when rows are added, removed, hidden or rewrapped) and sees a "new messages" button;
* recently arrived and unread rows are marked, and only rows whose state changed are restyled.

Rows are matched to log entries by object identity, so no sequence number has to be stored in the
simulation or in save files. A different list (new session, loaded save) triggers a single rebuild.
"""
from __future__ import annotations

import html
import re
import time

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

NEW_SECONDS = 8.0          # how long a freshly received row keeps its "new" marker
FOLLOW_TOLERANCE_PX = 6    # this close to the bottom still counts as "reading the latest"


def open_entries(entries: list[dict], waiting: set[str]) -> set[int]:
    """Indexes of the latest action-needed entry for every callsign that is still waiting."""
    found: set[int] = set()
    seen: set[str] = set()
    for index in range(len(entries) - 1, -1, -1):
        entry = entries[index]
        callsign = entry.get("callsign", "")
        if entry.get("action") and callsign in waiting and callsign not in seen:
            found.add(index)
            seen.add(callsign)
    return found


class _Row(QLabel):
    def __init__(self, entry: dict, arrived: float, parent=None) -> None:
        super().__init__(parent)
        self.entry = entry
        self.arrived = arrived
        self.state: tuple | None = None
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.setOpenExternalLinks(False)


class CommsLog(QWidget):
    callsign_clicked = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.chrome: dict = {}
        self.radar: dict = {}
        self.rows: list[_Row] = []
        self.only_open = False
        self.following = True
        self.unread = 0
        self._anchor: tuple[_Row, int] | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.body.setObjectName("commsBody")
        self.column = QVBoxLayout(self.body)
        self.column.setContentsMargins(0, 0, 4, 0)
        self.column.setSpacing(2)
        self.placeholder = QLabel("No transmissions yet.")
        self.placeholder.setObjectName("muted")
        self.column.addWidget(self.placeholder)
        self.column.addStretch(1)
        self.scroll.setWidget(self.body)
        outer.addWidget(self.scroll)
        self.jump = QPushButton("", self.scroll)
        self.jump.setObjectName("primary")
        self.jump.setCursor(Qt.CursorShape.PointingHandCursor)
        self.jump.setToolTip("Jump to the newest transmission")
        self.jump.clicked.connect(self.scroll_to_latest)
        self.jump.hide()
        bar = self.scroll.verticalScrollBar()
        bar.valueChanged.connect(self._scrolled)
        bar.rangeChanged.connect(self._range_changed)
        self.scroll.viewport().installEventFilter(self)

    # ------------------------------------------------------------------ public interface
    def set_palette(self, chrome: dict, radar: dict) -> None:
        self.chrome, self.radar = chrome, radar
        self.body.setStyleSheet("#commsBody { background: transparent; }")
        self.placeholder.setStyleSheet(f"color: {chrome['muted']}; background: transparent;")
        for row in self.rows:
            row.state = None          # force a restyle with the new colours on the next sync

    def _discard(self, row: _Row) -> None:
        # deleteLater only runs on a later event-loop pass; hide first so a removed row can never be
        # painted over the rows that replace it.
        self.column.removeWidget(row)
        row.hide()
        row.deleteLater()

    def reset(self) -> None:
        for row in self.rows:
            self._discard(row)
        self.rows = []
        self.unread = 0
        self.following = True
        self._anchor = None
        self._update_jump()

    def sync(self, entries: list[dict], waiting: set[str], only_open: bool = False,
             now: float | None = None) -> int:
        """Mirror `entries` (oldest first). Returns the number of transmissions waiting for a reply."""
        now = time.monotonic() if now is None else now
        filter_changed = only_open != self.only_open
        self.only_open = only_open
        if self.rows and not any(entry is self.rows[-1].entry for entry in entries):
            self.reset()              # a different log (new session or loaded save)
        initial = not self.rows
        if not self.following:
            self._capture_anchor()
        # Entries trimmed from the front of the log leave from the top of the transcript.
        first = entries[0] if entries else None
        while self.rows and self.rows[0].entry is not first:
            row = self.rows.pop(0)
            self._discard(row)
            if self._anchor and self._anchor[0] is row:
                self._anchor = (self.rows[0], 0) if self.rows else None   # keep the oldest surviving row in view
        start = 0
        if self.rows:
            last = self.rows[-1].entry
            start = next(index for index in range(len(entries) - 1, -1, -1) if entries[index] is last) + 1
        added = 0
        for entry in entries[start:]:
            row = _Row(entry, -1e9 if initial else now, self.body)
            row.linkActivated.connect(self.callsign_clicked.emit)
            self.column.insertWidget(self.column.count() - 2, row)     # before placeholder and stretch
            self.rows.append(row)
            added += 1
        if added and not initial and not self.following:
            self.unread += added
        waiting_rows = open_entries(entries, waiting)
        visible = 0
        for index, row in enumerate(self.rows):
            is_open = index in waiting_rows
            show = is_open or not only_open
            unread = self.unread and index >= len(self.rows) - self.unread
            is_new = not is_open and (now - row.arrived < NEW_SECONDS or bool(unread))
            state = (is_open, is_new)
            if state != row.state:
                row.state = state
                self._paint(row, is_open, is_new)
            if row.isHidden() == show:
                row.setVisible(show)
            visible += show
        self.placeholder.setText("Nothing is waiting for a reply." if only_open else "No transmissions yet.")
        self.placeholder.setVisible(visible == 0)
        self.column.activate()
        if filter_changed or initial:
            self.scroll_to_latest()
        elif self.following:
            self._to_bottom()
        else:
            self._restore_anchor()
        self._update_jump()
        return len(waiting_rows)

    def scroll_to_latest(self) -> None:
        self.following = True
        self.unread = 0
        self._anchor = None
        self._to_bottom()
        self._update_jump()

    def plain_text(self) -> str:
        return "\n".join(row.text() for row in self.rows if not row.isHidden())

    def visible_text(self) -> list[str]:
        return [_strip_tags(row.text()) for row in self.rows if not row.isHidden()]

    # ------------------------------------------------------------------ rendering
    def _paint(self, row: _Row, is_open: bool, is_new: bool) -> None:
        chrome, radar, entry = self.chrome, self.radar, row.entry
        if not chrome:
            return
        speaker, category = entry.get("speaker", ""), entry.get("category", "radio")
        callsign = entry.get("callsign", "")
        if speaker == "ATC":
            who, colour = "YOU", chrome["accent"]
        elif speaker == "PILOT":
            who, colour = callsign, radar["emergency"] if category == "emergency" else chrome["text"]
        elif speaker == "COORD":
            who, colour = "COORD", radar["handoff"]
        else:
            who, colour = "INFO", chrome["danger"] if category == "penalty" else chrome["muted"]
        head = (f"<a href='{html.escape(callsign)}' style='color:{colour};text-decoration:none'><b>{html.escape(who)}</b></a>"
                if callsign else f"<b style='color:{colour}'>{html.escape(who)}</b>")
        flag = ""
        if is_open:
            flag = f" <span style='color:{chrome['warning']}'><b>● reply needed</b></span>"
        elif is_new:
            flag = f" <span style='color:{chrome['accent']}'>NEW</span>"
        text_colour = chrome["text"] if speaker != "SYSTEM" else colour
        row.setText(f"<span style='color:{chrome['muted']};font-family:Consolas;font-size:11px'>"
                    f"{html.escape(entry.get('time', '')[:8])}</span> {head}{flag}<br>"
                    f"<span style='color:{text_colour}'>{html.escape(entry.get('text', ''))}</span>")
        if is_open:
            border, background = chrome["warning"], chrome["hover"]
        elif is_new:
            border, background = chrome["accent"], "transparent"
        else:
            border, background = "transparent", "transparent"
        row.setStyleSheet(f"QLabel {{ padding: 3px 4px; border-left: 3px solid {border}; background: {background}; }}")

    # ------------------------------------------------------------------ scrolling
    def _bar(self):
        return self.scroll.verticalScrollBar()

    def _to_bottom(self) -> None:
        bar = self._bar()
        bar.setValue(bar.maximum())

    def _scrolled(self, value: int) -> None:
        bar = self._bar()
        self.following = value >= bar.maximum() - FOLLOW_TOLERANCE_PX
        if self.following:
            self.unread = 0           # the reader has caught up; markers clear on the next sync
        self._update_jump()

    def _range_changed(self, _minimum: int, maximum: int) -> None:
        # Layout finishes asynchronously; re-apply the reader's position once the range is final.
        if self.following:
            self._bar().setValue(maximum)
        else:
            self._restore_anchor()

    def _capture_anchor(self) -> None:
        value = self._bar().value()
        for row in self.rows:
            if not row.isHidden() and row.y() + row.height() > value:
                self._anchor = (row, value - row.y())
                return
        self._anchor = None

    def _restore_anchor(self) -> None:
        if self._anchor is None:
            return
        row, offset = self._anchor
        if row not in self.rows or row.isHidden():
            self._anchor = None
            return
        bar = self._bar()
        bar.blockSignals(True)
        bar.setValue(max(0, min(bar.maximum(), row.y() + offset)))
        bar.blockSignals(False)

    def _update_jump(self) -> None:
        if self.unread and not self.following:
            self.jump.setText(f"↓ {self.unread} new message{'s' if self.unread != 1 else ''}")
            self.jump.adjustSize()
            viewport = self.scroll.viewport()
            self.jump.move((viewport.width() - self.jump.width()) // 2, viewport.height() - self.jump.height() - 8)
            self.jump.show()
            self.jump.raise_()
        else:
            self.jump.hide()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._update_jump()
        return super().eventFilter(watched, event)


def _strip_tags(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())
