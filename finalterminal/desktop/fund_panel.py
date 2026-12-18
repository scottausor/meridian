"""FUND: the fundamentals overview - Rhine water level and European gas storage.

Two tables, then a chart:

  * **The Rhine at Kaub** (WSV PEGELONLINE): the newest 15-minute reading
    and when it was taken, the day's mean so far, the day's and week's
    change, the same day last year, the 5-year average and range, the gap
    to GlW (the equivalent low water the fairway depth is guaranteed at)
    and the navigable depth that implies. All in cm.
  * **Gas storage** (GIE AGSI+), one row per reporting region, EU first,
    then by capacity: % full, the day's and week's change, last year and
    the 5-year average (in pp), the stock and capacity in TWh, and the
    week's average net injection.

Below, the highlighted row's year overlay - with the gauge's marks drawn
across it for Kaub. Enter or double-click opens that series' SEAS; the
series are tickers (`KAUB`, `EUSTOR`, `DESTOR`, ...) that HIST and SEAS
draw like prices.

The store is `data/fundamentals.duckdb` (commodex.fundamentals), synced
by FundSyncWorker: the gauges every hour (no key), storage every few
hours once an AGSI+ key is set.
"""
from __future__ import annotations

import pandas as pd
from PySide6 import QtCore, QtWidgets

from ..analytics.seasonality import year_overlay
from ..core.fundamentals import FUNDAMENTALS_BY_KEY, resolve_fundamental
from ..fundamentals import storage_overview
from ..fundamentals.gie import load_api_key
from ..fundamentals.pegel import chart_marks
from ..fundamentals.service import (
    CombinedSync,
    SyncResult,
    levels_overview,
    not_reporting_note,
    sync_all,
)
from .charts import YearOverlayChart
from .models import Column, FrameModel, make_table
from .panels import Panel, _split
from .theme import ACCENT, BORDER, MUTED, PANEL, TEXT

HOW_TO_FILL = (
    "No fundamentals yet.  The Rhine at Kaub fills itself from PEGELONLINE (the last "
    "31 days; import an export for the history: python -m finalterminal fund import <file>). "
    "Gas storage needs your free AGSI+ API key: python -m finalterminal fund key")


def _regions(n: int) -> str:
    return f"{n} region" + ("" if n == 1 else "s")


class FundSyncWorker(QtCore.QObject):
    """One fundamentals sync off the UI thread, through its own connection."""

    finished = QtCore.Signal(object)

    def __init__(self, store, force: bool = False, reimport: bool = False):
        super().__init__()
        self.store = store.thread_copy()      # taken on the UI thread
        self.force = force
        self.reimport = reimport

    @QtCore.Slot()
    def run(self) -> None:
        try:
            result = sync_all(self.store, force=self.force, reimport=self.reimport)
        except Exception as exc:
            failed = SyncResult(label="sync")
            failed.failures["sync"] = f"{type(exc).__name__}: {exc}"
            result = CombinedSync([failed])
        finally:
            self.store.close()
        self.finished.emit(result)


def _section(text: str) -> QtWidgets.QLabel:
    label = QtWidgets.QLabel(text)
    label.setStyleSheet(f"color: {ACCENT}; font-weight: bold; padding: 4px 2px 2px 2px;")
    return label


