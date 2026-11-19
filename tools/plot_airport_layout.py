"""Render an airport layout document to a PNG for data review (not the in-game renderer).

Colours: runways white; mapped taxiways grey, approximate (inferred) edges orange; stand lead-ins
blue (dashed when inferred); holding points green (mapped), yellow (snapped), magenta (synthesised);
red rings mark unprotected/unprotectable runway accesses; unconnected stands are red crosses.

    python tools/plot_airport_layout.py VVTS [--out docs/reports/airport-validation] [--focus LAT,LON,RADIUS_M]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen, QPolygonF  # noqa: E402

from atc.airportdata.geo import LocalPlane  # noqa: E402
from atc.airportdata.schema import layout_path  # noqa: E402


BACKGROUND = "#0b1116"
LEGEND = ("#1b2730", "#33404a", "#d8e2e6", "#7d8b93", "#ff9f43", "#4c8dff", "#7fe3b0", "#ffe066", "#ff5fd2",
          "#ff4d4d", "#ffb000", "#e6eef0")


def _palette() -> list[int]:
    """Legend colours plus their anti-aliasing blends against the background and the apron fill.

    Saving against this fixed table keeps every legend colour exact (an adaptive palette merges the
    rare ones, such as synthesised holds, into neighbours) while cutting file size about fivefold.
    """
    table = []
    for base in (BACKGROUND, "#1b2730"):
        b = QColor(base)
        for colour in (BACKGROUND,) + LEGEND:
            c = QColor(colour)
            for step in range(0, 9):
                t = step / 8
                blend = QColor(round(b.red() + (c.red() - b.red()) * t), round(b.green() + (c.green() - b.green()) * t),
                               round(b.blue() + (c.blue() - b.blue()) * t)).rgb()
                if blend not in table:
                    table.append(blend)
    return table[:256]


def save_indexed(image: QImage, path: Path) -> None:
    indexed = image.convertToFormat(QImage.Format.Format_Indexed8, _palette(),
                                    Qt.ImageConversionFlag.ThresholdDither | Qt.ImageConversionFlag.AvoidDither)
    indexed.save(str(path), "PNG", 0)


def render(layout: dict, path: Path, size: int = 2000, focus=None, title: str = "") -> None:
    ref = layout["reference_point"]
    plane = LocalPlane(ref["lat"], ref["lon"])
    xy = lambda lat, lon: plane.to_xy(lat, lon)  # noqa: E731
    points = [xy(*p) for edge in layout["edges"] for p in edge["geometry"]]
    if focus:
        cx, cy = xy(focus[0], focus[1])
        half = focus[2]
        box = (cx - half, cy - half, cx + half, cy + half)
    else:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        box = (min(xs) - 100, min(ys) - 100, max(xs) + 100, max(ys) + 100)
    scale = size / max(box[2] - box[0], box[3] - box[1])
    pad_x = (size - (box[2] - box[0]) * scale) / 2          # centre the drawing in the square image
    pad_y = (size - (box[3] - box[1]) * scale) / 2

    def screen(p):
        return QPointF(pad_x + (p[0] - box[0]) * scale, size - pad_y - (p[1] - box[1]) * scale)

    image = QImage(size, size, QImage.Format.Format_RGB32)
    image.fill(QColor(BACKGROUND))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    for kind, colour in (("aprons", "#1b2730"), ("terminals", "#33404a")):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour))
        for polygon in layout[kind]:
            painter.drawPolygon(QPolygonF([screen(xy(*p)) for p in polygon["outline"]]))
    for edge in layout["edges"]:
        line = [screen(xy(*p)) for p in edge["geometry"]]
        if edge["kind"] == "runway":
            width = next(r["width_m"] for r in layout["runways"] if r["id"] == edge["runway"])
            pen = QPen(QColor("#d8e2e6"), max(2.0, width * scale))
        elif edge["kind"] == "stand":
            pen = QPen(QColor("#4c8dff"), 1.5, Qt.PenStyle.DashLine if edge["approximate"] else Qt.PenStyle.SolidLine)
        else:
            pen = QPen(QColor("#ff9f43" if edge["approximate"] else "#7d8b93"), 2.0 if edge["approximate"] else 1.6)
        painter.setPen(pen)
        painter.drawPolyline(QPolygonF(line))
    nodes = {node["id"]: node for node in layout["nodes"]}
    colours = {"osm": "#7fe3b0", "osm_line": "#7fe3b0", "osm_snapped": "#ffe066", "synthesised": "#ff5fd2"}
    for hold in layout["holding_points"]:
        node = nodes.get(hold["node"])
        if node is None:
            continue
        painter.setPen(QPen(QColor(colours[hold["source"]]), 1))
        painter.setBrush(QColor(colours[hold["source"]]))
        painter.drawEllipse(screen(xy(node["lat"], node["lon"])), 4.5, 4.5)
    for entry in layout["runway_protection"]:
        if entry["status"] in ("unprotected", "unprotectable", "partial"):
            node = nodes[entry["access"]]
            painter.setPen(QPen(QColor("#ff4d4d" if entry["status"] != "partial" else "#ffb000"), 2.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(screen(xy(node["lat"], node["lon"])), 11, 11)
    font = QFont("Consolas")
    font.setPointSize(7)
    painter.setFont(font)
    for stand in layout["stands"]:
        point = screen(xy(stand["lat"], stand["lon"]))
        if stand["node"]:
            painter.setPen(QPen(QColor("#4c8dff"), 1))
            painter.setBrush(QColor("#4c8dff"))
            painter.drawRect(QRectF(point.x() - 2.5, point.y() - 2.5, 5, 5))
        else:
            painter.setPen(QPen(QColor("#ff4d4d"), 1.6))
            painter.drawLine(QPointF(point.x() - 4, point.y() - 4), QPointF(point.x() + 4, point.y() + 4))
            painter.drawLine(QPointF(point.x() - 4, point.y() + 4), QPointF(point.x() + 4, point.y() - 4))
    painter.setPen(QColor("#e6eef0"))
    font.setPointSize(14)
    painter.setFont(font)
    validation = layout.get("validation", {})
    painter.drawText(QPointF(16, 30), title or f"{layout['icao']}  {validation.get('status', '')}  {layout.get('layout_version', '')}")
    painter.end()
    path.parent.mkdir(parents=True, exist_ok=True)
    save_indexed(image, path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("icao", nargs="+")
    parser.add_argument("--out", default=str(ROOT / "docs" / "reports" / "assets" / "airport-validation"))
    parser.add_argument("--focus", help="LAT,LON,HALF_SIZE_M")
    parser.add_argument("--size", type=int, default=2000)
    args = parser.parse_args()
    QGuiApplication.instance() or QGuiApplication([])
    focus = tuple(float(v) for v in args.focus.split(",")) if args.focus else None
    for icao in args.icao:
        layout = json.loads(layout_path(icao).read_text(encoding="utf-8"))
        suffix = "-focus" if focus else ""
        render(layout, Path(args.out) / f"{icao.upper()}{suffix}.png", args.size, focus)
        print(f"{icao}: {Path(args.out) / (icao.upper() + suffix + '.png')}")


if __name__ == "__main__":
    main()
