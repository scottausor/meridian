"""The two equity screens: the dashboard grid and the detail view.

Both read from `commodex.equities` and from the equities DuckDB file
only. Neither imports the commodity store, and the commodity panels do
not import these - the two sections share the window, the theme and the
table models, and nothing else.

Refreshing is always explicit. Opening a screen renders whatever is
cached; the wire is only touched when the Refresh button, `Ctrl+R` or an
`EQ ... REFRESH` command says so.
"""
from __future__ import annotations

import pandas as pd
from PySide6 import QtCore, QtGui, QtWidgets

from ..equities import service, universe
from ..equities.provider import YahooProvider
from ..equities.universe import format_price
from .equity_charts import MiniRangeBar, PriceChart, Sparkline, VolumeChart
from .models import Column, FrameModel, Metric, MetricModel, make_table
from .theme import ACCENT, BORDER, MUTED, NEGATIVE, PANEL, POSITIVE, RAISED, TEXT

TILE_MIN_WIDTH = 186
TILE_HEIGHT = 112

# Scoped to this file rather than added to theme.py, so the commodity
# stylesheet stays exactly as it was.
EQUITY_QSS = f"""
QFrame#equityTile {{
    background-color: {PANEL};
    border: 1px solid {BORDER};
}}
QFrame#equityTile:hover {{
    border: 1px solid {ACCENT};
    background-color: {RAISED};
}}
QLabel#tileSymbol {{ color: {ACCENT}; font-weight: bold; font-size: 13px; }}
QLabel#tileName   {{ color: {MUTED}; font-size: 10px; }}
QLabel#tilePrice  {{ color: {TEXT}; font-size: 17px; }}
QLabel#tileChange {{ font-size: 11px; }}
QLabel#tileFlag   {{ color: {MUTED}; font-size: 9px; }}
QLabel#sectionHeader {{
    color: {ACCENT};
    font-size: 12px;
    font-weight: bold;
    padding: 10px 2px 4px 2px;
    border-bottom: 1px solid {BORDER};
}}
QLabel#bigPrice {{ color: {TEXT}; font-size: 26px; }}
QLabel#bigChange {{ font-size: 15px; }}
QPushButton {{
    background-color: {PANEL};
    color: {TEXT};
    border: 1px solid {BORDER};
    padding: 5px 12px;
}}
QPushButton:hover {{ border: 1px solid {ACCENT}; color: {ACCENT}; }}
QPushButton:checked {{
    border: 1px solid {ACCENT};
    color: {ACCENT};
    background-color: {RAISED};
}}
QPushButton:disabled {{ color: {MUTED}; border: 1px solid {BORDER}; }}
"""


