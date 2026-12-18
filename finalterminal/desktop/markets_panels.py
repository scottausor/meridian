"""MARKETS pages - WEI, ECO, CMDTY - in the amber terminal's layout.

    +-------------------------+----------------------------------+
    | INDICES                 |  chart of the selected ticker    |
    |  S&P 500   6,812  +0.4% |  (candles, MA50, MA200; 3M-10Y)  |
    |  ...                    +----------------------------------+
    | FUTURES / FX / ...      |  its news        |  preview      |
    +-------------------------+----------------------------------+

Everything is read from the lake (`lake/markets/`, `lake/news/`), which the
background collector refreshes every 5 minutes - the pages never wait on the
network. Click or arrow through the tickers: chart and news follow.
"""
from __future__ import annotations

import html
import webbrowser

import duckdb
import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from .. import markets
from ..collector import cycle_minutes
from ..data.lake import LAKE_DIR
from .analysis_chart import CandlestickItem
from .charts import to_epoch
from .news_panel import local_time
from .models import Column, FrameModel, make_table
from .panels import Panel, _split
from .theme import ACCENT, MUTED, NEGATIVE, POSITIVE, SECONDARY, TEXT

MARKETS_DIR = LAKE_DIR / "markets"
RANGES = [("3M", 63), ("6M", 126), ("1Y", 252), ("2Y", 504), ("5Y", 1260), ("10Y", 2520)]
CANDLE_LIMIT = 400                      # more bars than this: a close line instead


def _read(name: str) -> pd.DataFrame:
    path = MARKETS_DIR / f"{name}.parquet"
    if not path.exists():
        return pd.DataFrame()
    con = duckdb.connect()
    try:
        return con.execute(f"SELECT * FROM read_parquet('{path.as_posix()}')").df()
    finally:
        con.close()


def _when(stamp) -> str:
    try:
        return local_time(stamp).strftime("%d %b %H:%M")
    except Exception:
        return "--"


def _fmt(v, spec="{:,.2f}") -> str:
    try:
        if v is None or pd.isna(v):
            return "--"
        return spec.format(v)
    except (TypeError, ValueError):
        return str(v)


def _price_fmt(v) -> str:
    if v is None or pd.isna(v):
        return "--"
    a = abs(v)
    return f"{v:,.0f}" if a >= 10000 else f"{v:,.2f}" if a >= 10 else f"{v:,.4f}"


# --- pieces ------------------------------------------------------------------------------
class SectionTable(QtWidgets.QTableWidget):
    """Tickers grouped under section rows (INDICES, FUTURES ... / ENERGY, METALS ...)."""

    picked = QtCore.Signal(str)                 # symbol

    def __init__(self, columns: list[tuple[str, str, str]], parent=None):
        """columns: (key, header, kind) - kind text | price | signed | pct."""
        super().__init__(0, len(columns), parent)
        self.cols = columns
        self.setHorizontalHeaderLabels([h for _, h, _ in columns])
        self.verticalHeader().setVisible(False)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.verticalHeader().setDefaultSectionSize(22)
        self.currentCellChanged.connect(self._on_current)
        self._symbols: list[str | None] = []

    def fill(self, quotes: pd.DataFrame, keep: str | None = None) -> None:
        self.blockSignals(True)
        self.setRowCount(0)
        self._symbols = []
        bold = QtGui.QFont(self.font())
        bold.setBold(True)
        for section, group in quotes.groupby(["section_order", "section"], sort=True):
            row = self.rowCount()
            self.insertRow(row)
            item = QtWidgets.QTableWidgetItem(section[1])
            item.setForeground(QtGui.QColor(ACCENT))
            item.setFont(bold)
            item.setFlags(QtCore.Qt.ItemFlag.ItemIsEnabled)
            self.setItem(row, 0, item)
            self.setSpan(row, 0, 1, len(self.cols))
            self._symbols.append(None)
            for _, q in group.iterrows():
                row = self.rowCount()
                self.insertRow(row)
                self._symbols.append(q["symbol"])
                for c, (key, _, kind) in enumerate(self.cols):
                    v = q.get(key)
                    if kind == "text":
                        text = "--" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v)
                    elif kind == "price":
                        text = _price_fmt(v)
                    elif kind == "pct":
                        text = _fmt(v, "{:+.2f}%")
                    else:
                        text = _fmt(v, "{:+,.2f}")
                    item = QtWidgets.QTableWidgetItem(("  " + text) if c == 0 else text)
                    if kind != "text":
                        item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignRight
                                              | QtCore.Qt.AlignmentFlag.AlignVCenter)
                    colour = TEXT
                    if kind in ("signed", "pct") and v is not None and not pd.isna(v):
                        colour = POSITIVE if v > 0 else NEGATIVE if v < 0 else MUTED
                    elif kind == "text" and c > 0:
                        colour = MUTED
                    item.setForeground(QtGui.QColor(colour))
                    self.setItem(row, c, item)
        self.blockSignals(False)
        target = keep if keep and keep in self._symbols else next((s for s in self._symbols if s), None)
        if target:
            self.setCurrentCell(self._symbols.index(target), 0)

    def symbol(self) -> str | None:
        r = self.currentRow()
        return self._symbols[r] if 0 <= r < len(self._symbols) else None

    def _on_current(self, row, _col, prev_row, _pc) -> None:
        if not (0 <= row < len(self._symbols)):
            return
        if self._symbols[row] is None:          # a section row: step over it
            step = 1 if row >= prev_row else -1
            nxt = row + step
            if 0 <= nxt < len(self._symbols):
                self.setCurrentCell(nxt, 0)
            return
        self.picked.emit(self._symbols[row])


