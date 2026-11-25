"""Radar display: themed scope, map layers per position, de-cluttered data blocks, pan and zoom."""
from __future__ import annotations

import math

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from atc import radarmodel
from atc.basemap import GeoScene, build_scene
from atc.navigation import turn_delta
from atc.ui.airport_layer import LOD_STANDS, AirportLayer
from atc.ui.basemap_layer import BasemapLayer
from atc.ui.theme import MONO, theme
from atc.viewmath import heading_vector, ring_step, step_range, zoom_label, zoom_ladder
from atc.world import OCTANTS, TMA_RADIUS_NM, unit

LABEL_OFFSETS = ("ne", "se", "nw", "sw", "e", "w", "n", "s")
OWNERSHIP_KEY = "● yours   ○ HO inbound   ○ XFR leaving   ◌ OUT outside (view only)"
REFERENCE_AIRPORTS_NM = 1500.0      # large airports shown as reference points within this distance
_SCENES: dict[str, GeoScene] = {}


def geo_scene_for(sim) -> GeoScene | None:
    """The projected geography of a position session's hub (cached per hub; immutable once built).
    None for legacy scenario sessions: their map grid is illustrative, not geographic, so a real basemap
    would be drawn in the wrong place."""
    world = getattr(sim, "world", None)
    if world is None or not getattr(sim, "is_position_session", False):
        return None
    scene = _SCENES.get(world.icao)
    if scene is None:
        airports = []
        database = getattr(sim, "airport_database", None)
        if database is not None:
            for row in database.large_airports_near(world.latitude, world.longitude, REFERENCE_AIRPORTS_NM):
                code = row.get("icao") or row["ident"]
                if code == world.icao:
                    continue
                x, y = world.project(row["latitude"], row["longitude"])
                airports.append({"icao": code, "name": row["name"], "x": x, "y": y})
        scene = build_scene(world.icao, world.latitude, world.longitude, airports)
        _SCENES[world.icao] = scene
    return scene


def ils_scope_label(sim, end: str) -> str:
    """Scope text for the ILS of a runway end. A real ILS shows its frequency; a simulated one says so and
    shows none (it has no frequency)."""
    selection = sim.ils_selection(end)
    if selection.kind == "real":
        return f"{end} REAL ILS {selection.guidance.frequency_mhz:.2f}"
    if selection.kind == "simulated":
        return f"{end} SIMULATED ILS {selection.guidance.glide_slope_deg:.1f}°"
    if selection.kind == "legacy":
        return f"{end} ILS UNVERIFIED (LEGACY)"
    return f"{end} ILS UNAVAILABLE"