def _sign_colour(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return MUTED
    return POSITIVE if value > 0 else NEGATIVE if value < 0 else MUTED


def _fmt(value, spec: str = "{:,.2f}") -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "--"
    try:
        return spec.format(value)
    except (ValueError, TypeError):
        return str(value)


def _split(orientation, *widgets, sizes=None) -> QtWidgets.QSplitter:
    splitter = QtWidgets.QSplitter(orientation)
    for widget in widgets:
        splitter.addWidget(widget)
    if sizes:
        splitter.setSizes(sizes)
    return splitter


# --- refresh worker -----------------------------------------------------
class EquityRefreshWorker(QtCore.QObject):
    """Pulls Yahoo off the UI thread and writes through its own cursor."""

    progress = QtCore.Signal(str)
    finished = QtCore.Signal(object)

    def __init__(self, store, symbols: list[str], deep: bool = False,
                 period: str = service.DEFAULT_PERIOD,
                 with_profile: bool = False):
        super().__init__()
        # Taken here, on the UI thread, so the parent connection is never
        # touched from the worker thread - only the cursor is.
        self.store = store.thread_copy()
        self.symbols = symbols
        self.deep = deep
        self.period = period
        self.with_profile = with_profile

    @QtCore.Slot()
    def run(self) -> None:
        try:
            provider = YahooProvider()
            if self.with_profile and len(self.symbols) == 1:
                result = service.refresh_symbol(
                    self.store, self.symbols[0], provider=provider,
                    period=self.period)
            else:
                result = service.refresh(
                    self.store, self.symbols, provider=provider,
                    period=self.period, deep=self.deep,
                    progress=self.progress.emit)
        except Exception as exc:
            result = service.RefreshResult(
                errors=[f"{type(exc).__name__}: {exc}"])
        finally:
            try:
                self.store.close()
            except Exception:
                pass
        self.finished.emit(result)


# --- dashboard ----------------------------------------------------------
class EquityTile(QtWidgets.QFrame):
    """One watchlist tile. Clicking it opens the detail screen."""

    clicked = QtCore.Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("equityTile")
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.setMinimumWidth(TILE_MIN_WIDTH)
        self.setFixedHeight(TILE_HEIGHT)
        self.symbol = ""

        self.symbol_label = QtWidgets.QLabel()
        self.symbol_label.setObjectName("tileSymbol")
        self.flag_label = QtWidgets.QLabel()
        self.flag_label.setObjectName("tileFlag")
        self.flag_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight
                                     | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.name_label = QtWidgets.QLabel()
        self.name_label.setObjectName("tileName")
        self.price_label = QtWidgets.QLabel()
        self.price_label.setObjectName("tilePrice")
        self.change_label = QtWidgets.QLabel()
        self.change_label.setObjectName("tileChange")
        self.spark = Sparkline()

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.symbol_label)
        top.addStretch()
        top.addWidget(self.flag_label)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(9, 6, 9, 6)
        layout.setSpacing(1)
        layout.addLayout(top)
        layout.addWidget(self.name_label)
        layout.addWidget(self.price_label)
        layout.addWidget(self.change_label)
        layout.addWidget(self.spark, 1)

    def set_row(self, row: pd.Series, points: list[float] | None = None) -> None:
        self.symbol = str(row["symbol"])
        kind = row.get("kind") or "equity"
        unit = row.get("unit") or ""

        self.symbol_label.setText(self.symbol)
        self.name_label.setText(str(row.get("name") or ""))
        self.price_label.setText(format_price(row.get("last"), kind, unit))

        change, percent = row.get("change"), row.get("change_pct")
        if change is None or pd.isna(change):
            self.change_label.setText("--")
            self.change_label.setStyleSheet(f"color: {MUTED};")
        else:
            decimals = universe.price_decimals(row.get("last"), kind)
            text = f"{change:+,.{decimals}f}"
            if percent is not None and not pd.isna(percent):
                text += f"   {percent:+,.2f}%"
            self.change_label.setText(text)
            self.change_label.setStyleSheet(f"color: {_sign_colour(change)};")

        # A tile with no price at all is a different state from a stale
        # one, and the flag says which so an empty tile is never a
        # mystery.
        if row.get("last") is None or pd.isna(row.get("last")):
            self.flag_label.setText("no data")
            self.flag_label.setStyleSheet(f"color: {NEGATIVE};")
        elif row.get("stale"):
            self.flag_label.setText("stale")
            self.flag_label.setStyleSheet(f"color: {MUTED};")
        else:
            self.flag_label.setText("")

        self.spark.set_points(points or [])
        tooltip = [f"{self.symbol}   {row.get('name')}"]
        if row.get("quote_time") is not None and not pd.isna(row.get("quote_time")):
            tooltip.append(f"as of {pd.Timestamp(row['quote_time']):%Y-%m-%d %H:%M} UTC")
        if row.get("source"):
            tooltip.append(f"source: {row['source']}")
        if row.get("error"):
            tooltip.append(str(row["error"]))
        if row.get("note"):
            tooltip.append("")
            tooltip.append(str(row["note"]))
        self.setToolTip("\n".join(tooltip))

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self.symbol:
            self.clicked.emit(self.symbol)
        super().mouseReleaseEvent(event)


