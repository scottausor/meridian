"""pyqtgraph chart widgets.

The reason the desktop front-end exists: real antialiased vector lines
instead of braille approximations, with scroll-to-zoom, drag-to-pan and
a crosshair that reads out the nearest actual data point rather than the
pixel under the cursor.

Every chart is a `ChartPanel` - a title, a readout line and a plot -
so the crosshair behaviour is written once.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from ..analytics.seasonality import MONTH_ABBR
from .theme import (
    ACCENT,
    BACKGROUND,
    BAND,
    MUTED,
    NEGATIVE,
    POSITIVE,
    SECONDARY,
    TEXT,
)

pg.setConfigOptions(antialias=True, background=BACKGROUND, foreground=TEXT)

EPOCH = pd.Timestamp("1970-01-01")


def to_epoch(dates) -> np.ndarray:
    """Datetimes to unix seconds, which is what DateAxisItem expects."""
    stamps = pd.to_datetime(pd.Series(list(dates)))
    return (stamps - EPOCH).dt.total_seconds().to_numpy(dtype=float)


def _pen(color: str, width: float = 2.0, dash: bool = False):
    pen = pg.mkPen(color=color, width=width)
    if dash:
        pen.setStyle(QtCore.Qt.PenStyle.DashLine)
    return pen


# Reference marks a source publishes for a series - a river gauge's
# record low, equivalent low water, mean, high-water marks - by their code.
MARK_COLORS = {"NNW": NEGATIVE, "GlW": "#ff8a65", "MW": MUTED,
               "M_I": SECONDARY, "M_II": "#b388ff"}


def draw_marks(plot, marks, labels_right: bool = False) -> None:
    """Labelled horizontal lines for (label, value, code) marks.

    Outside the auto-range, so a high-water mark at 640 cm does not squash
    a summer at 50 cm; they show when the view reaches them. Labels sit at
    the left, or the right where a legend has the top-left corner.
    """
    position, anchor = (0.985, (1, 1)) if labels_right else (0.015, (0, 1))
    for label, value, code in marks or []:
        color = MARK_COLORS.get(code, MUTED)
        pen = pg.mkPen(color, width=1)
        pen.setStyle(QtCore.Qt.PenStyle.DotLine)
        line = pg.InfiniteLine(pos=float(value), angle=0, pen=pen, label=label,
                               labelOpts={"position": position, "color": color,
                                          "anchors": [anchor, anchor], "movable": False})
        line.setZValue(-5)
        plot.addItem(line, ignoreBounds=True)


class ChartPanel(QtWidgets.QWidget):
    """A plot with a title, a crosshair and a value readout.

    Subclasses supply `format_readout` to say how a point should be
    described - "M14  118.35" for a curve, "2026-08-24  110.50" for a
    time series.
    """

    def __init__(self, title: str = "", y_label: str = "", x_label: str = "",
                 date_axis: bool = False, parent=None):
        super().__init__(parent)
        self._x = np.array([])
        self._y = np.array([])
        self._series_label = ""

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QtWidgets.QHBoxLayout()
        header.setContentsMargins(4, 2, 4, 2)
        self.title_label = QtWidgets.QLabel(title)
        self.title_label.setObjectName("screenTitle")
        self.readout_label = QtWidgets.QLabel("")
        self.readout_label.setObjectName("readout")
        self.readout_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight
                                        | QtCore.Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.title_label)
        header.addStretch()
        header.addWidget(self.readout_label)
        layout.addLayout(header)

        axis_items = {"bottom": pg.DateAxisItem(orientation="bottom")} if date_axis else {}
        self.plot = pg.PlotWidget(axisItems=axis_items)
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.plot.setLabel("left", y_label)
        if x_label:
            self.plot.setLabel("bottom", x_label)
        # pyqtgraph rescales small or large axes by an SI factor - a +0.28
        # move drawn as "250 (x0.001)". Prices are read as they are quoted.
        for side in ("left", "bottom"):
            self.plot.getAxis(side).enableAutoSIPrefix(False)
        self.plot.getPlotItem().getViewBox().setMouseMode(pg.ViewBox.RectMode)
        layout.addWidget(self.plot, 1)

        crosshair_pen = pg.mkPen(color=MUTED, width=1,
                                 style=QtCore.Qt.PenStyle.DashLine)
        self.vline = pg.InfiniteLine(angle=90, movable=False, pen=crosshair_pen)
        self.hline = pg.InfiniteLine(angle=0, movable=False, pen=crosshair_pen)
        for line in (self.vline, self.hline):
            line.setZValue(100)
            self.plot.addItem(line, ignoreBounds=True)
        self.plot.scene().sigMouseMoved.connect(self._on_mouse_moved)

    # -- crosshair --------------------------------------------------------
    def set_hover_series(self, x, y, label: str = "") -> None:
        """The series the crosshair snaps to."""
        self._x = np.asarray(x, dtype=float)
        self._y = np.asarray(y, dtype=float)
        self._series_label = label

    def format_readout(self, x: float, y: float) -> str:
        return f"{x:,.2f}   {y:,.2f}"

    def _on_mouse_moved(self, position) -> None:
        if self._x.size == 0:
            return
        view = self.plot.getPlotItem().getViewBox()
        if not self.plot.sceneBoundingRect().contains(position):
            return
        point = view.mapSceneToView(position)
        # Snap to the nearest real observation rather than reporting the
        # interpolated position of the cursor.
        index = int(np.argmin(np.abs(self._x - point.x())))
        x, y = float(self._x[index]), float(self._y[index])
        self.vline.setPos(x)
        self.hline.setPos(y)
        prefix = f"{self._series_label}   " if self._series_label else ""
        self.readout_label.setText(prefix + self.format_readout(x, y))

    def clear(self) -> None:
        self.plot.clear()
        for line in (self.vline, self.hline):
            self.plot.addItem(line, ignoreBounds=True)
        self._x = np.array([])
        self._y = np.array([])

    def set_title(self, title: str) -> None:
        self.title_label.setText(title)

    def show_message(self, message: str) -> None:
        self.clear()
        text = pg.TextItem(message, color=MUTED, anchor=(0.5, 0.5))
        self.plot.addItem(text)
        text.setPos(0.5, 0.5)
        self.plot.setXRange(0, 1)
        self.plot.setYRange(0, 1)
        self.readout_label.setText("")


class CurveChart(ChartPanel):
    """Forward curve by tenor, with an optional fitted overlay."""

    def __init__(self, parent=None):
        super().__init__(y_label="USD/t", x_label="months forward", parent=parent)

    def format_readout(self, x: float, y: float) -> str:
        tenor = "Spot" if round(x) == 0 else f"M{round(x)}"
        return f"{tenor}   {y:,.2f}"

    def render(self, curve: pd.DataFrame, instrument: str = "",
               fitted: pd.DataFrame | None = None, fit_label: str = "") -> None:
        data = curve.dropna(subset=["last"]).sort_values("maturity_rank")
        if data.empty:
            self.set_title(f"{instrument} forward curve")
            self.show_message("no curve data for this date")
            return

        self.clear()
        self.plot.addLegend(offset=(12, 10), labelTextColor=TEXT)

        ranks = data["maturity_rank"].to_numpy(dtype=float)
        prices = data["last"].to_numpy(dtype=float)

        # Spot is a different instrument from the strip; show it as a
        # marker rather than joining it to M1 with a line that implies a
        # roll which is not there.
        strip_mask = ranks >= 1
        if strip_mask.any():
            self.plot.plot(ranks[strip_mask], prices[strip_mask],
                           pen=_pen(ACCENT, 2), name="strip",
                           symbol="o", symbolSize=4,
                           symbolBrush=ACCENT, symbolPen=None)
        if (~strip_mask).any():
            self.plot.plot(ranks[~strip_mask], prices[~strip_mask],
                           pen=None, name="spot (front contract)",
                           symbol="d", symbolSize=11,
                           symbolBrush=POSITIVE, symbolPen=None)

        if fitted is not None and not fitted.empty:
            self.plot.plot(fitted["maturity_rank"].to_numpy(dtype=float),
                           fitted["fitted"].to_numpy(dtype=float),
                           pen=_pen(SECONDARY, 1.5, dash=True), name=fit_label)

        date = pd.Timestamp(data["date"].iloc[0]) if "date" in data else None
        stamp = f"   {date:%Y-%m-%d}" if date is not None else ""
        self.set_title(f"{instrument} forward curve{stamp}")
        self.set_hover_series(ranks, prices)
        self.plot.enableAutoRange()


class CurveShiftChart(ChartPanel):
    """Curve change against 1D / 1W / 1M ago."""

    def __init__(self, parent=None):
        super().__init__(y_label="change", x_label="months forward", parent=parent)

    def format_readout(self, x: float, y: float) -> str:
        tenor = "Spot" if round(x) == 0 else f"M{round(x)}"
        return f"{tenor}   {y:+,.2f}"

    def render(self, shift: pd.DataFrame, instrument: str = "") -> None:
        self.set_title(f"{instrument} curve shift")
        if shift.empty:
            self.show_message("no comparable prior curves in the archive")
            return

        self.clear()
        self.plot.addLegend(offset=(12, 10), labelTextColor=TEXT)
        ranks = shift["maturity_rank"].to_numpy(dtype=float)

        zero = pg.InfiniteLine(pos=0, angle=0,
                               pen=pg.mkPen(color=MUTED, width=1))
        self.plot.addItem(zero, ignoreBounds=True)

        plotted = False
        for column, color in (("1D", ACCENT), ("1W", SECONDARY), ("1M", POSITIVE)):
            if column in shift.columns and shift[column].notna().any():
                values = shift[column].to_numpy(dtype=float)
                self.plot.plot(ranks, values, pen=_pen(color, 1.8), name=column)
                if not plotted:
                    self.set_hover_series(ranks, values, column)
                plotted = True

        if not plotted:
            self.show_message("no comparable prior curves in the archive")
            return
        self.plot.enableAutoRange()


class TimeSeriesChart(ChartPanel):
    """Dated line chart with a real date axis."""

    def __init__(self, y_label: str = "USD/t", parent=None):
        super().__init__(y_label=y_label, date_axis=True, parent=parent)

    def format_readout(self, x: float, y: float) -> str:
        stamp = EPOCH + pd.Timedelta(seconds=x)
        return f"{stamp:%Y-%m-%d}   {y:,.2f}"

    def render(self, dates, values, title: str = "", color: str = ACCENT,
               zero_line: bool = False, reference: dict | None = None) -> None:
        self.set_title(title)
        series = pd.Series(list(values), dtype="float64")
        if series.dropna().empty:
            self.show_message("no data in range")
            return

        self.clear()
        x = to_epoch(dates)
        y = series.to_numpy(dtype=float)
        self.plot.plot(x, y, pen=_pen(color, 1.6))

        if zero_line:
            self.plot.addItem(pg.InfiniteLine(pos=0, angle=0,
                                              pen=pg.mkPen(color=MUTED, width=1)),
                              ignoreBounds=True)
        # Mean and 5th/95th percentile rails put the current level in
        # context without needing a second chart.
        for key, color_, dash in (("mean", SECONDARY, True),
                                  ("p05", MUTED, True), ("p95", MUTED, True)):
            if reference and key in reference and pd.notna(reference[key]):
                self.plot.addItem(
                    pg.InfiniteLine(pos=float(reference[key]), angle=0,
                                    pen=pg.mkPen(color=color_, width=1,
                                                 style=QtCore.Qt.PenStyle.DashLine)),
                    ignoreBounds=True)

        self.set_hover_series(x, y)
        self.plot.enableAutoRange()
        # A series only days old - a spread against an eSignal instrument,
        # whose history starts 2026-09-29 - collapses the auto range to
        # seconds and ticks the date axis in seconds. Pad it to a month.
        if np.ptp(x) < 7 * 86400:
            middle = float(np.mean(x))
            self.plot.setXRange(middle - 15 * 86400, middle + 15 * 86400, padding=0)


class SeasonalChart(ChartPanel):
    """Seasonal quartile band with the current year overlaid.

    pyqtgraph can shade between two curves, so the interquartile range is
    a filled band here rather than the two bare lines the terminal build
    had to settle for.
    """

    def __init__(self, parent=None):
        super().__init__(y_label="USD/t", parent=parent)
        self.plot.getAxis("bottom").setTicks(
            [[(i, MONTH_ABBR[i]) for i in range(12)]])

    def format_readout(self, x: float, y: float) -> str:
        index = min(max(int(round(x)), 0), 11)
        return f"{MONTH_ABBR[index]}   {y:,.2f}"

    def render(self, envelope: pd.DataFrame, title: str = "",
               current: pd.Series | None = None) -> None:
        self.set_title(title)
        if envelope.empty:
            self.show_message("not enough history for a seasonal envelope")
            return

        self.clear()
        self.plot.addLegend(offset=(12, 10), labelTextColor=TEXT)
        x = np.arange(len(envelope), dtype=float)

        upper = self.plot.plot(x, envelope["p75"].to_numpy(dtype=float),
                               pen=_pen(SECONDARY, 1.2), name="p75")
        lower = self.plot.plot(x, envelope["p25"].to_numpy(dtype=float),
                               pen=_pen(SECONDARY, 1.2), name="p25")
        band = pg.FillBetweenItem(upper, lower, brush=pg.mkBrush(BAND + "80"))
        band.setZValue(-10)
        self.plot.addItem(band)

        median = envelope["median"].to_numpy(dtype=float)
        self.plot.plot(x, median, pen=_pen(ACCENT, 2.2), name="median")

        hover_x, hover_y = x, median
        if current is not None and not current.empty:
            aligned = current.reindex(envelope.index)
            if aligned.notna().any():
                values = aligned.to_numpy(dtype=float)
                self.plot.plot(x, values, pen=_pen(POSITIVE, 2.2),
                               name="current year", symbol="o", symbolSize=5,
                               symbolBrush=POSITIVE, symbolPen=None)
                hover_y = values

        self.set_hover_series(hover_x, hover_y)
        self.plot.enableAutoRange()


class YearOverlayChart(ChartPanel):
    """The traditional seasonal: this year against the years before it.

    Day of the year along the bottom (1 Jan to 31 Dec, every year laid on
    the same calendar), the current year to date on top, the two before
    it, and the range and average of the five before that as a band.
    """

    YEAR_COLORS = (SECONDARY, "#b388ff", "#ff8a65", "#a5d6a7")
    MONTH_STARTS = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)

    def __init__(self, parent=None):
        super().__init__(y_label="USD/t", parent=parent)
        self.plot.getAxis("bottom").setTicks(
            [[(d, MONTH_ABBR[i]) for i, d in enumerate(self.MONTH_STARTS)]])
        self._frame = pd.DataFrame()

    def format_readout(self, x: float, y: float) -> str:
        if self._frame.empty:
            return ""
        row = self._frame.iloc[min(max(int(round(x)), 0), len(self._frame) - 1)]
        attrs = self._frame.attrs
        parts = [row["label"]]
        years = [("current", attrs.get("current_year"))] + [
            (f"y{k}", year) for k, year in enumerate(attrs.get("compare_years", []), start=1)]
        for column, year in years:
            if column in row and pd.notna(row[column]):
                parts.append(f"{year} {row[column]:,.2f}")
        if pd.notna(row.get("env_min")):
            parts.append(f"range {row['env_min']:,.2f}-{row['env_max']:,.2f}  "
                         f"avg {row['env_avg']:,.2f}")
        return "   ".join(parts)

    def render(self, frame: pd.DataFrame, title: str = "", marks=None) -> None:
        self.set_title(title)
        self._frame = frame
        if frame.empty or frame["current"].notna().sum() == 0:
            self.show_message("not enough history for a year-on-year overlay")
            return
        self.clear()
        self.plot.addLegend(offset=(12, 10), labelTextColor=TEXT)
        draw_marks(self.plot, marks, labels_right=True)
        x = frame["day"].to_numpy(dtype=float)
        attrs = frame.attrs
        envelope = attrs.get("envelope_years", [])

        if frame["env_min"].notna().any():
            span = (f"{envelope[0]}-{envelope[-1]}" if len(envelope) > 1
                    else str(envelope[0]) if envelope else "")
            upper = self.plot.plot(x, frame["env_max"].to_numpy(dtype=float),
                                   pen=_pen(BAND, 0.8), name=f"{span} range")
            lower = self.plot.plot(x, frame["env_min"].to_numpy(dtype=float),
                                   pen=_pen(BAND, 0.8))
            band = pg.FillBetweenItem(upper, lower, brush=pg.mkBrush(BAND + "90"))
            band.setZValue(-10)
            self.plot.addItem(band)
            self.plot.plot(x, frame["env_avg"].to_numpy(dtype=float),
                           pen=_pen(MUTED, 1.3, dash=True), name=f"{span} average")

        compare = attrs.get("compare_years", [])
        for k in range(len(compare), 0, -1):
            column = f"y{k}"
            if column in frame and frame[column].notna().any():
                self.plot.plot(x, frame[column].to_numpy(dtype=float),
                               pen=_pen(self.YEAR_COLORS[(k - 1) % len(self.YEAR_COLORS)],
                                        1.5 if k == 1 else 1.2),
                               name=str(compare[k - 1]))

        current = frame["current"].to_numpy(dtype=float)
        self.plot.plot(x, current, pen=_pen(ACCENT, 2.6),
                       name=f"{attrs.get('current_year')} YTD")
        last = int(np.nanargmax(np.where(np.isfinite(current), x, -1)))
        self.plot.plot([x[last]], [current[last]], pen=None, symbol="o", symbolSize=7,
                       symbolBrush=ACCENT, symbolPen=None)

        # The crosshair follows this year while it lasts, then last year.
        hover = np.where(np.isfinite(current), current,
                         frame["y1"].to_numpy(dtype=float) if "y1" in frame else current)
        self.set_hover_series(x, hover)
        self.plot.enableAutoRange()
        self.plot.setXRange(0, 364, padding=0.01)


class DetrendedChart(ChartPanel):
    """Detrended seasonal index as bars around 100."""

    def __init__(self, parent=None):
        super().__init__(y_label="index (100 = annual mean)", parent=parent)
        self.plot.getAxis("bottom").setTicks(
            [[(i, MONTH_ABBR[i]) for i in range(12)]])

    def format_readout(self, x: float, y: float) -> str:
        index = min(max(int(round(x)), 0), 11)
        return f"{MONTH_ABBR[index]}   {y:,.1f}"

    def render(self, frame: pd.DataFrame, title: str = "") -> None:
        self.set_title(title)
        if frame.empty:
            self.show_message("not enough history for a detrended index")
            return

        self.clear()
        x = np.arange(len(frame), dtype=float)
        values = frame["index"].to_numpy(dtype=float)
        bars = pg.BarGraphItem(x=x, height=values - 100.0, width=0.6, y0=100.0,
                               brush=pg.mkBrush(ACCENT + "cc"), pen=None)
        self.plot.addItem(bars)
        self.plot.addItem(pg.InfiniteLine(pos=100, angle=0,
                                          pen=pg.mkPen(color=MUTED, width=1)),
                          ignoreBounds=True)
        self.set_hover_series(x, values)
        self.plot.enableAutoRange()