class PriceChart(QtWidgets.QWidget):
    """Daily candles (a close line past CANDLE_LIMIT bars) with MA50 / MA200."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        head = QtWidgets.QHBoxLayout()
        self.title = QtWidgets.QLabel("")
        self.title.setObjectName("screenTitle")
        self.readout = QtWidgets.QLabel("")
        self.readout.setObjectName("readout")
        head.addWidget(self.title)
        head.addStretch()
        head.addWidget(self.readout)
        self.range_buttons = {}
        for label, _ in RANGES:
            b = QtWidgets.QPushButton(label)
            b.setCheckable(True)
            b.setFixedWidth(38)
            b.clicked.connect(lambda _c=False, lab=label: self.set_range(lab))
            head.addWidget(b)
            self.range_buttons[label] = b
        layout.addLayout(head)
        self.plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem(orientation="bottom")})
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        for side in ("left", "bottom"):
            self.plot.getAxis(side).enableAutoSIPrefix(False)
        self.plot.addLegend(offset=(10, 10))
        layout.addWidget(self.plot, 1)
        self.range = "1Y"
        self.range_buttons[self.range].setChecked(True)
        self._frame = pd.DataFrame()
        self._name = ""

    def set_range(self, label: str) -> None:
        self.range = label
        for lab, b in self.range_buttons.items():
            b.setChecked(lab == label)
        self._draw()

    def show(self, frame: pd.DataFrame, name: str, quote: dict | None = None) -> None:
        self._frame, self._name = frame, name
        q = quote or {}
        chg = q.get("chg_1d")
        self.readout.setText(
            f"last {_price_fmt(q.get('last'))}   "
            + (f"<span style='color:{POSITIVE if chg >= 0 else NEGATIVE}'>{chg:+.2f}%</span>   "
               if chg is not None and not pd.isna(chg) else "")
            + (f"<span style='color:{MUTED}'>as of {q.get('asof')}</span>" if q.get("asof") else ""))
        self._draw()

    def _draw(self) -> None:
        plot = self.plot
        plot.clear()
        df = self._frame
        self.title.setText(self._name)
        if df.empty:
            plot.setTitle("no price history yet - the collector fetches it on its next update",
                          color=MUTED)
            return
        plot.setTitle(None)
        full = df.sort_values("date").reset_index(drop=True)
        ma50 = full["close"].rolling(50).mean()
        ma200 = full["close"].rolling(200).mean()
        bars = dict(RANGES)[self.range]
        view = full.tail(bars)
        idx = view.index
        x = to_epoch(view["date"])
        if len(view) <= CANDLE_LIMIT and view[["open", "high", "low"]].notna().all().all():
            plot.addItem(CandlestickItem(x, view["open"].to_numpy(float), view["high"].to_numpy(float),
                                         view["low"].to_numpy(float), view["close"].to_numpy(float),
                                         width=86400 * 0.6))
        else:
            plot.plot(x, view["close"].to_numpy(float), pen=pg.mkPen(ACCENT, width=1.5), name="close")
        plot.plot(x, ma50.loc[idx].to_numpy(float), pen=pg.mkPen(SECONDARY, width=1.3), name="MA50")
        plot.plot(x, ma200.loc[idx].to_numpy(float), pen=pg.mkPen("#c678dd", width=1.3), name="MA200")
        plot.enableAutoRange()


class NewsPane(QtWidgets.QWidget):
    """Headlines on the left, the selected story on the right."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.heading = QtWidgets.QLabel("NEWS")
        self.heading.setObjectName("screenTitle")
        layout.addWidget(self.heading)
        self.model = FrameModel([Column("when", "Time", "text"), Column("source", "Source", "text"),
                                 Column("title", "Headline", "text")])
        self.table = make_table(self.model, stretch_column=2)
        self.table.selectionModel().currentRowChanged.connect(lambda cur, _p: self._preview(cur.row()))
        self.table.doubleClicked.connect(lambda i: self._open(i.row()))
        self.preview = QtWidgets.QTextBrowser()
        self.preview.setObjectName("newsPreview")
        self.preview.setOpenLinks(False)
        self.preview.anchorClicked.connect(lambda url: webbrowser.open(url.toString()))
        layout.addWidget(_split(QtCore.Qt.Orientation.Horizontal, self.table, self.preview,
                                sizes=[560, 380]), 1)
        self._frame = pd.DataFrame()

    def show(self, frame: pd.DataFrame, heading: str) -> None:
        self.heading.setText(heading)
        df = frame.copy()
        if not df.empty:
            df["when"] = [_when(v) for v in df["published_at"]]
            keep = [c for c in ("when", "source", "title", "summary", "url") if c in df]
            df = df[keep].astype(object).reset_index(drop=True)   # plain cells: fast to draw
        self._frame = df
        self.model.set_frame(df)
        if len(df):
            self.table.selectRow(0)
        else:
            self.preview.setHtml(f"<p style='color:{MUTED}'>No headlines yet for this one.</p>")

    def _row(self, i):
        return self._frame.iloc[i] if 0 <= i < len(self._frame) else None

    def _preview(self, i) -> None:
        r = self._row(i)
        if r is None:
            return

        def esc(v):
            return "" if v is None or (isinstance(v, float) and np.isnan(v)) else html.escape(str(v))
        url = esc(r.get("url"))
        self.preview.setHtml(
            f"<div style='color:{ACCENT};font-size:14px;font-weight:bold'>{esc(r.get('title'))}</div>"
            f"<div style='color:{MUTED};margin:4px 0 10px'>{esc(r.get('source'))} · {esc(r.get('when'))}</div>"
            f"<div style='color:{TEXT}'>{esc(r.get('summary'))}</div>"
            + (f"<p><a style='color:{SECONDARY}' href='{url}'>Open the article ↗</a></p>" if url else ""))

    def _open(self, i) -> None:
        r = self._row(i)
        url = r.get("url") if r is not None else None
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            webbrowser.open(url)


