"""Chart widgets for the equities screens.

Built on the same `ChartPanel` the commodity charts use, so the
crosshair, the readout line and the scroll/drag behaviour are identical
across the two sections - nothing to relearn moving from a coal curve to
an equity chart. `charts.py` itself is imported, not modified.

The sparkline is deliberately not pyqtgraph. A dashboard draws 38 of
them at once and a `PlotWidget` each - with its own view box, axes and
scene - costs far more than a `QWidget` that paints one polyline.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ..equities.analytics import moving_average
from ..equities.universe import price_decimals
from .charts import EPOCH, ChartPanel, _pen, to_epoch
from .theme import ACCENT, BORDER, NEGATIVE, POSITIVE, SECONDARY, TEXT


class PriceChart(ChartPanel):
    """Closing price with optional 50 and 200-day moving averages."""

    def __init__(self, parent=None):
        super().__init__(y_label="price", date_axis=True, parent=parent)
        self._decimals = 2

    def format_readout(self, x: float, y: float) -> str:
        stamp = EPOCH + pd.Timedelta(seconds=x)
        return f"{stamp:%Y-%m-%d}   {y:,.{self._decimals}f}"

    def render(self, bars: pd.DataFrame, equity, title: str = "",
               show_averages: bool = True) -> None:
        self.set_title(title or f"{equity.symbol}  {equity.name}")
        if bars is None or bars.empty or bars["close"].dropna().empty:
            self.show_message("no price history cached - press Refresh")
            return

        data = bars.dropna(subset=["close"]).sort_values("date")
        self._decimals = price_decimals(data["close"].iloc[-1], equity.kind)
        self.clear()

        x = to_epoch(data["date"])
        y = data["close"].to_numpy(dtype=float)

        # A rising window gets the positive colour, a falling one the
        # negative - the same read the tiles give at a glance.
        rising = y[-1] >= y[0]
        self.plot.plot(x, y, pen=_pen(POSITIVE if rising else NEGATIVE, 1.7))

        if show_averages:
            legend_added = False
            for window, colour in ((50, ACCENT), (200, SECONDARY)):
                if len(data) < window:
                    continue
                average = moving_average(data, window)
                values = average.to_numpy(dtype=float)
                valid = ~np.isnan(values)
                if valid.sum() < 2:
                    continue
                if not legend_added:
                    self.plot.addLegend(offset=(12, 10), labelTextColor=TEXT)
                    legend_added = True
                self.plot.plot(x[valid], values[valid],
                               pen=_pen(colour, 1.1, dash=True),
                               name=f"MA{window}")

        self.set_hover_series(x, y)
        self.plot.setLabel("left", equity.unit or "price")
        self.plot.enableAutoRange()


class VolumeChart(ChartPanel):
    """Traded volume as daily bars under the price chart."""

    def __init__(self, parent=None):
        super().__init__(y_label="volume", date_axis=True, parent=parent)

    def format_readout(self, x: float, y: float) -> str:
        stamp = EPOCH + pd.Timedelta(seconds=x)
        return f"{stamp:%Y-%m-%d}   {y:,.0f}"

    def render(self, bars: pd.DataFrame) -> None:
        self.set_title("Volume")
        if bars is None or bars.empty or "volume" not in bars:
            self.show_message("")
            return
        data = bars.dropna(subset=["volume"])
        data = data[data["volume"] > 0]
        if data.empty:
            # Indices and FX pairs report no volume at all, which is not
            # a failure worth an error message.
            self.show_message("no volume reported for this instrument")
            return

        self.clear()
        x = to_epoch(data["date"])
        y = data["volume"].to_numpy(dtype=float)

        # Bar width is in axis units, and this axis is unix seconds.
        span = float(np.median(np.diff(x))) if x.size > 1 else 86400.0
        bars_item = pg.BarGraphItem(x=x, height=y, width=span * 0.7, y0=0,
                                    brush=pg.mkBrush(SECONDARY + "70"),
                                    pen=None)
        self.plot.addItem(bars_item)
        self.set_hover_series(x, y)
        self.plot.enableAutoRange()


class Sparkline(QtWidgets.QWidget):
    """A single hand-painted trend line for a dashboard tile."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._points: list[float] = []
        self._rising = True
        self.setMinimumHeight(26)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                           QtWidgets.QSizePolicy.Policy.Fixed)

    def set_points(self, points: list[float]) -> None:
        self._points = [p for p in (points or []) if p == p]
        if len(self._points) > 1:
            self._rising = self._points[-1] >= self._points[0]
        self.update()

    def paintEvent(self, event) -> None:
        if len(self._points) < 2:
            return
        values = np.asarray(self._points, dtype=float)
        low, high = float(values.min()), float(values.max())
        span = high - low
        if span <= 0:
            span = 1.0

        rect = self.rect().adjusted(1, 2, -1, -2)
        width, height = rect.width(), rect.height()
        if width <= 2 or height <= 2:
            return

        xs = np.linspace(rect.left(), rect.right(), values.size)
        ys = rect.bottom() - (values - low) / span * height

        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        colour = QtGui.QColor(POSITIVE if self._rising else NEGATIVE)

        path = QtGui.QPainterPath()
        path.moveTo(float(xs[0]), float(ys[0]))
        for x, y in zip(xs[1:], ys[1:]):
            path.lineTo(float(x), float(y))

        # A faint wash under the line reads as direction even at 26px
        # tall, where the line alone is easy to miss.
        fill = QtGui.QPainterPath(path)
        fill.lineTo(float(xs[-1]), float(rect.bottom()))
        fill.lineTo(float(xs[0]), float(rect.bottom()))
        fill.closeSubpath()
        wash = QtGui.QColor(colour)
        wash.setAlpha(38)
        painter.fillPath(fill, QtGui.QBrush(wash))

        painter.setPen(QtGui.QPen(colour, 1.4))
        painter.drawPath(path)
        painter.end()


class MiniRangeBar(QtWidgets.QWidget):
    """Where the last price sits inside the 52-week range."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._position: float | None = None
        self.setFixedHeight(6)

    def set_position(self, percent) -> None:
        try:
            value = float(percent)
        except (TypeError, ValueError):
            self._position = None
        else:
            self._position = None if value != value else max(0.0, min(100.0, value))
        self.update()

    def paintEvent(self, event) -> None:
        painter = QtGui.QPainter(self)
        rect = self.rect().adjusted(0, 1, -1, -1)
        painter.setPen(QtGui.QPen(QtGui.QColor(BORDER)))
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        if self._position is not None:
            marker = int(rect.left() + rect.width() * self._position / 100.0)
            painter.setPen(QtGui.QPen(QtGui.QColor(ACCENT), 2))
            painter.drawLine(marker, rect.top(), marker, rect.bottom())
        painter.end()
