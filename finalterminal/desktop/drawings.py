"""Drawing tools for HIST: trend lines, rays, levels, Fibonacci, measure.

A drawing lives in price/date space - its points are (unix seconds, price)
- so it stays where it was put whether the chart shows a line or weekly
candles, one year or ten. Drawings are saved per instrument and tenor in
`data/chart_drawings.json` (`DrawingStore`), a plain file you can read or
back up, and come back with the chart.

Every drawing can be moved afterwards - drag a handle or the body - and
removed with a right-click. The saved dict is the source of truth: the
chart rebuilds live items from it on every redraw.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore

from ..analytics.technicals import fib_levels
from .theme import ACCENT, MUTED, SECONDARY, TEXT

EPOCH = pd.Timestamp("1970-01-01")
POINTS_NEEDED = {"trend": 2, "ray": 2, "hline": 1, "vline": 1, "fib": 2, "measure": 2}
SAVED_KINDS = ("trend", "ray", "hline", "vline", "fib")
TOOL_LABELS = {"trend": "Trend line", "ray": "Ray", "hline": "Horizontal line",
               "vline": "Vertical line", "fib": "Fibonacci retracement",
               "measure": "Measure"}
DRAW_COLOR = "#e8c46a"
FAR = 25 * 365 * 86400.0          # how far rays and levels reach beyond the data


def _date_text(x: float) -> str:
    return f"{EPOCH + pd.Timedelta(seconds=float(x)):%d %b %Y}"


class DrawingStore:
    """Drawings per chart key ("API4|Spot"), kept in one JSON file."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else None
        self._data: dict[str, list] = {}
        if self.path and self.path.exists():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._data = {}

    def get(self, key: str) -> list[dict]:
        return [dict(d) for d in self._data.get(key, [])]

    def put(self, key: str, drawings: list[dict]) -> None:
        if drawings:
            self._data[key] = drawings
        else:
            self._data.pop(key, None)
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".writing")
        temp.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
        os.replace(temp, self.path)


class _RemovableLine(pg.InfiniteLine):
    """A draggable level that a right-click removes."""

    sigRemoveRequested = QtCore.Signal(object)

    def mouseClickEvent(self, ev):
        if ev.button() == QtCore.Qt.MouseButton.RightButton:
            ev.accept()
            self.sigRemoveRequested.emit(self)
            return
        super().mouseClickEvent(ev)


class Drawing(QtCore.QObject):
    """One live drawing on a plot, backed by its saved dict."""

    changed = QtCore.Signal(object)
    remove_requested = QtCore.Signal(object)

    def __init__(self, spec: dict, plot, data_x_range: tuple[float, float]):
        super().__init__()
        self.spec = spec
        self.plot = plot
        self.x_range = data_x_range
        self.items: list = []

    @property
    def kind(self) -> str:
        return self.spec["kind"]

    def _add(self, item, ignore_bounds: bool = True):
        self.plot.addItem(item, ignoreBounds=ignore_bounds)
        self.items.append(item)
        return item

    def remove(self) -> None:
        for item in self.items:
            try:
                self.plot.removeItem(item)
            except Exception:
                pass
        self.items = []

    def _changed(self) -> None:
        self.changed.emit(self)


class _SegmentDrawing(Drawing):
    """Two draggable points joined by a segment (trend, ray, Fibonacci)."""

    def __init__(self, spec, plot, data_x_range):
        super().__init__(spec, plot, data_x_range)
        (x1, y1), (x2, y2) = spec["points"]
        pen = pg.mkPen(DRAW_COLOR, width=1.6)
        self.roi = pg.LineSegmentROI([(x1, y1), (x2, y2)], pen=pen, removable=True,
                                     hoverPen=pg.mkPen(ACCENT, width=2.2))
        self._add(self.roi, ignore_bounds=False)
        self.roi.sigRegionChanged.connect(lambda _r: self.refresh())
        self.roi.sigRegionChangeFinished.connect(lambda _r: self._store_points())
        self.roi.sigRemoveRequested.connect(lambda _r: self.remove_requested.emit(self))
        self.refresh()

    def points(self) -> list[tuple[float, float]]:
        out = []
        for handle in self.roi.getHandles():
            p = self.roi.mapToParent(handle.pos())
            out.append((float(p.x()), float(p.y())))
        return out

    def _store_points(self) -> None:
        self.spec["points"] = [list(p) for p in self.points()]
        self._changed()

    def refresh(self) -> None:
        """Redraw whatever hangs off the two points."""


class TrendDrawing(_SegmentDrawing):
    pass