# --- pages --------------------------------------------------------------------------------
class MarketsPage(Panel):
    """A page: left (tickers or events), right chart over news."""

    title = ""
    page = ""
    columns: list[tuple[str, str, str]] = []

    def __init__(self, parent=None):
        super().__init__(parent)
        self.news_store = None
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        head = QtWidgets.QHBoxLayout()
        self.heading = QtWidgets.QLabel(self.title)
        self.heading.setObjectName("screenTitle")
        self.note = QtWidgets.QLabel("")
        self.note.setStyleSheet(f"color: {MUTED};")
        head.addWidget(self.heading)
        head.addStretch()
        head.addWidget(self.note)
        outer.addLayout(head)
        self.chart = PriceChart()
        self.news = NewsPane()
        self.left = self.build_left()
        right = _split(QtCore.Qt.Orientation.Vertical, self.chart, self.news, sizes=[560, 380])
        outer.addWidget(_split(QtCore.Qt.Orientation.Horizontal, self.left, right, sizes=[560, 1100]), 1)
        self._history = pd.DataFrame()
        self._quotes = pd.DataFrame()

    # subclasses
    def build_left(self) -> QtWidgets.QWidget:
        self.table = SectionTable(self.columns)
        self.table.picked.connect(self.select)
        return self.table

    def load_data(self) -> None:
        self._quotes = _read("quotes")
        self._history = _read("history")

    def update_view(self, store, key, legs, args) -> str:
        self.news_store = store
        self.reload_data(first=True, want=args[0].upper() if args else None)
        return self.status_text()

    def reload_data(self, first: bool = False, want: str | None = None) -> None:
        keep = want or (None if first else self.table.symbol())
        self.load_data()
        page = self._quotes[self._quotes["page"] == self.page] if len(self._quotes) else self._quotes
        if page.empty:
            self.note.setText("no market data yet - the collector fetches it on its next update")
            return
        self.table.fill(page, keep=keep)
        fetched = page["fetched_at"].max() if "fetched_at" in page else None
        if fetched is not None and not pd.isna(fetched):
            local = pd.Timestamp(fetched).tz_localize("UTC").to_pydatetime().astimezone()
            self.note.setText(f"prices {local:%H:%M}  (Yahoo, futures delayed 10-30 min)  -  refreshed every {cycle_minutes()} min")

    def status_text(self) -> str:
        return f"{self.page}  {self.table.symbol() or ''}"

    def quote(self, symbol: str) -> dict:
        q = self._quotes[self._quotes["symbol"] == symbol] if len(self._quotes) else self._quotes
        return q.iloc[0].to_dict() if len(q) else {}

    def select(self, symbol: str) -> None:
        q = self.quote(symbol)
        name = q.get("name") or symbol
        hist = self._history[self._history["symbol"] == symbol] if len(self._history) else self._history
        self.chart.show(hist, f"{name}  ({symbol})", q)
        topic, words = markets.NEWS_KEYS.get(symbol, ("MACRO", [name]))
        self.show_news(topic, words, f"NEWS - {name}")
        self.status.emit(f"{self.page}  {symbol}  {name}")

    def show_news(self, topic, words, heading) -> None:
        conn = getattr(self.news_store, "conn", None)
        if conn is None:
            self.news.show(pd.DataFrame(), heading + "  (news unavailable)")
            return
        try:
            frame = markets.ticker_news(conn, topic, words)
        except Exception as exc:
            frame = pd.DataFrame()
            heading += f"  ({type(exc).__name__})"
        self.news.show(frame, heading)