class FundamentalsPanel(Panel):
    COLUMNS = [
        Column("key", "Ticker", "text"),
        Column("region", "Region", "text"),
        Column("gas_day", "Gas day", "text"),
        Column("full", "% full", "num", "{:,.2f}"),
        Column("chg_1d", "1d pp", "signed", "{:+,.2f}"),
        Column("chg_7d", "7d pp", "signed", "{:+,.2f}"),
        Column("y1", "Last yr", "num", "{:,.2f}"),
        Column("vs_y1", "vs LY pp", "signed", "{:+,.2f}"),
        Column("avg5", "5y avg", "num", "{:,.2f}"),
        Column("vs_avg5", "vs 5y pp", "signed", "{:+,.2f}"),
        Column("min5", "5y low", "num", "{:,.2f}"),
        Column("max5", "5y high", "num", "{:,.2f}"),
        Column("position", "In range %", "num", "{:,.0f}"),
        Column("twh", "TWh", "num", "{:,.1f}"),
        Column("capacity", "Cap TWh", "num", "{:,.1f}"),
        Column("net_7d", "Net inj 7d GWh/d", "signed", "{:+,.0f}"),
        Column("status", "St", "text"),
    ]
    LEVEL_COLUMNS = [
        Column("key", "Ticker", "text"),
        Column("region", "Gauge", "text"),
        Column("reading", "Reading at", "text"),
        Column("latest", "Level cm", "num", "{:,.0f}"),
        Column("mean", "Day mean", "num", "{:,.1f}"),
        Column("chg_1d", "1d cm", "signed", "{:+,.1f}"),
        Column("chg_7d", "7d cm", "signed", "{:+,.1f}"),
        Column("y1", "Last yr", "num", "{:,.1f}"),
        Column("vs_y1", "vs LY cm", "signed", "{:+,.1f}"),
        Column("avg5", "5y avg", "num", "{:,.1f}"),
        Column("vs_avg5", "vs 5y cm", "signed", "{:+,.1f}"),
        Column("min5", "5y low", "num", "{:,.1f}"),
        Column("max5", "5y high", "num", "{:,.1f}"),
        Column("vs_glw", "vs GlW cm", "signed", "{:+,.0f}"),
        Column("depth_m", "Depth ~m", "num", "{:,.2f}"),
        Column("flag", "", "text"),
    ]

    command_requested = QtCore.Signal(str)
    sync_requested = QtCore.Signal()

    def __init__(self, store=None, error: str | None = None, parent=None):
        super().__init__(parent)
        self.store = store
        self.error = error
        self.frame = pd.DataFrame()           # storage rows
        self.levels = pd.DataFrame()          # gauge rows
        self.current_key: str | None = None

        self.heading = QtWidgets.QLabel("FUNDAMENTALS")
        self.heading.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        self.info = QtWidgets.QLabel("")
        self.info.setStyleSheet(f"color: {MUTED};")
        self.info.setWordWrap(True)
        self.sync_button = QtWidgets.QPushButton("Sync")
        self.sync_button.setObjectName("fundSync")
        self.sync_button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.sync_button.setToolTip("Ask PEGELONLINE and the AGSI+ API now (Ctrl+R)")
        self.sync_button.clicked.connect(self.sync_requested.emit)
        self.setStyleSheet(f"""
            QPushButton#fundSync {{ background-color: {PANEL}; color: {TEXT};
                border: 1px solid {BORDER}; padding: 4px 10px; }}
            QPushButton#fundSync:hover {{ border: 1px solid {ACCENT}; color: {ACCENT}; }}""")

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(2, 0, 2, 4)
        top.addWidget(self.heading)
        top.addSpacing(16)
        top.addWidget(self.info, 1)
        top.addWidget(self.sync_button)

        self.level_model = FrameModel(self.LEVEL_COLUMNS)
        self.level_table = self._table(self.level_model, "levels")
        self.level_table.setMaximumHeight(96)
        self.model = FrameModel(self.COLUMNS)
        self.table = self._table(self.model, "storage")

        tables = QtWidgets.QWidget()
        tables_layout = QtWidgets.QVBoxLayout(tables)
        tables_layout.setContentsMargins(0, 0, 0, 0)
        tables_layout.setSpacing(0)
        self.level_label = _section("RHINE WATER LEVEL   WSV PEGELONLINE")
        tables_layout.addWidget(self.level_label)
        tables_layout.addWidget(self.level_table)
        self.storage_label = _section("EUROPEAN GAS STORAGE   GIE AGSI+")
        tables_layout.addWidget(self.storage_label)
        tables_layout.addWidget(self.table, 1)

        self.chart = YearOverlayChart()
        self.hint = QtWidgets.QLabel(
            "Enter / double-click: that series' SEAS     "
            "KAUB SEAS YOY   KAUB HIST CANDLES D   EUSTOR SEAS YOY   DESTOR HIST NET     "
            "Kaub: LEVEL LOW HIGH LAST FLOW    storage: FULL TWH NET INJ WD CAP CONS")
        self.hint.setStyleSheet(f"color: {MUTED};")

        lower = QtWidgets.QWidget()
        lower_layout = QtWidgets.QVBoxLayout(lower)
        lower_layout.setContentsMargins(0, 0, 0, 0)
        lower_layout.addWidget(self.chart, 1)
        lower_layout.addWidget(self.hint)

        root = _split(QtCore.Qt.Orientation.Vertical, tables, lower, sizes=[440, 480])
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(top)
        layout.addWidget(root, 1)

    def _table(self, model, which: str) -> QtWidgets.QTableView:
        table = make_table(model)
        table.horizontalHeader().setStretchLastSection(False)
        table.activated.connect(lambda index, w=which: self._open_row(w, index))
        # Selection, not the current row: a table given focus or a fresh
        # model sets its current row by itself, which would repaint the
        # chart for a row nobody picked (FUND KAUB drawing EU storage).
        table.selectionModel().selectionChanged.connect(
            lambda selected, _deselected, w=which: self._on_selection(w, selected))
        return table

    # --- state --------------------------------------------------------------------
    def set_busy(self, busy: bool) -> None:
        self.sync_button.setEnabled(not busy)
        self.sync_button.setText("Syncing..." if busy else "Sync")

    def _info_text(self) -> str:
        if self.store is None:
            return self.error or "fundamentals database unavailable"
        parts = []
        gauge = self.store.sync_status("wsv_level")
        gauge_ok = [s["last_success"] for s in gauge.values() if s.get("last_success")]
        if gauge_ok:
            parts.append(f"gauges synced {max(gauge_ok):%d %b %H:%M} UTC")
        if not self.frame.empty:
            latest = self.frame["date"].max()
            parts.append(f"storage: gas day {latest:%a %d %b %Y}, {_regions(len(self.frame))}")
            note = not_reporting_note(self.frame)
            if note:
                parts.append(note)
        status = self.store.sync_status("gie_storage")
        successes = [s["last_success"] for s in status.values() if s.get("last_success")]
        if successes:
            parts.append(f"AGSI+ synced {max(successes):%d %b %H:%M} UTC")
        elif not load_api_key():
            parts.append("storage: no AGSI+ key (python -m finalterminal fund key)")
        return "   |   ".join(parts)

    # --- the screen -----------------------------------------------------------------
    def update_view(self, store, key, legs, args) -> str:
        if store is not None:
            self.store = store
        if self.store is None:
            self.model.set_frame(pd.DataFrame())
            self.level_model.set_frame(pd.DataFrame())
            self.chart.show_message(self.error or "fundamentals database unavailable")
            self.info.setText(self._info_text())
            return f"FUND  unavailable: {self.error}"

        self.frame = storage_overview(self.store)
        table = self.frame.copy()
        if not table.empty:
            table["gas_day"] = [f"{d:%d %b %Y}" for d in table["date"]]
        self.model.set_frame(table)

        self.levels = levels_overview(self.store)
        levels = self.levels.copy()
        if not levels.empty:
            levels["reading"] = [f"{t:%d %b %H:%M}" if pd.notna(t) else f"{d:%d %b}"
                                 for t, d in zip(levels["reading_at"], levels["date"])]
            levels["depth_m"] = levels["depth"] / 100.0
            levels["flag"] = ["BELOW RECORD LOW" if b else "" for b in levels["below_record"]]
        self.level_model.set_frame(levels)
        self.level_label.setVisible(not levels.empty)
        self.level_table.setVisible(not levels.empty)
        self.storage_label.setVisible(not table.empty)
        self.info.setText(self._info_text())

        if self.frame.empty and self.levels.empty:
            self.chart.show_message(HOW_TO_FILL)
            return "FUND  no data yet - see the screen"

        # `KAUB FUND` carries the series as its ticker, `FUND KAUB` (or
        # `FUND RHINE`) as an argument - either picks the row.
        wanted = next((f.key for f in (resolve_fundamental(t) for t in [*(legs or []),
                                                                         *(args or [])])
                       if f is not None), None)
        if wanted in set(self.levels.get("key", [])):
            self._select("levels", wanted)
        elif wanted in set(self.frame.get("key", [])):
            self._select("storage", wanted)
        elif not self.frame.empty:
            self._select("storage", self.frame.iloc[0]["key"])
        else:
            self._select("levels", self.levels.iloc[0]["key"])

        parts = []
        if not self.levels.empty:
            row = self.levels.iloc[0]
            parts.append(f"{row['key']} {row['latest']:,.0f} cm")
        if not self.frame.empty:
            parts.append(f"storage {_regions(len(self.frame))}, gas day "
                         f"{self.frame['date'].max():%Y-%m-%d}")
        return "FUND  " + "   ".join(parts)

    def _select(self, which: str, key: str) -> None:
        frame, table = (self.levels, self.level_table) if which == "levels" else (
            self.frame, self.table)
        row = int(frame.index[frame["key"] == key][0])
        other = self.table if which == "levels" else self.level_table
        other.clearSelection()
        self.current_key = None
        table.selectRow(row)
        if self.current_key != key:
            self._show_key(key)

    def _on_selection(self, which: str, selected) -> None:
        rows = sorted({index.row() for index in selected.indexes()})
        frame = self.levels if which == "levels" else self.frame
        if not rows or not 0 <= rows[0] < len(frame):
            return
        key = frame.iloc[rows[0]]["key"]
        if key == self.current_key:
            return
        (self.table if which == "levels" else self.level_table).clearSelection()
        self._show_key(key)

    def _show_key(self, key: str) -> None:
        if self.store is None:
            return
        fund = FUNDAMENTALS_BY_KEY[key]
        field = fund.spec.field(fund.spec.default_field)
        series = self.store.series(fund.dataset, fund.region, field.column)
        overlay = year_overlay(series, envelope_years=5, compare=2)
        attrs = overlay.attrs
        envelope = attrs.get("envelope_years", [])
        span = f"{envelope[0]}-{envelope[-1]}" if len(envelope) > 1 else "range"
        marks = chart_marks(self.store.references(fund.dataset, fund.region)) \
            if fund.dataset == "wsv_level" else None
        self.current_key = key
        self.chart.plot.setLabel("left", field.unit)
        self.chart.render(overlay, f"{fund.name} - {field.name}   {attrs.get('current_year')} vs "
                                   f"{', '.join(map(str, attrs.get('compare_years', [])))} "
                                   f"and the {span} range", marks=marks)

    def _open_row(self, which: str, index) -> None:
        frame = self.levels if which == "levels" else self.frame
        if frame.empty or not index.isValid():
            return
        self.command_requested.emit(f"{frame.iloc[index.row()]['key']} SEAS")

    def selected_key(self) -> str | None:
        return self.current_key
