"""DAY: every contract's move since the day's open.

Reads the 15-minute board polls from `quotes` and the captured opens from
`daily_opens` (see `commodex.data.boards`). Three views of the same day:

  * each contract's move since the open, as bars along the curve;
  * one contract's path through the day's polls, against its open - the
    front contract to start with, any other by selecting its row;
  * the table, with each contract's move and where its open came from.

An index with quarterly and yearly boards (API4, API2, NEWC, globalCOAL)
is one instrument here with a toggle: SUMMARY (prompt month to Cal +1,
data/strips.py) / MONTHLY / QUARTERLY / YEARLY. TTF, JKM, Henry Hub,
Brent, WTI and iron ore get SUMMARY / MONTHLY, their quarters and years
averaged from the months.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from ..core.symbols import INSTRUMENTS_BY_KEY, board_family, listed_key
from ..data.boards import OPEN_WINDOW_END, POLL_MINUTES, intraday, market_closed, now_utc
from ..data.strips import strip_family, strip_summary
from .charts import ChartPanel, _pen
from .models import Column, FrameModel, make_table
from .theme import MUTED, NEGATIVE, POSITIVE, SECONDARY
from .toggles import ToggleBar

EPOCH = pd.Timestamp("1970-01-01")


class MoveChart(ChartPanel):
    """Each contract's move since the open, as signed bars along the curve.

    Bars rather than the two curves: a 1.35 move on Brent's front is
    invisible drawn against a curve running from 105 down to 60, but it
    is the whole point of this screen.
    """

    def __init__(self, parent=None):
        super().__init__(y_label="move since open", x_label="contract", parent=parent)
        self._labels: list[str] = []
        self._pct: np.ndarray = np.array([])

    def format_readout(self, x: float, y: float) -> str:
        index = int(round(x))
        if not 0 <= index < len(self._labels):
            return ""
        pct = self._pct[index]
        return (f"{self._labels[index]}   {y:+,.3f}"
                + (f"  ({pct:+,.2f}%)" if np.isfinite(pct) else ""))

    def render(self, table: pd.DataFrame, title: str) -> None:
        self.set_title(title)
        if table.empty:
            self.show_message("no board polls today yet")
            return
        self.clear()
        x = table["position"].to_numpy(dtype=float)
        move = table["move"].to_numpy(dtype=float)
        self._labels = list(table["contract"].astype(str))
        self._pct = table["move_pct"].to_numpy(dtype=float)
        up, down = move >= 0, move < 0
        for mask, colour in ((up, POSITIVE), (down, NEGATIVE)):
            if mask.any():
                self.plot.addItem(pg.BarGraphItem(
                    x=x[mask], height=move[mask], width=0.7, y0=0,
                    brush=pg.mkBrush(colour + "cc"), pen=None))
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=0,
                                          pen=pg.mkPen(color=MUTED, width=1)),
                          ignoreBounds=True)
        step = max(1, len(x) // 10)
        self.plot.getAxis("bottom").setTicks(
            [[(float(i), self._labels[i]) for i in range(0, len(x), step)]])
        self.set_hover_series(x, move)
        self.plot.enableAutoRange()
        if len(x) < 5:
            # A Yahoo front month is one contract: left to autorange, its
            # bar would fill the chart edge to edge.
            centre = (len(x) - 1) / 2.0
            self.plot.setXRange(centre - 2.5, centre + 2.5, padding=0)


class IntradayPathChart(ChartPanel):
    """One contract through the day's polls, with its open as a rail."""

    def __init__(self, parent=None):
        super().__init__(y_label="price", date_axis=True, parent=parent)
        # Times arrive already in Zurich wall-clock, encoded as epoch
        # seconds. Left at its default, the date axis would shift them
        # again by the machine's own UTC offset and label a 16:40 poll
        # as 18:40.
        self.plot.getAxis("bottom").utcOffset = 0

    def format_readout(self, x: float, y: float) -> str:
        # Values are local wall-clock times encoded as epoch seconds.
        stamp = EPOCH + pd.Timedelta(seconds=x)
        return f"{stamp:%H:%M}   {y:,.3f}"

    def render(self, times, prices, open_price, title: str) -> None:
        self.set_title(title)
        prices = np.asarray(prices, dtype=float)
        if prices.size == 0:
            self.show_message("no polls for this contract today")
            return
        self.clear()
        x = np.array([(pd.Timestamp(t) - EPOCH).total_seconds() for t in times])
        rising = open_price is None or prices[-1] >= open_price
        self.plot.plot(x, prices, pen=_pen(POSITIVE if rising else NEGATIVE, 2),
                       symbol="o", symbolSize=5,
                       symbolBrush=POSITIVE if rising else NEGATIVE, symbolPen=None)
        if open_price is not None and np.isfinite(open_price):
            self.plot.addItem(pg.InfiniteLine(
                pos=float(open_price), angle=0,
                pen=pg.mkPen(color=SECONDARY, width=1,
                             style=QtCore.Qt.PenStyle.DashLine),
                label="open", labelOpts={"color": SECONDARY, "position": 0.05}),
                ignoreBounds=False)
        self.set_hover_series(x, prices)
        self.plot.enableAutoRange()
        # With a single poll the auto range collapses to a second and the
        # axis ticks in seconds. Pad by a poll interval either side so it
        # always reads in clock time.
        pad = POLL_MINUTES * 60.0
        self.plot.setXRange(float(x.min()) - pad, float(x.max()) + pad, padding=0)