class WorldPanel(MarketsPage):
    title = "WEI - World markets: indices, futures, FX, yields, crypto"
    page = "WEI"
    columns = [("name", "Name", "text"), ("symbol", "Ticker", "text"), ("last", "Last", "price"),
               ("change", "Chg", "signed"), ("chg_1d", "1D", "pct"), ("chg_ytd", "YTD", "pct")]


class CommodityPanel(MarketsPage):
    title = "CMDTY - Commodity futures, CFTC positioning, EIA stocks"
    page = "CMDTY"
    columns = [("name", "Contract", "text"), ("exchange", "Exch", "text"), ("last", "Last", "price"),
               ("chg_1d", "1D", "pct"), ("chg_1w", "1W", "pct"), ("chg_1m", "1M", "pct"),
               ("chg_ytd", "YTD", "pct")]

    def build_left(self) -> QtWidgets.QWidget:
        table = super().build_left()
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(table, "Futures")
        self.cot_model = FrameModel([])
        self.tabs.addTab(make_table(self.cot_model, stretch_column=1), "CFTC COT")
        self.eia_model = FrameModel([Column("name", "Series", "text"), Column("value", "Latest", "num"),
                                     Column("chg", "Change", "signed", "{:+,.2f}"),
                                     Column("unit", "Unit", "text"), Column("asof", "As of", "text")])
        self.tabs.addTab(make_table(self.eia_model, stretch_column=0), "EIA (FRED)")
        return self.tabs

    def reload_data(self, first: bool = False, want: str | None = None) -> None:
        super().reload_data(first, want)
        cot = _read("cot")
        if not cot.empty:
            cols = [c for c in ("report_date", "market", "open_interest", "large_specs",
                                "large_specs_change", "large_specs_zone", "commercials",
                                "commercials_change", "commercials_zone") if c in cot]
            self.cot_model.columns = [Column(c, c.replace("_", " ").upper(),
                                             "signed" if c.endswith("change") else
                                             "text" if c in ("report_date", "market") or c.endswith("zone")
                                             else "num", "{:+,.1f}" if c.endswith("change") else "{:,.1f}")
                                      for c in cols]
            self.cot_model.set_frame(cot[cols])
            self.tabs.setTabText(1, "CFTC COT")
        else:
            self.tabs.setTabText(1, "CFTC COT (not fetched yet)")
        eia = _read("eia")
        self.eia_model.set_frame(eia)
        self.tabs.setTabText(2, "EIA (FRED)" if not eia.empty else "EIA (needs FRED_API_KEY)")


