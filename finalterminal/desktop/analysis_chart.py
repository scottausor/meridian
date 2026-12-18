"""HIST's chart: line or candles, indicators, and drawing tools.

The toolbar across the top, left to right:

  LINE / CANDLES      how the price is drawn
  D / W / M           candle interval - daily only where the source has a
                      session high and low (the Yahoo front months); the
                      one-settlement-a-day archive gets weekly and monthly
                      candles built from its daily prices (see
                      analytics/technicals.py)
  MA20 MA50 MA200     simple moving averages of the closes drawn
  BB                  Bollinger bands (20, 2 sigma)
  RSI                 RSI (14) in a pane under the chart
  STATS               mean and 5th/95th percentile rails, as before
  tools               cursor, trend line, ray, horizontal and vertical
                      line, Fibonacci retracement, measure; clear

A drawing tool takes one or two clicks on the chart and hands back to the
cursor. Esc cancels one half drawn. Settings stick between sessions.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ..analytics import technicals as tx
from .charts import EPOCH, ChartPanel, _pen, draw_marks, to_epoch
from .drawings import (
    POINTS_NEEDED,
    SAVED_KINDS,
    TOOL_LABELS,
    DrawingStore,
    MeasureOverlay,
    make_drawing,
)
from .theme import ACCENT, BORDER, MUTED, NEGATIVE, PANEL, POSITIVE, RAISED, SECONDARY

DAY = 86400.0
CANDLE_SECONDS = {"D": DAY, "W": 7 * DAY, "M": 30.4 * DAY}
MA_COLORS = {20: "#4dd0e1", 50: "#b388ff", 200: "#ff8a65"}
TOOLS = ("trend", "ray", "hline", "vline", "fib", "measure")
TOOL_TEXT = {"trend": "TREND", "ray": "RAY", "hline": "H-LINE", "vline": "V-LINE",
             "fib": "FIB", "measure": "MEASURE"}

TOOLBAR_STYLE = f"""
QPushButton#chartTool {{
    background-color: {PANEL}; color: {MUTED}; border: 1px solid {BORDER};
    padding: 3px 7px; font-size: 11px;
}}
QPushButton#chartTool:hover {{ border: 1px solid {ACCENT}; color: {ACCENT}; }}
QPushButton#chartTool:checked {{ border: 1px solid {ACCENT}; color: {ACCENT};
    background-color: {RAISED}; }}