# DAY's views of an index: the summary, or one of its boards.
VIEW_TOKENS = {"S": "S", "SUM": "S", "SUMMARY": "S", "STRIP": "S", "STRIPS": "S",
               "M": "M", "MONTH": "M", "MONTHS": "M", "MONTHLY": "M",
               "Q": "Q", "QTR": "Q", "QUARTER": "Q", "QUARTERS": "Q", "QUARTERLY": "Q",
               "Y": "Y", "CAL": "Y", "CALS": "Y", "YEAR": "Y", "YEARS": "Y", "YEARLY": "Y"}
VIEW_TEXT = {"S": "SUMMARY", "M": "MONTHLY", "Q": "QUARTERLY", "Y": "YEARLY"}
VIEW_TIPS = {"S": "Prompt month, months +1..+3, quarters +1..+3, prompt cal and cal +1",
             "M": "The monthly board", "Q": "The quarterly board", "Y": "The yearly board"}


def tenor_labels(table: pd.DataFrame, tenor: str) -> pd.DataFrame:
    """The boards label a quarter or a year by its first month ("Jan'27");
    say what it is - Q1-27, Cal-27."""
    if tenor not in ("Q", "Y") or table.empty:
        return table
    out = table.copy()
    months = pd.to_datetime(out["contract_month"])
    out["contract"] = [f"Q{(m.month - 1) // 3 + 1}-{m:%y}" if tenor == "Q" else f"Cal-{m:%y}"
                       for m in months]
    return out