class RayDrawing(_SegmentDrawing):
    """A segment continued beyond its second point, off the chart."""

    def refresh(self) -> None:
        if not hasattr(self, "extension"):
            self.extension = self._add(pg.PlotCurveItem(
                pen=pg.mkPen(DRAW_COLOR, width=1.2, style=QtCore.Qt.PenStyle.DashLine)))
        (x1, y1), (x2, y2) = self.points()
        dx = x2 - x1
        if abs(dx) < 1e-9:
            self.extension.setData([], [])
            return
        x_far = (self.x_range[1] + FAR) if dx > 0 else (self.x_range[0] - FAR)
        y_far = y1 + (x_far - x1) * (y2 - y1) / dx
        self.extension.setData([x2, x_far], [y2, y_far])


class FibDrawing(_SegmentDrawing):
    """Retracement levels of the move from the first point to the second."""

    def refresh(self) -> None:
        if not hasattr(self, "levels"):
            self.levels, self.labels = [], []
        for item in self.levels + self.labels:
            self.plot.removeItem(item)
            if item in self.items:
                self.items.remove(item)
        self.levels, self.labels = [], []
        (x1, y1), (x2, y2) = self.points()
        left, right = min(x1, x2), max(max(x1, x2), self.x_range[1])
        for ratio, price in fib_levels(y1, y2):
            key = ratio in (0.382, 0.5, 0.618)
            color = SECONDARY if key else MUTED
            line = self._add(pg.PlotCurveItem([left, right], [price, price],
                                              pen=pg.mkPen(color, width=1.1 if key else 0.9)))
            label = self._add(pg.TextItem(f"{ratio * 100:.1f}%  {price:,.2f}",
                                          color=color, anchor=(0, 1)))
            label.setPos(left, price)
            self.levels.append(line)
            self.labels.append(label)


class _LevelDrawing(Drawing):
    """A horizontal or vertical line through one point."""

    angle = 0

    def __init__(self, spec, plot, data_x_range):
        super().__init__(spec, plot, data_x_range)
        x, y = spec["points"][0]
        self.line = _RemovableLine(pos=y if self.angle == 0 else x, angle=self.angle,
                                   movable=True, pen=pg.mkPen(DRAW_COLOR, width=1.3),
                                   hoverPen=pg.mkPen(ACCENT, width=2),
                                   label=" ", labelOpts={"position": 0.96 if self.angle == 0 else 0.06,
                                                         "color": DRAW_COLOR,
                                                         "fill": (16, 19, 23, 200)})
        self._add(self.line, ignore_bounds=True)
        self.line.sigPositionChanged.connect(lambda _l: self._relabel())
        self.line.sigPositionChangeFinished.connect(lambda _l: self._store_points())
        self.line.sigRemoveRequested.connect(lambda _l: self.remove_requested.emit(self))
        self._relabel()

    def points(self):
        x, y = self.spec["points"][0]
        value = float(self.line.value())
        return [(x, value)] if self.angle == 0 else [(value, y)]

    def _relabel(self) -> None:
        value = float(self.line.value())
        self.line.label.setFormat(f"{value:,.2f}" if self.angle == 0 else _date_text(value))

    def _store_points(self) -> None:
        self.spec["points"] = [list(p) for p in self.points()]
        self._changed()


class HLineDrawing(_LevelDrawing):
    angle = 0


class VLineDrawing(_LevelDrawing):
    angle = 90


DRAWING_CLASSES = {"trend": TrendDrawing, "ray": RayDrawing, "fib": FibDrawing,
                   "hline": HLineDrawing, "vline": VLineDrawing}


def make_drawing(spec: dict, plot, data_x_range) -> Drawing:
    return DRAWING_CLASSES[spec["kind"]](spec, plot, data_x_range)


class MeasureOverlay:
    """The measure tool's box: change, % change and days between two points.

    Not saved - it stays until the next measure, Esc, or another tool.
    """

    def __init__(self, plot):
        self.plot = plot
        self.items: list = []

    def show(self, p1, p2) -> dict:
        from ..analytics.technicals import measure
        self.clear()
        (x1, y1), (x2, y2) = sorted([p1, p2])
        result = measure(x1, y1, x2, y2)
        color = "#3ddc84" if result["change"] >= 0 else "#ff5c5c"
        box = pg.PlotCurveItem([x1, x2, x2, x1, x1], [y1, y1, y2, y2, y1],
                               pen=pg.mkPen(color, width=1.2),
                               brush=pg.mkBrush(color + "22"), fillLevel=None)
        pct = f" ({result['change_pct']:+.2f}%)" if result["change_pct"] is not None else ""
        label = pg.TextItem(f"{result['change']:+,.2f}{pct}   {result['days']:,.0f} days",
                            color=TEXT, fill=pg.mkBrush(16, 19, 23, 220), anchor=(0, 1))
        label.setPos(x2, y2)
        for item in (box, label):
            self.plot.addItem(item, ignoreBounds=True)
            self.items.append(item)
        return result

    def clear(self) -> None:
        for item in self.items:
            try:
                self.plot.removeItem(item)
            except Exception:
                pass
        self.items = []