class RadarView(QWidget):
    aircraft_clicked = Signal(str)
    view_changed = Signal()

    def __init__(self, simulation=None, theme_name: str = "dark", interactive: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.simulation = simulation
        self.colours = theme(theme_name)["radar"]
        self.interactive = interactive
        self.selected: str | None = None
        self.conflicts: list = []
        self.display = {"show_trails": True, "show_vectors": True, "show_fixes": True, "label_size": 9,
                        "heading_vector_minutes": 2, "show_all_heading_vectors": False}
        # Heading being prepared in the command panel for the selected aircraft (not yet transmitted).
        self.heading_preview: int | None = None
        # Real airport layout (atc.surface): attached by set_simulation for real-layout sessions (the same
        # AirportSurface the aircraft move on), or explicitly with set_surface.
        self.airport_layer: AirportLayer | None = None
        self.show_predictions = True
        self.basemap: BasemapLayer | None = None
        self.limits: radarmodel.ZoomLimits | None = None
        self.default_range = 40.0
        self.ladder = zoom_ladder(40)
        self.range_nm = 40.0
        self.target_range = 40
        self.center = [0.0, 0.0]
        self._press = None
        self._press_center = (0.0, 0.0)
        self._dragging = False
        self._wheel = 0
        self._anchor = None
        self._blink = False
        self._hits: list[tuple[QPointF, str]] = []
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(140)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._animate_range)
        self._animation.finished.connect(self.update)      # crisp airport layer once a zoom settles
        self.setMinimumSize(420, 320)
        self.setMouseTracking(interactive)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus if interactive else Qt.FocusPolicy.NoFocus)
        self._blink_timer = QTimer(self)
        self._blink_timer.timeout.connect(self._toggle_blink)
        self._blink_timer.start(500)
        if simulation is not None:
            self.set_simulation(simulation)

    # ------------------------------------------------------------------ configuration
    def set_simulation(self, simulation, reset: bool = True) -> None:
        self.simulation = simulation
        self.default_range = float(simulation.radar_range_nm)
        rules = getattr(simulation, "rules", None)
        self.show_predictions = True if rules is None else bool(rules["show_predictions"])
        scene = geo_scene_for(simulation)
        if scene is None:
            self.basemap = None
        elif self.basemap is None or self.basemap.scene is not scene:
            self.basemap = BasemapLayer(scene)
        surface = getattr(simulation, "radar_surface", None)
        if surface is None:
            self.airport_layer = None
        elif self.airport_layer is None or self.airport_layer.surface is not surface:
            self.airport_layer = AirportLayer(surface)
        self._update_ladder()
        if reset:
            self.reset_view()
        self.update()

    def set_surface(self, surface) -> None:
        """Draw this AirportSurface as the airport map (None returns to the schematic map)."""
        self.airport_layer = AirportLayer(surface) if surface is not None else None
        self._update_ladder()
        self.update()

    def _update_ladder(self) -> None:
        """Zoom ladder from the scope's limits (atc.radarmodel.zoom_limits): close enough for stand numbers
        on a real airport layout, wide enough for the scope's regional overview, never arbitrary."""
        sim = self.simulation
        minimum = 1 if self.airport_layer is not None else 2
        fir_extent = None
        if self.basemap is not None:
            controlling = [fir for fir in self.basemap.scene.firs if fir.controlling]
            if controlling:
                fir_extent = radarmodel.fir_extent_nm(controlling[0].polygons_nm)
        position = getattr(sim, "position", None) if getattr(sim, "is_position_session", False) else None
        area = getattr(sim, "area_radius", None) if position else None
        self.limits = radarmodel.zoom_limits(position, self.default_range, area, fir_extent, minimum)
        if position is None:
            self.ladder = zoom_ladder(self.default_range, minimum=minimum)
        else:
            self.ladder = zoom_ladder(self.default_range, minimum=minimum, maximum=self.limits.maximum_nm,
                                      lowest=self.limits.minimum_nm)

    @property
    def band(self) -> str:
        return radarmodel.band_for(self.range_nm)

    def set_theme(self, name: str) -> None:
        self.colours = theme(name)["radar"]
        self.update()

    def set_display(self, display: dict) -> None:
        self.display = dict(display)
        self.update()

    def reset_view(self) -> None:
        self._animation.stop()
        self.center = [0.0, 0.0]
        self.target_range = int(round(self.default_range))
        self.range_nm = float(self.target_range)
        self.view_changed.emit()
        self.update()

    def set_range(self, range_nm: float) -> None:
        self._animation.stop()
        self.target_range = step_range(range_nm, 0, self.ladder)
        self.range_nm = float(self.target_range)
        self.view_changed.emit()
        self.update()

    def zoom_text(self) -> str:
        return zoom_label(self.default_range, self.target_range)

    def _toggle_blink(self) -> None:
        self._blink = not self._blink
        if self.simulation is not None and self.isVisible():
            self.update()

    # ------------------------------------------------------------------ view geometry
    def scale(self) -> float:
        return min(self.width(), self.height()) * 0.46 / self.range_nm

    def to_screen(self, x: float, y: float) -> QPointF:
        scale = self.scale()
        return QPointF(self.width() / 2 + (x - self.center[0]) * scale, self.height() / 2 - (y - self.center[1]) * scale)

    def to_world(self, point: QPointF) -> tuple[float, float]:
        scale = self.scale()
        return (self.center[0] + (point.x() - self.width() / 2) / scale,
                self.center[1] - (point.y() - self.height() / 2) / scale)

    def zoom(self, steps: int, anchor: QPointF | None = None) -> None:
        """Zoom by whole ladder steps, keeping the world point under the anchor fixed on screen."""
        target = step_range(self.target_range, steps, self.ladder)
        if target == self.target_range:
            return
        anchor = anchor or QPointF(self.width() / 2, self.height() / 2)
        self._anchor = (self.to_world(anchor), anchor)
        self.target_range = target
        self._animation.stop()
        self._animation.setStartValue(float(self.range_nm))
        self._animation.setEndValue(float(target))
        self._animation.start()
        self.view_changed.emit()

    def _animate_range(self, value) -> None:
        self.range_nm = max(0.5, float(value))
        if self._anchor:
            (wx, wy), point = self._anchor
            scale = self.scale()
            self.center = [wx - (point.x() - self.width() / 2) / scale, wy + (point.y() - self.height() / 2) / scale]
        self.update()

    def center_on(self, x: float, y: float) -> None:
        self.center = [x, y]
        self.view_changed.emit()
        self.update()

    # ------------------------------------------------------------------ interaction
    def _hit(self, position: QPointF) -> str:
        best, nearest = "", 16.0
        for point, callsign in self._hits:
            distance = math.hypot(point.x() - position.x(), point.y() - position.y())
            if distance < nearest:
                best, nearest = callsign, distance
        return best

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self.interactive:
            return
        self._wheel += event.angleDelta().y()
        steps = int(self._wheel / 120)
        if steps:
            self._wheel -= steps * 120
            self.zoom(steps, event.position())
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self.interactive:
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self.reset_view()
            return
        self._press = event.position()
        self._press_center = tuple(self.center)
        self._dragging = False

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self.interactive:
            return
        position = event.position()
        if self._press is not None and event.buttons() & (Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton):
            delta = position - self._press
            if self._dragging or math.hypot(delta.x(), delta.y()) > 4:
                self._dragging = True
                self._animation.stop()
                scale = self.scale()
                self.center = [self._press_center[0] - delta.x() / scale, self._press_center[1] + delta.y() / scale]
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
            return
        callsign = self._hit(position)
        self.setCursor(Qt.CursorShape.PointingHandCursor if callsign else Qt.CursorShape.CrossCursor)
        self.setToolTip(self._tooltip(callsign) if callsign else "")

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if not self.interactive or self._press is None:
            return
        if self._dragging:
            self.view_changed.emit()
        elif event.button() == Qt.MouseButton.LeftButton:
            self.aircraft_clicked.emit(self._hit(event.position()))
        self._press, self._dragging = None, False
        self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if not self.interactive:
            return
        callsign = self._hit(event.position())
        plane = self.simulation.get(callsign) if callsign and self.simulation else None
        if plane is not None:
            self.center_on(plane.x, plane.y)
        else:
            self.reset_view()

    def _tooltip(self, callsign: str) -> str:
        plane = self.simulation.get(callsign) if self.simulation else None
        if plane is None:
            return ""
        variant = self.simulation.aircraft_variants.get(plane.aircraft_variant_id, {})
        model = f"{variant.get('manufacturer', '')} {variant.get('model', plane.aircraft_type)}".strip()
        state = {"PENDING": f"Offered by {plane.unit_from}", "RELEASED": f"Transferred to {plane.unit_to}"}.get(
            plane.control, plane.phase.title())
        owner = radarmodel.OWNERSHIP_TEXT[self.ownership(plane)]
        return (f"<b>{plane.callsign}</b> · {plane.airline}<br>{model} · wake {plane.wake}<br>"
                f"{plane.origin} → {plane.destination}<br>"
                f"{plane.altitude:,.0f} ft · {plane.speed:.0f} kt · heading {plane.heading:03.0f}°<br>{state}"
                f"<br><i>{owner}</i>")

    # ------------------------------------------------------------------ painting
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = self.colours
        painter.fillRect(self.rect(), QColor(c["bg"]))
        sim = self.simulation
        if sim is None:
            painter.end()
            return
        if self.basemap is not None:
            self.basemap.paint(painter, self.width(), self.height(), self.devicePixelRatioF(), self.center,
                               self.scale(), self.range_nm, c, self._aircraft_screen_boxes())
        self._draw_rings(painter)
        if self.airport_layer is not None:
            self._map_surface(painter)
        elif getattr(sim, "is_position_session", False):
            getattr(self, f"_map_{sim.position}")(painter)
        else:
            self._map_legacy(painter)
        self._draw_conflicts(painter)
        self._draw_heading_vectors(painter)
        self._draw_aircraft(painter)
        self._draw_overlays(painter)
        painter.end()

    def _aircraft_screen_boxes(self) -> list[QRectF]:
        """Screen area every aircraft symbol and its data block can occupy (the block may sit on any side),
        kept clear by map labels so geography never covers traffic."""
        boxes = []
        for plane in self.simulation.aircraft:
            point = self.to_screen(plane.x, plane.y)
            if -120 <= point.x() <= self.width() + 120 and -80 <= point.y() <= self.height() + 80:
                boxes.append(QRectF(point.x() - 115, point.y() - 50, 230, 100))
        return boxes

    def gameplay_layer_visible(self, layer: str) -> bool:
        """Scale-band rule for gameplay layers; legacy sessions (no basemap) keep every layer."""
        return self.basemap is None or radarmodel.layer_visible(layer, self.range_nm)

    # ------------------------------------------------------------------ assigned heading vectors
    @staticmethod
    def instructed_heading(plane) -> float:
        """The heading the controller instructed. A misread readback changes what the pilot flies
        (`assigned_heading`) but the controller's picture still shows their own instruction; the
        mismatch shows up as the track diverging from the vector, as on a real scope."""
        error = getattr(plane, "pending_error", "")
        if error.startswith("HDG:"):
            return float(error[4:])
        return float(plane.assigned_heading)

    def heading_vectors(self) -> list[tuple[object, float, str]]:
        """(aircraft, heading, kind) for every vector to draw; kind is 'preview' or 'assigned'."""
        sim = self.simulation
        if sim is None or getattr(sim, "position", "") == "tower":
            return []                   # Tower does not vector aircraft
        result = []
        show_all = self.display.get("show_all_heading_vectors", False)
        for plane in sim.aircraft:
            if plane.movement_domain != "AIR" or plane.control != "OWNED":
                continue
            selected = plane.callsign == self.selected
            instructed = self.instructed_heading(plane)
            if selected and self.heading_preview is not None and \
                    round(self.heading_preview) % 360 != round(instructed) % 360:
                result.append((plane, float(self.heading_preview % 360), "preview"))
            vectored = plane.navigation_mode == "VECTOR" and not plane.established
            if vectored and (selected or (show_all and abs(turn_delta(plane.heading, instructed)) > 2)):
                result.append((plane, instructed, "assigned"))
        return result

    def _draw_heading_vectors(self, painter: QPainter) -> None:
        minutes = float(self.display.get("heading_vector_minutes", 2))
        view = min(self.width(), self.height())
        scale = self.scale()
        for plane, heading, kind in self.heading_vectors():
            preview = kind == "preview"
            selected = plane.callsign == self.selected
            ex, ey, _ = heading_vector(plane.x, plane.y, heading, max(plane.speed, 120.0), minutes, scale, view)
            start, end = self.to_screen(plane.x, plane.y), self.to_screen(ex, ey)
            colour = QColor(self.colours["vector"])
            colour.setAlpha(255 if selected else 150)
            pen = QPen(colour, 1.8 if selected else 1.1)
            pen.setStyle(Qt.PenStyle.DotLine if preview else Qt.PenStyle.DashDotLine)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(start, end)
            # Arrowhead at the projected end, pointing along the heading.
            ux, uy = unit(heading)
            dx, dy = ux, -uy                                # screen direction of travel
            size = 8.0 if selected else 6.0
            back = QPointF(end.x() - dx * size, end.y() - dy * size)
            left = QPointF(back.x() + dy * size * 0.5, back.y() - dx * size * 0.5)
            right = QPointF(back.x() - dy * size * 0.5, back.y() + dx * size * 0.5)
            painter.setPen(QPen(colour, 1.2))
            painter.setBrush(colour if not preview else QColor(self.colours["bg"]))
            painter.drawPolygon(QPolygonF([end, left, right]))
            if not selected:
                continue
            turn = turn_delta(plane.heading, heading)
            text = f"HDG {round(heading) % 360 or 360:03d}"
            if abs(turn) > 2:
                text += f" {'L' if turn < 0 else 'R'}"
            if preview:
                text += "  PREVIEW"
            painter.setFont(self._font(8, bold=True))
            metrics = QFontMetricsF(painter.font())
            box = QRectF(0, 0, metrics.horizontalAdvance(text) + 10, metrics.height() + 4)
            # Place the label just beyond the arrow, on the side the line is heading towards.
            box.moveCenter(QPointF(end.x() + dx * (box.width() / 2 + 6), end.y() + dy * (box.height() / 2 + 6)))
            painter.setBrush(QColor(self.colours["banner_bg"] if not preview else self.colours["bg"]))
            painter.setPen(QPen(colour, 1, Qt.PenStyle.DotLine if preview else Qt.PenStyle.SolidLine))
            painter.drawRoundedRect(box, 3, 3)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def _font(self, size: float | None = None, bold: bool = False) -> QFont:
        font = QFont(MONO)
        font.setPointSizeF(size or self.display.get("label_size", 9))
        font.setBold(bold)
        return font

    def _pen(self, key: str, width: float = 1.0, style=Qt.PenStyle.SolidLine, alpha: int = 255) -> QPen:
        colour = QColor(self.colours.get(key, key))
        colour.setAlpha(alpha)
        return QPen(colour, width, style)

    def _draw_rings(self, painter: QPainter) -> None:
        step = ring_step(self.range_nm)
        origin = self.to_screen(0, 0)
        corners = (QPointF(0, 0), QPointF(self.width(), 0), QPointF(0, self.height()), QPointF(self.width(), self.height()))
        far = max(math.hypot(corner.x() - origin.x(), corner.y() - origin.y()) for corner in corners) / self.scale()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setFont(self._font(8))
        count = int(far / step) + 1
        for index in range(1, min(count, 60) + 1):
            radius = index * step * self.scale()
            major = index % 2 == 0
            painter.setPen(self._pen("ring_major" if major else "ring", 1,
                                     Qt.PenStyle.SolidLine if major else Qt.PenStyle.DotLine))
            painter.drawEllipse(origin, radius, radius)
            if major or count <= 4:
                painter.setPen(self._pen("grid_text"))
                painter.drawText(QPointF(origin.x() + 4, origin.y() - radius - 3), f"{index * step}")

    def _line(self, painter: QPainter, a, b) -> None:
        painter.drawLine(self.to_screen(*a), self.to_screen(*b))

    def _text(self, painter: QPainter, x: float, y: float, text: str, dx: float = 6, dy: float = -5) -> None:
        point = self.to_screen(x, y)
        painter.drawText(QPointF(point.x() + dx, point.y() + dy), text)

    def _runway_polygon(self, world, half_width_nm: float) -> QPolygonF:
        low, high = world.runway_ends
        a, b = world.threshold(low), world.threshold(high)
        ux, uy = unit(world.headings[low])
        px, py = uy * half_width_nm, -ux * half_width_nm
        return QPolygonF([self.to_screen(a.x + px, a.y + py), self.to_screen(b.x + px, b.y + py),
                          self.to_screen(b.x - px, b.y - py), self.to_screen(a.x - px, a.y - py)])

    def _centreline(self, painter: QPainter, world, end: str, length: float, active: bool) -> None:
        painter.setPen(self._pen("boundary" if active else "centerline", 1.2 if active else 1, Qt.PenStyle.DashLine))
        threshold = world.threshold(end)
        self._line(painter, (threshold.x, threshold.y), world.final_point(end, length))
        painter.setPen(self._pen("boundary" if active else "centerline", 1))
        for distance in range(2, int(length) + 1, 2):
            self._line(painter, world.final_point(end, distance, -0.25), world.final_point(end, distance, 0.25))
        if self.display.get("show_fixes", True):
            painter.setFont(self._font(8))
            painter.setPen(self._pen("fix_text"))
            self._text(painter, threshold.x, threshold.y, end, 6, 14)

    def _map_surface(self, painter: QPainter) -> None:
        layer, sim = self.airport_layer, self.simulation
        stale = (layer.stale_transform(self.width(), self.height(), self.center, self.scale())
                 if self._animation.state() == QAbstractAnimation.State.Running else None)
        if stale is not None:
            painter.save()
            painter.setTransform(stale, True)
            painter.drawPixmap(0, 0, layer._pixmap)        # scaled blit while the zoom animates
            painter.restore()
            transform = layer.transform(self.width(), self.height(), self.center, self.scale())
            layer.paint_active(painter, transform, self.colours, getattr(sim, "active_runways", ()),
                               self._occupied_runways())
            return
        pixmap, offset = layer.static_pixmap(self.size(), self.devicePixelRatioF(), self.center, self.scale(),
                                             self.colours, self.display)
        painter.drawPixmap(offset, pixmap)
        transform = layer.transform(self.width(), self.height(), self.center, self.scale())
        layer.paint_active(painter, transform, self.colours, getattr(sim, "active_runways", ()),
                           self._occupied_runways())
        self._draw_runway_roles(painter)
        self._draw_parked_traffic(painter)

    def _draw_parked_traffic(self, painter: QPainter) -> None:
        """Initial parked traffic at its stands: static silhouettes in the stand colour, drawn with the airport
        map. They are not radar targets: no symbol, label or tag, and they cannot be selected."""
        parked = getattr(self.simulation, "parked_aircraft", None)
        metres = self.scale() / 1852.0                     # pixels per metre
        if not parked or metres < LOD_STANDS:
            return
        colour = QColor(self.colours["stand"])
        colour.setAlpha(170)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        size = max(3.0, min(14.0, 22.0 * metres))          # about half a narrow-body length
        for flight in parked:
            point = self.to_screen(flight.plane.x, flight.plane.y)
            if not (-20 <= point.x() <= self.width() + 20 and -20 <= point.y() <= self.height() + 20):
                continue
            ux, uy = unit(flight.plane.heading)
            px, py = uy, ux                                 # screen-space perpendicular (y grows downwards)
            nose = QPointF(point.x() + ux * size, point.y() - uy * size)
            left = QPointF(point.x() - ux * size * 0.6 - px * size * 0.7, point.y() + uy * size * 0.6 - py * size * 0.7)
            right = QPointF(point.x() - ux * size * 0.6 + px * size * 0.7, point.y() + uy * size * 0.6 + py * size * 0.7)
            painter.drawPolygon(QPolygonF([nose, left, point, right]))

    def _occupied_runways(self):
        """Runway ids occupied now (real-layout sessions), else whether the single runway is occupied."""
        sim = self.simulation
        if hasattr(sim, "runway_occupancy") and getattr(sim, "real_layout", False):
            return set(sim.runway_occupancy())
        return bool(getattr(sim, "runway_occupied_by", None))

    def _draw_ground_route(self, painter: QPainter, plane) -> None:
        """Remaining taxi route of the selected aircraft: solid up to its clearance limit, dashed beyond."""
        cleared, beyond = self.simulation.ground_route(plane)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for points, style, width in ((cleared, Qt.PenStyle.SolidLine, 2.0), (beyond, Qt.PenStyle.DashLine, 1.2)):
            if len(points) >= 2:
                painter.setPen(self._pen("route", width, style))
                painter.drawPolyline(QPolygonF([self.to_screen(x, y) for x, y in points]))
        if cleared:
            limit = self.to_screen(*cleared[-1])
            painter.setPen(self._pen("route", 2.0))
            painter.drawLine(QPointF(limit.x() - 5, limit.y() - 5), QPointF(limit.x() + 5, limit.y() + 5))
            painter.drawLine(QPointF(limit.x() - 5, limit.y() + 5), QPointF(limit.x() + 5, limit.y() - 5))

    def _draw_surface_notices(self, painter: QPainter) -> None:
        """Approximate-data notice (top left) and map attribution (bottom left, above the range)."""
        layer = self.airport_layer
        painter.setFont(self._font(8))
        notice = layer.notice_text()
        if notice:
            metrics = QFontMetricsF(painter.font())
            width = min(self.width() - 80, metrics.horizontalAdvance(notice) + 16)
            rect = QRectF(10, 10, width, metrics.height() + 8)
            painter.setBrush(QColor(self.colours["banner_bg"]))
            painter.setPen(self._pen("inferred", 1))
            painter.drawRoundedRect(rect, 4, 4)
            painter.drawText(rect.adjusted(8, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             metrics.elidedText(notice, Qt.TextElideMode.ElideRight, width - 16))
        painter.setPen(self._pen("grid_text"))
        painter.drawText(14, self.height() - 30, layer.attribution_text())

    def _map_tower(self, painter: QPainter) -> None:
        sim, world = self.simulation, self.simulation.world
        points = sim.navigation_points
        painter.setPen(self._pen("map_line", 2))
        seen = set()
        for route in world.taxi_routes.values():
            names = [route["origin"], *route["waypoints"]]
            for first, second in zip(names, names[1:]):
                if (first, second) in seen or (second, first) in seen:
                    continue
                seen.add((first, second))
                self._line(painter, (points[first].x, points[first].y), (points[second].x, points[second].y))
        for end in world.runway_ends:
            self._line(painter, (points[f"TWY_{end}"].x, points[f"TWY_{end}"].y), (points[f"HS_{end}"].x, points[f"HS_{end}"].y))
            self._centreline(painter, world, end, 12, end in sim.active_runways)
        painter.setBrush(QColor(self.colours["map_fill"]))
        painter.setPen(self._pen("runway", 1.5))
        painter.drawPolygon(self._runway_polygon(world, 0.07))
        painter.setFont(self._font(8))
        for stand in world.stands:
            point = self.to_screen(points[stand].x, points[stand].y)
            painter.setPen(self._pen("map_line", 1))
            painter.setBrush(QColor(self.colours["map_fill"]))
            painter.drawRect(QRectF(point.x() - 5, point.y() - 5, 10, 10))
            if self.display.get("show_fixes", True):
                painter.setPen(self._pen("fix_text"))
                painter.drawText(QPointF(point.x() - 6, point.y() + 18), stand)
        if sim.runway_occupied_by:
            painter.setPen(self._pen("conflict", 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolygon(self._runway_polygon(world, 0.11))

    def _map_approach_real(self, painter: QPainter) -> None:
        """Approach scope on the real runway geometry (AirportSurface): every runway as mapped, the
        extended centreline of each usable end, the gameplay FAF/IF on the centreline in use, the
        touchdown reference, and the ILS provider of the runway in use (REAL ILS / SIMULATED ILS / ILS
        UNAVAILABLE) at the end of its centreline."""
        sim = self.simulation
        painter.setBrush(Qt.BrushStyle.NoBrush)
        self._terminal_ring(painter)
        arrivals = getattr(sim, "arrival_runways", None) or sim.active_runways[:1]
        active = arrivals[0]
        for end in sim.usable_ends:
            self._centreline_xy(painter, sim, end, 16 if end in arrivals else 6, end in arrivals)
        for runway in sim.surface.runways.values():
            a, b = (runway.ends[end] for end in runway.designators)
            excluded = runway.id in sim.excluded_runways
            painter.setPen(self._pen("unowned" if excluded else "runway", 1.5 if excluded else 3,
                                     Qt.PenStyle.DotLine if excluded else Qt.PenStyle.SolidLine))
            self._line(painter, (a.x, a.y), (b.x, b.y))
        x, y, _ = sim.touchdown_point(active)
        point = self.to_screen(x, y)
        painter.setPen(self._pen("route", 1.5))
        painter.drawLine(QPointF(point.x() - 4, point.y()), QPointF(point.x() + 4, point.y()))
        if not self.display.get("show_fixes", True) or not self.gameplay_layer_visible("gameplay_fixes"):
            return
        painter.setFont(self._font(8))
        for name in OCTANTS:
            fix = sim.navigation_points[name]
            self._fix(painter, fix.x, fix.y, name)
        for end in arrivals:
            for label in ("FAF", "IF"):
                fix = sim.navigation_points[f"{label}_{end}"]
                self._fix(painter, fix.x, fix.y, label, diamond=True)
            if hasattr(sim, "ils_selection"):
                lx, ly = sim.final_point(end, 16.5)
                painter.setPen(self._pen("fix_text"))
                self._text(painter, lx, ly, ils_scope_label(sim, end))
        self._draw_runway_roles(painter)

    def runway_role_tags(self) -> list[tuple[str, str]]:
        """(runway end, tag) for every end in use: DEP, ARR or DEP/ARR (real runway geometry only)."""
        sim = self.simulation
        if not getattr(sim, "real_runways", False) or not hasattr(sim, "runway_configuration"):
            return []
        config = sim.runway_configuration()
        tags = []
        for end in config.ends:
            roles = [tag for role, tag in (("departure", "DEP"), ("arrival", "ARR")) if end in config.role(role)]
            tags.append((end, "/".join(roles)))
        return tags

    def _draw_runway_roles(self, painter: QPainter) -> None:
        """Role tag beside the threshold of every runway end in use (not colour alone: text)."""
        sim = self.simulation
        painter.setFont(self._font(8, bold=True))
        for end, tag in self.runway_role_tags():
            x, y = sim.threshold_point(end)
            painter.setPen(self._pen("route"))
            self._text(painter, x, y, f"{end} {tag}", 6, 14)

    def _centreline_xy(self, painter: QPainter, sim, end: str, length: float, active: bool) -> None:
        """Same styling as the schematic centreline, on the real runway end and heading."""
        painter.setPen(self._pen("boundary" if active else "centerline", 1.2 if active else 1, Qt.PenStyle.DashLine))
        self._line(painter, sim.threshold_point(end), sim.final_point(end, length))
        painter.setPen(self._pen("boundary" if active else "centerline", 1))
        for distance in range(2, int(length) + 1, 2):
            self._line(painter, sim.final_point(end, distance, -0.25), sim.final_point(end, distance, 0.25))

    def _draw_data_notices(self, painter: QPainter) -> None:
        """Missing or unreliable runway / navigation data, stated on the scope (top left)."""
        notices = self.simulation.approach_notices() if hasattr(self.simulation, "approach_notices") else []
        if not notices or self.airport_layer is not None:
            return
        painter.setFont(self._font(8))
        metrics = QFontMetricsF(painter.font())
        y = 48.0                                   # below the centred conflict banner
        for notice in notices[:4]:
            width = min(self.width() * 0.45, metrics.horizontalAdvance(notice) + 16)
            rect = QRectF(10, y, width, metrics.height() + 8)
            painter.setBrush(QColor(self.colours["banner_bg"]))
            painter.setPen(self._pen("inferred", 1))
            painter.drawRoundedRect(rect, 4, 4)
            painter.drawText(rect.adjusted(8, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             metrics.elidedText(notice, Qt.TextElideMode.ElideRight, int(width) - 16))
            y += metrics.height() + 12

    def _map_approach(self, painter: QPainter) -> None:
        if getattr(self.simulation, "real_runways", False):
            self._map_approach_real(painter)
            return
        sim, world = self.simulation, self.simulation.world
        self._terminal_ring(painter)
        for end in world.runway_ends:
            self._centreline(painter, world, end, 16 if end in sim.active_runways else 8, end in sim.active_runways)
        painter.setPen(self._pen("runway", 3))
        low, high = world.runway_ends
        self._line(painter, (world.threshold(low).x, world.threshold(low).y),
                   (world.threshold(high).x, world.threshold(high).y))
        if not self.display.get("show_fixes", True) or not self.gameplay_layer_visible("gameplay_fixes"):
            return
        painter.setFont(self._font(8))
        for name in OCTANTS:
            point = sim.navigation_points[name]
            self._fix(painter, point.x, point.y, name)
        runway = sim.active_runways[0]
        for label in ("FAF", "IF"):
            point = sim.navigation_points[f"{label}_{runway}"]
            self._fix(painter, point.x, point.y, label, diamond=True)

    def _terminal_ring(self, painter: QPainter) -> None:
        """The 40 NM terminal area of the Approach position: a gameplay construction, labelled as such so it is
        never read as a real TMA boundary."""
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(self._pen("boundary", 1.2, Qt.PenStyle.DashLine))
        origin = self.to_screen(0, 0)
        radius = TMA_RADIUS_NM * self.scale()
        painter.drawEllipse(origin, radius, radius)
        if self.basemap is not None and radius > 60:
            painter.setFont(self._font(7.5))
            painter.setPen(self._pen("boundary"))
            text = "TERMINAL AREA 40 NM · GAMEPLAY"
            width = QFontMetricsF(painter.font()).horizontalAdvance(text)
            painter.drawText(QPointF(origin.x() - width / 2, origin.y() + radius + 13), text)

    def _fix(self, painter: QPainter, x: float, y: float, name: str, diamond: bool = False) -> None:
        point = self.to_screen(x, y)
        painter.setPen(self._pen("fix", 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if diamond:
            painter.drawPolygon(QPolygonF([QPointF(point.x(), point.y() - 5), QPointF(point.x() + 5, point.y()),
                                           QPointF(point.x(), point.y() + 5), QPointF(point.x() - 5, point.y())]))
        else:
            painter.drawPolygon(QPolygonF([QPointF(point.x(), point.y() - 5), QPointF(point.x() + 5, point.y() + 4),
                                           QPointF(point.x() - 5, point.y() + 4)]))
        painter.setPen(self._pen("fix_text"))
        painter.drawText(QPointF(point.x() + 8, point.y() + 4), name)

    def _map_enroute(self, painter: QPainter) -> None:
        sim, world = self.simulation, self.simulation.world
        origin = self.to_screen(0, 0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(self._pen("boundary", 1.6))
        radius = world.enroute_radius_nm * self.scale()
        painter.drawEllipse(origin, radius, radius)
        painter.setPen(self._pen("boundary", 1.1, Qt.PenStyle.DashLine))
        tma = TMA_RADIUS_NM * self.scale()
        painter.drawEllipse(origin, tma, tma)
        painter.setFont(self._font(8))
        painter.setPen(self._pen("fix_text"))
        if self.basemap is None:
            painter.drawText(QPointF(origin.x() - 12, origin.y() - tma - 4), "TMA")
        elif self.band == "terminal":
            painter.drawText(QPointF(origin.x() - 40, origin.y() - tma - 4), "TERMINAL (GAMEPLAY)")
        if self.basemap is not None:
            # A circle centred on the hub, not a real FIR or sector boundary: say so on the scope.
            text = f"CONTROL AREA {world.enroute_radius_nm:.0f} NM · GAMEPLAY (NOT FIR)"
            width = QFontMetricsF(painter.font()).horizontalAdvance(text)
            painter.drawText(QPointF(origin.x() - width / 2, origin.y() + radius + 14), text)
        else:
            painter.drawText(QPointF(origin.x() - 44, origin.y() + radius + 14), "AREA BOUNDARY")
        self._airport(painter, 0, 0, world.icao, major=True)
        if self.display.get("show_fixes", True) and self.gameplay_layer_visible("gameplay_fixes"):
            if self.basemap is None:            # the basemap draws reference airports itself
                for row in world.neighbours:
                    self._airport(painter, row["x"], row["y"], row["icao"])
            for name in OCTANTS:
                point = sim.navigation_points[f"T{name}"]
                screen = self.to_screen(point.x, point.y)
                painter.setPen(self._pen("fix", 1))
                painter.drawLine(QPointF(screen.x() - 3, screen.y()), QPointF(screen.x() + 3, screen.y()))
                painter.drawLine(QPointF(screen.x(), screen.y() - 3), QPointF(screen.x(), screen.y() + 3))

    def _airport(self, painter: QPainter, x: float, y: float, name: str, major: bool = False) -> None:
        point = self.to_screen(x, y)
        painter.setPen(self._pen("runway" if major else "fix", 1.4 if major else 1))
        painter.setBrush(QColor(self.colours["map_fill"]))
        size = 5 if major else 3.5
        painter.drawRect(QRectF(point.x() - size, point.y() - size, size * 2, size * 2))
        painter.setFont(self._font(8, bold=major))
        painter.setPen(self._pen("label_dim" if major else "fix_text"))
        painter.drawText(QPointF(point.x() + 8, point.y() + 4), name)

    def _map_legacy(self, painter: QPainter) -> None:
        sim = self.simulation
        if sim.game_mode_id == "fir":
            for airport in sim.airports["airports"]:
                self._airport(painter, airport["x"], airport["y"], airport["icao"], major=airport["icao"] == "VVTS")
            painter.setPen(self._pen("boundary", 1, Qt.PenStyle.DashLine))
            for boundary in (-20, 35):
                self._line(painter, (boundary, -150), (boundary, 150))
            return
        painter.setPen(self._pen("map_line", 2))
        for route in sim.airport["taxi_routes"].values():
            points = [sim.navigation_points[name] for name in [route["origin"], *route["waypoints"]]]
            painter.drawPolyline(QPolygonF([self.to_screen(point.x, point.y) for point in points]))
        painter.setBrush(QColor(self.colours["map_fill"]))
        painter.setPen(self._pen("runway", 1.5))
        painter.drawPolygon(QPolygonF([self.to_screen(-1.8, -0.4), self.to_screen(1.8, 0.4),
                                       self.to_screen(1.8, 0.0), self.to_screen(-1.8, -0.8)]))
        if self.display.get("show_fixes", True):
            painter.setFont(self._font(8))
            for name in ("BMT", "PQC", "CXR", "HAN"):
                point = sim.navigation_points.get(name)
                if point:
                    self._fix(painter, point.x, point.y, name)

    # ------------------------------------------------------------------ traffic
    def _conflict_sets(self) -> tuple[set[str], set[str]]:
        warning, loss = set(), set()
        for conflict in self.conflicts:
            target = loss if conflict.severity == "LOSS" else warning
            target.update((conflict.first, conflict.second))
        return warning - loss, loss

    def _draw_conflicts(self, painter: QPainter) -> None:
        sim = self.simulation
        for conflict in self.conflicts:
            first, second = sim.get(conflict.first), sim.get(conflict.second)
            if first is None or second is None:
                continue
            is_loss = conflict.severity == "LOSS"
            if not is_loss and not self.show_predictions:
                continue
            painter.setPen(self._pen("loss" if is_loss else "conflict", 1.6 if is_loss else 1.1,
                                     Qt.PenStyle.SolidLine if is_loss else Qt.PenStyle.DashLine))
            a, b = self.to_screen(first.x, first.y), self.to_screen(second.x, second.y)
            painter.drawLine(a, b)
            painter.setFont(self._font(8, bold=True))
            middle = QPointF((a.x() + b.x()) / 2 + 5, (a.y() + b.y()) / 2 - 4)
            painter.drawText(middle, f"{conflict.distance_nm:.1f}NM" if is_loss else f"{conflict.minutes:.0f}min")

    def _track_colour(self, plane, warning: set[str], loss: set[str]) -> str:
        if plane.emergency and plane.control != "RELEASED":
            return "emergency"
        if plane.callsign in loss:
            return "loss"
        if plane.callsign in warning and self.show_predictions:
            return "conflict"
        if plane.control == "PENDING":
            return "handoff"
        if plane.control == "RELEASED":
            return "unowned"
        if plane.movement_domain == "SURFACE":
            return "surface"
        if plane.flow == "OVF" or plane.phase == "ENROUTE":
            return "overflight"
        return "arrival" if plane.arrival else "departure"

    def ownership(self, plane) -> str:
        """Display ownership class (atc.radarmodel): controlled / inbound / transferred / outside. Presentation
        only: commands are still validated by the session's ownership rules."""
        sim = self.simulation
        area = getattr(sim, "area_radius", None) if getattr(sim, "is_position_session", False) else None
        if area is None:
            return radarmodel.ownership(plane.control, 0.0, float("inf"))
        return radarmodel.ownership(plane.control, math.hypot(plane.x, plane.y), area)

    def _label_lines(self, plane) -> list[str]:
        sim = self.simulation
        owner = self.ownership(plane)
        head = plane.callsign + (f" {plane.wake}" if plane.wake in ("H", "J") else "")
        if plane.emergency and plane.control != "RELEASED":
            head += " EMG"
        elif plane.control == "PENDING":
            head += " HO"
        elif owner in (radarmodel.TRANSFERRED, radarmodel.OUTSIDE) and self.basemap is not None:
            head += " " + radarmodel.OWNERSHIP_TAGS[owner]
        elif plane.request or plane.pending_error:
            head += " *"
        detail = "full" if self.basemap is None else radarmodel.label_detail(self.band, owner,
                                                                              plane.callsign == self.selected)
        if detail == "none" and plane.movement_domain == "AIR":
            return []
        if detail == "callsign" and plane.movement_domain == "AIR":
            return [head]
        if plane.movement_domain == "SURFACE":
            if plane.callsign != self.selected and plane.phase in ("PARKED", "AT GATE"):
                return [head]
            return [head, f"{plane.aircraft_type} {plane.phase}"]
        level = f"{plane.altitude / 100:03.0f}"
        assigned = plane.assigned_altitude
        if abs(assigned - plane.altitude) > 150:
            level += ("↑" if assigned > plane.altitude else "↓") + f"{assigned / 100:03.0f}"
        lines = [head, f"{level} {plane.speed / 10:02.0f}"]
        if plane.control == "RELEASED" or detail == "short":
            return lines
        position = getattr(sim, "position", "approach")
        if position == "enroute":
            lines.append(f"{plane.aircraft_type} {plane.exit_fix or plane.destination}")
        elif position == "approach":
            if plane.flow == "ARR" or (not plane.flow and plane.arrival):
                tag = "ILS" if plane.established else f"APP{plane.approach_runway}" if plane.approach_runway else plane.origin
            else:
                tag = plane.exit_fix or plane.destination
            lines.append(f"{plane.aircraft_type} {tag}")
        else:
            tag = "CLR" if plane.landing_cleared else plane.phase[:8]
            lines.append(f"{plane.aircraft_type} {tag}")
        return lines

    def _draw_symbol(self, painter: QPainter, plane, point: QPointF, colour: QColor) -> None:
        owned = plane.control == "OWNED"
        outside = self.basemap is not None and self.ownership(plane) == radarmodel.OUTSIDE
        # Filled = yours; hollow = not yours; hollow and dotted = outside your airspace (awareness only).
        painter.setPen(QPen(colour, 1.2 if outside else 1.4, Qt.PenStyle.DotLine if outside else Qt.PenStyle.SolidLine))
        painter.setBrush(colour if owned else QColor(self.colours["bg"]))
        size = 4.4 if owned else 3.2 if outside else 3.6
        if plane.movement_domain == "SURFACE":
            painter.drawRect(QRectF(point.x() - size, point.y() - size, size * 2, size * 2))
        elif plane.flow == "OVF" or plane.phase == "ENROUTE":
            painter.drawPolygon(QPolygonF([QPointF(point.x(), point.y() - size - 1), QPointF(point.x() + size + 1, point.y()),
                                           QPointF(point.x(), point.y() + size + 1), QPointF(point.x() - size - 1, point.y())]))
        elif plane.arrival:
            painter.drawEllipse(point, size, size)
        else:
            painter.drawPolygon(QPolygonF([QPointF(point.x(), point.y() - size - 1.5), QPointF(point.x() + size + 1, point.y() + size),
                                           QPointF(point.x() - size - 1, point.y() + size)]))

    def _draw_aircraft(self, painter: QPainter) -> None:
        sim = self.simulation
        warning, loss = self._conflict_sets()
        attention = {callsign for callsign, _ in sim.attention()}
        margin = 60
        visible = []
        for plane in sim.aircraft:
            point = self.to_screen(plane.x, plane.y)
            if -margin <= point.x() <= self.width() + margin and -margin <= point.y() <= self.height() + margin:
                visible.append((plane, point))
        visible.sort(key=lambda item: (item[0].callsign != self.selected, item[0].callsign not in attention,
                                       item[0].control != "OWNED"))
        self._hits = [(point, plane.callsign) for plane, point in visible]
        symbols = [QRectF(point.x() - 7, point.y() - 7, 14, 14) for _, point in visible]
        placed: list[QRectF] = []
        font, bold = self._font(), self._font(bold=True)
        metrics = QFontMetricsF(bold)
        line_height = metrics.height() - 1
        scale = self.scale()
        for index, (plane, point) in enumerate(visible):
            key = self._track_colour(plane, warning, loss)
            colour = QColor(self.colours[key])
            selected = plane.callsign == self.selected
            dim = plane.control == "RELEASED"
            outside = dim and self.basemap is not None and self.ownership(plane) == radarmodel.OUTSIDE
            if dim:
                colour.setAlpha(120 if outside else 150)
            if self.display.get("show_trails", True) and plane.movement_domain == "AIR" and \
                    not (outside and self.band == "regional"):
                painter.setPen(Qt.PenStyle.NoPen)
                trail = QColor(colour)
                for age, (hx, hy) in enumerate(plane.history[-8:]):
                    trail.setAlpha(25 + 14 * age)
                    painter.setBrush(trail)
                    painter.drawEllipse(self.to_screen(hx, hy), 1.5, 1.5)
            if selected and plane.movement_domain == "SURFACE" and getattr(sim, "real_layout", False):
                self._draw_ground_route(painter, plane)
            if selected and plane.navigation_mode == "ROUTE" and plane.flight_plan:
                route = [point] + [self.to_screen(fix.x, fix.y) for fix in plane.flight_plan[plane.route_index:]]
                painter.setPen(self._pen("route", 1.2, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolyline(QPolygonF(route))
                painter.setFont(self._font(8))
                last = plane.flight_plan[-1]
                self._text(painter, last.x, last.y, last.identifier)
            if self.display.get("show_vectors", True) and plane.movement_domain == "AIR" and not dim:
                vx, vy = plane.velocity()        # NM per minute: a one-minute leader
                painter.setPen(QPen(colour, 1))
                painter.drawLine(point, QPointF(point.x() + vx * scale, point.y() - vy * scale))
            elif plane.movement_domain == "SURFACE" or dim:
                ux, uy = unit(plane.heading)
                painter.setPen(QPen(colour, 1))
                painter.drawLine(point, QPointF(point.x() + ux * 9, point.y() - uy * 9))
            self._draw_symbol(painter, plane, point, colour)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if key == "loss" or (key in ("emergency", "handoff") and self._blink) or (key == "conflict"):
                painter.setPen(QPen(colour, 1.5, Qt.PenStyle.SolidLine if key == "loss" else Qt.PenStyle.DashLine))
                painter.drawEllipse(point, 11 + (2 if self._blink and key == "loss" else 0),
                                    11 + (2 if self._blink and key == "loss" else 0))
            if plane.callsign in attention and key not in ("emergency", "handoff", "loss") and self._blink:
                painter.setPen(self._pen("request", 1.2))
                painter.drawEllipse(point, 9, 9)
            if selected:
                painter.setPen(self._pen("selected", 1.6))
                painter.drawEllipse(point, 15, 15)
            # data block with collision-avoiding placement
            lines = self._label_lines(plane)
            if not lines:
                continue                      # symbol only (regional overview)
            width = max(metrics.horizontalAdvance(line) for line in lines) + 4
            height = line_height * len(lines)
            rect = None
            for anchor in LABEL_OFFSETS:
                candidate = self._label_rect(point, width, height, anchor)
                if any(candidate.intersects(other) for other in placed):
                    continue
                if any(candidate.intersects(symbol) for position, symbol in enumerate(symbols) if position != index):
                    continue
                rect = candidate
                break
            if rect is None:
                rect = self._label_rect(point, width, height, "ne")
            placed.append(rect)
            leader = QColor(colour)
            leader.setAlpha(110)
            painter.setPen(QPen(leader, 1))
            edge = QPointF(max(rect.left(), min(point.x(), rect.right())), max(rect.top(), min(point.y(), rect.bottom())))
            if math.hypot(edge.x() - point.x(), edge.y() - point.y()) > 9:
                painter.drawLine(point, edge)
            baseline = rect.top() + metrics.ascent()
            painter.setFont(bold)
            painter.setPen(self._pen("selected") if selected else QPen(colour))
            painter.drawText(QPointF(rect.left() + 2, baseline), lines[0])
            painter.setFont(font)
            painter.setPen(self._pen("label_dim" if dim or plane.control == "PENDING" else "label"))
            for row, line in enumerate(lines[1:], start=1):
                painter.drawText(QPointF(rect.left() + 2, baseline + row * line_height), line)

    @staticmethod
    def _label_rect(point: QPointF, width: float, height: float, anchor: str) -> QRectF:
        gap = 12
        positions = {
            "ne": (point.x() + gap, point.y() - height - 3), "se": (point.x() + gap, point.y() + 5),
            "nw": (point.x() - gap - width, point.y() - height - 3), "sw": (point.x() - gap - width, point.y() + 5),
            "e": (point.x() + gap + 16, point.y() - height / 2), "w": (point.x() - gap - 16 - width, point.y() - height / 2),
            "n": (point.x() - width / 2, point.y() - height - 20), "s": (point.x() - width / 2, point.y() + 20),
        }
        x, y = positions[anchor]
        return QRectF(x, y, width, height)

    def airspace_panel_lines(self) -> list[str]:
        """Top-right panel: which FIR is in view, which area the player controls, the scale band. Every line
        says where its information comes from or that it is a gameplay construction."""
        sim, scene = self.simulation, self.basemap.scene if self.basemap else None
        if scene is None:
            return []
        lines = []
        fir = next((f for f in scene.firs if f.controlling), None)
        if fir is not None:
            lines.append(f"{fir.label.upper()}  boundary: VAT-Spy (approx.)")
        elif scene.controlling_fir:
            lines.append(f"{scene.controlling_fir}: FIR boundary unavailable")
        else:
            lines.append("FIR not confirmed for this airport")
        neighbours = [f.id for f in scene.firs if not f.controlling]
        if neighbours:
            lines.append("Adjacent: " + " ".join(neighbours))
        radius = getattr(sim.world, "enroute_radius_nm", 0)
        area = {"tower": "aerodrome (runways and taxiways)", "approach": "terminal area 40 NM (gameplay)",
                "enroute": f"control area {radius:.0f} NM (gameplay, not FIR)"}
        lines.append(f"You control: {sim.station_name} · {area.get(sim.position, '')}")
        lines.append(f"Scale: {self.band.upper()}  ·  zoom {self.ladder[0]}-{self.ladder[-1]} NM")
        return lines

    def _draw_airspace_panel(self, painter: QPainter) -> None:
        lines = self.airspace_panel_lines()
        if not lines:
            return
        painter.setFont(self._font(7.5))
        metrics = QFontMetricsF(painter.font())
        width = min(self.width() * 0.5, max(metrics.horizontalAdvance(line) for line in lines) + 16)
        height = metrics.height() * len(lines) + 10
        rect = QRectF(self.width() - width - 44, 10, width, height)
        background = QColor(self.colours["bg"])
        background.setAlpha(200)
        painter.setBrush(background)
        painter.setPen(self._pen("ring_major", 1))
        painter.drawRoundedRect(rect, 4, 4)
        for row, line in enumerate(lines):
            painter.setPen(self._pen("fir_text" if row == 0 else "grid_text"))
            painter.drawText(QPointF(rect.left() + 8, rect.top() + 5 + metrics.ascent() + row * metrics.height()),
                             metrics.elidedText(line, Qt.TextElideMode.ElideRight, int(width - 16)))
        # Track ownership key: shape and tag, not colour alone.
        key = OWNERSHIP_KEY
        painter.setPen(self._pen("grid_text"))
        painter.drawText(QPointF(self.width() - metrics.horizontalAdvance(key) - 14, self.height() - 30), key)
        attribution = "Map: Natural Earth · FIR: VAT-Spy, CC BY-SA 4.0 (community data, approximate)"
        painter.drawText(QPointF(14, self.height() - (44 if self.airport_layer is not None else 30)), attribution)
        scene = self.basemap.scene
        notice = scene.fir_note if scene.fir_note and not any(f.controlling for f in scene.firs) else ""
        if notice and self.airport_layer is None:
            painter.setPen(self._pen("inferred"))
            painter.drawText(QPointF(14, self.height() - 44),
                             metrics.elidedText(notice, Qt.TextElideMode.ElideRight, int(self.width() * 0.6)))

    def _draw_overlays(self, painter: QPainter) -> None:
        c = self.colours
        if self.airport_layer is not None:
            self._draw_surface_notices(painter)
        else:
            self._draw_data_notices(painter)
        self._draw_airspace_panel(painter)
        painter.setFont(self._font(9, bold=True))
        painter.setPen(self._pen("grid_text"))
        painter.drawText(14, self.height() - 14, self.zoom_text())
        painter.drawText(self.width() - 30, 22, "N")
        painter.drawLine(QPointF(self.width() - 26, 26), QPointF(self.width() - 26, 44))
        painter.drawLine(QPointF(self.width() - 26, 26), QPointF(self.width() - 30, 33))
        painter.drawLine(QPointF(self.width() - 26, 26), QPointF(self.width() - 22, 33))
        if self.interactive:
            painter.setFont(self._font(8))
            hint = "Wheel: zoom   Drag: pan   Double-click: recentre"
            painter.drawText(self.width() - QFontMetricsF(painter.font()).horizontalAdvance(hint) - 14,
                             self.height() - 14, hint)
        losses = [conflict for conflict in self.conflicts if conflict.severity == "LOSS"]
        warnings = [conflict for conflict in self.conflicts if conflict.severity != "LOSS"]
        if losses:
            first = losses[0]
            text = f"SEPARATION  {first.first} / {first.second}  {first.distance_nm:.1f} NM  {first.vertical_ft} FT"
            key = "loss"
        elif warnings and self.show_predictions:
            first = min(warnings, key=lambda item: item.minutes)
            text = f"CONFLICT ALERT  {first.first} / {first.second}  IN {first.minutes:.0f} MIN"
            key = "conflict"
        else:
            return
        more = len(losses) + (len(warnings) if self.show_predictions else 0) - 1
        if more > 0:
            text += f"   +{more} MORE"
        painter.setFont(self._font(10, bold=True))
        width = QFontMetricsF(painter.font()).horizontalAdvance(text) + 28
        rect = QRectF((self.width() - width) / 2, 12, width, 28)
        painter.setBrush(QColor(c["banner_bg"]))
        painter.setPen(self._pen(key, 2 if (key == "loss" and self._blink) else 1.2))
        painter.drawRoundedRect(rect, 6, 6)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
