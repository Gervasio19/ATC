"""PySide6 ATC workstation prototype."""

from __future__ import annotations

import math

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from atc.persistence import SaveFormatError, load_session, save_session
from atc.simulation import Aircraft, Conflict, Simulation


COLORS = {
    "bg": "#090f14", "panel": "#101920", "panel2": "#131f27", "line": "#23333c",
    "muted": "#82949b", "text": "#e1ece9", "green": "#83e1b4", "cyan": "#73d8e4",
    "yellow": "#f0cd75", "red": "#ff8178", "blue": "#89b6ff", "orange": "#f3a76f",
}


def card() -> QFrame:
    panel = QFrame()
    panel.setObjectName("card")
    return panel


def caption(text: str) -> QLabel:
    label = QLabel(text.upper())
    label.setObjectName("caption")
    return label


class Radar(QWidget):
    aircraft_clicked = Signal(str)

    def __init__(self, simulation: Simulation):
        super().__init__()
        self.simulation = simulation
        self.selected = None
        self.range_nm = 40.0
        self.setMinimumSize(520, 420)
        self.setMouseTracking(True)

    def screen_point(self, x: float, y: float) -> QPointF:
        radius = min(self.width(), self.height()) * 0.43
        return QPointF(self.width() / 2 + x / self.range_nm * radius,
                       self.height() / 2 - y / self.range_nm * radius)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#081116"))
        center = self.screen_point(0, 0)
        radius = min(self.width(), self.height()) * 0.43
        painter.setPen(QPen(QColor("#20323a"), 1))
        painter.drawEllipse(center, radius, radius)
        for nm in (10, 20, 30, 40):
            r = radius * nm / self.range_nm
            painter.setPen(QPen(QColor("#1b2a31" if nm < 40 else "#2b4149"), 1,
                                Qt.PenStyle.DashLine if nm < 40 else Qt.PenStyle.SolidLine))
            painter.drawEllipse(center, r, r)
            painter.setPen(QColor("#657c83"))
            painter.setFont(QFont("Consolas", 8))
            painter.drawText(QPointF(center.x() + 5, center.y() - r + 12), str(nm))
        for angle in range(0, 360, 30):
            a = math.radians(angle)
            start = QPointF(center.x() + math.sin(a) * radius * .94, center.y() - math.cos(a) * radius * .94)
            end = QPointF(center.x() + math.sin(a) * radius, center.y() - math.cos(a) * radius)
            painter.setPen(QPen(QColor("#31454d"), 1))
            painter.drawLine(start, end)
        painter.setPen(QColor("#61777d"))
        painter.setFont(QFont("Consolas", 9, QFont.Weight.DemiBold))
        painter.drawText(QPointF(center.x() - 5, center.y() - radius - 9), "N")
        painter.drawText(QPointF(center.x() - 5, center.y() + radius + 18), "S")
        painter.drawText(QPointF(center.x() + radius + 6, center.y() + 3), "E")
        painter.drawText(QPointF(center.x() - radius - 17, center.y() + 3), "W")

        # Simplified field/runway reference; all radar coordinates are local NM.
        runway = QPolygonF([self.screen_point(-1.8, -0.4), self.screen_point(1.8, 0.4),
                            self.screen_point(1.8, 0.0), self.screen_point(-1.8, -0.8)])
        painter.setBrush(QColor("#14252a"))
        painter.setPen(QPen(QColor("#4e676b"), 1))
        painter.drawPolygon(runway)
        p = self.screen_point(0, 0)
        painter.setPen(QPen(QColor("#b6c9bd"), 1))
        painter.drawLine(QPointF(p.x() - 9, p.y()), QPointF(p.x() + 9, p.y()))
        painter.drawLine(QPointF(p.x(), p.y() - 9), QPointF(p.x(), p.y() + 9))
        painter.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        painter.setPen(QColor(COLORS["text"]))
        painter.drawText(QPointF(p.x() + 12, p.y() - 9), "VVTS")
        painter.setFont(QFont("Consolas", 8))
        painter.setPen(QColor("#70868a"))
        painter.drawText(QPointF(p.x() - 30, p.y() + 24), "TAN SON NHAT")

        for plane in self.simulation.aircraft:
            point = self.screen_point(plane.x, plane.y)
            if math.hypot(plane.x, plane.y) > self.range_nm * 1.04:
                continue
            if plane.callsign == self.selected and plane.navigation_mode == "ROUTE" and plane.flight_plan:
                route_points = [point] + [self.screen_point(w.x, w.y) for w in plane.flight_plan[plane.route_index:]]
                painter.setPen(QPen(QColor(COLORS["yellow"]), 1, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolyline(QPolygonF(route_points))
            color = QColor(COLORS["green"] if plane.arrival else COLORS["cyan"])
            if plane.callsign == self.selected:
                color = QColor(COLORS["yellow"])
            for j, (hx, hy) in enumerate(plane.history[-8:]):
                trail_point = self.screen_point(hx, hy)
                color.setAlpha(20 + 13 * j)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(trail_point, 1.4, 1.4)
            color.setAlpha(255)
            painter.setPen(QPen(color, 1.2))
            painter.setBrush(QColor("#081116"))
            painter.drawEllipse(point, 4.2, 4.2)
            a = math.radians(plane.heading)
            painter.drawLine(point, QPointF(point.x() + math.sin(a) * 10, point.y() - math.cos(a) * 10))
            painter.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
            painter.drawText(QPointF(point.x() + 9, point.y() - 6), plane.callsign)
            painter.setFont(QFont("Consolas", 8))
            painter.setPen(QColor("#b6c7c1"))
            painter.drawText(QPointF(point.x() + 9, point.y() + 8), f"{plane.altitude // 100:03d}  {round(plane.speed)}")
            if plane.callsign == self.selected:
                painter.setPen(QPen(QColor(COLORS["yellow"]), 1, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(point, 13, 13)

        painter.setPen(QColor("#71858b"))
        painter.setFont(QFont("Consolas", 8))
        painter.drawText(14, self.height() - 14, f"RANGE  {self.range_nm:.0f} NM     NORTH UP     SIMULATION RADAR")
        painter.end()

    def mousePressEvent(self, event):  # noqa: N802
        pos = event.position()
        hit = None
        nearest = 18.0
        for plane in self.simulation.aircraft:
            point = self.screen_point(plane.x, plane.y)
            distance = math.hypot(point.x() - pos.x(), point.y() - pos.y())
            if distance < nearest:
                hit, nearest = plane.callsign, distance
        self.aircraft_clicked.emit(hit or "")

    def wheelEvent(self, event):  # noqa: N802
        self.range_nm = max(10.0, min(80.0, self.range_nm * (0.8 if event.angleDelta().y() > 0 else 1.25)))
        self.update()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.sim = Simulation()
        self.selected_callsign = "HVN214"
        self.sim.select(self.selected_callsign)
        self.setWindowTitle("ATC Simulator — VVTS Approach")
        self.session_path = None
        self.resize(1540, 960)
        self.setMinimumSize(1150, 760)
        self.setStyleSheet(f"""
            QWidget {{ background: {COLORS['bg']}; color: {COLORS['text']}; font-family: 'Segoe UI'; font-size: 12px; }}
            QFrame#card {{ background: {COLORS['panel']}; border: 1px solid {COLORS['line']}; border-radius: 8px; }}
            QLabel#caption {{ color: {COLORS['muted']}; font-size: 10px; font-weight: 700; letter-spacing: 1.1px; }}
            QLabel#dim {{ color: {COLORS['muted']}; }}
            QLabel#big {{ font-size: 20px; font-weight: 700; }}
            QPushButton {{ background: {COLORS['panel2']}; border: 1px solid #344751; border-radius: 5px; padding: 7px 10px; color: {COLORS['text']}; }}
            QPushButton:hover {{ border-color: {COLORS['cyan']}; background: #1b2c34; }}
            QPushButton#primary {{ background: #174339; border-color: #2d725c; color: #b9f4d4; font-weight: 700; }}
            QPushButton#danger {{ color: {COLORS['red']}; }}
            QComboBox, QSpinBox {{ background: #0b141a; border: 1px solid #344751; border-radius: 4px; padding: 6px; min-height: 20px; }}
            QComboBox QAbstractItemView {{ background: {COLORS['panel2']}; selection-background-color: #285647; }}
            QScrollArea {{ border: 0; background: transparent; }}
        """)
        self._create_session_menu()
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(11)
        layout.addWidget(self._header())
        body = QHBoxLayout()
        body.setSpacing(11)
        body.addWidget(self._left_rail(), 0)
        body.addWidget(self._radar_card(), 1)
        body.addWidget(self._right_rail(), 0)
        layout.addLayout(body, 1)
        layout.addWidget(self._strips_card())
        layout.addWidget(self._command_card())
        self.setCentralWidget(root)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)
        self._refresh()

    def _create_session_menu(self):
        self.menuBar().setNativeMenuBar(False)
        session_menu = self.menuBar().addMenu("&Session")
        save_action = QAction("&Save session…", self)
        save_action.setShortcut("Ctrl+S")
        save_action.triggered.connect(self._save_session)
        session_menu.addAction(save_action)
        load_action = QAction("&Load session…", self)
        load_action.setShortcut("Ctrl+O")
        load_action.triggered.connect(self._load_session)
        session_menu.addAction(load_action)

    def _save_session(self):
        path = self.session_path
        if not path:
            path, _ = QFileDialog.getSaveFileName(self, "Save ATC session", "ATC Session.atc", "ATC Session (*.atc)")
        if not path:
            return
        if not path.lower().endswith(".atc"):
            path += ".atc"
        try:
            self.sim.select(self.selected_callsign)
            save_session(self.sim, path, {
                "selected_callsign": self.selected_callsign,
                "control_position": self.scope.currentText(),
                "radar_range_nm": self.radar.range_nm,
            })
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Save failed", str(error))
            return
        self.session_path = path
        self.status.setText(f"SESSION SAVED  ·  {path}")

    def _load_session(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load ATC session", "", "ATC Session (*.atc)")
        if not path:
            return
        try:
            view = load_session(self.sim, path)
        except (OSError, SaveFormatError) as error:
            QMessageBox.critical(self, "Load failed", str(error))
            return
        self.session_path = path
        saved_position = view.get("control_position")
        if isinstance(saved_position, str) and self.scope.findText(saved_position) >= 0:
            self.scope.setCurrentText(saved_position)
        radar_range = view.get("radar_range_nm")
        if isinstance(radar_range, (float, int)) and 10 <= radar_range <= 80:
            self.radar.range_nm = float(radar_range)
        selected = view.get("selected_callsign")
        if not isinstance(selected, str) or not self.sim.get(selected):
            selected = next((plane.callsign for plane in self.sim.aircraft if plane.selected), None)
        self.selected_callsign = selected
        self.sim.select(selected)
        self.pause_button.setText("▶  RESUME" if self.sim.paused else "Ⅱ  PAUSE")
        self.status.setText(f"SESSION LOADED  ·  {path}")
        self._refresh()

    def _header(self) -> QWidget:
        panel = card()
        row = QHBoxLayout(panel)
        row.setContentsMargins(14, 9, 14, 9)
        brand = QLabel("ATC  /  SIMULATOR")
        brand.setStyleSheet(f"font-weight: 800; letter-spacing: 1px; color: {COLORS['green']}; font-size: 14px")
        row.addWidget(brand)
        row.addWidget(self._divider())
        station = QLabel("VVTS  ·  TAN SON NHAT")
        station.setStyleSheet("font-weight: 700")
        row.addWidget(station)
        row.addWidget(self._pill("APPROACH", COLORS["cyan"]))
        row.addStretch(1)
        self.weather_label = QLabel(f"WIND {self.sim.weather['wind']}     VIS {self.sim.weather['visibility']}     {self.sim.weather['conditions']}")
        self.weather_label.setObjectName("dim")
        row.addWidget(self.weather_label)
        row.addWidget(self._divider())
        self.clock_label = QLabel("08:00:00Z")
        self.clock_label.setStyleSheet("font-family: Consolas; font-size: 19px; font-weight: 700")
        row.addWidget(self.clock_label)
        self.pause_button = QPushButton("Ⅱ  PAUSE")
        self.pause_button.clicked.connect(self._toggle_pause)
        row.addWidget(self.pause_button)
        return panel

    def _left_rail(self) -> QWidget:
        panel = card()
        panel.setFixedWidth(210)
        col = QVBoxLayout(panel)
        col.setContentsMargins(13, 14, 13, 14)
        col.setSpacing(11)
        col.addWidget(caption("Control position"))
        self.scope = QComboBox()
        self.scope.addItems(["VVTS Approach", "VVTS Tower", "VVTS Ground", "Ho Chi Minh FIR"])
        col.addWidget(self.scope)
        col.addWidget(self._line())
        col.addWidget(caption("Traffic picture"))
        self.stat_aircraft = self._metric("TRACKS", "11", COLORS["cyan"])
        self.stat_arrivals = self._metric("ARRIVALS", "07", COLORS["green"])
        self.stat_departures = self._metric("DEPARTURES", "04", COLORS["blue"])
        for item in (self.stat_aircraft, self.stat_arrivals, self.stat_departures):
            col.addWidget(item)
        col.addWidget(self._line())
        col.addWidget(caption("Traffic flow"))
        runway = QLabel("RUNWAY IN USE\n07L / 25R")
        runway.setText("RUNWAY IN USE\n" + " / ".join(self.sim.airport["runways_in_use"]))
        runway.setStyleSheet("font-weight: 700; line-height: 1.4")
        col.addWidget(runway)
        flow = QLabel("ARRIVAL SEQUENCE\nHVN214  →  VJC182\nUAE392   →  QTR970")
        flow.setObjectName("dim")
        flow.setStyleSheet("line-height: 1.6")
        col.addWidget(flow)
        col.addWidget(self._line())
        col.addWidget(caption("Scenario"))
        scenario = QLabel("Morning arrival bank\nLight rain possible\nSimulation seed 24")
        scenario.setObjectName("dim")
        col.addWidget(scenario)
        self.spawn_button = QPushButton("＋  ADD TRAFFIC")
        self.spawn_button.clicked.connect(self._spawn)
        col.addWidget(self.spawn_button)
        col.addStretch(1)
        col.addWidget(self._pill("TRAINING MODE", COLORS["yellow"]))
        return panel

    def _radar_card(self) -> QWidget:
        panel = card()
        col = QVBoxLayout(panel)
        col.setContentsMargins(10, 8, 10, 8)
        title = QHBoxLayout()
        title.addWidget(caption("Surveillance display  ·  Primary radar"))
        title.addStretch(1)
        title.addWidget(self._pill("NORTH UP", COLORS["muted"]))
        col.addLayout(title)
        self.radar = Radar(self.sim)
        self.radar.selected = self.selected_callsign
        self.radar.aircraft_clicked.connect(self._select)
        col.addWidget(self.radar, 1)
        legend = QHBoxLayout()
        legend.addWidget(self._legend("ARRIVAL", COLORS["green"]))
        legend.addWidget(self._legend("DEPARTURE", COLORS["cyan"]))
        legend.addWidget(self._legend("SELECTED", COLORS["yellow"]))
        legend.addWidget(self._legend("CONFLICT", COLORS["red"]))
        legend.addStretch(1)
        legend.addWidget(QLabel("Scroll to change range"))
        col.addLayout(legend)
        return panel

    def _right_rail(self) -> QWidget:
        panel = card()
        panel.setFixedWidth(280)
        col = QVBoxLayout(panel)
        col.setContentsMargins(13, 14, 13, 14)
        col.setSpacing(9)
        col.addWidget(caption("Selected track"))
        self.selected_title = QLabel("HVN214")
        self.selected_title.setObjectName("big")
        col.addWidget(self.selected_title)
        self.selected_subtitle = QLabel("VIETNAM AIRLINES · A321")
        self.selected_subtitle.setObjectName("dim")
        col.addWidget(self.selected_subtitle)
        col.addWidget(self._line())
        self.selected_metrics = QLabel("ALTITUDE       9,000 ft\nGROUNDSPEED    250 kt\nHEADING        145°\nDIST TO FIELD  24.7 NM")
        self.selected_metrics.setStyleSheet("font-family: Consolas; line-height: 1.6")
        col.addWidget(self.selected_metrics)
        self.selected_route = QLabel("FROM  HAN   →   VVTS\nSTAR  BMT · L644\nASSIGNED  H210  /  FL080")
        self.selected_route.setObjectName("dim")
        self.selected_route.setStyleSheet("line-height: 1.6")
        col.addWidget(self.selected_route)
        self.nav_state = QLabel("VECTOR CONTROL")
        self.nav_state.setStyleSheet(f"color: {COLORS['cyan']}; font-size: 10px; font-weight: 700")
        col.addWidget(self.nav_state)
        self.follow_route_button = QPushButton("FOLLOW FLIGHT PLAN")
        self.follow_route_button.clicked.connect(self._follow_route)
        col.addWidget(self.follow_route_button)
        self.direct_fix = QComboBox()
        self.direct_fix.addItems(sorted(self.sim.navigation_points))
        col.addWidget(self.direct_fix)
        self.direct_to_button = QPushButton("DIRECT TO FIX")
        self.direct_to_button.clicked.connect(self._direct_to)
        col.addWidget(self.direct_to_button)
        col.addWidget(self._line())
        col.addWidget(caption("Conflict monitor"))
        self.conflict_label = QLabel("No predicted conflicts")
        self.conflict_label.setStyleSheet(f"color: {COLORS['green']}; font-weight: 600")
        col.addWidget(self.conflict_label)
        col.addWidget(self._line())
        col.addWidget(caption("Radio · 124.00 MHz"))
        self.comms = QLabel("08:00:00  Approach, good morning.\n08:00:00  Radar contact, descend 8,000.")
        self.comms.setWordWrap(True)
        self.comms.setMinimumHeight(70)
        self.comms.setStyleSheet("color: #a5b6b4; line-height: 1.5")
        col.addWidget(self.comms)
        col.addStretch(1)
        col.addWidget(self._pill("VOICE  TEXT MODE", COLORS["muted"]))
        return panel

    def _strips_card(self) -> QWidget:
        panel = card()
        col = QVBoxLayout(panel)
        col.setContentsMargins(12, 8, 12, 8)
        row = QHBoxLayout()
        row.addWidget(caption("Flight progress strips"))
        row.addStretch(1)
        row.addWidget(QLabel("SELECT TRACK  ·  CLICK TO FOCUS"))
        col.addLayout(row)
        self.strips = QHBoxLayout()
        self.strips.setSpacing(6)
        col.addLayout(self.strips)
        self.strip_widgets = []
        for _ in self.sim.aircraft:
            button = QPushButton()
            button.setCheckable(True)
            button.setMinimumHeight(58)
            button.setStyleSheet(f"text-align: left; font-family: Consolas; font-size: 10px; border-left: 3px solid {COLORS['green']}; padding: 5px")
            button.clicked.connect(lambda checked=False, b=button: self._select(b.property("callsign")))
            self.strips.addWidget(button, 1)
            self.strip_widgets.append(button)
        return panel

    def _command_card(self) -> QWidget:
        panel = card()
        row = QHBoxLayout(panel)
        row.setContentsMargins(12, 8, 12, 8)
        row.addWidget(caption("Control instructions"))
        row.addWidget(QLabel("HDG"))
        self.heading = QSpinBox(); self.heading.setRange(0, 359); self.heading.setSingleStep(10); self.heading.setValue(210)
        row.addWidget(self.heading)
        button = QPushButton("↗  VECTOR"); button.setObjectName("primary"); button.clicked.connect(self._issue_heading)
        row.addWidget(button)
        row.addWidget(QLabel("ALT"))
        self.altitude = QComboBox(); self.altitude.addItems(["3,000 ft", "5,000 ft", "7,000 ft", "8,000 ft", "10,000 ft", "12,000 ft", "FL150"]); self.altitude.setCurrentIndex(3)
        row.addWidget(self.altitude)
        button = QPushButton("⇵  ASSIGN ALT"); button.clicked.connect(self._issue_altitude)
        row.addWidget(button)
        row.addWidget(QLabel("SPD"))
        self.speed = QSpinBox(); self.speed.setRange(140, 320); self.speed.setSingleStep(10); self.speed.setValue(210); self.speed.setSuffix(" kt")
        row.addWidget(self.speed)
        button = QPushButton("◉  ASSIGN SPD"); button.clicked.connect(self._issue_speed)
        row.addWidget(button)
        row.addStretch(1)
        self.status = QLabel("READY  ·  SELECT A TRACK TO ISSUE CLEARANCE")
        self.status.setStyleSheet(f"color: {COLORS['muted']}; font-family: Consolas; font-size: 10px")
        row.addWidget(self.status)
        return panel

    @staticmethod
    def _divider() -> QFrame:
        line = QFrame(); line.setFrameShape(QFrame.Shape.VLine); line.setStyleSheet(f"color: {COLORS['line']}")
        return line

    @staticmethod
    def _line() -> QFrame:
        line = QFrame(); line.setFrameShape(QFrame.Shape.HLine); line.setStyleSheet(f"color: {COLORS['line']}")
        return line

    @staticmethod
    def _pill(text: str, color: str) -> QLabel:
        label = QLabel(f"  {text}  ")
        label.setStyleSheet(f"color: {color}; border: 1px solid {color}; border-radius: 8px; padding: 3px; font-size: 9px; font-weight: 700")
        return label

    @staticmethod
    def _metric(title: str, value: str, color: str) -> QWidget:
        box = QWidget(); row = QHBoxLayout(box); row.setContentsMargins(0, 0, 0, 0)
        label = QLabel(title); label.setObjectName("dim")
        val = QLabel(value); val.setStyleSheet(f"color: {color}; font-family: Consolas; font-size: 17px; font-weight: 700")
        row.addWidget(label); row.addStretch(1); row.addWidget(val)
        box.value_label = val
        return box

    @staticmethod
    def _legend(text: str, color: str) -> QLabel:
        label = QLabel("●  " + text)
        label.setStyleSheet(f"color: {color}; font-size: 9px; font-weight: 700")
        return label

    def _tick(self):
        self.sim.tick()
        self._refresh()

    def _refresh(self):
        self.clock_label.setText(self.sim.clock)
        self.radar.update()
        arrivals = sum(1 for a in self.sim.aircraft if a.arrival)
        self.stat_aircraft.value_label.setText(f"{len(self.sim.aircraft):02d}")
        self.stat_arrivals.value_label.setText(f"{arrivals:02d}")
        self.stat_departures.value_label.setText(f"{len(self.sim.aircraft) - arrivals:02d}")
        for i, plane in enumerate(self.sim.aircraft):
            if i >= len(self.strip_widgets):
                button = QPushButton(); button.setCheckable(True); button.setMinimumHeight(58)
                button.setStyleSheet(f"text-align: left; font-family: Consolas; font-size: 10px; border-left: 3px solid {COLORS['orange']}; padding: 5px")
                button.clicked.connect(lambda checked=False, b=button: self._select(b.property("callsign")))
                self.strips.addWidget(button, 1); self.strip_widgets.append(button)
            button = self.strip_widgets[i]
            button.setProperty("callsign", plane.callsign)
            button.setText(f"{plane.callsign}   {plane.aircraft_type}\n{plane.origin} → {plane.destination}    {plane.altitude // 100:03d}")
            button.setChecked(plane.callsign == self.selected_callsign)
            button.setStyleSheet(f"text-align: left; font-family: Consolas; font-size: 10px; border-left: 3px solid {COLORS['yellow'] if plane.callsign == self.selected_callsign else COLORS['green'] if plane.arrival else COLORS['cyan']}; padding: 5px")
        plane = self.sim.get(self.selected_callsign) if self.selected_callsign else None
        if plane:
            self.selected_title.setText(plane.callsign)
            self.selected_subtitle.setText(f"{plane.airline} · {plane.aircraft_type}")
            self.selected_metrics.setText(f"ALTITUDE       {plane.altitude:,} ft\nGROUNDSPEED    {round(plane.speed)} kt\nHEADING        {round(plane.heading):03d}°\nDIST TO FIELD  {math.hypot(plane.x, plane.y):.1f} NM")
            self.selected_route.setText(f"FROM  {plane.origin}   →   {plane.destination}\nROUTE  {plane.route}\nASSIGNED  H{plane.assigned_heading:03.0f}  /  FL{plane.assigned_altitude // 100:03d}")
            self.nav_state.setText(f"{plane.navigation_mode} CONTROL" + (f"  ·  {plane.flight_plan[plane.route_index].identifier}" if plane.navigation_mode == "ROUTE" and plane.route_index < len(plane.flight_plan) else ""))
            self.follow_route_button.setEnabled(bool(plane.flight_plan))
            self.heading.setValue(round(plane.assigned_heading))
            self.status.setText(f"TRACK SELECTED  ·  {plane.callsign}  ·  {plane.phase}")
        conflicts = self.sim.conflicts()
        if conflicts:
            conflict = conflicts[0]
            self.conflict_label.setText(f"{len(conflicts)} {conflict.severity}  ·  {conflict.first} / {conflict.second}\nLOSS IN {conflict.minutes:.1f} min  ·  {conflict.distance_nm:.1f} NM / {conflict.vertical_ft} ft")
            self.conflict_label.setStyleSheet(f"color: {COLORS['red']}; font-weight: 700")
        else:
            self.conflict_label.setText("No predicted conflicts")
            self.conflict_label.setStyleSheet(f"color: {COLORS['green']}; font-weight: 600")

    def _select(self, callsign: str):
        self.selected_callsign = callsign or None
        self.sim.select(self.selected_callsign)
        self.radar.selected = self.selected_callsign
        self._refresh()

    def _toggle_pause(self):
        self.sim.paused = not self.sim.paused
        self.pause_button.setText("▶  RESUME" if self.sim.paused else "Ⅱ  PAUSE")
        self.status.setText("SIMULATION PAUSED" if self.sim.paused else "SIMULATION RUNNING")

    def _spawn(self):
        plane = self.sim.spawn()
        self._select(plane.callsign)
        self.status.setText(f"NEW TRAFFIC  ·  {plane.callsign}  ·  CONTACT ESTABLISHED")

    def _log_clearance(self, text: str):
        prefix = self.sim.clock[:8]
        self.comms.setText(f"{prefix}  ATC  {text}\n{prefix}  PILOT  Wilco, {text.split(',')[0]}.")
        self.status.setText(f"CLEARANCE TRANSMITTED  ·  {self.selected_callsign}")

    def _issue_heading(self):
        if self.selected_callsign:
            self._log_clearance(self.sim.issue_heading(self.selected_callsign, self.heading.value()))
            self._refresh()

    def _issue_altitude(self):
        if self.selected_callsign:
            text = self.altitude.currentText().replace(",", "").replace(" ft", "")
            altitude = 15000 if text == "FL150" else int(text)
            self._log_clearance(self.sim.issue_altitude(self.selected_callsign, altitude))
            self._refresh()

    def _issue_speed(self):
        if self.selected_callsign:
            self._log_clearance(self.sim.issue_speed(self.selected_callsign, self.speed.value()))
            self._refresh()

    def _follow_route(self):
        if not self.selected_callsign:
            return
        try:
            self._log_clearance(self.sim.follow_route(self.selected_callsign))
        except ValueError as error:
            self.status.setText(str(error))
        self._refresh()

    def _direct_to(self):
        if not self.selected_callsign:
            return
        try:
            self._log_clearance(self.sim.direct_to(self.selected_callsign, self.direct_fix.currentText()))
        except ValueError as error:
            self.status.setText(str(error))
        self._refresh()
