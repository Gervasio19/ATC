"""Draws an AirportSurface on the radar: runways, taxiways, aprons, terminals, stands, holds, labels.

The AirportSurface is the only geometry source. Everything is converted once into QPainterPaths in
world NM coordinates (`AirportLayer.__init__`); a static redraw paints those paths through the radar's
own world-to-screen transform into a pixmap, so geometry and aircraft use exactly the same mapping.

Cache: the static layer is drawn into a pixmap that extends PAN_MARGIN of the view beyond each edge.
It is keyed by everything that changes its content (widget size, device pixel ratio, scale, theme
colours, display flags, label size) plus the centre it was drawn for. A simulation tick changes none
of these, so ordinary frames only blit the pixmap and draw the dynamic overlay (active runway outline,
approximate-data notice, attribution). Panning within the margin just shifts the blit; panning beyond
it, zooming, resizing, theme or display changes redraw it.

Level of detail by screen scale (pixels per metre): stands from 0.05, holding bars from 0.07, taxiway
names from 0.085, stand numbers and gate numbers from 0.17. On an 800 px radar 2 NM is 0.099 px/m and
1 NM is 0.199 px/m. Labels are placed only when on screen and
not overlapping one another.
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform

from atc.surface.surface import NM_M, AirportSurface
from atc.ui.theme import MONO

TAXIWAY_WIDTH_M = 23.0
HOLD_BAR_M = 34.0
STAND_SIZE_M = 14.0
LOD_STANDS = 0.05          # reached at about 4 NM range on an 800 px radar
LOD_HOLDS = 0.07           # about 3 NM
LOD_TAXI_NAMES = 0.085     # about 2 NM
LOD_STAND_LABELS = 0.17    # about 1 NM (the closest Tower step when an airport layout is shown)
CACHE_FLAGS = ("show_fixes", "highlight_inferred", "label_size")
PAN_MARGIN = 0.5                 # cached area extends half a view beyond each edge
LABEL_CELL_PX = 48.0


def _path(points) -> QPainterPath:
    path = QPainterPath()
    if points:
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
    return path


def _bearing(a, b) -> float:
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0


class AirportLayer:
    def __init__(self, surface: AirportSurface) -> None:
        started = time.perf_counter()
        self.surface = surface
        self.runway_paths = {}            # runway id -> polygon path (world NM)
        self.runway_labels = []           # (x, y, rotation, text)
        for runway in surface.runways.values():
            low, high = runway.designators
            a, b = runway.ends[low], runway.ends[high]
            ux, uy = b.x - a.x, b.y - a.y
            length = math.hypot(ux, uy) or 1.0
            ux, uy = ux / length, uy / length
            half = runway.width_m / 2 / NM_M
            px, py = uy * half, -ux * half
            polygon = QPolygonF([QPointF(a.x + px, a.y + py), QPointF(b.x + px, b.y + py),
                                 QPointF(b.x - px, b.y - py), QPointF(a.x - px, a.y - py)])
            path = QPainterPath()
            path.addPolygon(polygon)
            path.closeSubpath()
            self.runway_paths[runway.id] = path
            inset = min(0.12, length * 0.06)          # designator a little inside each threshold
            for designator, end, sign in ((low, a, 1), (high, b, -1)):
                heading = end.true_heading
                self.runway_labels.append((end.x + ux * inset * sign, end.y + uy * inset * sign, heading, designator))
        # Taxi network as separate polylines with bounding boxes: stroking one merged path with thousands of
        # overlapping wide antialiased sub-paths is several times slower than culled per-edge polylines.
        self.lines = {"taxiway": [], "taxilane": [], "stand": [], "inferred": []}
        self.taxi_path, self.taxilane_path = QPainterPath(), QPainterPath()      # extent only
        names = {}
        for edge in surface.edges.values():
            if edge.kind == "runway":
                continue
            polygon = QPolygonF([QPointF(*point) for point in edge.points])
            item = (polygon.boundingRect(), polygon)
            self.lines[edge.kind].append(item)
            if edge.approximate:
                self.lines["inferred"].append(item)
            if edge.kind in ("taxiway", "taxilane"):
                (self.taxi_path if edge.kind == "taxiway" else self.taxilane_path).addRect(item[0])
            if edge.kind == "taxiway" and edge.ref and len(edge.points) > 1:
                names.setdefault(edge.ref, []).append(edge)
        # One name per taxiway, at the middle of its longest edge, oriented along it.
        self.taxi_labels = []
        for ref, edges in sorted(names.items()):
            edge = max(edges, key=lambda e: e.length_nm)
            middle = len(edge.points) // 2
            p, q = edge.points[max(0, middle - 1)], edge.points[min(len(edge.points) - 1, middle)]
            self.taxi_labels.append(((p[0] + q[0]) / 2, (p[1] + q[1]) / 2, _bearing(p, q), ref, edge.length_nm))
        self.apron_path, self.terminal_path = QPainterPath(), QPainterPath()
        for kind, target in (("aprons", self.apron_path), ("terminals", self.terminal_path)):
            for outline in surface.polygons.get(kind, []):
                if len(outline) > 2:
                    target.addPolygon(QPolygonF([QPointF(*p) for p in outline]))
                    target.closeSubpath()
        # Holding bars: across the taxiway at the hold node, perpendicular to the taxiway there.
        self.hold_path, self.hold_inferred_path = QPainterPath(), QPainterPath()
        self.holds_not_drawn = []         # holds on a node without a taxiway to orient the bar
        half_bar = HOLD_BAR_M / 2 / NM_M
        for hold in surface.holds.values():
            node = surface.nodes.get(hold.node)
            edge_ids = [e for e in surface.adjacency.get(hold.node, ()) if surface.edges[e].kind != "stand"]
            if node is None or not edge_ids:
                self.holds_not_drawn.append(hold.id)
                continue
            # Orient the bar from the first geometry point that is actually away from the node (a duplicate
            # point would give a zero-length, invisible bar).
            ahead, frontier, seen = None, [hold.node], {hold.node}
            for _ in range(4):                   # step past zero-length edges (hold placed on a node)
                nxt = []
                for current in frontier:
                    for e in surface.adjacency.get(current, ()):
                        edge = surface.edges[e]
                        if edge.kind == "stand":
                            continue
                        for p in edge.points_from(current)[1:]:
                            if ahead is None and math.hypot(p[0] - node.x, p[1] - node.y) * NM_M > 0.5:
                                ahead = p
                        if edge.other(current) not in seen:
                            seen.add(edge.other(current))
                            nxt.append(edge.other(current))
                if ahead is not None:
                    break
                frontier = nxt
            if ahead is None:
                self.holds_not_drawn.append(hold.id)
                continue
            dx, dy = ahead[0] - node.x, ahead[1] - node.y
            norm = math.hypot(dx, dy)
            nx, ny = -dy / norm * half_bar, dx / norm * half_bar
            bar = QPainterPath()
            bar.moveTo(node.x - nx, node.y - ny)
            bar.lineTo(node.x + nx, node.y + ny)
            (self.hold_inferred_path if hold.approximate else self.hold_path).addPath(bar)
        self.stands = [(s.x, s.y, s.ref or "", s.gate, s.approximate, s.operational) for s in surface.stands.values()]
        self.build_ms = (time.perf_counter() - started) * 1000
        self.extent = self._extent()
        self._pixmap: QPixmap | None = None
        self._key = None
        self.renders = 0                  # static-layer redraws, for tests and measurements
        self.last_render_ms = 0.0
        self.last_labels = {"runway": 0, "taxiway": 0, "stand": 0}

    def _extent(self) -> QRectF:
        rect = QRectF()
        for path in (self.taxi_path, self.taxilane_path, self.apron_path, *self.runway_paths.values()):
            rect = rect.united(path.boundingRect())
        return rect

    # ------------------------------------------------------------------ static layer
    @staticmethod
    def transform(width: float, height: float, center, scale: float) -> QTransform:
        """World NM -> screen pixels; identical to RadarView.to_screen."""
        return QTransform(scale, 0.0, 0.0, -scale, width / 2 - center[0] * scale, height / 2 + center[1] * scale)

    def static_pixmap(self, size, dpr: float, center, scale: float, colours: dict, display: dict):
        """(pixmap, top-left offset in widget pixels) for the current view; redrawn only when needed."""
        width, height = size.width(), size.height()
        key = (width, height, round(dpr, 3), round(scale, 9), tuple(sorted(colours.items())),
               tuple(display.get(name) for name in CACHE_FLAGS))
        mx, my = width * PAN_MARGIN, height * PAN_MARGIN
        if key == self._key and self._pixmap is not None:
            dx = (self._center[0] - center[0]) * scale       # how far the cached drawing has moved on screen
            dy = (center[1] - self._center[1]) * scale
            if abs(dx) <= mx and abs(dy) <= my:
                return self._pixmap, QPointF(-mx + dx, -my + dy)
        started = time.perf_counter()
        full_w, full_h = width + 2 * mx, height + 2 * my
        pixmap = QPixmap(int(full_w * dpr), int(full_h * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_static(painter, full_w, full_h, center, scale, colours, display)
        painter.end()
        self._pixmap, self._key, self._center = pixmap, key, (center[0], center[1])
        self.renders += 1
        self.last_render_ms = (time.perf_counter() - started) * 1000
        return pixmap, QPointF(-mx, -my)

    def stale_transform(self, width: float, height: float, center, scale: float) -> QTransform | None:
        """Map the cached pixmap onto the current view when only scale/centre changed (zoom animation).

        Used while the radar animates a zoom so each animation frame is a cheap scaled blit; the
        layer is redrawn crisply once the range settles."""
        if self._pixmap is None or self._key is None:
            return None
        old_scale = self._key[3]
        mx, my = self._key[0] * PAN_MARGIN, self._key[1] * PAN_MARGIN
        # pixmap pixel (u, v) -> world: x = cx_old + (u - mx - w/2) / s_old,  y = cy_old - (v - my - h/2) / s_old
        to_world = QTransform(1 / old_scale, 0, 0, -1 / old_scale,
                              self._center[0] - (mx + self._key[0] / 2) / old_scale,
                              self._center[1] + (my + self._key[1] / 2) / old_scale)
        return to_world * self.transform(width, height, center, scale)

    def _paint_static(self, painter, width, height, center, scale, colours, display) -> None:
        metres = scale / NM_M                                 # pixels per metre
        world = self.transform(width, height, center, scale)
        view = QRectF(0, 0, width, height)
        inverse, _ = world.inverted()
        visible = inverse.mapRect(view).adjusted(-0.05, -0.05, 0.05, 0.05)

        def colour(key, alpha=255):
            value = QColor(colours[key])
            value.setAlpha(alpha)
            return value

        def cosmetic(key, width_px, alpha=255, style=Qt.PenStyle.SolidLine):
            pen = QPen(colour(key, alpha), width_px, style)
            pen.setCosmetic(True)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            return pen

        painter.save()
        painter.setTransform(world)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour("apron"))
        painter.drawPath(self.apron_path)
        painter.setBrush(colour("terminal"))
        painter.drawPath(self.terminal_path)
        taxi_px = max(1.2, min(28.0, TAXIWAY_WIDTH_M * metres))
        painter.restore()

        def stroke(kind, pen) -> None:
            painter.setPen(pen)
            for box, polygon in self.lines[kind]:
                if box.intersects(visible):
                    painter.drawPolyline(world.map(polygon))

        painter.setBrush(Qt.BrushStyle.NoBrush)
        stroke("taxiway", cosmetic("taxiway", taxi_px))
        stroke("taxilane", cosmetic("taxiway", max(1.0, taxi_px * 0.7)))
        if metres >= LOD_STANDS:
            stroke("stand", cosmetic("taxiway", max(1.0, taxi_px * 0.35)))
        if taxi_px >= 6:
            stroke("taxiway", cosmetic("centerline", 1.0))
            stroke("taxilane", cosmetic("centerline", 1.0))
        painter.save()
        painter.setTransform(world)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour("runway"))
        for path in self.runway_paths.values():
            painter.drawPath(path)
        if metres >= LOD_HOLDS:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            bar_px = max(1.5, min(4.0, 3.0 * metres))
            painter.setPen(cosmetic("hold", bar_px))
            painter.drawPath(self.hold_path)
            painter.setPen(cosmetic("inferred" if display.get("highlight_inferred") else "hold", bar_px))
            painter.drawPath(self.hold_inferred_path)
        painter.restore()
        if display.get("highlight_inferred"):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            stroke("inferred", cosmetic("inferred", max(1.5, taxi_px * 0.45), 220))

        # Screen-space marks and labels, only for what is visible.
        if metres >= LOD_STANDS:
            box = max(3.0, min(12.0, STAND_SIZE_M * metres))
            for x, y, ref, gate, approximate, operational in self.stands:
                if not visible.contains(QPointF(x, y)):
                    continue
                point = world.map(QPointF(x, y))
                key = "inferred" if approximate and display.get("highlight_inferred") else "stand"
                painter.setPen(QPen(colour(key), 1.2))
                painter.setBrush(colour(key, 90 if operational else 30))
                painter.drawRect(QRectF(point.x() - box / 2, point.y() - box / 2, box, box))
        size = display.get("label_size", 9)
        counts = self.last_labels = {"runway": 0, "taxiway": 0, "stand": 0}
        grid: dict = {}
        metrics_cache: dict = {}

        def place(text, point, rotation, font, pen, background=None, kind="") -> None:
            metrics = metrics_cache.get(id(font))
            if metrics is None:
                metrics = metrics_cache[id(font)] = QFontMetricsF(font)
            width, height = metrics.horizontalAdvance(text) + 4, metrics.height()
            reach = max(width, height) / 2 + 1
            footprint = QRectF(point.x() - reach, point.y() - reach, reach * 2, reach * 2)
            if not view.intersects(footprint):
                return
            cells = [(i, j) for i in range(int((point.x() - reach) // LABEL_CELL_PX), int((point.x() + reach) // LABEL_CELL_PX) + 1)
                     for j in range(int((point.y() - reach) // LABEL_CELL_PX), int((point.y() + reach) // LABEL_CELL_PX) + 1)]
            if any(footprint.intersects(other) for cell in cells for other in grid.get(cell, ())):
                return
            for cell in cells:
                grid.setdefault(cell, []).append(footprint)
            counts[kind] += 1
            painter.save()
            painter.translate(point)
            angle = (rotation + 90) % 180 - 90                 # keep text upright (-90..90 degrees)
            painter.rotate(angle)
            painter.setFont(font)
            rect = QRectF(-width / 2, -height / 2, width, height)
            if background is not None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(background)
                painter.drawRoundedRect(rect, 2, 2)
            painter.setPen(pen)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
            painter.restore()

        bold = QFont(MONO)
        bold.setPointSizeF(size)
        bold.setBold(True)
        for x, y, heading, text in self.runway_labels:
            if visible.contains(QPointF(x, y)):
                # Designators read along the runway, from the threshold they belong to.
                place(text, world.map(QPointF(x, y)), heading - 90, bold, QPen(colour("bg")), None, "runway")
        if not display.get("show_fixes", True):
            return
        if metres >= LOD_TAXI_NAMES:
            font = QFont(MONO)
            font.setPointSizeF(max(7.0, size - 1))
            for x, y, heading, ref, length_nm in sorted(self.taxi_labels, key=lambda item: -item[4]):
                if visible.contains(QPointF(x, y)):
                    place(ref, world.map(QPointF(x, y)), heading - 90, font, QPen(colour("label")), colour("bg", 200),
                          "taxiway")
        if metres >= LOD_STAND_LABELS:
            font = QFont(MONO)
            font.setPointSizeF(max(6.5, size - 2))
            for x, y, ref, gate, approximate, operational in self.stands:
                if not visible.contains(QPointF(x, y)) or not ref:
                    continue
                text = ref if not gate or gate == ref else f"{ref}·G{gate}"
                point = world.map(QPointF(x, y))
                place(text, QPointF(point.x(), point.y() + max(8.0, STAND_SIZE_M * metres)), 0, font,
                      QPen(colour("fix_text")), None, "stand")

    # ------------------------------------------------------------------ dynamic overlay
    def paint_active(self, painter, transform: QTransform, colours: dict, active_ends, occupied) -> None:
        """Outline the runways in use and the occupied runways (cheap, so it is drawn every frame).

        `occupied` is the set of occupied runway ids, or a bool meaning "the runway in use is occupied"."""
        active = {runway.id for runway in self.surface.runways.values() if set(runway.designators) & set(active_ends)}
        if isinstance(occupied, bool):
            occupied = set(active) if occupied else set()
        busy = {runway for runway in occupied if runway in self.runway_paths}
        if not active and not busy:
            return
        painter.save()
        painter.setTransform(transform)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for runway_id in sorted(active | busy):
            on = runway_id in busy
            pen = QPen(QColor(colours["conflict" if on else "boundary"]), 2.2 if on else 1.6)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPath(self.runway_paths[runway_id])
        painter.restore()

    def notice_text(self) -> str:
        surface = self.surface
        if surface.status == "verified":
            return ""
        return ("APPROXIMATE AIRPORT DATA · OpenStreetMap layout, not checked against an official chart; "
                "inferred elements present" if surface.status == "approximate" else
                f"AIRPORT DATA {surface.status.replace('_', ' ').upper()}")

    def attribution_text(self) -> str:
        return f"Map data {self.surface.attribution} · ODbL"