class EcoPanel(MarketsPage):
    title = "ECO - Economic calendar, next 7 days"
    page = "ECO"
    WANTED = ("date", "country", "event", "period", "actual", "consensus", "forecast", "previous", "source")

    def build_left(self) -> QtWidgets.QWidget:
        self.model = FrameModel([])
        self.table = make_table(self.model)
        self.table.selectionModel().currentRowChanged.connect(lambda cur, _p: self._event(cur.row()))
        self._events = pd.DataFrame()
        return self.table

    def reload_data(self, first: bool = False, want: str | None = None) -> None:
        self._quotes = _read("quotes")
        self._history = _read("history")
        df = _read("eco")
        if df.empty:
            self.note.setText("no calendar yet - the collector fetches it hourly")
            self._event(-1)
            return
        cols = [c for c in self.WANTED if c in df.columns]
        frame = df[cols].copy()
        frame["_when"] = pd.to_datetime(frame.get("date"), errors="coerce")
        frame = frame.sort_values("_when").reset_index(drop=True)
        if "date" in frame:
            frame["date"] = frame["_when"].dt.strftime("%a %d %b %H:%M")
        self._events = frame
        self.model.columns = [Column(c, c.upper(), "text") for c in cols]
        self.model.set_frame(frame)
        if "event" in cols:
            self.table.horizontalHeader().setSectionResizeMode(
                cols.index("event"), QtWidgets.QHeaderView.ResizeMode.Stretch)
        provider = df["provider"].iloc[0] if "provider" in df else ""
        self.note.setText(f"{len(frame)} releases   source: {provider}   -  refreshed hourly")
        upcoming = frame.index[frame["_when"] >= pd.Timestamp.now().normalize()]
        self.table.selectRow(int(upcoming[0]) if len(upcoming) else 0)

    def status_text(self) -> str:
        return "ECO - economic calendar"

    def _event(self, row: int) -> None:
        ev = self._events.iloc[row] if 0 <= row < len(self._events) else None
        country = str(ev.get("country", "US")).upper() if ev is not None else "US"
        symbol, words = markets.ECO_COUNTRY.get(country, markets.ECO_COUNTRY["US"])
        q = self.quote(symbol)
        hist = self._history[self._history["symbol"] == symbol] if len(self._history) else self._history
        self.chart.show(hist, f"{q.get('name') or symbol}  ({symbol}) - {country} market", q)
        event = str(ev.get("event")) if ev is not None else ""
        self.show_news("MACRO", words + ([event] if event else []), f"MACRO NEWS - {country}")
