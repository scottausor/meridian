"""One widget per terminal function.

Each panel owns its charts and tables and exposes `update_view(...)`.
The analytics come straight from `commodex.analytics` - identical to
what the terminal build renders, just drawn with real vectors.
"""
from __future__ import annotations

import pandas as pd
from PySide6 import QtCore, QtWidgets

from ..analytics import (
    FreightMatrix,
    current_vs_seasonal,
    curve_shift,
    describe_curve,
    detrended_seasonal_index,
    fit_curve,
    history_stats,
    hub_spread,
    monitor_frame,
    netback_table,
    price_history,
    prompt_prices,
    return_distribution,
    reverse_netback_table,
    seasonal_envelope,
    spread_matrix,
    spread_stats,
)
from ..analytics.curve import on_calendar, strip
from ..analytics.periods import PERIODS, Period, from_setting, parse_period, window as period_window
from ..analytics.seasonality import (
    MONTH_ABBR,
    overlay_monthly,
    overlay_summary,
    return_horizon,
    year_overlay,
)
from ..core.command import FUNCTION_HELP
from ..core.contracts import contract_spec
from ..core.symbols import INSTRUMENTS_BY_KEY, board_family, listed_key, market_pair
from ..core.tenor import maturity_label, parse_tenor_token
from ..core.units import mmbtu_per_tonne, mwh_per_tonne, usd_per_mmbtu
from ..data.strips import strip_summary
from ..fundamentals.service import STATUS_TEXT
from .analysis_chart import AnalysisChart
from .charts import (
    CurveChart,
    CurveShiftChart,
    DetrendedChart,
    SeasonalChart,
    TimeSeriesChart,
    YearOverlayChart,
)
from .models import (
    Column,
    FrameModel,
    Metric,
    MetricModel,
    PercentileDelegate,
    make_table,
)
from .theme import ACCENT, MUTED, NEGATIVE, POSITIVE, TEXT
from .toggles import ToggleBar

# Which board draws an index's curve: CRV's toggle, or typed (`API4 CRV Q`).
BOARD_TOKENS = {"M": "M", "MONTHLY": "M", "MONTHS": "M",
                "Q": "Q", "QUARTERLY": "Q", "QUARTERS": "Q", "QTR": "Q",
                "Y": "Y", "YEARLY": "Y", "CAL": "Y", "CALS": "Y", "YEARS": "Y"}
BOARD_TEXT = {"M": "MONTHLY", "Q": "QUARTERLY", "Y": "YEARLY"}

# HIST and SEAS on a market with two sources (GOLD: Yahoo's front month
# since 2000, and the eSignal GC board's own record): which one to draw.
SOURCE_TOKENS = {"YAHOO": "yahoo", "YH": "yahoo",
                 "ESIGNAL": "esignal", "BOARD": "esignal", "ES": "esignal"}
PERIOD_TEXT = {"1M": "the last month", "3M": "the last three months",
               "6M": "the last six months", "YTD": "this year so far",
               "1Y": "the last year", "2Y": "the last two years",
               "5Y": "the last five years", "ALL": "the whole history"}
assert tuple(PERIOD_TEXT) == PERIODS
SOURCE_OPTIONS = [("yahoo", "YAHOO", "Yahoo's front-month series - daily since 2000"),
                  ("esignal", "BOARD", "The futures board's curve history - Bloomberg's "
                                       "generics up to 2026-10-15, the eSignal capture since")]


def _source_choice(key: str, args, settings, setting: str) -> tuple[str, str | None]:
    """(the key to draw, "yahoo" / "esignal") for a two-source market; the
    key itself and None for any other. Typed wins (and sticks); the board's
    own key (GC) means the board; otherwise the last choice, Yahoo first."""
    pair = market_pair(key)
    if pair is None:
        return key, None
    typed = next((SOURCE_TOKENS[a.upper()] for a in args if a.upper() in SOURCE_TOKENS), None)
    if typed:
        source = typed
        if settings is not None:
            settings.setValue(setting, source)
    elif key == pair[1]:
        source = "esignal"
    else:
        remembered = settings.value(setting, "yahoo") if settings is not None else "yahoo"
        source = remembered if remembered in ("yahoo", "esignal") else "yahoo"
    return (pair[0] if source == "yahoo" else pair[1]), source


def _fmt(value, spec: str = "{:,.2f}") -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "--"
    text = spec.format(value)
    if text.startswith("-") and not text.strip("-+0.,%"):
        # Float noise below the shown precision (a spread of -1e-14): no "-0.000".
        text = spec.format(0.0)
    return text