class IntradayPanel(QtWidgets.QWidget):
    # Speaks on the command line when the toggle changes the view.
    status = QtCore.Signal(str)

    COLUMNS = [
        Column("contract", "Contract", "text"),
        Column("open", "Open", "num", "{:,.3f}"),
        Column("last", "Last", "num", "{:,.3f}"),
        Column("move", "Move", "signed", "{:+,.3f}"),
        Column("move_pct", "Move %", "signed", "{:+,.2f}%"),
        Column("high", "High", "num", "{:,.3f}"),
        Column("low", "Low", "num", "{:,.3f}"),
        Column("time", "Board time", "text"),
        Column("open_source", "Open from", "text"),
    ]
    SUMMARY_COLUMNS = [
        Column("tenor", "Tenor", "text"),
        Column("contract", "Contract", "text"),
        Column("open", "Open", "num", "{:,.3f}"),
        Column("last", "Last", "num", "{:,.3f}"),
        Column("move", "Move", "signed", "{:+,.3f}"),
        Column("move_pct", "Move %", "signed", "{:+,.2f}%"),
        Column("time", "Board time", "text"),
        Column("source", "From", "text"),
    ]

    def __init__(self, settings=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self._view = None
        self._summary = None
        self._last = None                     # (store, family, has_summary)
        self.view_code = "M"
        self.curve_chart = MoveChart()
        self.path_chart = IntradayPathChart()
        self.model = FrameModel(self.COLUMNS)
        self.table = make_table(self.model, stretch_column=0)
        self.table.selectionModel().currentRowChanged.connect(
            lambda current, _previous: self._show_path(current.row()))

        self.note = QtWidgets.QLabel("")
        self.note.setObjectName("note")
        self.note.setWordWrap(True)

        self.toggle = ToggleBar([(c, VIEW_TEXT[c], f"{VIEW_TIPS[c]}   (DAY {c})")
                                 for c in ("S", "M", "Q", "Y")])
        self.toggle.chosen.connect(self.set_view)

        charts = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        charts.addWidget(self.curve_chart)
        charts.addWidget(self.path_chart)
        charts.setSizes([420, 360])
        root = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        root.addWidget(charts)
        root.addWidget(self.table)
        root.setSizes([900, 620])

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.toggle)
        layout.addWidget(root, 1)
        layout.addWidget(self.note)

    # --- choosing the view ---------------------------------------------------------
    def _remembered(self) -> str | None:
        return self.settings.value("day/view", None) if self.settings is not None else None

    def set_view(self, code: str) -> None:
        """The toggle: the same index, another view. The choice sticks."""
        if self._last is None:
            return
        if self.settings is not None:
            self.settings.setValue("day/view", code)
        store, family, has_summary = self._last
        self.status.emit(self._render(store, family, has_summary, code))

    def update_view(self, store, key, legs, args) -> str:
        family = board_family(key) or {"M": key}
        has_summary = strip_family(key) is not None
        views = (["S"] if has_summary else []) + list(family)
        typed = next((VIEW_TOKENS[a.upper()] for a in args or ()
                      if VIEW_TOKENS.get(a.upper()) in views), None)
        own = next((code for code, board in family.items() if board == key), "M")
        remembered = self._remembered()
        if typed:
            code = typed
            if self.settings is not None:
                self.settings.setValue("day/view", code)
        elif own != "M":
            code = own                        # API4Q DAY: the quarterly board
        elif remembered in views:
            code = remembered
        else:
            code = "M"
        return self._render(store, family, has_summary, code)

    def _render(self, store, family: dict, has_summary: bool, code: str) -> str:
        self._last = (store, family, has_summary)
        views = (["S"] if has_summary else []) + list(family)
        self.view_code = code if code in views else "M"
        self.toggle.show_options(views, self.view_code)
        if self.view_code == "S":
            return self._render_summary(store, family)
        self._summary = None
        self.model.columns = self.COLUMNS
        return self._render_board(store, family)

    # --- one board ---------------------------------------------------------------------
    def _render_board(self, store, family: dict) -> str:
        tenor = self.view_code
        key = family[tenor]
        label = (f"{family['M']} {VIEW_TEXT[tenor].lower()}" if len(family) > 1
                 else key if listed_key(key) == key
                 else f"{listed_key(key)} ({key})")      # GOLD's board is GC
        view = intraday(store, key)
        view.table = tenor_labels(view.table, tenor)
        self._view = view
        self.model.set_frame(view.table)
        stamp = f"{view.day:%a %d %b}"

        instrument = INSTRUMENTS_BY_KEY.get(key)
        yahoo = instrument is not None and instrument.source == "yahoo"

        if instrument is not None and instrument.is_monthly_price:
            self.curve_chart.render(view.table, f"{label}   no intraday prices")
            self.path_chart.render([], [], None, "")
            self.note.setText(
                f"{key} is a monthly average from the {instrument.exchange} "
                f"(no futures market), published early the next month - "
                f"there is nothing to watch through the day. HIST and SEAS show it.")
            return f"DAY  {label}  (monthly price - see HIST)"

        if view.empty:
            self.curve_chart.render(view.table, f"{label} move since open   {stamp}")
            self.path_chart.render([], [], None, "")
            what = "Yahoo prices" if yahoo else "board polls"
            if market_closed(now_utc()):
                self.note.setText(
                    f"No {what} for {key} on {stamp}, the last session. Weekend - "
                    f"markets closed: nothing is polled until Monday 00:00 Zurich.")
                return f"DAY  {label}  {stamp}  (weekend, no polls)"
            self.note.setText(
                f"No {what} for {key} today yet. COMMODEX polls at start-up "
                f"and every {POLL_MINUTES} minutes; Ctrl+R polls now.")
            return f"DAY  {label}  {stamp}  (no polls yet)"

        self.curve_chart.render(view.table, f"{label} move since open   {stamp}")
        if self.table.currentIndex().row() < 0 or \
                self.table.currentIndex().row() >= len(view.table):
            self.table.selectRow(0)
        self._show_path(max(self.table.currentIndex().row(), 0))

        board_opens = len(view.table) - view.captured
        polls = (f"{view.polls} poll{'s' if view.polls != 1 else ''} today, "
                 f"{view.first_poll:%H:%M} to {view.last_poll:%H:%M}.")
        if yahoo:
            note = (f"{polls}  Yahoo front contract {view.table.iloc[0]['contract']}, "
                    f"priced from the contract itself, not the continuous "
                    f"{instrument.url} series, so a roll is never read as a move. "
                    f"Open = that contract's previous settlement; a move of zero "
                    f"means it has not traded today. Yahoo delays futures "
                    f"prices by 10-30 minutes.")
        else:
            note = (f"{polls}  Open = last - change from the first poll "
                    f"before {OPEN_WINDOW_END:%H:%M}; a contract with no change has not "
                    f"traded yet, so its last is the previous settlement.")
        if board_opens and not yahoo:
            note += (f"  {board_opens} contracts show 'board' - their open was not "
                     f"captured today (first poll came after "
                     f"{OPEN_WINDOW_END:%H:%M}, when coal boards may already show "
                     f"tomorrow's open), so treat their move with care.")
        if market_closed(now_utc()):
            note = (f"Weekend - markets closed: this is {stamp}, the last session; "
                    f"nothing is polled until Monday 00:00 Zurich.  " + note)
        self.note.setText(note)

        front = view.table.iloc[0]
        move = f"{front['move']:+,.3f} ({front['move_pct']:+,.2f}%)" \
            if pd.notna(front["move_pct"]) else f"{front['move']:+,.3f}"
        return (f"DAY  {label}  {front['contract']}  {front['last']:,.3f}  {move}  "
                f"since open   last poll {view.last_poll:%H:%M}")

    # --- the summary ----------------------------------------------------------------------
    def _render_summary(self, store, family: dict) -> str:
        base = family["M"]
        summary = strip_summary(store, base)
        self._summary = summary
        self._view = None
        self.model.columns = self.SUMMARY_COLUMNS
        if summary is None or summary.empty:
            self.model.set_frame(pd.DataFrame())
            self.curve_chart.render(pd.DataFrame(), f"{base} summary")
            self.path_chart.render([], [], None, "")
            self.note.setText(f"No board polls for {base} yet; Ctrl+R polls now.")
            return f"DAY  {base} summary  (no polls yet)"
        table = summary.table.reset_index(drop=True).copy()
        table["position"] = range(len(table))
        self.model.set_frame(table)
        stamp = f"{summary.day:%a %d %b}"
        self.curve_chart.render(table.fillna({"move": 0.0}),
                                f"{base} summary - move since open   {stamp}")
        self.table.selectRow(0)
        self._show_path(0)
        boards = " / ".join(b for b in (summary.family.monthly, summary.family.quarterly,
                                        summary.family.yearly) if b)
        self.note.setText(
            f"From the {boards} board{'s' if '/' in boards else ''}"
            + ("" if summary.family.quarterly or summary.family.yearly else
               "; quarters and cals are the plain average of their months (all of them, "
               "or none)")
            + ". Prompt month is the board's front contract; quarters count from the "
              "quarter after this one, cals from next year. Moves against the day's open.")
        front = table.iloc[0]
        move = (f"{front['move']:+,.3f} ({front['move_pct']:+,.2f}%)"
                if pd.notna(front["move_pct"]) else "")
        polled = f"   last poll {summary.polled:%H:%M}" if summary.polled is not None else ""
        return (f"DAY  {base} summary  {front['contract']}  {front['last']:,.3f}  {move}"
                f"{polled}")

    # --- one contract through the day ---------------------------------------------------
    def _show_path(self, row: int) -> None:
        if self.view_code == "S":
            self._show_summary_path(row)
            return
        view = self._view
        if view is None or view.empty or not 0 <= row < len(view.table):
            return
        contract = view.table.iloc[row]
        path = view.path[view.path["contract_month"] == contract["contract_month"]]
        self.path_chart.render(
            path["local_time"], path["last"], float(contract["open"]),
            f"{view.instrument} {contract['contract']} through the day")

    def _show_summary_path(self, row: int) -> None:
        summary = self._summary
        if summary is None or summary.empty or not 0 <= row < len(summary.table):
            return
        line = summary.table.iloc[row]
        board = {"board": summary.family.monthly,
                 "quarterly board": summary.family.quarterly,
                 "yearly board": summary.family.yearly}.get(line["source"])
        if board is None or pd.isna(line["open"]):
            self.path_chart.show_message(
                f"{line['tenor']} {line['contract']}: {line['source']} - "
                f"no single contract to follow through the day")
            return
        store = self._last[0]
        path = intraday(store, board, summary.day).path
        path = path[path["contract_month"] == pd.Timestamp(line["contract_month"])]
        self.path_chart.render(path["local_time"], path["last"], float(line["open"]),
                               f"{summary.key} {line['tenor']} ({line['contract']}) "
                               f"through the day")
