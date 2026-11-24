"""Radar basemap painter: land, lakes, country borders, FIR boundaries and reference airports.

Draws an `atc.basemap.GeoScene` (local NM, y north) under the traffic. Visual hierarchy, lowest first:
land fill and coastline (low contrast), country borders (dotted), neighbouring FIRs (thin dash-dot),
the controlling FIR (dash-dot, stronger), reference airports, then FIR labels placed clear of aircraft.
Layer visibility and simplification follow `atc.radarmodel` (scale bands). The static part is cached in a
pixmap keyed by the view, so redraws for traffic updates only blit it.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPixmap, QPolygonF, QTransform

from atc.basemap import GeoScene, point_in_polygon_nm
from atc.radarmodel import band_for, layer_visible, simplify_level
from atc.ui.theme import MONO


class BasemapLayer:
    def __init__(self, scene: GeoScene) -> None:
        self.scene = scene
        self._polygons: dict[tuple[int, int], QPolygonF] = {}
        self._pixmap: QPixmap | None = None
        self._key = None
        self.last_labels: list[tuple[str, QRectF]] = []      # FIR labels drawn on the last paint (for tests)

    # ------------------------------------------------------------------ geometry
    @staticmethod
    def transform(width: float, height: float, center, scale: float) -> QTransform:
        """NM (x east, y north) to screen pixels, matching RadarView.to_screen."""
        return QTransform(scale, 0, 0, -scale, width / 2 - center[0] * scale, height / 2 + center[1] * scale)

    @staticmethod
    def view_box(width: float, height: float, center, scale: float) -> tuple[float, float, float, float]:
        half_w, half_h = width / 2 / scale, height / 2 / scale
        return center[0] - half_w, center[1] - half_h, center[0] + half_w, center[1] + half_h

    def _polygon(self, shape, level: int) -> QPolygonF:
        key = (id(shape), level)
        polygon = self._polygons.get(key)
        if polygon is None:
            polygon = QPolygonF([QPointF(x, y) for x, y in shape.at(level)])
            self._polygons[key] = polygon
        return polygon

    @staticmethod
    def _visible(shape, box) -> bool:
        x0, y0, x1, y1 = shape.bbox
        return not (x1 < box[0] or x0 > box[2] or y1 < box[1] or y0 > box[3])

    def _use_detail(self, range_nm: float, box) -> bool:
        detail = self.scene.detail_box
        if not self.scene.land_detail or detail is None or not layer_visible("land_detail", range_nm):
            return False
        return detail[0] <= box[0] and detail[1] <= box[1] and box[2] <= detail[2] and box[3] <= detail[3]

    # ------------------------------------------------------------------ painting
    def paint(self, painter: QPainter, width: int, height: int, dpr: float, center, scale: float, range_nm: float,
              colours: dict, avoid: list[QRectF] | None = None) -> None:
        key = (width, height, round(dpr, 3), round(center[0], 5), round(center[1], 5), round(scale, 7),
               id(colours), band_for(range_nm))
        if key != self._key or self._pixmap is None:
            pixmap = QPixmap(max(1, int(width * dpr)), max(1, int(height * dpr)))
            pixmap.setDevicePixelRatio(dpr)
            pixmap.fill(Qt.GlobalColor.transparent)
            inner = QPainter(pixmap)
            inner.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._paint_static(inner, width, height, center, scale, range_nm, colours)
            inner.end()
            self._pixmap, self._key = pixmap, key
        painter.drawPixmap(0, 0, self._pixmap)
        self.last_labels = self._paint_labels(painter, width, height, center, scale, range_nm, colours, avoid or [])

    def _pen(self, colour: str, width: float, style=Qt.PenStyle.SolidLine, alpha: int = 255) -> QPen:
        c = QColor(colour)
        c.setAlpha(alpha)
        pen = QPen(c, width, style)
        pen.setCosmetic(True)               # width in pixels whatever the transform
        return pen

    def _paint_static(self, painter: QPainter, width, height, center, scale, range_nm, colours) -> None:
        scene = self.scene
        box = self.view_box(width, height, center, scale)
        level = simplify_level(range_nm, min(width, height))
        painter.save()
        painter.setTransform(self.transform(width, height, center, scale))
        detail = self._use_detail(range_nm, box)
        land = scene.land_detail if detail else scene.land
        if layer_visible("land", range_nm):
            painter.setPen(self._pen(colours["coast"], 1.0))
            painter.setBrush(QColor(colours["land"]))
            for shape in land:
                if self._visible(shape, box):
                    painter.drawPolygon(self._polygon(shape, level))
        if layer_visible("lakes", range_nm):
            painter.setPen(self._pen(colours["coast"], 0.8))
            painter.setBrush(QColor(colours["bg"]))
            for shape in scene.lakes:
                if self._visible(shape, box):
                    painter.drawPolygon(self._polygon(shape, level))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if layer_visible("borders", range_nm):
            painter.setPen(self._pen(colours["border"], 1.0, Qt.PenStyle.DotLine))
            for shape in (scene.borders_detail if detail else scene.borders):
                if self._visible(shape, box):
                    painter.drawPolyline(self._polygon(shape, level))
        fir_level = min(level, 1)
        if layer_visible("fir_neighbours", range_nm):
            painter.setPen(self._pen(colours["fir_neighbour"], 1.1, Qt.PenStyle.DashDotLine))
            for fir in scene.firs:
                if not fir.controlling:
                    for shape in fir.rings:
                        if self._visible(shape, box):
                            painter.drawPolyline(self._polygon(shape, fir_level))
        if layer_visible("fir_controlling", range_nm):
            painter.setPen(self._pen(colours["fir"], 1.8, Qt.PenStyle.DashDotLine))
            for fir in scene.firs:
                if fir.controlling:
                    for shape in fir.rings:
                        if self._visible(shape, box):
                            painter.drawPolyline(self._polygon(shape, fir_level))
        painter.restore()
        if layer_visible("airports", range_nm):
            self._paint_airports(painter, width, height, center, scale, range_nm, colours, box)

    def _paint_airports(self, painter, width, height, center, scale, range_nm, colours, box) -> None:
        transform = self.transform(width, height, center, scale)
        labels = layer_visible("airport_labels", range_nm)
        font = QFont(MONO)
        font.setPointSizeF(7.5)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        placed: list[QRectF] = []
        for airport in self.scene.airports:
            x, y = airport["x"], airport["y"]
            if not (box[0] <= x <= box[2] and box[1] <= y <= box[3]):
                continue
            point = transform.map(QPointF(x, y))
            painter.setPen(self._pen(colours["airport_ref"], 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(point.x() - 2.5, point.y() - 2.5, 5, 5))
            if labels:
                rect = QRectF(point.x() + 5, point.y() - metrics.height() + 3, metrics.horizontalAdvance(airport["icao"]),
                              metrics.height())
                if not any(rect.intersects(other) for other in placed):
                    placed.append(rect)
                    painter.drawText(QPointF(rect.left(), point.y() + 3), airport["icao"])

    # ------------------------------------------------------------------ FIR labels
    def label_position(self, fir, box, avoid_nm: list[tuple[float, float, float, float]],
                       half_w: float = 0.0, half_h: float = 0.0) -> tuple[float, float] | None:
        """Centre for a label of half-size (half_w, half_h) NM: inside the FIR and the view, as close as possible
        to the FIR's anchor, its box clear of `avoid_nm` (aircraft symbols and data blocks, earlier labels).
        None when no part of the FIR is in view or every candidate is covered."""
        x0, y0, x1, y1 = box
        margin_x, margin_y = (x1 - x0) * 0.08, (y1 - y0) * 0.08
        inner = (x0 + margin_x, y0 + margin_y, x1 - margin_x, y1 - margin_y)

        def clear(x, y):
            return not any(a[0] <= x + half_w and x - half_w <= a[2] and a[1] <= y + half_h and y - half_h <= a[3]
                           for a in avoid_nm)

        ax, ay = fir.label_point
        if inner[0] <= ax <= inner[2] and inner[1] <= ay <= inner[3] and clear(ax, ay) and \
                point_in_polygon_nm(ax, ay, fir.polygons_nm):
            return ax, ay
        steps = 9
        best = None
        for i in range(steps):
            for j in range(steps):
                x = inner[0] + (inner[2] - inner[0]) * (i + 0.5) / steps
                y = inner[1] + (inner[3] - inner[1]) * (j + 0.5) / steps
                if not clear(x, y) or not point_in_polygon_nm(x, y, fir.polygons_nm):
                    continue
                distance = (x - ax) ** 2 + (y - ay) ** 2
                if best is None or distance < best[0]:
                    best = (distance, x, y)
        return (best[1], best[2]) if best else None

    def _paint_labels(self, painter, width, height, center, scale, range_nm, colours, avoid) -> list:
        own, others = layer_visible("fir_labels", range_nm), layer_visible("neighbour_fir_labels", range_nm)
        if not (own or others):
            return []
        transform = self.transform(width, height, center, scale)
        inverse, _ = transform.inverted()
        box = self.view_box(width, height, center, scale)
        avoid_nm = []
        for rect in avoid:
            a, b = inverse.map(rect.topLeft()), inverse.map(rect.bottomRight())
            avoid_nm.append((min(a.x(), b.x()), min(a.y(), b.y()), max(a.x(), b.x()), max(a.y(), b.y())))
        drawn = []
        for fir in sorted(self.scene.firs, key=lambda f: not f.controlling):
            if (fir.controlling and not own) or (not fir.controlling and not others):
                continue
            font = QFont(MONO)
            font.setPointSizeF(8.5 if fir.controlling else 7.5)
            font.setBold(fir.controlling)
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
            metrics = QFontMetricsF(font)
            text = fir.label.upper() if fir.controlling else fir.id
            rect = QRectF(0, 0, metrics.horizontalAdvance(text) + 6, metrics.height())
            position = self.label_position(fir, box, avoid_nm, rect.width() / 2 / scale, rect.height() / 2 / scale)
            if position is None:
                continue
            painter.setFont(font)
            rect.moveCenter(transform.map(QPointF(*position)))
            if any(rect.intersects(other) for _, other in drawn) or any(rect.intersects(other) for other in avoid):
                continue
            painter.setPen(self._pen(colours["fir_text"], 1, alpha=235 if fir.controlling else 190))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
            drawn.append((fir.id, rect))
            # the avoided area for the next label also covers this one (in NM)
            a, b = inverse.map(rect.topLeft()), inverse.map(rect.bottomRight())
            avoid_nm.append((min(a.x(), b.x()), min(a.y(), b.y()), max(a.x(), b.x()), max(a.y(), b.y())))
        return drawn