QPushButton#chartTool:disabled {{ color: #4a4f57; border: 1px solid #1c2026; }}
QLabel#toolGroup {{ color: #5c616a; font-size: 10px; padding: 0 2px 0 8px; }}
"""


class CandlestickItem(pg.GraphicsObject):
    """Candles drawn once into a QPicture: wick high-low, body open-close."""

    def __init__(self, x, open_, high, low, close, width):
        super().__init__()
        self.picture = QtGui.QPicture()
        painter = QtGui.QPainter(self.picture)
        up_pen, down_pen = pg.mkPen(POSITIVE), pg.mkPen(NEGATIVE)
        up_brush, down_brush = pg.mkBrush(POSITIVE + "cc"), pg.mkBrush(NEGATIVE + "cc")
        half = width / 2.0
        for xi, o, h, lo, c in zip(x, open_, high, low, close):
            up = c >= o
            painter.setPen(up_pen if up else down_pen)
            painter.drawLine(QtCore.QPointF(xi, lo), QtCore.QPointF(xi, h))
            painter.setBrush(up_brush if up else down_brush)
            body = max(abs(c - o), 1e-9)
            painter.drawRect(QtCore.QRectF(xi - half, min(o, c), width, body))
        painter.end()
        self._bounds = QtCore.QRectF(self.picture.boundingRect())
        if len(x):
            self._bounds = QtCore.QRectF(float(np.min(x)) - half, float(np.min(low)),
                                         float(np.max(x) - np.min(x)) + width,
                                         float(np.max(high) - np.min(low)) or 1.0)

        self._x = np.asarray(x, dtype=float)
        self._low = np.asarray(low, dtype=float)
        self._high = np.asarray(high, dtype=float)
        self._half = half

    def paint(self, painter, *args):
        painter.drawPicture(0, 0, self.picture)

    def boundingRect(self):
        return self._bounds

    def dataBounds(self, ax, frac=1.0, orthoRange=None):
        """What the view fits to: with the dates in view given, only the
        candles in them - so the price axis follows scrolling and zoom."""
        if self._x.size == 0:
            return (None, None)
        if ax == 0:
            return (float(self._x.min() - self._half), float(self._x.max() + self._half))
        mask = np.ones(self._x.size, dtype=bool)
        if orthoRange is not None:
            mask = (self._x >= orthoRange[0]) & (self._x <= orthoRange[1])
        if not mask.any():
            return (None, None)
        return (float(self._low[mask].min()), float(self._high[mask].max()))


class AnalysisChart(ChartPanel):
    status = QtCore.Signal(str)

    def __init__(self, y_label: str = "USD/t", settings=None,
                 drawing_store: DrawingStore | None = None, parent=None):
        super().__init__(y_label=y_label, date_axis=True, parent=parent)
        self.settings = settings
        self.drawing_store = drawing_store or DrawingStore(None)
        self.setStyleSheet(TOOLBAR_STYLE)

        self.mode = self._setting("hist/mode", "line")
        self.interval = self._setting("hist/interval", "W")
        saved = self._setting("hist/overlays", "stats")
        self.overlays = set(filter(None, saved.split(",")))

        self.key = ""
        self.dates = pd.Series(dtype="datetime64[ns]")
        self.values = np.array([])
        self.bars: pd.DataFrame | None = None
        self.reference: dict = {}
        self.view_from: pd.Timestamp | None = None
        self.view_to: pd.Timestamp | None = None
        self.title = ""
        self.tool: str | None = None
        self.pending: list[tuple[float, float]] = []
        self.drawings: list = []
        self.specs: list[dict] = []
        self._candles = pd.DataFrame()
        self._x_range = (0.0, 1.0)

        self._build_toolbar()
        self._build_rsi_pane()
        self.preview = pg.PlotCurveItem(pen=pg.mkPen(ACCENT, width=1.2,
                                                     style=QtCore.Qt.PenStyle.DashLine))
        self.measure = MeasureOverlay(self.plot)
        self.plot.scene().sigMouseClicked.connect(self._on_click)
        self.plot.scene().sigMouseMoved.connect(self._on_move_preview)

    # --- settings ------------------------------------------------------------
    def _setting(self, name: str, default: str) -> str:
        if self.settings is None:
            return default
        value = self.settings.value(name, default)
        return str(value) if value is not None else default

    def _save_settings(self) -> None:
        if self.settings is None:
            return
        self.settings.setValue("hist/mode", self.mode)
        self.settings.setValue("hist/interval", self.interval)
        self.settings.setValue("hist/overlays", ",".join(sorted(self.overlays)))

    # --- construction ----------------------------------------------------------
    def _button(self, text: str, tip: str = "", checkable: bool = True) -> QtWidgets.QPushButton:
        button = QtWidgets.QPushButton(text)
        button.setObjectName("chartTool")
        button.setCheckable(checkable)
        button.setToolTip(tip)
        button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        return button

    def _group_label(self, text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text)
        label.setObjectName("toolGroup")
        return label

    def _build_toolbar(self) -> None:
        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(4, 2, 4, 4)
        bar.setSpacing(2)

        self.mode_group = QtWidgets.QButtonGroup(self)
        self.mode_buttons = {}
        for mode, text in (("line", "LINE"), ("candles", "CANDLES")):
            button = self._button(text, f"Draw the price as a {mode}")
            button.clicked.connect(lambda _c=False, m=mode: self.set_mode(m))
            self.mode_group.addButton(button)
            self.mode_buttons[mode] = button
            bar.addWidget(button)

        self.interval_group = QtWidgets.QButtonGroup(self)
        self.interval_buttons = {}
        for interval in ("D", "W", "M"):
            button = self._button(interval, {"D": "Daily candles", "W": "Weekly candles",
                                             "M": "Monthly candles"}[interval])
            button.clicked.connect(lambda _c=False, i=interval: self.set_interval(i))
            self.interval_group.addButton(button)
            self.interval_buttons[interval] = button
            bar.addWidget(button)

        bar.addWidget(self._group_label("STUDIES"))
        self.overlay_buttons = {}
        for name, text, tip in (("ma20", "MA20", "20-period simple moving average"),
                                ("ma50", "MA50", "50-period simple moving average"),
                                ("ma200", "MA200", "200-period simple moving average"),
                                ("bb", "BB", "Bollinger bands: 20 periods, 2 standard deviations"),
                                ("rsi", "RSI", "Relative strength index (14) under the chart"),
                                ("stats", "STATS", "Mean and 5th / 95th percentile of the window")):
            button = self._button(text, tip)
            button.clicked.connect(lambda checked, n=name: self.toggle_overlay(n, checked))
            self.overlay_buttons[name] = button
            bar.addWidget(button)

        bar.addWidget(self._group_label("DRAW"))
        self.tool_group = QtWidgets.QButtonGroup(self)
        self.tool_buttons = {}
        cursor = self._button("CURSOR", "Pan and zoom (Esc)")
        cursor.clicked.connect(lambda: self.set_tool(None))
        self.tool_group.addButton(cursor)
        self.tool_buttons[None] = cursor
        bar.addWidget(cursor)
        for tool in TOOLS:
            clicks = POINTS_NEEDED[tool]
            tip = (f"{TOOL_LABELS[tool]}: click {'two points' if clicks == 2 else 'once'} "
                   f"on the chart. Drag to adjust, right-click to remove.")
            if tool == "measure":
                tip = "Measure: click two points - change, % and days between them"
            button = self._button(TOOL_TEXT[tool], tip)
            button.clicked.connect(lambda _c=False, t=tool: self.set_tool(t))
            self.tool_group.addButton(button)
            self.tool_buttons[tool] = button
            bar.addWidget(button)
        clear = self._button("CLEAR", "Remove every drawing on this chart", checkable=False)
        clear.clicked.connect(lambda: self.clear_drawings(confirm=True))
        self.clear_button = clear
        bar.addWidget(clear)
        bar.addStretch()

        layout = self.layout()
        layout.insertLayout(1, bar)
        self._sync_buttons()

    def _build_rsi_pane(self) -> None:
        self.rsi_plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem(orientation="bottom")})
        self.rsi_plot.setMaximumHeight(150)
        self.rsi_plot.setMinimumHeight(110)
        self.rsi_plot.showGrid(x=True, y=True, alpha=0.15)
        self.rsi_plot.setLabel("left", "RSI 14")
        self.rsi_plot.setYRange(0, 100, padding=0.02)
        self.rsi_plot.setMouseEnabled(x=True, y=False)
        self.rsi_plot.setXLink(self.plot)
        for side in ("left", "bottom"):
            self.rsi_plot.getAxis(side).enableAutoSIPrefix(False)
        self.layout().addWidget(self.rsi_plot)
        self.rsi_plot.setVisible(False)

    def _sync_buttons(self) -> None:
        self.mode_buttons[self.mode].setChecked(True)
        candles = self.mode == "candles"
        daily_ok = self.bars is not None and not self.bars.empty
        for interval, button in self.interval_buttons.items():
            button.setEnabled(candles and (interval != "D" or daily_ok))
        self.interval_buttons["D"].setToolTip(
            "Daily candles" if daily_ok else
            "Daily candles need each session's high and low, which this series "
            "does not have - it is one settlement a day. Weekly and monthly "
            "candles are built from those settlements.")
        if self.interval == "D" and not daily_ok:
            self.interval = "W"
        self.interval_buttons[self.interval].setChecked(True)
        for name, button in self.overlay_buttons.items():
            button.setChecked(name in self.overlays)
        self.tool_buttons[self.tool].setChecked(True)

    # --- controls ------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._save_settings()
        self.redraw()

    def set_interval(self, interval: str) -> None:
        self.interval = interval
        self._save_settings()
        self.redraw()

    def toggle_overlay(self, name: str, on: bool) -> None:
        (self.overlays.add if on else self.overlays.discard)(name)
        self._save_settings()
        self.redraw()

    def set_tool(self, tool: str | None) -> None:
        self.cancel_pending()
        self.tool = tool
        self.measure.clear()
        view = self.plot.getPlotItem().getViewBox()
        self.plot.setCursor(QtCore.Qt.CursorShape.CrossCursor if tool
                            else QtCore.Qt.CursorShape.ArrowCursor)
        view.setMouseEnabled(x=tool is None, y=tool is None)
        self._sync_buttons()
        if tool:
            self.status.emit(f"{TOOL_LABELS[tool]}: click "
                             f"{'the first point' if POINTS_NEEDED[tool] == 2 else 'on the chart'}"
                             f"   (Esc cancels)")

    def cancel_pending(self) -> bool:
        """Esc: drop a half-made drawing or the active tool. True if it did."""
        busy = bool(self.pending) or self.tool is not None or bool(self.measure.items)
        self.pending = []
        self.preview.setData([], [])
        if self.preview.scene() is not None:
            self.plot.removeItem(self.preview)
        if busy and self.tool is not None:
            self.tool = None
            self.plot.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
            self.plot.getPlotItem().getViewBox().setMouseEnabled(x=True, y=True)
            self._sync_buttons()
        elif self.measure.items:
            self.measure.clear()
        return busy

    # --- data ------------------------------------------------------------------------
    def render(self, key: str, dates, values, bars: pd.DataFrame | None = None,
               title: str = "", reference: dict | None = None, view_from=None,
               marks=None, view_to=None) -> None:
        """`dates`/`values` (and `bars`) are the whole history - studies need
        it, a 200-week average most of all - and `view_from` / `view_to` are
        where the view opens; scroll out for the rest."""
        if key != self.key:
            self.cancel_pending()
            self.specs = [s for s in self.drawing_store.get(key) if s.get("kind") in SAVED_KINDS]
        self.key = key
        self.dates = pd.to_datetime(pd.Series(list(dates)))
        self.values = np.asarray(list(values), dtype=float)
        self.bars = bars if bars is not None and not bars.empty else None
        self.title = title
        self.reference = reference or {}
        # Fixed levels the source publishes (a gauge's GlW, record low ...),
        # always drawn - unlike the STATS rails, which are the window's own.
        self.marks = list(marks or [])
        self.view_from = pd.Timestamp(view_from) if view_from is not None else None
        self.view_to = pd.Timestamp(view_to) if view_to is not None else None
        self._sync_buttons()
        self.redraw()

    def _candles_frame(self) -> pd.DataFrame:
        if self.bars is not None:
            return tx.resample_bars(self.bars, self.interval)
        interval = "W" if self.interval == "D" else self.interval
        return tx.to_ohlc(self.dates, self.values, interval)

    def redraw(self) -> None:
        self.set_title(self.title)
        if self.values.size == 0 or np.isnan(self.values).all():
            self.show_message("no data in range")
            self.rsi_plot.setVisible(False)
            return
        self.clear()
        self.measure.items = []
        x_line = to_epoch(self.dates)
        self._x_range = (float(np.nanmin(x_line)), float(np.nanmax(x_line)))

        if self.mode == "candles":
            candles = self._candles_frame()
            self._candles = candles
            if candles.empty:
                self.show_message("no candles in range")
                return
            starts, ends = to_epoch(candles["start"]), to_epoch(candles["end"])
            x = (starts + ends) / 2.0 if self.interval != "D" else starts
            width = CANDLE_SECONDS[self.interval] * 0.7
            self.plot.addItem(CandlestickItem(x, candles["open"].to_numpy(float),
                                              candles["high"].to_numpy(float),
                                              candles["low"].to_numpy(float),
                                              candles["close"].to_numpy(float), width))
            close = pd.Series(candles["close"].to_numpy(float), index=x)
            self._x_range = (float(x.min()), float(x.max()))
            hover_x, hover_y = x, candles["close"].to_numpy(float)
        else:
            self._candles = pd.DataFrame()
            self.plot.plot(x_line, self.values, pen=_pen(ACCENT, 1.6))
            close = pd.Series(self.values, index=x_line)
            hover_x, hover_y = x_line, self.values

        for window in (20, 50, 200):
            if f"ma{window}" in self.overlays and len(close) >= window:
                ma = tx.sma(close, window)
                self.plot.plot(ma.index.to_numpy(float), ma.to_numpy(float),
                               pen=_pen(MA_COLORS[window], 1.3))
        if "bb" in self.overlays and len(close) >= 20:
            bands = tx.bollinger(close)
            xs = bands.index.to_numpy(float)
            upper = self.plot.plot(xs, bands["upper"].to_numpy(float), pen=_pen(SECONDARY, 1.0, dash=True))
            lower = self.plot.plot(xs, bands["lower"].to_numpy(float), pen=_pen(SECONDARY, 1.0, dash=True))
            self.plot.plot(xs, bands["middle"].to_numpy(float), pen=_pen(SECONDARY, 0.9))
            fill = pg.FillBetweenItem(upper, lower, brush=pg.mkBrush(SECONDARY + "14"))
            fill.setZValue(-10)
            # The fill spans the whole history; the band lines already give
            # the view its bounds, per visible date range.
            self.plot.addItem(fill, ignoreBounds=True)
        if "stats" in self.overlays:
            for name, color in (("mean", SECONDARY), ("p05", MUTED), ("p95", MUTED)):
                value = self.reference.get(name)
                if value is not None and pd.notna(value):
                    self.plot.addItem(pg.InfiniteLine(
                        pos=float(value), angle=0,
                        pen=pg.mkPen(color, width=1, style=QtCore.Qt.PenStyle.DashLine)),
                        ignoreBounds=True)

        draw_marks(self.plot, getattr(self, "marks", []))
        self._draw_rsi(close)
        self._rebuild_drawings()
        self.set_hover_series(hover_x, hover_y)
        self.plot.enableAutoRange()
        view = self.plot.getPlotItem().getViewBox()
        if np.ptp(hover_x) < 7 * DAY:
            middle = float(np.mean(hover_x))
            self.plot.setXRange(middle - 15 * DAY, middle + 15 * DAY, padding=0)
        elif self.view_from is not None or self.view_to is not None:
            start = (float(to_epoch([self.view_from])[0]) if self.view_from is not None
                     else float(np.min(hover_x)))
            end = (float(to_epoch([self.view_to])[0]) if self.view_to is not None
                   else float(np.max(hover_x)))
            if self.mode == "candles":
                # A candle sits mid-period: keep the last one whole.
                end += CANDLE_SECONDS[self.interval] / 2.0
            pad = max(end - start, DAY) * 0.02
            self.plot.setXRange(start - pad, end + pad, padding=0)
        # Price axis fits whatever is in view, as you scroll or zoom.
        view.setAutoVisible(y=True)
        view.enableAutoRange(axis=pg.ViewBox.YAxis, enable=True)

    def _draw_rsi(self, close: pd.Series) -> None:
        show = "rsi" in self.overlays and len(close) > 15
        self.rsi_plot.setVisible(show)
        if not show:
            return
        self.rsi_plot.clear()
        values = tx.rsi(close)
        self.rsi_plot.plot(values.index.to_numpy(float), values.to_numpy(float),
                           pen=_pen("#b388ff", 1.3))
        for level, color in ((70, NEGATIVE), (30, POSITIVE), (50, MUTED)):
            self.rsi_plot.addItem(pg.InfiniteLine(
                pos=level, angle=0,
                pen=pg.mkPen(color, width=0.8, style=QtCore.Qt.PenStyle.DashLine)),
                ignoreBounds=True)
        self.rsi_plot.setYRange(0, 100, padding=0.02)

    # --- readout ---------------------------------------------------------------------
    def format_readout(self, x: float, y: float) -> str:
        stamp = EPOCH + pd.Timedelta(seconds=x)
        if self.mode == "candles" and not self._candles.empty:
            starts = to_epoch(self._candles["start"])
            ends = to_epoch(self._candles["end"])
            centres = (starts + ends) / 2.0 if self.interval != "D" else starts
            row = self._candles.iloc[int(np.argmin(np.abs(centres - x)))]
            period = (f"{row['start']:%Y-%m-%d}" if self.interval == "D" else
                      f"{row['start']:%d %b} - {row['end']:%d %b %Y}")
            change = row["close"] - row["open"]
            return (f"{period}   O {row['open']:,.2f}  H {row['high']:,.2f}  "
                    f"L {row['low']:,.2f}  C {row['close']:,.2f}  ({change:+,.2f})")
        return f"{stamp:%Y-%m-%d}   {y:,.2f}"

    # --- drawings ----------------------------------------------------------------------
    def _rebuild_drawings(self) -> None:
        self.drawings = []
        for spec in self.specs:
            drawing = make_drawing(spec, self.plot, self._x_range)
            drawing.changed.connect(lambda _d: self._save_drawings())
            drawing.remove_requested.connect(self._remove_drawing)
            self.drawings.append(drawing)

    def add_drawing(self, kind: str, points) -> None:
        """Place a drawing from data-space points - what the clicks do."""
        spec = {"kind": kind, "points": [[float(x), float(y)] for x, y in points]}
        self.specs.append(spec)
        drawing = make_drawing(spec, self.plot, self._x_range)
        drawing.changed.connect(lambda _d: self._save_drawings())
        drawing.remove_requested.connect(self._remove_drawing)
        self.drawings.append(drawing)
        self._save_drawings()

    def _remove_drawing(self, drawing) -> None:
        drawing.remove()
        if drawing in self.drawings:
            self.drawings.remove(drawing)
        if drawing.spec in self.specs:
            self.specs.remove(drawing.spec)
        self._save_drawings()

    def _save_drawings(self) -> None:
        if self.key:
            self.drawing_store.put(self.key, [dict(s) for s in self.specs])

    def clear_drawings(self, confirm: bool = False) -> None:
        if not self.specs:
            return
        if confirm:
            answer = QtWidgets.QMessageBox.question(
                self, "Clear drawings",
                f"Remove all {len(self.specs)} drawings on {self.key.replace('|', ' ')}?")
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        for drawing in list(self.drawings):
            drawing.remove()
        self.drawings, self.specs = [], []
        self._save_drawings()

    # --- mouse --------------------------------------------------------------------------
    def _view_point(self, scene_pos):
        view = self.plot.getPlotItem().getViewBox()
        if not view.sceneBoundingRect().contains(scene_pos):
            return None
        point = view.mapSceneToView(scene_pos)
        return float(point.x()), float(point.y())

    def _on_click(self, event) -> None:
        if self.tool is None or event.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        point = self._view_point(event.scenePos())
        if point is None:
            return
        event.accept()
        self.click(point)

    def click(self, point) -> None:
        """One click of the active tool at a data-space point."""
        if self.tool is None:
            return
        self.pending.append(point)
        needed = POINTS_NEEDED[self.tool]
        if len(self.pending) < needed:
            if self.preview.scene() is None:
                self.plot.addItem(self.preview, ignoreBounds=True)
            self.preview.setData([point[0]], [point[1]])
            self.status.emit(f"{TOOL_LABELS[self.tool]}: now the second point   (Esc cancels)")
            return
        tool, points = self.tool, list(self.pending)
        self.pending = []
        if self.preview.scene() is not None:
            self.plot.removeItem(self.preview)
        if tool == "measure":
            result = self.measure.show(*points)
            pct = f" ({result['change_pct']:+.2f}%)" if result["change_pct"] is not None else ""
            self.status.emit(f"Measure: {result['change']:+,.2f}{pct} over "
                             f"{result['days']:,.0f} days")
            self.tool = None
            self.plot.getPlotItem().getViewBox().setMouseEnabled(x=True, y=True)
            self.plot.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
            self._sync_buttons()
            return
        self.add_drawing(tool, points)
        self.set_tool(None)
        self.status.emit(f"{TOOL_LABELS[tool]} added - drag to adjust, right-click to remove")

    def _on_move_preview(self, scene_pos) -> None:
        if self.tool is None or len(self.pending) != 1:
            return
        point = self._view_point(scene_pos)
        if point is None:
            return
        (x1, y1) = self.pending[0]
        self.preview.setData([x1, point[0]], [y1, point[1]])