def _sign_colour(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return MUTED
    if abs(value) < 1e-9:
        return MUTED
    return POSITIVE if value > 0 else NEGATIVE if value < 0 else MUTED


def _unit_label(key: str) -> str:
    """The instrument's own price unit, for a chart axis.

    The charts were built when every instrument was coal and hard-coded
    USD/t; Brent is USD/bbl, gold USD/troy oz and corn US cents/bushel.
    """
    instrument = INSTRUMENTS_BY_KEY.get(key)
    return instrument.price_unit if instrument else ""


def _series_meta(store):
    """What a fundamental series says about itself, or None for a price.

    HIST and SEAS are handed a FundamentalView instead of the price store
    for `EUSTOR` and friends (fundamentals/view.py); it carries the unit
    and whether comparisons are differences (pp) or percentage changes.
    """
    return getattr(store, "series_meta", None)


def _diff(value, unit: str) -> str:
    return "--" if value is None or pd.isna(value) else f"{value:+,.2f} {unit}"


def _split(orientation, *widgets, sizes=None) -> QtWidgets.QSplitter:
    splitter = QtWidgets.QSplitter(orientation)
    for widget in widgets:
        splitter.addWidget(widget)
    if sizes:
        splitter.setSizes(sizes)
    return splitter


class Panel(QtWidgets.QWidget):
    """Base panel. `title` is shown in the window's status line.

    `status` lets a panel speak to the command line when something on it
    changes without a command - a toggle, a drawing tool.
    """

    title = ""
    status = QtCore.Signal(str)

    def update_view(self, store, key: str, legs: list[str], args: list[str]) -> str:
        raise NotImplementedError


# --- MON ----------------------------------------------------------------
class MonitorPanel(Panel):
    COLUMNS = [
        Column("key", "Ticker", "text"),
        Column("name", "Instrument", "text"),
        Column("unit", "Unit", "text"),
        Column("spot", "Spot", "num", "{:,.3f}"),
        # Where the day is now, against where it opened - from the latest
        # 15-minute poll of the front contract.
        Column("last_price", "Last", "num", "{:,.3f}"),
        Column("today_pct", "Today %", "signed", "{:+,.2f}%"),
        # Only where a tonne adds something: copper in USD/lb, the grains
        # in cents/bushel. Blank for coal (already /t) and for gold (/oz).
        Column("per_tonne", "USD/t", "num", "{:,.2f}"),
        Column("change", "1D", "signed", "{:+,.3f}"),
        Column("m1", "Front", "num", "{:,.3f}"),
        Column("front_spread", "Front spd", "signed", "{:+,.3f}"),
        Column("gap", "Gap m", "num", "{:,.0f}"),
        Column("structure", "Structure", "text"),
        Column("roll", "Roll % ann", "signed", "{:+,.2f}"),
        Column("seasonal_pctile", "Seasonal %ile", "pct", width=180),
        Column("date", "As of", "text"),
        # Which contract "Last" is, and when it was polled - on a roll day
        # the front contract can differ from the one Spot opened on.
        Column("polled", "Last from", "text"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = FrameModel(self.COLUMNS)
        self.table = make_table(self.model,
                                {[c.key for c in self.COLUMNS].index("seasonal_pctile"):
                                 PercentileDelegate()}, stretch_column=1)
        note = QtWidgets.QLabel(
            "Spot is the first listed contract and Front the next - the "
            "historical workbooks' convention - and every price is the day's "
            "open (the previous settlement). 1D is the change in Front. "
            "Seasonal percentile ranks spot against the same calendar month "
            "over 10 years. F6 (DAY) shows today's move since the open.")
        note.setObjectName("note")
        note.setWordWrap(True)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.table, 1)
        layout.addWidget(note)

    def update_view(self, store, key, legs, args) -> str:
        self.model.set_frame(monitor_frame(store))
        return "MON  watchlist"


# --- CRV ----------------------------------------------------------------
class CurvePanel(Panel):
    LADDER = [
        Column("maturity", "Tenor", "text"),
        Column("last", "Price"),
        Column("step", "Step", "signed", "{:+,.2f}"),
        Column("vs_front", "vs M1", "signed", "{:+,.2f}"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last = None                     # (store, family, args) for the toggle
        self.board = "M"
        self.toggle = ToggleBar([(c, BOARD_TEXT[c], f"The index's {BOARD_TEXT[c].lower()} "
                                                    f"board   (CRV {c})") for c in "MQY"])
        self.toggle.chosen.connect(self.set_board)
        self.curve_chart = CurveChart()
        self.shift_chart = CurveShiftChart()
        self.metric_model = MetricModel()
        self.metric_table = make_table(self.metric_model, stretch_column=0)
        self.metric_table.horizontalHeader().setVisible(False)
        self.ladder_model = FrameModel(self.LADDER)
        self.ladder_table = make_table(self.ladder_model)

        # The contract summary: prompt month to Cal +1, off the boards.
        self.summary_label = QtWidgets.QLabel("CONTRACT SUMMARY")
        self.summary_label.setStyleSheet(f"color: {ACCENT}; font-weight: bold; padding: 2px;")
        self.summary_model = FrameModel(self._summary_columns(2))
        self.summary_table = make_table(self.summary_model)
        self.summary_table.horizontalHeader().setStretchLastSection(False)
        self.summary_note = QtWidgets.QLabel("")
        self.summary_note.setStyleSheet(f"color: {MUTED}; padding: 2px;")
        self.summary_note.setWordWrap(True)
        self.summary_box = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(self.summary_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(self.summary_label)
        box.addWidget(self.summary_table, 1)
        box.addWidget(self.summary_note)

        self.right_split = _split(QtCore.Qt.Orientation.Vertical,
                                  self.metric_table, self.ladder_table,
                                  sizes=[400, 400])
        top = _split(QtCore.Qt.Orientation.Horizontal,
                     self.curve_chart, self.right_split, sizes=[720, 400])
        bottom = _split(QtCore.Qt.Orientation.Horizontal,
                        self.summary_box, self.shift_chart, sizes=[640, 480])
        root = _split(QtCore.Qt.Orientation.Vertical,
                      top, bottom, sizes=[500, 320])

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.toggle)
        layout.addWidget(root)

    def set_board(self, code: str) -> None:
        """The toggle: the same index's curve from another of its boards."""
        if self._last is None:
            return
        store, family, args = self._last
        self.status.emit(self._render(store, family, code, args))

    def update_view(self, store, key, legs, args) -> str:
        family = board_family(key) or {"M": key}
        own = next((code for code, board in family.items() if board == key), "M")
        typed = next((BOARD_TOKENS[a.upper()] for a in args
                      if BOARD_TOKENS.get(a.upper()) in family), None)
        return self._render(store, family, typed or own, args)

    def _render(self, store, family: dict, code: str, args) -> str:
        self._last = (store, family, list(args))
        self.board = code if code in family else "M"
        self.toggle.show_options(list(family), self.board)
        unit = {"M": "months", "Q": "quarters", "Y": "years"}[self.board]
        for chart in (self.curve_chart, self.shift_chart):
            chart.plot.setLabel("bottom", f"{unit} forward")
        label = self._render_curve(store, family[self.board], args)
        if len(family) > 1:
            label = label.replace(f"CRV  {family[self.board]}",
                                  f"CRV  {family['M']} {BOARD_TEXT[self.board].lower()}", 1)
        elif listed_key(family["M"]) != family["M"]:
            # GOLD's curve is its eSignal board's: say which.
            label = label.replace(f"CRV  {family['M']}",
                                  f"CRV  {listed_key(family['M'])} ({family['M']})", 1)
        return label

    def _board_labels(self, ladder: pd.DataFrame, date) -> pd.DataFrame:
        """Name a quarterly or yearly board's tenors by their contract. The
        quarterly board's front is the current quarter and the yearly
        board's next year (2026-10-01: Q4-26, Cal-27), so position n is n
        quarters or years on."""
        if self.board == "M" or ladder.empty:
            return ladder
        out = ladder.copy()
        day = pd.Timestamp(date)
        if self.board == "Q":
            start = day.to_period("Q").to_timestamp()
            out["maturity"] = [
                f"Q{(m.month - 1) // 3 + 1}-{m:%y}"
                for m in (start + pd.DateOffset(months=3 * int(r)) for r in out["maturity_rank"])]
        else:
            out["maturity"] = [f"Cal-{(day.year + 1 + int(r)) % 100:02d}"
                               for r in out["maturity_rank"]]
        return out

    def _render_curve(self, store, key, args) -> str:
        method = next((a.lower() for a in args
                       if a.lower() in ("linear", "pchip", "cubic", "ns")), "pchip")
        instrument = INSTRUMENTS_BY_KEY.get(key)
        if instrument is not None and instrument.is_monthly_price:
            self.curve_chart.show_message(
                f"{key} has no futures market, so no curve: it is the "
                f"{instrument.exchange}'s monthly average price - HIST and SEAS show it")
            self.metric_model.set_metrics([])
            self.ladder_model.set_frame(pd.DataFrame())
            return f"CRV  {key}  (no curve: monthly price - see HIST)"
        curve = store.curve_on(key)
        if self.board == "M" and not curve.empty and hasattr(store, "contract_months"):
            # By calendar month where the contracts are known: corn's Dec->Mar
            # is three months, not one (analytics/curve.py, on_calendar).
            curve = on_calendar(curve, store.contract_months(key, curve["date"].iloc[0]))
        if curve.empty:
            self.curve_chart.show_message(f"no curve data for {key}")
            self.metric_model.set_metrics([])
            self.ladder_model.set_frame(pd.DataFrame())
            return f"CRV  {key}  (no data)"

        date = curve["date"].iloc[0]
        shape = describe_curve(curve, key, date)

        fitted = None
        if shape.points >= 4:
            try:
                fitted = fit_curve(curve, method=method)
            except (ValueError, RuntimeError):
                fitted = None

        self.curve_chart.plot.setLabel("left", _unit_label(key))
        self.curve_chart.render(curve, key, fitted, method)
        self.shift_chart.render(curve_shift(store.curve_history(key), asof=date), key)

        self.metric_model.set_metrics([
            Metric("Spot (cash)", _fmt(shape.spot)),
            Metric("M1 (prompt)", _fmt(shape.front), ACCENT),
            Metric("Spot vs M1", _fmt(shape.spot_vs_m1, "{:+,.2f}"),
                   _sign_colour(shape.spot_vs_m1)),
            Metric(f"Back (M{shape.back_rank})", _fmt(shape.back)),
            Metric("Structure", shape.structure, ACCENT),
            Metric("Slope M1->back", _fmt(shape.slope_abs, "{:+,.2f}"),
                   _sign_colour(shape.slope_abs)),
            Metric("Slope annualised", _fmt(shape.annualised_slope_pct, "{:+,.2f}%"),
                   _sign_colour(shape.annualised_slope_pct)),
            Metric("Calendar spreads", "", ACCENT, is_header=True),
            Metric("M1-M2", _fmt(shape.m1_m2, "{:+,.2f}"), _sign_colour(shape.m1_m2)),
            Metric("M1-M6", _fmt(shape.m1_m6, "{:+,.2f}"), _sign_colour(shape.m1_m6)),
            Metric("M1-M12", _fmt(shape.m1_m12, "{:+,.2f}"), _sign_colour(shape.m1_m12)),
            Metric("Roll", "", ACCENT, is_header=True),
            Metric("Roll yield", _fmt(shape.roll_yield_pct, "{:+,.3f}%/mo"),
                   _sign_colour(shape.roll_yield_pct)),
            Metric("Roll annualised", _fmt(shape.roll_yield_ann_pct, "{:+,.2f}%"),
                   _sign_colour(shape.roll_yield_ann_pct)),
            Metric("Contango share",
                   _fmt(shape.contango_share * 100 if shape.contango_share else None,
                        "{:,.0f}%")),
            Metric("Tenors quoted", _fmt(shape.points, "{:,.0f}")),
            Metric("Fit", f"{method}"),
        ])

        ladder = self._board_labels(strip(curve).copy(), date)
        if not ladder.empty:
            front = ladder["last"].iloc[0]
            ladder["step"] = ladder["last"].diff()
            ladder["vs_front"] = ladder["last"] - front
        self.ladder_model.set_frame(ladder)
        self._fit_metrics_to_content()
        self._render_summary(store, key)
        return f"CRV  {key}  {pd.Timestamp(date):%Y-%m-%d}  fit={method}"

    @staticmethod
    def _summary_columns(decimals: int) -> list[Column]:
        number = "{:,.%df}" % decimals
        return [
            Column("tenor", "Tenor", "text"),
            Column("contract", "Contract", "text"),
            Column("last", "Last", "num", number),
            Column("move", "Chg", "signed", "{:+,.%df}" % decimals),
            Column("move_pct", "Chg %", "signed", "{:+,.2f}%"),
            Column("open", "Open", "num", number),
            Column("time", "Board time", "text"),
            Column("source", "From", "text"),
        ]

    def _render_summary(self, store, key: str) -> None:
        summary = strip_summary(store, key) if hasattr(store, "sql") else None
        self.summary_box.setVisible(summary is not None)
        if summary is None:
            return
        family = summary.family
        if summary.empty:
            self.summary_model.set_frame(pd.DataFrame())
            self.summary_label.setText(f"CONTRACT SUMMARY   {family.monthly}")
            self.summary_note.setText("no board polled yet - REFRESH (Ctrl+R) fetches them")
            return
        table = summary.table
        # Henry Hub at 2.974 and TTF at 73.015 need three places; coal does not.
        decimals = 3 if table["last"].abs().max() < 100 else 2
        self.summary_model.columns = self._summary_columns(decimals)
        self.summary_model.set_frame(table)
        boards = " / ".join(b for b in (family.monthly, family.quarterly, family.yearly) if b)
        self.summary_label.setText(
            f"CONTRACT SUMMARY   {boards}   {_unit_label(family.monthly)}   "
            f"as of {summary.polled:%a %d %b %H:%M}" if summary.polled is not None
            else f"CONTRACT SUMMARY   {boards}")
        self.summary_note.setText(
            "Quarters and cals from their own boards; change against the day's open, as on DAY."
            if family.quarterly or family.yearly else
            "No quarterly or yearly board: quarters and cals are the plain average of their "
            "months (all of them, or none). Change against the day's open, as on DAY.")

    def _fit_metrics_to_content(self) -> None:
        """Give the metrics block exactly the height it needs.

        The metric list is a fixed length, so a 50/50 split clipped the
        last few rows. The ladder scrolls anyway, so it absorbs the rest.
        """
        row_height = self.metric_table.verticalHeader().defaultSectionSize()
        needed = self.metric_model.rowCount() * row_height + 6
        available = max(self.right_split.height(), needed + 120)
        self.right_split.setSizes([needed, available - needed])


# --- HIST ---------------------------------------------------------------
class HistoryPanel(Panel):
    """Price history: line or candles, studies and drawing tools.

    One constant-maturity series through time, drawn by AnalysisChart.
    Typed arguments set the chart as well as the window:
    `API4 HIST 5Y CANDLES W` - five years of weekly candles. The window is
    a period button (1M 3M 6M YTD 1Y 2Y 5Y ALL), the FROM / TO dates, or
    typed (`3M`, `YTD`, `10Y`, `2020-01-01 2022-12-31`; a bare `5` is
    still five years) - analytics/periods.py. It sticks.
    """

    CHART_TOKENS = {"CANDLE": ("mode", "candles"), "CANDLES": ("mode", "candles"),
                    "CNDL": ("mode", "candles"), "LINE": ("mode", "line"),
                    "D": ("interval", "D"), "DAILY": ("interval", "D"),
                    "W": ("interval", "W"), "WEEKLY": ("interval", "W"),
                    "M": ("interval", "M"), "MONTHLY": ("interval", "M")}

    def __init__(self, settings=None, drawing_store=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self._last = None                     # (store, key, legs, args) for the source toggle
        self.source = None
        self.source_bar = ToggleBar([(c, t, f"{tip}   (HIST {t})") for c, t, tip in SOURCE_OPTIONS])
        self.source_bar.chosen.connect(self.set_source)
        self.source_bar.setVisible(False)
        # The window: a period button, or FROM / TO dates. Either sticks.
        self.period = from_setting(settings.value("hist/period", "ALL")
                                   if settings is not None else "ALL") or Period("ALL")
        self.period_bar = ToggleBar([(code, code, f"Show {code_text}   (HIST {code})")
                                     for code, code_text in PERIOD_TEXT.items()])
        self.period_bar.chosen.connect(lambda code: self.set_period(Period(code)))
        self.date_from, self.date_to = self._date_edit("From"), self._date_edit("To")
        self.chart = AnalysisChart(y_label="USD/t", settings=settings,
                                   drawing_store=drawing_store)
        self.chart.status.connect(self.status.emit)
        self.stats_model = MetricModel()
        self.stats_table = make_table(self.stats_model, stretch_column=0)
        self.stats_table.horizontalHeader().setVisible(False)

        root = _split(QtCore.Qt.Orientation.Horizontal,
                      self.chart, self.stats_table, sizes=[1180, 380])

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        for bar in (self.source_bar, self.period_bar):     # left-aligned, not spread
            bar.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum,
                              QtWidgets.QSizePolicy.Policy.Fixed)
        top.addWidget(self.source_bar)
        top.addWidget(self.period_bar)
        for text, edit in (("FROM", self.date_from), ("TO", self.date_to)):
            label = QtWidgets.QLabel(text)
            label.setStyleSheet(f"color: {MUTED}; font-size: 10px; padding: 0 0 4px 6px;")
            top.addWidget(label)
            top.addWidget(edit)
        top.addStretch()
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(top)
        layout.addWidget(root, 1)

    def _date_edit(self, which: str) -> QtWidgets.QDateEdit:
        edit = QtWidgets.QDateEdit()
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd")
        edit.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        edit.setToolTip(f"{which} this date (HIST 2020-01-01 2022-12-31)")
        edit.setStyleSheet("QDateEdit { background-color: #101317; color: #c9ccd1; "
                           "border: 1px solid #2a2e35; padding: 2px 4px; font-size: 11px; }")
        # Only a finished date: picked from the calendar, or typed and
        # confirmed - not one re-draw per keystroke.
        edit.setKeyboardTracking(False)
        edit.dateChanged.connect(self._dates_chosen)
        return edit

    def _show_window(self, start, end) -> None:
        """The FROM / TO fields show the window in force, whatever chose it."""
        for edit, day in ((self.date_from, start), (self.date_to, end)):
            edit.blockSignals(True)
            edit.setDate(QtCore.QDate(day.year, day.month, day.day))
            edit.blockSignals(False)
        if self.period.code in PERIOD_TEXT:
            self.period_bar.show_options(PERIOD_TEXT, self.period.code)
        else:
            self.period_bar.clear()

    def _dates_chosen(self, _date=None) -> None:
        start = pd.Timestamp(self.date_from.date().toPython())
        end = pd.Timestamp(self.date_to.date().toPython())
        if end < start:
            start, end = end, start
        self.set_period(Period("RANGE", start, end))

    def set_period(self, period: Period) -> None:
        """A period button or the dates: same market, another window. Sticks."""
        self.period = period
        if self.settings is not None:
            self.settings.setValue("hist/period", period.to_setting())
        if self._last is None:
            return
        store, key, legs, args = self._last
        args = [a for a in args if parse_period([a]) is None]
        self.status.emit(self.update_view(store, key, legs, args))

    def set_source(self, source: str) -> None:
        """The toggle: the same market from its other source."""
        if self._last is None:
            return
        store, key, legs, args = self._last
        args = [a for a in args if a.upper() not in SOURCE_TOKENS] + [source.upper()]
        self.status.emit(self.update_view(store, key, legs, args))

    def update_view(self, store, key, legs, args) -> str:
        self._last = (store, key, legs, list(args))
        key, self.source = _source_choice(key, args, self.settings, "hist/source")
        self.source_bar.show_options(["yahoo", "esignal"] if self.source else [],
                                     self.source or "yahoo")
        typed = parse_period(args)
        if typed is not None:
            self.period = typed
            if self.settings is not None:
                self.settings.setValue("hist/period", typed.to_setting())
        rank = next((r for r in (parse_tenor_token(a) for a in args)
                     if r is not None), 0)
        chosen = [self.CHART_TOKENS[t.upper()] for t in args if t.upper() in self.CHART_TOKENS]
        for attribute, value in chosen:
            setattr(self.chart, attribute, value)
        if chosen:
            self.chart._save_settings()
        meta = _series_meta(store)
        if meta is not None:
            rank = 0

        full = price_history(store, key, rank=rank)
        frame, view_from, view_to = period_window(full, self.period)
        tenor = maturity_label(rank) if meta is None else meta.field_name
        name = f"{key}  {tenor}" if meta is None else meta.short
        window = self.period.label
        if not full.empty:
            dates = pd.to_datetime(full["date"])
            self._show_window(*self.period.bounds(dates.min(), dates.max()))

        if frame.empty:
            self.chart.show_message(f"no {tenor} history for {key}")
            self.stats_model.set_metrics([])
            return f"HIST  {name}  (no data)"

        stats = history_stats(frame)
        instrument = INSTRUMENTS_BY_KEY.get(key)
        unit = _unit_label(key) if meta is None else meta.unit
        # Session OHLC bars exist only for the Yahoo front months; they are
        # what makes daily candles possible (analytics/technicals.py).
        bars = store.ohlc_bars(key) if rank == 0 and hasattr(store, "ohlc_bars") else None
        self.chart.plot.setLabel("left", unit)
        # The whole history goes to the chart, so a 200-period average is
        # valid from the first candle on screen; the view opens on the window.
        self.chart.render(f"{key}|{tenor}" if meta is None else meta.drawing_key,
                          full["date"], full["last"], bars=bars,
                          title=(f"{key} {tenor}   {window}   ({unit})" if meta is None
                                 else f"{meta.title}   {window}   ({unit})"),
                          reference={"mean": stats["mean"],
                                     "p05": stats["p05"], "p95": stats["p95"]},
                          view_from=view_from, view_to=view_to,
                          marks=store.marks() if hasattr(store, "marks") else None)
        drawn = (f"candles {self.chart.interval}" if self.chart.mode == "candles"
                 else "line")
        if meta is not None:
            self.stats_model.set_metrics(self._fundamental_metrics(store, meta, stats, full))
            return f"HIST  {name}  {window}  {drawn}"

        metrics = [
            Metric("Last", _fmt(stats["last"]), ACCENT),
            Metric("Change", _fmt(stats["change"], "{:+,.2f}"),
                   _sign_colour(stats["change"])),
            Metric("Change %", _fmt(stats["change_pct"], "{:+,.2f}%"),
                   _sign_colour(stats["change_pct"])),
            Metric("Unit", unit),
        ]
        if instrument is not None and instrument.converts_to_tonne:
            factor, currency = instrument.per_tonne
            metrics += [
                Metric(f"Last in {currency}/t", _fmt(stats["last"] * factor), ACCENT),
                Metric(f"Range in {currency}/t",
                       f"{stats['min'] * factor:,.2f} .. {stats['max'] * factor:,.2f}"),
            ]
        metrics += [
            Metric("Window", "", ACCENT, is_header=True),
            Metric("From", f"{stats['from']:%Y-%m-%d}"),
            Metric("To", f"{stats['to']:%Y-%m-%d}"),
            Metric("Observations", _fmt(stats["n"], "{:,.0f}")),
            Metric("Range", "", ACCENT, is_header=True),
            Metric("High", _fmt(stats["max"])),
            Metric("High on", f"{stats['max_date']:%Y-%m-%d}"),
            Metric("Low", _fmt(stats["min"])),
            Metric("Low on", f"{stats['min_date']:%Y-%m-%d}"),
            Metric("Position in range", _fmt(stats["range_position"], "{:,.1f}%")),
            Metric("Distribution", "", ACCENT, is_header=True),
            Metric("Mean", _fmt(stats["mean"])),
            Metric("Median", _fmt(stats["median"])),
            Metric("p05 / p95",
                   f"{stats['p05']:,.2f} / {stats['p95']:,.2f}"),
            Metric("Annualised vol", _fmt(stats["annualised_vol_pct"], "{:,.1f}%")),
        ]
        if rank > 0:
            metrics.append(
                Metric("Note", "curves only from 2025-05-16", MUTED))
        self.stats_model.set_metrics(metrics)
        return f"HIST  {key}  {tenor}  {window}  {drawn}"

    @staticmethod
    def _gauge_metrics(store, references: dict) -> list[Metric]:
        """A river gauge: the newest reading and where it sits against the
        marks a barge operator reads it by."""
        from ..fundamentals.pegel import fairway_depth
        fund = store.fund
        day, level, stamp, status = store.store.latest_reading(fund.dataset, fund.region,
                                                               "level_close")
        metrics = []
        if level is not None:
            metrics.append(Metric("Latest reading",
                                  f"{level:,.0f} cm  ({pd.Timestamp(stamp):%d %b %H:%M})"
                                  if stamp is not None else f"{level:,.0f} cm", ACCENT))
            if status:
                metrics.append(Metric("Day", f"{pd.Timestamp(day):%d %b} in progress", MUTED))
        glw = references.get("GlW", {}).get("value")
        record = references.get("NNW")
        if level is not None and glw is not None:
            metrics.append(Metric("vs GlW (equivalent low water)", _diff(level - glw, "cm"),
                                  _sign_colour(level - glw)))
        depth = fairway_depth(level, references) if level is not None else None
        if depth is not None:
            metrics.append(Metric("Fairway depth, approx.", f"{depth / 100:,.2f} m"))
        if level is not None and record and record.get("value") is not None \
                and level < record["value"]:
            metrics.append(Metric("Below the record low", _diff(level - record["value"], "cm"),
                                  NEGATIVE))
        metrics.append(Metric("Gauge marks", "", ACCENT, is_header=True))
        for code in ("NNW", "GlW", "MNW", "MW", "MHW", "M_I", "M_II", "HHW"):
            mark = references.get(code)
            if mark and mark.get("value") is not None:
                note = f"  ({mark['note']})" if mark.get("note") else ""
                metrics.append(Metric(mark["name"], f"{mark['value']:,.0f} cm{note}"))
        return metrics

    @staticmethod
    def _fundamental_metrics(store, meta, stats, full) -> list[Metric]:
        """Storage reads in differences: +0.16 pp on the day, -15.6 pp
        against the 5-year average - and where it sits in the range."""
        unit, d = meta.unit, meta.diff_unit
        metrics = [
            Metric("Last", f"{stats['last']:,.2f} {unit}", ACCENT),
            Metric("Change", _diff(stats["change"], d), _sign_colour(stats["change"])),
        ]
        if meta.relative_ok:
            metrics.append(Metric("Change %", _fmt(stats["change_pct"], "{:+,.2f}%"),
                                  _sign_colour(stats["change_pct"])))
        references = store.references() if hasattr(store, "references") else {}
        if references:
            metrics += HistoryPanel._gauge_metrics(store, references)
        elif hasattr(store, "latest_status"):
            day, status = store.latest_status()
            if day is not None:
                metrics += [Metric("Gas day", f"{pd.Timestamp(day):%Y-%m-%d}"),
                            Metric("Status", f"{status} ({STATUS_TEXT.get(status, '?')})"
                                   if status else "--")]
        overlay = year_overlay(full, envelope_years=5, compare=1)
        seasonal = overlay_summary(overlay)
        if seasonal:
            envelope = overlay.attrs.get("envelope_years", [])
            span = f"{envelope[0]}-{envelope[-1]}" if len(envelope) > 1 else "range"
            last_year = overlay.attrs.get("compare_years", ["last year"])[0]
            metrics += [
                Metric(f"Same day ({seasonal['label']})", "", ACCENT, is_header=True),
                Metric(f"{last_year}", _fmt(seasonal.get("y1"))),
                Metric(f"vs {last_year}", _diff(seasonal.get("vs_y1"), d),
                       _sign_colour(seasonal.get("vs_y1"))),
                Metric(f"{span} average", _fmt(seasonal.get("env_avg"))),
                Metric("vs average", _diff(seasonal.get("vs_avg"), d),
                       _sign_colour(seasonal.get("vs_avg"))),
                Metric(f"{span} low .. high", f"{_fmt(seasonal.get('env_min'))} .. "
                                              f"{_fmt(seasonal.get('env_max'))}"),
                Metric("Position in range", _fmt(seasonal.get("range_position"), "{:,.1f}%")),
            ]
        metrics += [
            Metric("Window", "", ACCENT, is_header=True),
            Metric("From", f"{stats['from']:%Y-%m-%d}"),
            Metric("To", f"{stats['to']:%Y-%m-%d}"),
            Metric("Observations", _fmt(stats["n"], "{:,.0f}")),
            Metric("High", f"{_fmt(stats['max'])}  ({stats['max_date']:%Y-%m-%d})"),
            Metric("Low", f"{_fmt(stats['min'])}  ({stats['min_date']:%Y-%m-%d})"),
            Metric("Mean / median", f"{_fmt(stats['mean'])} / {_fmt(stats['median'])}"),
            Metric("p05 / p95", f"{stats['p05']:,.2f} / {stats['p95']:,.2f}"),
            Metric("Source", meta.source, MUTED),
        ]
        return metrics

    def cancel_pending(self) -> bool:
        return self.chart.cancel_pending()


# --- SEAS ---------------------------------------------------------------
class SeasonalityPanel(Panel):
    ENVELOPE = [
        Column("month", "Month", "text"),
        Column("min", "Min"),
        Column("p25", "p25"),
        Column("median", "Median"),
        Column("p75", "p75"),
        Column("max", "Max"),
        Column("n_years", "Yrs", "num", "{:,.0f}"),
        Column("index", "Index", "num", "{:,.1f}"),
    ]

    # Typed arguments that pick the view: `API4 SEAS YOY`, `API4 SEAS BANDS`.
    MODE_TOKENS = {"YOY": "overlay", "OVERLAY": "overlay", "TRAD": "overlay",
                   "TRADITIONAL": "overlay", "YEARS": "overlay",
                   "BANDS": "bands", "BAND": "bands", "PCT": "bands",
                   "PERCENTILE": "bands", "ENVELOPE": "bands"}

    def __init__(self, settings=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        mode = settings.value("seas/mode", "bands") if settings is not None else "bands"
        self.mode = mode if mode in ("bands", "overlay") else "bands"
        self._last = None                     # (store, key, args) of the view on show

        self.seasonal_chart = SeasonalChart()
        self.detrended_chart = DetrendedChart()
        self.overlay_chart = YearOverlayChart()
        self.envelope_model = FrameModel(self.ENVELOPE)
        self.envelope_table = make_table(self.envelope_model)
        self.overlay_model = FrameModel([Column("month", "Month", "text")])
        self.overlay_table = make_table(self.overlay_model)
        self.overlay_table.horizontalHeader().setStretchLastSection(False)
        self.summary_model = MetricModel()
        self.summary_table = make_table(self.summary_model, stretch_column=0)
        self.summary_table.horizontalHeader().setVisible(False)

        toggle = QtWidgets.QHBoxLayout()
        toggle.setContentsMargins(2, 0, 2, 4)
        self.mode_group = QtWidgets.QButtonGroup(self)
        self.mode_buttons = {}
        for mode, text, tip in (
                ("bands", "PERCENTILE BANDS", "Median and 25th-75th percentile by month, "
                                              "with the detrended index   (SEAS BANDS)"),
                ("overlay", "YEAR OVERLAY", "This year to date against the last two years "
                                            "and the 5-year range   (SEAS YOY)")):
            button = QtWidgets.QPushButton(text)
            button.setObjectName("seasMode")
            button.setCheckable(True)
            button.setToolTip(tip)
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _c=False, m=mode: self.set_mode(m))
            self.mode_group.addButton(button)
            self.mode_buttons[mode] = button
            toggle.addWidget(button)
        toggle.addSpacing(16)
        self.source = None
        self.source_bar = ToggleBar([(c, t, f"{tip}   (SEAS {t})") for c, t, tip in SOURCE_OPTIONS])
        self.source_bar.chosen.connect(self.set_source)
        self.source_bar.setVisible(False)
        toggle.addWidget(self.source_bar)
        toggle.addStretch()
        self.setStyleSheet(f"""
            QPushButton#seasMode {{ background-color: #101317; color: {MUTED};
                border: 1px solid #2a2e35; padding: 4px 12px; font-size: 11px; }}
            QPushButton#seasMode:hover {{ border: 1px solid {ACCENT}; color: {ACCENT}; }}
            QPushButton#seasMode:checked {{ border: 1px solid {ACCENT}; color: {ACCENT};
                background-color: #1a1e24; }}""")

        # HIST's shape: the main chart on the left at full height (a sensible
        # aspect to export), the detail on the side - the detrended index
        # (bands view), the summary and the monthly table.
        self.chart_stack = QtWidgets.QStackedWidget()
        self.chart_stack.addWidget(self.seasonal_chart)
        self.chart_stack.addWidget(self.overlay_chart)
        self.table_stack = QtWidgets.QStackedWidget()
        self.table_stack.addWidget(self.envelope_table)
        self.table_stack.addWidget(self.overlay_table)
        side = _split(QtCore.Qt.Orientation.Vertical, self.detrended_chart,
                      self.summary_table, self.table_stack, sizes=[260, 250, 340])
        root = _split(QtCore.Qt.Orientation.Horizontal, self.chart_stack, side,
                      sizes=[1060, 560])

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(toggle)
        layout.addWidget(root)
        self._show_mode()

    def _show_mode(self) -> None:
        overlay = self.mode == "overlay"
        self.mode_buttons[self.mode].setChecked(True)
        self.chart_stack.setCurrentIndex(1 if overlay else 0)
        self.table_stack.setCurrentIndex(1 if overlay else 0)
        self.detrended_chart.setVisible(not overlay)

    def set_mode(self, mode: str) -> None:
        """The toggle: switch views on the instrument already shown."""
        self.mode = mode
        if self.settings is not None:
            self.settings.setValue("seas/mode", mode)
        self._show_mode()
        if self._last is not None:
            store, key, args = self._last
            self.status.emit(self._render(store, key, args))

    def set_source(self, source: str) -> None:
        """The source toggle: the same market from its other source."""
        if getattr(self, "_typed", None) is None:
            return
        store, key, legs, args = self._typed
        args = [a for a in args if a.upper() not in SOURCE_TOKENS] + [source.upper()]
        self.status.emit(self.update_view(store, key, legs, args))

    def update_view(self, store, key, legs, args) -> str:
        for token in args:
            mode = self.MODE_TOKENS.get(token.upper())
            if mode:
                self.mode = mode
                if self.settings is not None:
                    self.settings.setValue("seas/mode", mode)
        self._show_mode()
        self._typed = (store, key, legs, list(args))
        key, self.source = _source_choice(key, args, self.settings, "seas/source")
        self.source_bar.show_options(["yahoo", "esignal"] if self.source else [],
                                     self.source or "yahoo")
        self._last = (store, key, list(args))
        return self._render(store, key, args)

    def _render(self, store, key, args) -> str:
        if self.mode == "overlay":
            return self._render_overlay(store, key, args)
        return self._render_bands(store, key, args)

    def _render_overlay(self, store, key, args) -> str:
        years = next((int(a) for a in args if a.isdigit()), 5)
        meta = _series_meta(store)
        name = key if meta is None else meta.short
        spot = store.tenor_series(key, 0)
        if spot.empty:
            self.overlay_chart.show_message(f"no history for {name}")
            self.summary_model.set_metrics([])
            return f"SEAS  {name}  (no data)"
        overlay = year_overlay(spot, envelope_years=years, compare=2)
        attrs = overlay.attrs
        envelope = attrs.get("envelope_years", [])
        span = f"{envelope[0]}-{envelope[-1]}" if len(envelope) > 1 else (
            str(envelope[0]) if envelope else "no earlier years")
        compare = attrs.get("compare_years", [])
        self.overlay_chart.plot.setLabel("left", _unit_label(key) if meta is None else meta.unit)
        self.overlay_chart.render(
            overlay, f"{f'{key} spot' if meta is None else meta.title}   "
                     f"{attrs.get('current_year')} YTD vs "
                     f"{', '.join(map(str, compare))} and the {span} range",
            marks=store.marks() if hasattr(store, "marks") else None)

        monthly = overlay_monthly(overlay).reset_index()
        columns = [Column("month", "Month", "text"),
                   Column("current", f"{attrs.get('current_year')}")]
        columns += [Column(f"y{k}", str(year)) for k, year in enumerate(compare, start=1)]
        columns += [Column("env_avg", f"{span} avg"), Column("env_min", f"{span} min"),
                    Column("env_max", f"{span} max")]
        self.overlay_model.columns = columns
        self.overlay_model.set_frame(monthly)

        summary = overlay_summary(overlay)
        metrics = []
        # A price compares in percent; a fundamental in its own units
        # (storage: pp), where a percent of a percent would mislead.
        relative = meta is None or meta.relative_ok
        unit = "%" if relative else f" {meta.diff_unit}"

        def compare_to(label, pct_key, diff_key):
            value = summary.get(pct_key if relative else diff_key)
            return Metric(label, _fmt(value, "{:+,.2f}" + unit), _sign_colour(value))

        if summary:
            current = overlay["current"].dropna()
            if relative:
                ytd = (100.0 * (current.iloc[-1] / current.iloc[0] - 1.0)
                       if len(current) > 1 and current.iloc[0] else None)
            else:
                ytd = float(current.iloc[-1] - current.iloc[0]) if len(current) > 1 else None
            metrics += [
                Metric(f"Today ({summary['label']})", "", ACCENT, is_header=True),
                Metric(f"{attrs.get('current_year')}", _fmt(summary["current"]), ACCENT),
                Metric("Change since 1 Jan", _fmt(ytd, "{:+,.2f}" + unit), _sign_colour(ytd)),
            ]
            for k, year in enumerate(compare, start=1):
                metrics.append(Metric(f"{year} same day", _fmt(summary.get(f"y{k}"))))
            metrics.append(compare_to(f"vs {compare[0]}" if compare else "vs last year",
                                      "vs_y1_pct", "vs_y1"))
            metrics += [
                Metric(f"{span} range", "", ACCENT, is_header=True),
                Metric("Average", _fmt(summary.get("env_avg"))),
                compare_to("vs average", "vs_avg_pct", "vs_avg"),
                Metric("Low .. high", f"{_fmt(summary.get('env_min'))} .. "
                                      f"{_fmt(summary.get('env_max'))}"),
                Metric("Position in range", _fmt(summary.get("range_position"), "{:,.1f}%")),
                Metric("Years in range", f"{len(envelope)}"),
            ]
        if meta is not None:
            metrics.append(Metric("Source", meta.source, MUTED))
        self.summary_model.set_metrics(metrics)
        return f"SEAS  {name}  year overlay  ({span} range)"

    def _render_bands(self, store, key, args) -> str:
        years = next((int(a) for a in args if a.isdigit()), 10)
        meta = _series_meta(store)
        name = key if meta is None else meta.short
        spot = store.tenor_series(key, 0)
        if spot.empty:
            self.seasonal_chart.show_message(f"no history for {name}")
            self.summary_model.set_metrics([])
            return f"SEAS  {name}  (no data)"

        envelope = seasonal_envelope(spot, years=years)
        # Each year over its own mean: meaningless for a flow whose mean is
        # near zero (net injection) or a level from a gauge zero (Kaub reads
        # below zero), so none is drawn for those.
        detrended = (pd.DataFrame() if meta is not None and (meta.flow or not meta.ratio)
                     else detrended_seasonal_index(spot, years=years))
        current = current_vs_seasonal(spot, years=years)

        series = pd.Series(spot["last"].to_numpy(), index=pd.to_datetime(spot["date"]))
        this_year = series[series.index.year == series.index.max().year]
        overlay = this_year.groupby(this_year.index.month).mean()
        overlay.index = [MONTH_ABBR[m - 1] for m in overlay.index]

        self.seasonal_chart.plot.setLabel("left", _unit_label(key) if meta is None else meta.unit)
        self.seasonal_chart.render(
            envelope, f"{f'{key} spot' if meta is None else meta.title} seasonality ({years}y)",
            overlay)
        if detrended.empty:
            self.detrended_chart.show_message(
                "no seasonal index: it divides by the year's mean, which a flow "
                "or a gauge level cannot carry")
        else:
            self.detrended_chart.render(
                detrended, f"{key} detrended seasonal index" if meta is None
                else f"{meta.short}: month vs the year's mean (100)")

        table = envelope.reset_index()
        if not detrended.empty:
            table = table.merge(detrended[["index"]].reset_index(), on="month",
                                how="left")
        self.envelope_model.set_frame(table)

        metrics = []
        if current:
            metrics += [
                Metric("Latest", _fmt(current.get("value")), ACCENT),
                Metric("Month", str(current.get("month"))),
                Metric("Median for month", _fmt(current.get("median"))),
                Metric("vs median", _fmt(current.get("vs_median"), "{:+,.2f}"),
                       _sign_colour(current.get("vs_median"))),
                Metric("Percentile", _fmt(current.get("percentile"), "{:,.1f}")),
                Metric("Range for month",
                       f"{_fmt(current.get('min'))} .. {_fmt(current.get('max'))}"),
                Metric("Years in sample", _fmt(current.get("n_years"), "{:,.0f}")),
            ]
        relative = meta is None or meta.relative_ok
        unit = "%" if relative else f" {meta.diff_unit}"
        horizon, span = return_horizon(spot["date"])
        dist = return_distribution(spot, horizon, change="pct" if relative else "diff")
        if dist:
            metrics += [
                Metric(f"{span} returns" if meta is None else f"{span} changes",
                       "", ACCENT, is_header=True),
                Metric("Median", _fmt(dist["median"], "{:+,.2f}" + unit),
                       _sign_colour(dist["median"])),
                Metric("p05 / p95",
                       f"{dist['p05']:+.1f}{unit} / {dist['p95']:+.1f}{unit}"),
                Metric("Std dev", _fmt(dist["std"], "{:,.2f}" + unit)),
                Metric("Up hit rate", _fmt(dist["hit_rate_up"], "{:,.1f}%")),
                Metric("Latest", _fmt(dist["latest"], "{:+,.2f}" + unit),
                       _sign_colour(dist["latest"])),
            ]
        if meta is not None:
            metrics.append(Metric("Source", meta.source, MUTED))
        self.summary_model.set_metrics(metrics)
        return f"SEAS  {name}  {years}y"


# --- SPD ----------------------------------------------------------------
class SpreadPanel(Panel):
    """Hub spreads: the chart on the left, the spread list and its stats on
    the side - HIST's shape, so the chart exports at a sensible aspect.
    Clicking (or arrowing to) a spread in the list draws it."""

    MATRIX = [
        Column("pair", "Pair", "text"),
        Column("spread", "Spread", "signed", "{:+,.2f}"),
        Column("pctile", "Percentile", "pct", width=120),
        Column("z", "Z", "signed", "{:+,.2f}"),
        Column("mean", "Mean", "signed", "{:+,.2f}"),
        Column("min", "Min"),
        Column("max", "Max"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.chart = TimeSeriesChart(y_label="spread")
        self.matrix_model = FrameModel(self.MATRIX)
        self.matrix_table = make_table(self.matrix_model,
                                       {2: PercentileDelegate()}, stretch_column=0)
        self.matrix_table.selectionModel().currentRowChanged.connect(
            lambda cur, _prev: self._pick(cur.row()))
        self.stats_model = MetricModel()
        self.stats_table = make_table(self.stats_model, stretch_column=0)
        self.stats_table.horizontalHeader().setVisible(False)
        self._store = None
        self._years = 10
        self._matrix = pd.DataFrame()

        side = _split(QtCore.Qt.Orientation.Vertical,
                      self.matrix_table, self.stats_table, sizes=[520, 330])
        root = _split(QtCore.Qt.Orientation.Horizontal,
                      self.chart, side, sizes=[1060, 560])

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(root)

    def update_view(self, store, key, legs, args) -> str:
        years = next((int(a) for a in args if a.isdigit()), 10)
        self._store, self._years = store, years
        matrix = spread_matrix(store, rank=0, lookback_years=years)
        self._matrix = matrix.reset_index(drop=True)
        self.matrix_table.selectionModel().blockSignals(True)
        self.matrix_model.set_frame(self._matrix)
        self.matrix_table.selectionModel().blockSignals(False)

        if len(legs) >= 2:
            leg_a, leg_b = legs[0], legs[1]
        elif len(self._matrix):
            leg_a, leg_b = self._matrix.iloc[0]["leg_a"], self._matrix.iloc[0]["leg_b"]
        else:
            self.chart.show_message("no spreads with enough history")
            self.stats_model.set_metrics([])
            return "SPD  matrix"
        match = self._matrix.index[(self._matrix.get("leg_a") == leg_a)
                                   & (self._matrix.get("leg_b") == leg_b)] \
            if len(self._matrix) else []
        if len(match):
            self.matrix_table.selectionModel().blockSignals(True)
            self.matrix_table.selectRow(int(match[0]))
            self.matrix_table.selectionModel().blockSignals(False)
        return self._show_pair(leg_a, leg_b)

    def _pick(self, row: int) -> None:
        if self._store is None or not (0 <= row < len(self._matrix)):
            return
        r = self._matrix.iloc[row]
        self.status.emit(self._show_pair(r["leg_a"], r["leg_b"]))

    def _show_pair(self, leg_a: str, leg_b: str) -> str:
        store, years = self._store, self._years
        frame = hub_spread(store, leg_a, leg_b, rank=0)
        if frame.empty:
            self.chart.show_message(f"no overlapping history for {leg_a}-{leg_b}")
            self.stats_model.set_metrics([])
            return f"SPD  {leg_a}-{leg_b}  (no data)"

        comparable = frame.attrs.get("comparable", True)
        unit_a = frame.attrs.get("unit_a", "?")
        unit_b = frame.attrs.get("unit_b", "?")
        if not comparable:
            # Refuse rather than draw a line that mixes currencies and
            # energy bases - the number would look perfectly plausible.
            self.chart.show_message(
                f"{leg_a} is quoted in {unit_a} and {leg_b} in {unit_b}.\n"
                f"Their difference has no meaning, so no spread is shown.")
            self.stats_model.set_metrics([
                Metric("Not comparable", "", NEGATIVE, is_header=True),
                Metric(leg_a, unit_a),
                Metric(leg_b, unit_b),
                Metric("Why", "different currency or energy basis", MUTED),
            ])
            return f"SPD  {leg_a}-{leg_b}  units differ"

        rank = int(frame["rank"].iloc[0])
        stats = spread_stats(frame, lookback_years=years)
        window = frame.tail(int(years * 253)) if years else frame
        tenor = "spot" if rank == 0 else f"M{rank}"
        self.chart.render(window["date"], window["spread"],
                          f"{leg_a} - {leg_b}   {tenor}   ({unit_a})", ACCENT,
                          zero_line=True, reference=stats)

        self.stats_model.set_metrics([
            Metric(f"{leg_a} - {leg_b}", "", ACCENT, is_header=True),
            Metric("Tenor", tenor, ACCENT),
            Metric("Unit", unit_a),
            Metric("Current", _fmt(stats["current"], "{:+,.2f}"),
                   _sign_colour(stats["current"])),
            Metric("Percentile", _fmt(stats["percentile"], "{:,.1f}"), ACCENT),
            Metric("Z-score", _fmt(stats["zscore"], "{:+,.2f}"),
                   _sign_colour(stats["zscore"])),
            Metric("Distribution", "", ACCENT, is_header=True),
            Metric("Mean", _fmt(stats["mean"], "{:+,.2f}")),
            Metric("Median", _fmt(stats["median"], "{:+,.2f}")),
            Metric("Std dev", _fmt(stats["std"])),
            Metric("p05 / p95",
                   f"{stats['p05']:+.2f} / {stats['p95']:+.2f}"),
            Metric("Range", f"{stats['min']:+.2f} .. {stats['max']:+.2f}"),
            Metric("Since", f"{stats['from']:%Y-%m-%d}"),
        ])
        return f"SPD  {leg_a}-{leg_b}  {tenor}  {years}y"


# --- NETBACK ------------------------------------------------------------
class NetbackPanel(Panel):
    LANES = [
        Column("destination", "Destination", "text"),
        Column("vessel", "Vessel", "text"),
        Column("freight", "Freight"),
        Column("fob", "FOB"),
        Column("laid_in_effective", "Laid-in"),
        Column("destination_index", "Mkt idx", "text"),
        Column("destination_price", "Mkt price"),
        Column("arb", "Arb", "signed", "{:+,.2f}"),
        Column("open", "Open", "bool"),
    ]
    BACKS = [
        Column("origin", "Origin", "text"),
        Column("vessel", "Vessel", "text"),
        Column("freight", "Freight"),
        Column("netback_fob", "Netback FOB"),
        Column("origin_index", "Own index", "text"),
        Column("origin_price", "Market"),
        Column("vs_market", "Netback vs mkt", "signed", "{:+,.2f}"),
    ]
    ROUTES = [
        Column("origin", "Origin", "text"),
        Column("destination", "Destination", "text"),
        Column("vessel", "Vessel", "text"),
        Column("rate", "USD/t"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lanes_model = FrameModel(self.LANES)
        self.backs_model = FrameModel(self.BACKS)
        self.routes_model = FrameModel(self.ROUTES)

        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(make_table(self.lanes_model), "Lanes out")
        self.tabs.addTab(make_table(self.backs_model), "Netbacks in")
        self.tabs.addTab(make_table(self.routes_model), "Freight matrix")

        self.stale_label = QtWidgets.QLabel("")
        self.stale_label.setObjectName("note")

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.stale_label)

    def update_view(self, store, key, legs, args) -> str:
        matrix = FreightMatrix()
        instrument = INSTRUMENTS_BY_KEY.get(key)
        origin = " ".join(args).title() if args else (
            instrument.port if instrument and instrument.port else "Richards Bay")

        prices = prompt_prices(store)
        self.lanes_model.set_frame(netback_table(prices, origin, matrix))
        self.backs_model.set_frame(reverse_netback_table(prices, "ARA", matrix))
        self.routes_model.set_frame(matrix.to_frame())
        self.tabs.setTabText(0, f"Lanes out of {origin}")

        self.stale_label.setObjectName("stale" if matrix.is_stale else "note")
        self.stale_label.setStyleSheet(
            f"color: {NEGATIVE};" if matrix.is_stale else f"color: {MUTED};")
        flag = "STALE" if matrix.is_stale else "ok"
        self.stale_label.setText(
            f"Freight marks as of {matrix.as_of} ({flag}) - these are yours to "
            f"maintain in finalterminal/config/freight.yaml")
        return f"NETBACK  {origin}"


# --- DES ----------------------------------------------------------------
class DesPanel(Panel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.physical_model = MetricModel()
        self.contract_model = MetricModel()
        self.energy_model = MetricModel()

        physical = make_table(self.physical_model, stretch_column=1)
        contract = make_table(self.contract_model, stretch_column=1)
        energy = make_table(self.energy_model, stretch_column=1)
        for table in (physical, contract, energy):
            table.horizontalHeader().setVisible(False)

        left = QtWidgets.QVBoxLayout()
        left_title = QtWidgets.QLabel("Physical")
        left_title.setObjectName("screenTitle")
        left.addWidget(left_title)
        left.addWidget(physical)
        energy_title = QtWidgets.QLabel("Energy equivalence")
        energy_title.setObjectName("screenTitle")
        left.addWidget(energy_title)
        left.addWidget(energy)
        left_widget = QtWidgets.QWidget()
        left_widget.setLayout(left)

        right = QtWidgets.QVBoxLayout()
        right_title = QtWidgets.QLabel("Contract")
        right_title.setObjectName("screenTitle")
        right.addWidget(right_title)
        right.addWidget(contract)
        self.contract_table = contract
        # A year of the front price under the spec, so DES is a one-look overview.
        self.history_chart = TimeSeriesChart(y_label="")
        self.history_chart.setMinimumHeight(220)
        self.history_stats = QtWidgets.QLabel("")
        self.history_stats.setStyleSheet(f"color: {MUTED}; padding: 2px 4px;")
        right.addWidget(self.history_chart, 1)
        right.addWidget(self.history_stats)
        right_widget = QtWidgets.QWidget()
        right_widget.setLayout(right)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(_split(QtCore.Qt.Orientation.Horizontal,
                                left_widget, right_widget, sizes=[560, 560]))

    def update_view(self, store, key, legs, args) -> str:
        instrument = INSTRUMENTS_BY_KEY.get(key)
        if instrument is None:
            return f"DES  unknown instrument {key}"
        spec = contract_spec(key)

        self.physical_model.set_metrics([
            Metric("Name", instrument.name, ACCENT),
            Metric("Asset class", instrument.asset_class),
            Metric("Granularity", instrument.granularity),
            Metric("Region", instrument.region or "--"),
            Metric("Port", instrument.port or "--"),
            Metric("Incoterm", instrument.incoterm or "--"),
            Metric("Currency / unit", instrument.price_unit),
            Metric("Calorific basis",
                   f"{instrument.cv_kcal_nar:,.0f} kcal/kg NAR"
                   if instrument.cv_kcal_nar else "n/a (not coal)"),
            Metric("Aliases", ", ".join(instrument.aliases) or "--"),
            Metric("Data source",
                   f"Yahoo Finance {instrument.url} - continuous front month, daily"
                   if instrument.source == "yahoo" else
                   f"World Bank Pink Sheet \"{instrument.url}\" - monthly average, "
                   f"filed under the month's first day"
                   if instrument.source == "worldbank" else instrument.source),
        ])

        # Energy equivalence is a coal calculation: it converts a price
        # per tonne using a calorific value. Crude is already per barrel
        # and gas already per MMBtu or MWh, so there is nothing to do.
        curve = store.curve_on(key)
        price = float(curve["last"].iloc[0]) if not curve.empty else None
        if instrument.cv_kcal_nar:
            energy = [
                Metric("MMBtu per tonne",
                       _fmt(mmbtu_per_tonne(instrument.cv_kcal_nar), "{:,.4f}")),
                Metric("MWh thermal per tonne",
                       _fmt(mwh_per_tonne(instrument.cv_kcal_nar), "{:,.4f}")),
            ]
            if price is not None:
                energy += [
                    Metric("At current front", "", ACCENT, is_header=True),
                    Metric("Price", _fmt(price, "${:,.2f}/t"), ACCENT),
                    Metric("USD per MMBtu",
                           _fmt(usd_per_mmbtu(price, instrument.cv_kcal_nar),
                                "${:,.3f}")),
                ]
        else:
            energy = [
                Metric("Quoted in", instrument.price_unit, ACCENT),
                Metric("Calorific conversion", "not applicable"),
            ]
            if price is not None:
                energy.append(Metric("Front price",
                                     _fmt(price, "{:,.3f}"), ACCENT))
            if instrument.converts_to_tonne:
                factor, currency = instrument.per_tonne
                energy += [
                    Metric("Per metric tonne", "", ACCENT, is_header=True),
                    Metric("Conversion",
                           f"{instrument.price_unit} x {factor:,.6f} = {currency}/t"),
                ]
                if price is not None:
                    energy.append(Metric(f"Front price, {currency}/t",
                                         _fmt(price * factor, "{:,.2f}"), ACCENT))
        self.energy_model.set_metrics(energy)

        if spec is None:
            self.contract_model.set_metrics(
                [Metric("Spec", "not configured", NEGATIVE)])
        else:
            self.contract_model.set_metrics([
                Metric("Exchange", spec.exchange),
                Metric("Code", spec.contract_code, ACCENT),
                Metric("Description", spec.description),
                Metric("Lot size", f"{spec.lot_size:,.0f} {spec.lot_unit}"),
                Metric("Tick size", f"{spec.tick_size} {spec.currency}"),
                Metric("Tick value", f"{spec.tick_value:,.2f} {spec.currency}/lot"),
                Metric("Settlement", spec.settlement),
                Metric("Listing", spec.listing),
                Metric("Verified",
                       "yes" if spec.verified
                       else "NO - defaults, confirm against the exchange",
                       POSITIVE if spec.verified else NEGATIVE),
            ])
        # The whole spec without scrolling; the chart below takes what is left.
        table = self.contract_table
        table.setFixedHeight(self.contract_model.rowCount() * table.verticalHeader().defaultSectionSize()
                             + 2 * table.frameWidth() + 2)
        self._render_history(store, key, instrument)
        return f"DES  {key}"

    def _render_history(self, store, key, instrument) -> None:
        """The last year of the front (Spot) price, with its range and change."""
        try:
            series = store.tenor_series(key, rank=0)
        except Exception:
            series = pd.DataFrame()
        if series.empty:
            self.history_chart.show_message(f"no price history for {key}")
            self.history_stats.setText("")
            return
        series = series.copy()
        series["date"] = pd.to_datetime(series["date"])
        last_date = series["date"].max()
        year = series[series["date"] >= last_date - pd.DateOffset(years=1)]
        if len(year) < 2:
            year = series.tail(2)
        self.history_chart.render(year["date"], year["last"],
                                  f"{key}  front price, last 12 months   ({instrument.price_unit})",
                                  ACCENT)
        first, last = float(year["last"].iloc[0]), float(year["last"].iloc[-1])
        change = (last / first - 1) * 100 if first else float("nan")
        colour = POSITIVE if change >= 0 else NEGATIVE
        self.history_stats.setText(
            f"last <b style='color:{ACCENT}'>{last:,.2f}</b> on {last_date:%d %b %Y}"
            f"&nbsp;&nbsp; 1Y <b style='color:{colour}'>{change:+.1f}%</b>"
            f"&nbsp;&nbsp; range {year['last'].min():,.2f} - {year['last'].max():,.2f}")


# --- HELP ---------------------------------------------------------------
class HelpPanel(Panel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.view = QtWidgets.QTextBrowser()
        self.view.setOpenExternalLinks(False)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.view)

    def update_view(self, store, key, legs, args) -> str:
        rows = "".join(
            f"<tr><td style='color:{ACCENT};padding-right:18px'><b>{code}</b></td>"
            f"<td>{text}</td></tr>"
            for code, text in FUNCTION_HELP.items())
        examples = [
            ("API4 CRV GO", "Forward curve for API4 (GO is optional)"),
            ("API4", "Bare ticker opens its curve"),
            ("SEAS", "Re-run a function on the instrument already loaded"),
            ("API2-API4 SPD", "Spread screen for a pair"),
            ("API4 SEAS 10", "Seasonality with a 10-year lookback"),
            ("API4 CRV NS", "Curve with a Nelson-Siegel fit overlay"),
            ("AFR / RB / RICHARDSBAY", "Aliases all resolve to API4"),
        ]
        example_rows = "".join(
            f"<tr><td style='color:{ACCENT};padding-right:18px'>{cmd}</td>"
            f"<td>{text}</td></tr>" for cmd, text in examples)
        keys = [("F1", "Help"), ("F2 / Alt+Home", "WEI - home"), ("F3", "CMDTY"),
                ("F4", "DES - spec and a 1-year chart"), ("F5", "History"),
                ("F6", "Intraday (DAY)"),
                ("F7", "Analysis - again for the next view: curve, spreads, seasonality, netback"),
                ("F8", "Fundamentals (FUND)"),
                ("F9 / F10", "Equity dashboard / the security on show"),
                ("F11", "Economic calendar (ECO)"), ("F12", "News"),
                ("Esc", "Back"),
                ("Ctrl+L", "Focus the command bar"),
                ("Ctrl+R", "Ask the collector for an update now"),
                ("Ctrl+M", "Commodity watchlist dock (MON)"),
                ("Ctrl+Q", "Quit")]
        key_rows = "".join(
            f"<tr><td style='color:{ACCENT};padding-right:18px'><b>{k}</b></td>"
            f"<td>{v}</td></tr>" for k, v in keys)

        self.view.setHtml(f"""
        <div style="color:{TEXT};font-family:Consolas,monospace;font-size:12px">
          <p><span style="color:{ACCENT};font-size:16px"><b>MERIDIAN</b></span>
             <span style="color:{MUTED}">&nbsp;1.0 &nbsp;&middot;&nbsp; Commodity &amp; markets terminal
             &nbsp;&middot;&nbsp; by WSI Resources</span></p>
          <h3 style="color:{ACCENT}">Command syntax</h3>
          <p style="color:{MUTED}">&lt;TICKER&gt; &lt;FUNCTION&gt; [ARGS] GO
             &mdash; GO is optional, case is ignored.</p>
          <table cellspacing="4">{example_rows}</table>
          <h3 style="color:{ACCENT}">Functions</h3>
          <table cellspacing="4">{rows}</table>
          <h3 style="color:{ACCENT}">Keys</h3>
          <table cellspacing="4">{key_rows}</table>
          <h3 style="color:{ACCENT}">Charts</h3>
          <p style="color:{MUTED}">Scroll to zoom, drag to pan, right-drag for a
             zoom box, right-click for autoscale and image export. The crosshair
             snaps to the nearest real observation.</p>
        </div>""")
        return "HELP"