class TileGrid(QtWidgets.QWidget):
    """Grid of tiles that re-flows to the window width."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tiles: list[EquityTile] = []
        self._columns = 0
        self.grid = QtWidgets.QGridLayout(self)
        self.grid.setContentsMargins(0, 2, 0, 6)
        self.grid.setSpacing(6)

    def set_tiles(self, tiles: list[EquityTile]) -> None:
        self._tiles = tiles
        self._columns = 0
        self._relayout()

    def _column_count(self) -> int:
        spacing = self.grid.spacing()
        usable = max(self.width(), TILE_MIN_WIDTH)
        return max(1, (usable + spacing) // (TILE_MIN_WIDTH + spacing))

    def _relayout(self) -> None:
        columns = self._column_count()
        if columns == self._columns:
            return
        self._columns = columns

        while self.grid.count():
            self.grid.takeAt(0)
        for index, tile in enumerate(self._tiles):
            self.grid.addWidget(tile, index // columns, index % columns)

        # Stretch every column position, not only the occupied ones. A
        # section holding three tiles has a three-column grid, and
        # stretching just those three makes its tiles two and a half
        # times wider than the seven-tile section above it. Giving the
        # empty positions their share keeps one tile width across the
        # whole dashboard and leaves the slack on the right.
        for column in range(max(columns, self.grid.columnCount())):
            self.grid.setColumnStretch(column, 1 if column < columns else 0)
        rows = (len(self._tiles) + columns - 1) // columns
        self.setMinimumHeight(rows * (TILE_HEIGHT + self.grid.spacing()) + 8)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()


class EquityDashboardPanel(QtWidgets.QWidget):
    """The landing screen: every watchlist symbol as a tile."""

    symbol_selected = QtCore.Signal(str)
    refresh_requested = QtCore.Signal()

    title = "EQ"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(EQUITY_QSS)
        self.tiles: dict[str, EquityTile] = {}
        self.grids: list[TileGrid] = []

        header = QtWidgets.QHBoxLayout()
        header.setContentsMargins(2, 2, 2, 2)
        title = QtWidgets.QLabel("EQUITIES")
        title.setObjectName("screenTitle")
        self.status_label = QtWidgets.QLabel("")
        self.status_label.setStyleSheet(f"color: {MUTED};")

        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText("any Yahoo ticker + Enter")
        self.search.setMaximumWidth(230)
        self.search.returnPressed.connect(self._on_search)

        self.refresh_button = QtWidgets.QPushButton("Refresh")
        self.refresh_button.setToolTip(
            "Re-pull every tile from Yahoo (Ctrl+R)")
        self.refresh_button.clicked.connect(
            lambda: self.refresh_requested.emit())

        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.status_label)
        header.addStretch()
        header.addWidget(self.search)
        header.addWidget(self.refresh_button)

        self.banner = QtWidgets.QLabel("")
        self.banner.setObjectName("note")
        self.banner.setWordWrap(True)
        self.banner.hide()

        body = QtWidgets.QWidget()
        self.body_layout = QtWidgets.QVBoxLayout(body)
        self.body_layout.setContentsMargins(2, 0, 8, 8)
        self.body_layout.setSpacing(0)
        self._build_sections()
        self.body_layout.addStretch()

        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(body)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

        # The commodity help screen (F1) documents the commodity grammar
        # and is left alone, so the equity grammar is documented here,
        # where it is in front of anyone actually using these screens.
        hint = QtWidgets.QLabel(
            "Click a tile for detail   ·   commands:  EQ  ·  EQ NVDA  ·  "
            "EQ NVDA 5Y  ·  EQ REFRESH  ·  bare tickers work too (NVDA, "
            "BTC, ^GSPC)   ·   keys:  F9 dashboard  ·  F10 last symbol  ·  "
            "Ctrl+R refresh  ·  Esc back")
        hint.setObjectName("note")
        hint.setWordWrap(True)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(header)
        layout.addWidget(self.banner)
        layout.addWidget(scroll, 1)
        layout.addWidget(hint)

    def _build_sections(self) -> None:
        for name, equities in universe.sections():
            label = QtWidgets.QLabel(f"{name}   ({len(equities)})")
            label.setObjectName("sectionHeader")
            self.body_layout.addWidget(label)

            grid = TileGrid()
            tiles = []
            for equity in equities:
                tile = EquityTile()
                tile.symbol = equity.symbol
                tile.symbol_label.setText(equity.symbol)
                tile.name_label.setText(equity.name)
                tile.price_label.setText("--")
                tile.clicked.connect(self.symbol_selected)
                self.tiles[equity.symbol] = tile
                tiles.append(tile)
            grid.set_tiles(tiles)
            self.body_layout.addWidget(grid)
            self.grids.append(grid)

    def _on_search(self) -> None:
        text = self.search.text().strip()
        if text:
            self.search.clear()
            self.symbol_selected.emit(text.upper())

    def set_busy(self, busy: bool) -> None:
        self.refresh_button.setEnabled(not busy)
        self.refresh_button.setText("Refreshing ..." if busy else "Refresh")

    def update_view(self, store) -> str:
        frame = service.dashboard_frame(store)
        sparks = service.dashboard_sparklines(store)

        for _, row in frame.iterrows():
            tile = self.tiles.get(row["symbol"])
            if tile is not None:
                tile.set_row(row, sparks.get(row["symbol"]))

        priced = int(frame["last"].notna().sum())
        stale = int(frame["stale"].fillna(True).sum())
        latest = frame["quote_time"].dropna()
        as_of = (f"as of {pd.Timestamp(latest.max()):%Y-%m-%d %H:%M} UTC"
                 if not latest.empty else "never refreshed")
        self.status_label.setText(
            f"{priced}/{len(frame)} priced   {as_of}"
            + (f"   {stale} stale" if stale else ""))

        if priced == 0:
            self.banner.setText(
                "Nothing cached yet. Press Refresh to pull every tile from "
                "Yahoo, or seed the cache from a terminal with:  "
                "python -m finalterminal eq refresh")
            self.banner.setStyleSheet(f"color: {ACCENT};")
            self.banner.show()
        elif priced < len(frame):
            missing = list(frame.loc[frame["last"].isna(), "symbol"])
            self.banner.setText(
                f"No price for {', '.join(missing)} - hover a tile for the "
                f"reason. A delisted or never-listed ticker returns an empty "
                f"response rather than an error.")
            self.banner.setStyleSheet(f"color: {MUTED};")
            self.banner.show()
        else:
            self.banner.hide()

        return f"EQ  dashboard  {priced}/{len(frame)} priced"


# --- detail -------------------------------------------------------------
class EquityDetailPanel(QtWidgets.QWidget):
    """Chart, quote, company profile and fundamentals for one symbol."""

    refresh_requested = QtCore.Signal(str)
    range_changed = QtCore.Signal(str)
    back_requested = QtCore.Signal()

    title = "EQD"

    RETURNS = [
        Column("period", "Period", "text"),
        Column("from_date", "From", "text"),
        Column("change", "Change", "signed", "{:+,.2f}"),
        Column("change_pct", "Change %", "signed", "{:+,.2f}%"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(EQUITY_QSS)
        self.symbol: str | None = None
        self.range_label = "1Y"

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        layout.addWidget(self._build_header())
        layout.addWidget(self._build_body(), 1)

        self.note_label = QtWidgets.QLabel("")
        self.note_label.setObjectName("note")
        self.note_label.setWordWrap(True)
        layout.addWidget(self.note_label)

    # -- construction -----------------------------------------------------
    def _build_header(self) -> QtWidgets.QWidget:
        header = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(header)
        outer.setContentsMargins(2, 2, 2, 2)
        outer.setSpacing(2)

        top = QtWidgets.QHBoxLayout()
        self.title_label = QtWidgets.QLabel("")
        self.title_label.setObjectName("screenTitle")

        self.back_button = QtWidgets.QPushButton("< Dashboard")
        self.back_button.clicked.connect(
            lambda: self.back_requested.emit())

        self.range_buttons = QtWidgets.QButtonGroup(self)
        self.range_buttons.setExclusive(True)
        range_row = QtWidgets.QHBoxLayout()
        range_row.setSpacing(2)
        for label, _, _ in service.RANGE_PRESETS:
            button = QtWidgets.QPushButton(label)
            button.setCheckable(True)
            button.setMaximumWidth(56)
            button.setChecked(label == self.range_label)
            button.clicked.connect(
                lambda _checked=False, value=label: self.range_changed.emit(value))
            self.range_buttons.addButton(button)
            range_row.addWidget(button)

        self.refresh_button = QtWidgets.QPushButton("Refresh")
        self.refresh_button.setToolTip(
            "Re-pull this symbol from Yahoo, including bid/offer and "
            "fundamentals (Ctrl+R)")
        self.refresh_button.clicked.connect(
            lambda: self.symbol and self.refresh_requested.emit(self.symbol))

        top.addWidget(self.back_button)
        top.addSpacing(8)
        top.addWidget(self.title_label)
        top.addStretch()
        top.addLayout(range_row)
        top.addSpacing(8)
        top.addWidget(self.refresh_button)
        outer.addLayout(top)

        price_row = QtWidgets.QHBoxLayout()
        price_row.setSpacing(12)
        self.price_label = QtWidgets.QLabel("--")
        self.price_label.setObjectName("bigPrice")
        self.change_label = QtWidgets.QLabel("")
        self.change_label.setObjectName("bigChange")
        self.meta_label = QtWidgets.QLabel("")
        self.meta_label.setStyleSheet(f"color: {MUTED};")

        range_block = QtWidgets.QVBoxLayout()
        range_block.setSpacing(1)
        self.range_text = QtWidgets.QLabel("")
        self.range_text.setStyleSheet(f"color: {MUTED}; font-size: 10px;")
        self.range_bar = MiniRangeBar()
        self.range_bar.setMinimumWidth(170)
        range_block.addWidget(self.range_text)
        range_block.addWidget(self.range_bar)

        price_row.addWidget(self.price_label)
        price_row.addWidget(self.change_label)
        price_row.addSpacing(10)
        price_row.addWidget(self.meta_label)
        price_row.addStretch()
        price_row.addLayout(range_block)
        outer.addLayout(price_row)
        return header

    def _metric_table(self) -> tuple[MetricModel, QtWidgets.QTableView]:
        model = MetricModel()
        table = make_table(model, stretch_column=0)
        table.horizontalHeader().setVisible(False)
        return model, table

    def _build_body(self) -> QtWidgets.QWidget:
        self.price_chart = PriceChart()
        self.volume_chart = VolumeChart()
        charts = _split(QtCore.Qt.Orientation.Vertical,
                        self.price_chart, self.volume_chart, sizes=[520, 170])

        self.tabs = QtWidgets.QTabWidget()

        self.quote_model, quote_table = self._metric_table()
        self.tabs.addTab(quote_table, "Quote")

        self.returns_model = FrameModel(self.RETURNS)
        self.stats_model, stats_table = self._metric_table()
        performance = _split(QtCore.Qt.Orientation.Vertical,
                             make_table(self.returns_model), stats_table,
                             sizes=[260, 420])
        self.tabs.addTab(performance, "Performance")

        self.profile_model, profile_table = self._metric_table()
        self.summary_view = QtWidgets.QTextBrowser()
        self.summary_view.setOpenExternalLinks(False)
        profile = _split(QtCore.Qt.Orientation.Vertical,
                         profile_table, self.summary_view, sizes=[380, 300])
        self.tabs.addTab(profile, "Profile")

        self.fundamentals_model, fundamentals_table = self._metric_table()
        self.tabs.addTab(fundamentals_table, "Fundamentals")

        self.history_model = FrameModel(self._history_columns(2))
        self.tabs.addTab(make_table(self.history_model), "History")

        return _split(QtCore.Qt.Orientation.Horizontal,
                      charts, self.tabs, sizes=[980, 500])

    @staticmethod
    def _history_columns(decimals: int) -> list[Column]:
        """Price columns follow the symbol's own tick, not a fixed 2dp."""
        money = f"{{:,.{decimals}f}}"
        return [
            Column("date", "Date", "text"),
            Column("open", "Open", "num", money),
            Column("high", "High", "num", money),
            Column("low", "Low", "num", money),
            Column("close", "Close", "num", money),
            Column("adj_close", "Adj close", "num", money),
            Column("change_pct", "Chg %", "signed", "{:+,.2f}%"),
            Column("volume", "Volume", "num", "{:,.0f}"),
        ]

    def set_busy(self, busy: bool) -> None:
        self.refresh_button.setEnabled(not busy)
        self.refresh_button.setText("Refreshing ..." if busy else "Refresh")

    def set_range(self, label: str) -> None:
        self.range_label = label
        for button in self.range_buttons.buttons():
            button.setChecked(button.text() == label)

    # -- rendering --------------------------------------------------------
    def update_view(self, store, symbol: str, range_label: str = "1Y") -> str:
        self.symbol = symbol
        self.set_range(range_label)
        bundle = service.detail(store, symbol, range_label)
        equity = bundle.equity
        kind, unit = equity.kind, equity.unit

        self.title_label.setText(f"{equity.symbol}   {equity.name}")
        self._render_header(bundle)
        self.price_chart.render(bundle.bars, equity,
                                f"{equity.symbol}   {range_label}")
        self.volume_chart.render(bundle.bars)
        self._render_quote(bundle)
        self._render_performance(bundle)
        self._render_profile(bundle)
        self._render_fundamentals(bundle)
        self._render_history(bundle)
        self._render_note(bundle)

        stamp = ""
        if bundle.has_bars:
            stamp = f"  {pd.Timestamp(bundle.bars['date'].max()):%Y-%m-%d}"
        price = format_price(bundle.stats.get("last"), kind, unit)
        return f"EQD  {equity.symbol}  {range_label}  {price}{stamp}"

    def _render_header(self, bundle: service.Detail) -> None:
        equity = bundle.equity
        quote, stats = bundle.quote, bundle.stats
        last = quote.get("last") if quote.get("last") is not None else stats.get("last")
        change = quote.get("change") if quote.get("change") is not None else stats.get("change")
        percent = (quote.get("change_pct") if quote.get("change_pct") is not None
                   else stats.get("change_pct"))

        self.price_label.setText(format_price(last, equity.kind, equity.unit))
        if change is None:
            self.change_label.setText("")
        else:
            decimals = universe.price_decimals(last, equity.kind)
            text = f"{change:+,.{decimals}f}"
            if percent is not None:
                text += f"   ({percent:+,.2f}%)"
            self.change_label.setText(text)
            self.change_label.setStyleSheet(f"color: {_sign_colour(change)};")

        meta = [quote.get("currency") or equity.currency]
        for key in ("exchange", "market_state"):
            if quote.get(key):
                meta.append(str(quote[key]))
        if quote.get("quote_time") is not None and not pd.isna(quote.get("quote_time")):
            meta.append(f"as of {pd.Timestamp(quote['quote_time']):%Y-%m-%d %H:%M} UTC")
        if quote.get("source"):
            meta.append(str(quote["source"]))
        self.meta_label.setText("  ·  ".join(str(m) for m in meta if m))

        high = quote.get("year_high") or stats.get("high")
        low = quote.get("year_low") or stats.get("low")
        if high and low and high > low and last is not None:
            position = 100.0 * (float(last) - float(low)) / (float(high) - float(low))
            self.range_bar.set_position(position)
            self.range_text.setText(
                f"52w  {format_price(low, equity.kind)} .. "
                f"{format_price(high, equity.kind)}   ({position:,.0f}%)")
        else:
            self.range_bar.set_position(None)
            self.range_text.setText("")

    def _render_quote(self, bundle: service.Detail) -> None:
        equity, quote, stats = bundle.equity, bundle.quote, bundle.stats
        kind, unit = equity.kind, equity.unit

        def price(value):
            return format_price(value, kind, unit)

        # The change follows the symbol's own tick rather than a fixed
        # spec: `{:+,.4g}` turns a 5-figure index move into scientific
        # notation, and 2dp pads a sub-dollar coin with noise.
        decimals = universe.price_decimals(
            quote.get("last") or stats.get("last"), kind)

        metrics = [
            Metric("Last", price(quote.get("last") or stats.get("last")), ACCENT),
            Metric("Change", _fmt(quote.get("change"), f"{{:+,.{decimals}f}}"),
                   _sign_colour(quote.get("change"))),
            Metric("Change %", _fmt(quote.get("change_pct"), "{:+,.2f}%"),
                   _sign_colour(quote.get("change_pct"))),
            Metric("Previous close", price(quote.get("previous_close"))),
            Metric("Open", price(quote.get("open"))),
            Metric("Day range",
                   f"{price(quote.get('day_low'))} .. {price(quote.get('day_high'))}"),
            Metric("52-week range",
                   f"{price(quote.get('year_low'))} .. {price(quote.get('year_high'))}"),
            Metric("Bid / offer", "", ACCENT, is_header=True),
        ]

        if quote.get("bid") is not None or quote.get("ask") is not None:
            metrics += [
                Metric("Bid", price(quote.get("bid")), POSITIVE),
                Metric("Offer", price(quote.get("ask")), NEGATIVE),
                Metric("Bid size", _fmt(quote.get("bid_size"), "{:,.0f}")),
                Metric("Offer size", _fmt(quote.get("ask_size"), "{:,.0f}")),
            ]
            if bundle.spread:
                metrics += [
                    Metric("Mid", price(bundle.spread.get("mid"))),
                    Metric("Spread", price(bundle.spread.get("spread"))),
                    Metric("Spread (bps)",
                           _fmt(bundle.spread.get("spread_bps"), "{:,.1f}")),
                ]
            else:
                metrics.append(
                    Metric("Spread", "not meaningful (crossed or zero book)",
                           MUTED))
        else:
            # Saying why is the difference between a missing feature and
            # a broken one.
            reason = (quote.get("error")
                      or ("indices, FX and crypto have no exchange book"
                          if kind != "equity"
                          else "not cached - press Refresh to pull depth"))
            metrics.append(Metric("Bid / offer", str(reason), MUTED))

        metrics += [
            Metric("Volume", "", ACCENT, is_header=True),
            Metric("Volume", _fmt(quote.get("volume"), "{:,.0f}")),
            Metric("Average volume", _fmt(quote.get("avg_volume"), "{:,.0f}")),
            Metric("Market cap", service.format_big(quote.get("market_cap"))),
            Metric("Reference", "", ACCENT, is_header=True),
            Metric("Currency", str(quote.get("currency") or equity.currency)),
            Metric("Exchange", str(quote.get("exchange") or "--")),
            Metric("Quote type", str(quote.get("quote_type") or equity.kind)),
            Metric("Market state", str(quote.get("market_state") or "--")),
            Metric("Source", str(quote.get("source") or "--")),
        ]
        if quote.get("error"):
            metrics.append(Metric("Last error", str(quote["error"]), NEGATIVE))
        self.quote_model.set_metrics(metrics)

    def _render_performance(self, bundle: service.Detail) -> None:
        returns = bundle.returns.copy()
        if not returns.empty:
            returns["from_date"] = pd.to_datetime(
                returns["from_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        self.returns_model.set_frame(returns)

        stats = bundle.stats
        equity = bundle.equity

        def price(value):
            return format_price(value, equity.kind, equity.unit)

        if not stats:
            self.stats_model.set_metrics(
                [Metric("No history cached", "press Refresh", MUTED)])
            return

        metrics = [
            Metric(f"Window ({bundle.range_label})", "", ACCENT, is_header=True),
            Metric("Bars", _fmt(stats.get("bars"), "{:,.0f}")),
            Metric("From", f"{stats['first_date']:%Y-%m-%d}"
                   if stats.get("first_date") is not None else "--"),
            Metric("To", f"{stats['last_date']:%Y-%m-%d}"
                   if stats.get("last_date") is not None else "--"),
            Metric("Window return", _fmt(stats.get("window_return_pct"), "{:+,.2f}%"),
                   _sign_colour(stats.get("window_return_pct"))),
            Metric("High", price(stats.get("high"))),
            Metric("High on", f"{stats['high_date']:%Y-%m-%d}"
                   if stats.get("high_date") is not None else "--"),
            Metric("Low", price(stats.get("low"))),
            Metric("Low on", f"{stats['low_date']:%Y-%m-%d}"
                   if stats.get("low_date") is not None else "--"),
            Metric("Position in range", _fmt(stats.get("range_position"), "{:,.1f}%")),
            Metric("Risk", "", ACCENT, is_header=True),
            Metric("Annualised vol", _fmt(stats.get("annualised_vol_pct"), "{:,.1f}%")),
            Metric("Max drawdown", _fmt(stats.get("max_drawdown_pct"), "{:,.1f}%"),
                   NEGATIVE if stats.get("max_drawdown_pct") else MUTED),
            Metric("Drawdown peak", f"{stats['peak_date']:%Y-%m-%d}"
                   if stats.get("peak_date") is not None else "--"),
            Metric("Drawdown trough", f"{stats['trough_date']:%Y-%m-%d}"
                   if stats.get("trough_date") is not None else "--"),
            Metric("Current drawdown", _fmt(stats.get("current_drawdown_pct"), "{:,.1f}%"),
                   _sign_colour(stats.get("current_drawdown_pct"))),
            Metric("Trend", "", ACCENT, is_header=True),
            Metric("50-day MA", price(stats.get("ma50"))),
            Metric("vs 50-day", _fmt(stats.get("vs_ma50_pct"), "{:+,.2f}%"),
                   _sign_colour(stats.get("vs_ma50_pct"))),
            Metric("200-day MA", price(stats.get("ma200"))),
            Metric("vs 200-day", _fmt(stats.get("vs_ma200_pct"), "{:+,.2f}%"),
                   _sign_colour(stats.get("vs_ma200_pct"))),
            Metric("Liquidity", "", ACCENT, is_header=True),
            Metric("Average volume", _fmt(stats.get("avg_volume"), "{:,.0f}")),
            Metric("Last volume", _fmt(stats.get("last_volume"), "{:,.0f}")),
            Metric("Note", "returns use the split-adjusted close", MUTED),
        ]
        self.stats_model.set_metrics(metrics)

    def _render_profile(self, bundle: service.Detail) -> None:
        equity, payload = bundle.equity, bundle.profile
        if not payload:
            reason = ("Nothing cached. Press Refresh to pull the company "
                      "profile from Yahoo."
                      if equity.has_fundamentals else
                      f"{equity.symbol} is a {equity.kind}, so it has no "
                      f"company profile - no sector, no employees, no "
                      f"filings.")
            self.profile_model.set_metrics(
                [Metric("Profile", reason, MUTED)])
            self.summary_view.setHtml(
                f"<div style='color:{MUTED};font-family:Consolas,monospace'>"
                f"{reason}</div>")
            return

        rows = service.profile_rows(payload, service.PROFILE_FIELDS)
        metrics = [Metric(label, value) for label, value in rows]
        if payload.get("_cached_at"):
            metrics.append(Metric("Cached at", str(payload["_cached_at"])[:19],
                                  MUTED))
        self.profile_model.set_metrics(metrics
                                       or [Metric("Profile", "empty", MUTED)])

        summary = bundle.summary_text
        website = payload.get("website") or ""
        self.summary_view.setHtml(f"""
        <div style="color:{TEXT};font-family:Consolas,monospace;font-size:12px">
          <h3 style="color:{ACCENT};margin-bottom:4px">
            {payload.get('longName') or equity.name}</h3>
          <p style="color:{MUTED};margin-top:0">{website}</p>
          <p style="line-height:1.5">{summary or 'No business summary supplied.'}</p>
        </div>""")

    def _render_fundamentals(self, bundle: service.Detail) -> None:
        equity, payload = bundle.equity, bundle.profile
        if not payload:
            self.fundamentals_model.set_metrics([
                Metric("Fundamentals", "not cached - press Refresh"
                       if equity.has_fundamentals
                       else f"not applicable to a {equity.kind}", MUTED)])
            return

        metrics: list[Metric] = []
        for group, fields in service.FUNDAMENTAL_GROUPS:
            rows = service.profile_rows(payload, fields)
            if not rows:
                continue
            metrics.append(Metric(group, "", ACCENT, is_header=True))
            metrics += [Metric(label, value) for label, value in rows]

        if not metrics:
            metrics = [Metric("Fundamentals",
                              f"Yahoo returned none for {equity.symbol}",
                              MUTED)]
        self.fundamentals_model.set_metrics(metrics)

    def _render_history(self, bundle: service.Detail) -> None:
        decimals = universe.price_decimals(bundle.stats.get("last"),
                                           bundle.equity.kind)
        self.history_model.columns = self._history_columns(decimals)

        if not bundle.has_bars:
            self.history_model.set_frame(pd.DataFrame())
            return

        table = bundle.bars.copy()
        table["change_pct"] = table["close"].pct_change() * 100.0
        table["date"] = pd.to_datetime(table["date"]).dt.strftime("%Y-%m-%d")
        # Newest first: a historical table is read from the top down and
        # the top is what anyone checks first.
        self.history_model.set_frame(
            table.iloc[::-1].reset_index(drop=True))

    def _render_note(self, bundle: service.Detail) -> None:
        parts = []
        if bundle.equity.note:
            parts.append(bundle.equity.note)
        if not bundle.has_bars:
            parts.append("No bars cached for this symbol.")
        self.note_label.setText("   ".join(parts))
        self.note_label.setStyleSheet(
            f"color: {ACCENT if parts else MUTED};")
