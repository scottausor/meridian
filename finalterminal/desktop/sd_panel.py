"""SD: supply & demand - customs trade flows as stacked bars.

Pick a dataset (coal, LNG, met coke, petcoke), a product (coal type),
imports or exports, monthly or yearly, and a country - the six biggest
importers or exporters are one click away, any other is in the list -
and the bars show where its coal comes from (imports) or goes to
(exports): its six biggest partners over the window on screen, the rest
as Others. The partner checklist on the right chooses which partners get
their own bar segment; Top 6 resets it.

The table under the chart reads the latest period against the one before
and the same period a year earlier, and the year to date against last
year's same months. Data: fundamentals/trade.py.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ..fundamentals import trade
from .charts import ChartPanel
from .models import Column, FrameModel, make_table
from .panels import Panel, _split
from .theme import ACCENT, BORDER, MUTED, PANEL, TEXT
from .toggles import ToggleBar

PALETTE = ["#4dd0e1", "#ff9f1c", "#b388ff", "#3ddc84", "#ff8a65", "#f06292",
           "#9ccc65", "#ffd54f", "#64b5f6", "#a1887f", "#4db6ac", "#e57373"]
OTHERS_COLOUR = "#5c6370"
TOP_N = 6
STALE_MONTHS = 6            # a reporter this far behind the latest month is not "top"
WINDOWS = {"2Y": 2, "5Y": 5, "10Y": 10, "ALL": None}

DATASET_TOKENS = {"COAL": "coal", "LNG": "lng", "COKE": "metcoke", "METCOKE": "metcoke",
                  "MET-COKE": "metcoke", "PETCOKE": "petcoke", "PET": "petcoke",
                  "PETROLEUM": "petcoke"}
FLOW_TOKENS = {"IMPORTS": "imports", "IMPORT": "imports", "IMP": "imports", "IM": "imports",
               "EXPORTS": "exports", "EXPORT": "exports", "EXP": "exports", "EX": "exports"}
FREQ_TOKENS = {"MONTHLY": "M", "MONTHS": "M", "M": "M", "YEARLY": "Y", "YEARS": "Y",
               "ANNUAL": "Y", "Y": "Y"}


def _scale(total: pd.Series) -> tuple[float, str]:
    """Tonnes shown as Mt where a period reaches a million, else kt."""
    peak = float(total.max()) if not total.empty else 0.0
    return (1e6, "Mt") if peak >= 1e6 else (1e3, "kt")


def _period_label(stamp: pd.Timestamp, freq: str) -> str:
    return f"{stamp:%Y}" if freq == "Y" else f"{stamp:%b %y}"


class StackedBarChart(ChartPanel):
    """Periods along the bottom, one coloured segment per partner."""

    def __init__(self, parent=None):
        super().__init__(y_label="kt", x_label="", parent=parent)
        self._frame = pd.DataFrame()
        self._freq = "M"
        self._unit = "kt"

    def format_readout(self, x: float, y: float) -> str:
        if self._frame.empty:
            return ""
        index = min(max(int(round(x)), 0), len(self._frame) - 1)
        row = self._frame.iloc[index]
        parts = [f"{_period_label(self._frame.index[index], self._freq)}"]
        parts += [f"{name} {value:,.2f}" for name, value in row.items() if value > 0]
        parts.append(f"total {row.sum():,.2f} {self._unit}")
        return "   ".join(parts)

    def render(self, frame: pd.DataFrame, colours: dict, title: str, unit: str,
               freq: str) -> None:
        self.set_title(title)
        self._frame, self._freq, self._unit = frame, freq, unit
        if frame.empty or frame.to_numpy().sum() == 0:
            self.show_message("no trade in this window")
            return
        self.clear()
        self.plot.setLabel("left", unit)
        # No legend over the bars: the partner list beside the chart carries
        # each partner's colour, and a legend box hid the first years.
        x = np.arange(len(frame), dtype=float)
        bottom = np.zeros(len(frame))
        width = 0.8 if len(frame) < 60 else 0.9
        for name in frame.columns:
            height = frame[name].to_numpy(dtype=float)
            if not height.any():
                continue
            bars = pg.BarGraphItem(x=x, height=height, y0=bottom.copy(), width=width,
                                   brush=pg.mkBrush(colours.get(name, OTHERS_COLOUR)),
                                   pen=pg.mkPen("#0b0e11", width=0.5))
            self.plot.addItem(bars)
            bottom += height
        labels = [_period_label(p, freq) for p in frame.index]
        step = max(1, len(labels) // 14)
        if freq == "M":
            # Ticks on Januaries where there are many months, so years line up.
            ticks = [(i, labels[i]) for i, p in enumerate(frame.index)
                     if (len(labels) <= 28 and i % step == 0)
                     or (len(labels) > 28 and p.month == 1)]
        else:
            ticks = [(i, labels[i]) for i in range(0, len(labels), step)]
        self.plot.getAxis("bottom").setTicks([ticks])
        self.set_hover_series(x, bottom)
        self.plot.setXRange(-0.7, len(frame) - 0.3, padding=0)
        self.plot.setYRange(0, float(bottom.max()) * 1.08 if bottom.max() > 0 else 1, padding=0)


class SupplyDemandPanel(Panel):
    def __init__(self, store=None, error: str | None = None, settings=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.error = error
        self.settings = settings
        self.dataset = self._setting("sd/dataset", "coal")
        self.flow = self._setting("sd/flow", "imports")
        self.freq = self._setting("sd/freq", "M")
        self.window = self._setting("sd/window", "5Y")
        self.product: str | None = None
        self.reporter: str | None = None
        self.chosen: list[str] | None = None      # None: the top six, recomputed
        self._ranked: list[str] = []
        self._loading = False

        # --- controls -----------------------------------------------------------
        self.dataset_combo = QtWidgets.QComboBox()
        for code, spec in trade.TRADE_DATASETS.items():
            self.dataset_combo.addItem(spec.name, code)
        self.dataset_combo.activated.connect(lambda _i: self._on_dataset())
        self.product_combo = QtWidgets.QComboBox()
        self.product_combo.setMinimumWidth(230)
        self.product_combo.activated.connect(lambda _i: self._on_product())
        self.flow_bar = ToggleBar([("imports", "IMPORTS", "Imports by origin, from the "
                                    "importer's customs"),
                                   ("exports", "EXPORTS", "Exports by destination, from the "
                                    "exporter's customs")])
        self.flow_bar.chosen.connect(self._on_flow)
        self.freq_bar = ToggleBar([("M", "MONTHLY", "Monthly"), ("Y", "YEARLY", "Yearly")])
        self.freq_bar.chosen.connect(self._on_freq)
        self.window_bar = ToggleBar([(k, k, f"{k} on screen") for k in WINDOWS])
        self.window_bar.chosen.connect(self._on_window)
        self.reimport = QtWidgets.QPushButton("Re-import")
        self.reimport.setObjectName("sdButton")
        self.reimport.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.reimport.setToolTip("Read every workbook in supply-demand/ again (a few minutes)")

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(2, 0, 2, 2)
        heading = QtWidgets.QLabel("SUPPLY & DEMAND")
        heading.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        top.addWidget(heading)
        top.addSpacing(10)
        top.addWidget(self.dataset_combo)
        top.addWidget(self.product_combo)
        top.addWidget(self.flow_bar)
        top.addWidget(self.freq_bar)
        top.addWidget(self.window_bar)
        top.addStretch()
        top.addWidget(self.reimport)

        self.reporter_label = QtWidgets.QLabel("Top importers")
        self.reporter_label.setStyleSheet(f"color: {MUTED};")
        self.reporter_buttons_box = QtWidgets.QHBoxLayout()
        self.reporter_buttons_box.setSpacing(4)
        self.reporter_buttons: dict[str, QtWidgets.QPushButton] = {}
        self.reporter_combo = QtWidgets.QComboBox()
        self.reporter_combo.setMinimumWidth(240)
        self.reporter_combo.activated.connect(
            lambda i: self.set_reporter(self.reporter_combo.itemData(i)))
        second = QtWidgets.QHBoxLayout()
        second.setContentsMargins(2, 0, 2, 4)
        second.addWidget(self.reporter_label)
        second.addLayout(self.reporter_buttons_box)
        second.addSpacing(12)
        second.addWidget(QtWidgets.QLabel("Country"))
        second.addWidget(self.reporter_combo)
        second.addStretch()

        self.chart = StackedBarChart()
        self.table_model = FrameModel([Column("partner", "Partner", "text")])
        self.table = make_table(self.table_model, stretch_column=0)
        self.table.horizontalHeader().setStretchLastSection(False)

        self.partner_title = QtWidgets.QLabel("ORIGINS")
        self.partner_title.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        self.partner_list = QtWidgets.QListWidget()
        self.partner_list.itemChanged.connect(self._on_partner_checked)
        self.top_button = QtWidgets.QPushButton(f"Top {TOP_N}")
        self.clear_button = QtWidgets.QPushButton("None")
        for button in (self.top_button, self.clear_button):
            button.setObjectName("sdButton")
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.top_button.clicked.connect(self._top_partners)
        self.clear_button.clicked.connect(self._no_partners)
        side = QtWidgets.QWidget()
        side_layout = QtWidgets.QVBoxLayout(side)
        side_layout.setContentsMargins(4, 0, 0, 0)
        side_layout.addWidget(self.partner_title)
        side_layout.addWidget(self.partner_list, 1)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.top_button)
        buttons.addWidget(self.clear_button)
        side_layout.addLayout(buttons)

        self.note = QtWidgets.QLabel("")
        self.note.setStyleSheet(f"color: {MUTED};")
        self.note.setWordWrap(True)

        left = _split(QtCore.Qt.Orientation.Vertical, self.chart, self.table, sizes=[560, 300])
        body = _split(QtCore.Qt.Orientation.Horizontal, left, side, sizes=[1320, 280])
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(top)
        layout.addLayout(second)
        layout.addWidget(body, 1)
        layout.addWidget(self.note)
        self.setStyleSheet(f"""
            QPushButton#sdButton, QPushButton#sdReporter {{ background-color: {PANEL};
                color: {MUTED}; border: 1px solid {BORDER}; padding: 3px 9px; font-size: 11px; }}
            QPushButton#sdButton:hover, QPushButton#sdReporter:hover {{
                border: 1px solid {ACCENT}; color: {ACCENT}; }}
            QPushButton#sdReporter:checked {{ border: 1px solid {ACCENT}; color: {ACCENT};
                background-color: #1a1e24; }}""")

    # --- settings ------------------------------------------------------------------------
    def _setting(self, name: str, default: str) -> str:
        if self.settings is None:
            return default
        value = self.settings.value(name, default)
        return value if isinstance(value, str) else default

    def _remember(self) -> None:
        if self.settings is not None:
            for name, value in (("dataset", self.dataset), ("flow", self.flow),
                                ("freq", self.freq), ("window", self.window)):
                self.settings.setValue(f"sd/{name}", value)

    # --- the command line ---------------------------------------------------------------
    def update_view(self, store, key, legs, args) -> str:
        if store is not None:
            self.store = store
        if self.store is None:
            self.chart.show_message(self.error or "fundamentals database unavailable")
            return f"SD  unavailable: {self.error}"
        words = []
        for token in args or []:
            upper = token.upper()
            if upper in DATASET_TOKENS:
                self._set_dataset(DATASET_TOKENS[upper])
            elif upper in FLOW_TOKENS:
                self.flow, self.chosen = FLOW_TOKENS[upper], None
            elif upper in FREQ_TOKENS:
                self.freq = FREQ_TOKENS[upper]
            elif upper.endswith("Y") and upper[:-1].isdigit() or upper.isdigit():
                # The nearest window on the toggle at least that long: SD 3 -> 5Y.
                years = int(upper.rstrip("Y"))
                self.window = next((k for k, v in WINDOWS.items() if v and v >= years), "ALL")
            elif upper == "ALL":
                self.window = "ALL"
            else:
                words.append(token)
        if words:
            wanted = " ".join(words).lower()
            names = list(trade.reporters(self.store, self.dataset, self.flow,
                                         self._product())["reporter"])
            match = next((n for n in names if n.lower() == wanted), None) or \
                next((n for n in names if n.lower().startswith(wanted)), None)
            if match:
                self.reporter, self.chosen = match, None
        return self.reload()

    def _set_dataset(self, code: str) -> None:
        if code != self.dataset:
            self.dataset, self.product, self.reporter, self.chosen = code, None, None, None

    def _product(self) -> str:
        return self.product or trade.TRADE_DATASETS[self.dataset].all_label

    # --- reacting to the controls -----------------------------------------------------------
    def _on_dataset(self) -> None:
        self._set_dataset(self.dataset_combo.currentData())
        self.status.emit(self.reload())

    def _on_product(self) -> None:
        self.product, self.chosen = self.product_combo.currentText(), None
        self.status.emit(self.reload())

    def _on_flow(self, flow: str) -> None:
        if flow != self.flow:
            self.flow, self.reporter, self.chosen = flow, None, None
        self.status.emit(self.reload())

    def _on_freq(self, freq: str) -> None:
        self.freq = freq
        self.status.emit(self.reload())

    def _on_window(self, window: str) -> None:
        self.window = window
        self.status.emit(self.reload())

    def set_reporter(self, reporter: str | None) -> None:
        if reporter:
            self.reporter, self.chosen = reporter, None
            self.status.emit(self.reload())

    def _top_partners(self) -> None:
        self.chosen = None
        self.status.emit(self.reload())

    def _no_partners(self) -> None:
        self.chosen = []
        self.status.emit(self.reload())

    def _on_partner_checked(self, item) -> None:
        if self._loading:
            return
        self.chosen = [self.partner_list.item(i).text() for i in range(self.partner_list.count())
                       if self.partner_list.item(i).checkState() == QtCore.Qt.CheckState.Checked]
        # Keep the chart's order: biggest first, as ranked.
        self.chosen.sort(key=lambda n: self._ranked.index(n) if n in self._ranked else 999)
        self.status.emit(self.reload())

    # --- drawing ------------------------------------------------------------------------------
    def reload(self) -> str:
        self._loading = True
        try:
            return self._reload()
        finally:
            self._loading = False

    def _reload(self) -> str:
        self._remember()
        spec = trade.TRADE_DATASETS[self.dataset]
        self.dataset_combo.setCurrentIndex(self.dataset_combo.findData(self.dataset))
        self.flow_bar.show_options(["imports", "exports"], self.flow)
        self.freq_bar.show_options(["M", "Y"], self.freq)
        self.window_bar.show_options(list(WINDOWS), self.window)

        products = trade.products(self.store, self.dataset)
        if not products:
            self.chart.show_message(
                "Nothing imported yet for this dataset. The workbooks in supply-demand/ are "
                "read on the next fundamentals sync (Ctrl+R on FUND), or now: Re-import.")
            self.table_model.set_frame(pd.DataFrame())
            self.partner_list.clear()
            return f"SD  {spec.name}  (not imported yet)"
        if self.product not in products:
            self.product = None
        self.product_combo.clear()
        self.product_combo.addItems(products)
        self.product_combo.setCurrentText(self._product())
        self.product_combo.setVisible(len(products) > 1)

        ranking = trade.reporters(self.store, self.dataset, self.flow, self._product())
        if ranking.empty:
            self.chart.show_message("no reporters for this product")
            return f"SD  {spec.name}  {self._product()}  (no data)"
        newest = pd.Timestamp(ranking["last"].max())
        ranking["current"] = pd.to_datetime(ranking["last"]) >= newest - pd.DateOffset(
            months=STALE_MONTHS)
        top = list(ranking[ranking["current"]]["reporter"].head(TOP_N))
        if self.reporter not in set(ranking["reporter"]):
            self.reporter = top[0] if top else ranking["reporter"].iloc[0]
        self._fill_reporters(ranking, top)

        start = None
        years = WINDOWS.get(self.window)
        first_cov, last_cov = trade.coverage(self.store, self.dataset, self.flow, self.freq,
                                             self.reporter)
        partners, total = trade.flows(self.store, self.dataset, self.flow, self.freq,
                                      self.reporter, self._product())
        if partners.empty and total.empty:
            self.chart.show_message(f"no {self._product()} {self.flow} reported by "
                                    f"{self.reporter} {'monthly' if self.freq == 'M' else 'yearly'}")
            self.table_model.columns = [Column("partner", "Partner", "text")]
            self.table_model.set_frame(pd.DataFrame())
            self.partner_list.clear()
            return f"SD  {self.reporter}  {self._product()}  (no data)"
        # Every period the reporter covers, zero where nothing moved; none
        # past its last report, which would read as a collapse to zero.
        index = total.index
        if first_cov is not None and last_cov is not None:
            freq = "MS" if self.freq == "M" else "YS"
            index = pd.date_range(pd.Timestamp(first_cov), pd.Timestamp(last_cov), freq=freq)
        partners = partners.reindex(index, fill_value=0.0)
        total = total.reindex(index, fill_value=0.0)
        if years:
            start = index.max() - pd.DateOffset(years=years) + (
                pd.DateOffset(months=1) if self.freq == "M" else pd.DateOffset(years=1))
            partners, total = partners[partners.index >= start], total[total.index >= start]

        self._ranked = trade.ranked_partners(partners)
        if self.chosen is None:
            chosen = self._ranked[:TOP_N]
        else:
            chosen = [p for p in self.chosen if p in self._ranked]
        stacked = trade.stack(partners, total, chosen)
        colours = {name: PALETTE[i % len(PALETTE)] for i, name in enumerate(self._ranked)}
        colours["Others"] = OTHERS_COLOUR
        divisor, unit = _scale(total)
        what = "origin" if self.flow == "imports" else "destination"
        title = (f"{self.reporter}  {self._product()} {self.flow} by {what}   "
                 f"{'monthly' if self.freq == 'M' else 'yearly'}, {unit}")
        self.chart.render(stacked / divisor, colours, title, unit, self.freq)
        self._fill_partners(chosen, colours)
        self._fill_table(stacked / divisor, unit, last_cov)

        # The monthly data's last month says how current a reporter is; the
        # yearly sheets stop at the last complete year.
        _, last_month = trade.coverage(self.store, self.dataset, self.flow, "M", self.reporter)
        through = (f"{pd.Timestamp(last_month):%b %Y}" if last_month is not None else
                   f"{pd.Timestamp(last_cov):%Y}" if last_cov is not None else "?")
        if self.freq == "Y" and last_cov is not None:
            through += f" (yearly figures to {pd.Timestamp(last_cov):%Y})"
        loaded = trade.datasets_loaded(self.store)
        imported = loaded[loaded["dataset"] == self.dataset]
        stamp = (f", imported {pd.Timestamp(imported['imported_at'].iloc[0]):%d %b %Y}"
                 if not imported.empty else "")
        source = "importer" if self.flow == "imports" else "exporter"
        self.note.setText(
            f"McCloskey / Global Trade Tracker customs data ({source}'s own customs), tonnes. "
            f"{self.reporter} reports to {through}{stamp}. Others = the reporter's total less "
            f"the partners ticked on the right."
            + (f"  {self._product()} is the sum of the individual types."
               if self._product() == spec.all_label and not spec.single else ""))
        return (f"SD  {spec.name}  {self._product()}  {self.reporter} {self.flow}  "
                f"{'monthly' if self.freq == 'M' else 'yearly'}  {self.window}")

    def _fill_reporters(self, ranking: pd.DataFrame, top: list[str]) -> None:
        self.reporter_label.setText("Top importers" if self.flow == "imports" else "Top exporters")
        while self.reporter_buttons_box.count():
            widget = self.reporter_buttons_box.takeAt(0).widget()
            if widget is not None:
                # Gone now, not when Qt gets round to the deletion: until
                # then the old buttons stayed drawn under the new ones.
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.reporter_buttons = {}
        for name in top:
            button = QtWidgets.QPushButton(name)
            button.setObjectName("sdReporter")
            button.setCheckable(True)
            button.setChecked(name == self.reporter)
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            # Sized to its own text: the panel's smaller button font is applied
            # after the size is worked out, which let names run into each other.
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(name) + 26)
            button.clicked.connect(lambda _c=False, n=name: self.set_reporter(n))
            self.reporter_buttons_box.addWidget(button)
            self.reporter_buttons[name] = button
        self.reporter_combo.clear()
        newest = pd.Timestamp(ranking["last"].max())
        for row in ranking.itertuples():
            last = pd.Timestamp(row.last)
            label = row.reporter if last >= newest - pd.DateOffset(months=STALE_MONTHS) \
                else f"{row.reporter}  (to {last:%b %Y})"
            self.reporter_combo.addItem(label, row.reporter)
        self.reporter_combo.setCurrentIndex(max(self.reporter_combo.findData(self.reporter), 0))

    def _fill_partners(self, chosen: list[str], colours: dict) -> None:
        self.partner_title.setText("ORIGINS" if self.flow == "imports" else "DESTINATIONS")
        self.partner_list.clear()
        for name in self._ranked:
            item = QtWidgets.QListWidgetItem(name)
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.CheckState.Checked if name in chosen
                               else QtCore.Qt.CheckState.Unchecked)
            swatch = QtGui.QPixmap(10, 10)
            swatch.fill(QtGui.QColor(colours.get(name, OTHERS_COLOUR) if name in chosen
                                     else OTHERS_COLOUR))
            item.setIcon(QtGui.QIcon(swatch))
            self.partner_list.addItem(item)

    def _fill_table(self, stacked: pd.DataFrame, unit: str, last_cov) -> None:
        """Latest period against the previous one and a year earlier; the
        year to date against last year's same months."""
        if stacked.empty:
            self.table_model.set_frame(pd.DataFrame())
            return
        frame = stacked.copy()
        frame["Total"] = frame.sum(axis=1)
        latest = frame.index.max()
        fmt = "{:,.2f}" if unit == "Mt" else "{:,.0f}"
        if self.freq == "M":
            previous = latest - pd.DateOffset(months=1)
            year_ago = latest - pd.DateOffset(years=1)
            ytd = frame[(frame.index.year == latest.year) & (frame.index <= latest)].sum()
            ytd_ly = frame[(frame.index.year == latest.year - 1)
                           & (frame.index.month <= latest.month)].sum()
            rows = pd.DataFrame({
                "partner": frame.columns,
                "latest": frame.loc[latest].to_numpy(),
                "previous": frame.loc[previous].to_numpy() if previous in frame.index else np.nan,
                "year_ago": frame.loc[year_ago].to_numpy() if year_ago in frame.index else np.nan,
                "ytd": ytd.to_numpy(),
                "ytd_ly": ytd_ly.to_numpy() if (frame.index.year == latest.year - 1).any() else np.nan,
            })
            rows["yoy"] = 100.0 * (rows["latest"] / rows["year_ago"] - 1.0)
            rows["ytd_pct"] = 100.0 * (rows["ytd"] / rows["ytd_ly"] - 1.0)
            columns = [Column("partner", "Partner", "text"),
                       Column("latest", f"{latest:%b %y} {unit}", "num", fmt),
                       Column("previous", f"{previous:%b %y}", "num", fmt),
                       Column("year_ago", f"{year_ago:%b %y}", "num", fmt),
                       Column("yoy", "YoY %", "signed", "{:+,.1f}%"),
                       Column("ytd", f"YTD {latest:%y} (to {latest:%b})", "num", fmt),
                       Column("ytd_ly", f"YTD {latest.year - 1 - 2000:02d}", "num", fmt),
                       Column("ytd_pct", "YTD %", "signed", "{:+,.1f}%")]
        else:
            previous = latest - pd.DateOffset(years=1)
            # Part year only if the monthly data stops inside the latest year
            # shown - the yearly sheets themselves end at complete years.
            month_last = self._last_month()
            partial = (month_last is not None and month_last.year == latest.year
                       and month_last.month < 12)
            rows = pd.DataFrame({
                "partner": frame.columns,
                "latest": frame.loc[latest].to_numpy(),
                "previous": frame.loc[previous].to_numpy() if previous in frame.index else np.nan,
            })
            rows["change"] = 100.0 * (rows["latest"] / rows["previous"] - 1.0)
            label = f"{latest:%Y}" + (" YTD" if partial else "")
            columns = [Column("partner", "Partner", "text"),
                       Column("latest", f"{label} {unit}", "num", fmt),
                       Column("previous", f"{previous:%Y}", "num", fmt),
                       Column("change", "Change %" + (" (part year)" if partial else ""),
                              "signed", "{:+,.1f}%")]
        window_total = frame.sum()
        rows["share"] = 100.0 * window_total.to_numpy() / window_total["Total"] \
            if window_total["Total"] else np.nan
        columns.append(Column("share", "Share of window", "num", "{:,.1f}%"))
        self.table_model.columns = columns
        self.table_model.set_frame(rows.replace([np.inf, -np.inf], np.nan))

    def _last_month(self) -> pd.Timestamp | None:
        """The reporter's last month of monthly data."""
        _, last = trade.coverage(self.store, self.dataset, self.flow, "M", self.reporter)
        return pd.Timestamp(last) if last is not None else None
