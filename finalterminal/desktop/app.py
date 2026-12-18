"""COMMODEX desktop terminal (PySide6).

Same grammar and same analytics as the terminal build - `API4 CRV GO`
still works, F-keys still navigate - drawn with real vectors instead of
character cells. The monitor lives in a dock you can tear off onto a
second monitor; the function screens occupy the central stack.
"""
from __future__ import annotations

import sys
from datetime import datetime

from PySide6 import QtCore, QtGui, QtWidgets

from ..core.command import (
    FUNDAMENTAL_FUNCTIONS,
    INSTRUMENT_FREE,
    Command,
    default_function,
    parse,
)
from ..core.fundamentals import FUNDAMENTALS_BY_KEY, field_token, is_fundamental
from ..core.symbols import (
    INSTRUMENTS,
    INSTRUMENTS_BY_KEY,
    board_family,
    display_name,
    listed_instruments,
    listed_key,
    resolve,
)
from ..data import Store, open_store
from ..data.background import AfterPollResult, after_poll
from ..data.boards import POLL_MINUTES, PollResult, now_utc, poll_boards
from ..data.worldbank import WorldBankSyncResult, sync_worldbank
from ..data.yahoo_sync import YahooPollResult, YahooSyncResult, poll_yahoo, sync_yahoo

# Yahoo's front-month series move once a day; an hourly check is plenty.
YAHOO_SYNC_MINUTES = 60
from ..equities import universe
from ..equities.command import parse_equity
from ..equities.store import EquityStoreLockedError, open_equity_store
from .equity_panels import (
    EquityDashboardPanel,
    EquityDetailPanel,
    EquityRefreshWorker,
)
from ..news import REFRESH_MINUTES as NEWS_MINUTES
from ..news import NewsStoreLockedError, open_news_store
from ..fundamentals import (
    FundamentalsStoreLockedError,
    FundamentalView,
    open_fundamentals_store,
)
from ..fundamentals.gie import load_api_key
from ..core.config import DATA_DIR
from .amber_panels import AMBER_FUNCTIONS, MARKETS_PAGES
from .branding import app_icon, mark_pixmap, set_app_id, APP_NAME, PUBLISHER, VERSION, TAGLINE
from .drawings import DrawingStore
from .fund_panel import FundamentalsPanel, FundSyncWorker
from .sd_panel import SupplyDemandPanel
from .intraday_panel import IntradayPanel
from .navbar import ANALYSIS, ANALYSIS_KEYS, ANALYSIS_VIEWS, NavBar, NavButton
from .news_panel import NewsPanel, NewsRefreshWorker
from .panels import (
    CurvePanel,
    DesPanel,
    HelpPanel,
    HistoryPanel,
    MonitorPanel,
    NetbackPanel,
    SeasonalityPanel,
    SpreadPanel,
)
from .theme import ACCENT, MUTED, NEGATIVE, POSITIVE, STYLESHEET

DEFAULT_INSTRUMENT = "API4"
DEFAULT_FUNDAMENTAL = "EUSTOR"
# How often the window asks whether the storage sync is due; the sync
# itself only calls the API for regions not asked in SYNC_HOURS.
FUND_CHECK_MINUTES = 60
DEFAULT_SYMBOL = "NVDA"
# Where Meridian opens and where Home (F2 / Alt+Home / WEI) lands.
HOME_FUNCTION = "WEI"
# The commodity screens that act on the picked instrument. From anywhere
# else, picking an instrument opens DES (its spec and a 1-year chart).
INSTRUMENT_SCREENS = {"DES", "HIST", "DAY", "CRV", "SPD", "SEAS", "NETBACK", "MON"}


class RefreshWorker(QtCore.QObject):
    """One board poll off the UI thread - see `commodex.data.boards`.

    Snapshots every board, records the day's opens while the capture
    window is open, derives curve points and adds the day to the board's
    curve file (`historical data/curves/`). Then, when due, syncs the
    Yahoo histories (which also settles each one's front contract), and
    on every poll prices those front contracts - see `data.yahoo_sync`.
    With the Yahoo sync it checks the World Bank's monthly prices, which
    downloads only when a new month is due - see `data.worldbank`.
    """

    progress = QtCore.Signal(str)
    # PollResult, YahooSyncResult | None, YahooPollResult, WorldBankSyncResult | None,
    # AfterPollResult | None (PTV3 catch-up + lake publish, data/background.py)
    finished = QtCore.Signal(object, object, object, object, object)

    def __init__(self, store, with_yahoo: bool = False, others: dict | None = None):
        super().__init__()
        # A cursor is an independent connection to the same database: the
        # worker writes through it while the UI thread keeps reading
        # through the original. Taken here, on the UI thread.
        self.store = Store(store.conn.cursor())
        self.with_yahoo = with_yahoo
        # Cursors on the other stores, for the lake publish after the poll.
        self.others = {k: s.conn.cursor() for k, s in (others or {}).items() if s is not None}

    @QtCore.Slot()
    def run(self) -> None:
        yahoo = worldbank = None
        try:
            result = poll_boards(self.store, progress=self.progress.emit)
        except Exception as exc:
            result = PollResult(started_at=now_utc())
            result.failures["poll"] = f"{type(exc).__name__}: {exc}"
        if self.with_yahoo:
            try:
                yahoo = sync_yahoo(self.store, progress=self.progress.emit)
            except Exception as exc:
                yahoo = YahooSyncResult()
                yahoo.failures["sync"] = f"{type(exc).__name__}: {exc}"
            try:
                worldbank = sync_worldbank(self.store, progress=self.progress.emit)
            except Exception as exc:
                worldbank = WorldBankSyncResult()
                worldbank.failures["sync"] = f"{type(exc).__name__}: {exc}"
        self.progress.emit("pricing Yahoo front contracts ...")
        try:
            prices = poll_yahoo(self.store)
        except Exception as exc:
            prices = YahooPollResult()
            prices.failures["poll"] = f"{type(exc).__name__}: {exc}"
        self.progress.emit("publishing to the agent lake ...")
        after = None
        try:
            after = after_poll(main=self.store.conn, **self.others)
        except Exception as exc:
            after = AfterPollResult(ptv3_note=f"lake publish failed: {type(exc).__name__}: {exc}")
        for con in [self.store, *self.others.values()]:
            try:
                con.close()
            except Exception:
                pass
        self.finished.emit(result, yahoo, prices, worldbank, after)


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, store=None, equity_store=None, poll: bool = False,
                 news_store=None, fund_store=None, lake_mode: bool = False):
        """`poll` starts the board poller: once at start-up, then every
        POLL_MINUTES. Off by default so that building a window - in a test,
        say - never touches the network or the open workbooks; `main()`
        turns it on.
        """
        super().__init__()
        # lake_mode: Final Terminal's normal way to run - the window only reads
        # the lake; the background collector does every update (lake_mode.py).
        self.lake_mode = lake_mode
        self.store = store or open_store()
        self.current_instrument = DEFAULT_INSTRUMENT
        self.history: list[Command] = []
        self.last_status = ""
        self._thread: QtCore.QThread | None = None

        # The equities section keeps its own DuckDB file, so a lock on it
        # is survivable: the commodity screens carry on and only the
        # equity ones report the problem.
        self.equity_store = equity_store
        self.equity_store_error: str | None = None
        if self.equity_store is None:
            try:
                self.equity_store = open_equity_store()
            except EquityStoreLockedError as exc:
                self.equity_store_error = (
                    "equities database is open in another process - close it "
                    f"and reopen Meridian ({exc})")
            except Exception as exc:
                self.equity_store_error = (
                    f"equities database unavailable: {type(exc).__name__}: {exc}")
        self.current_symbol = DEFAULT_SYMBOL
        self.equity_range = "1Y"
        self._equity_thread: QtCore.QThread | None = None

        # News has its own DuckDB file too; a lock on it costs only NEWS.
        self.news_store = news_store
        self.news_store_error: str | None = None
        if self.news_store is None:
            try:
                self.news_store = open_news_store()
            except NewsStoreLockedError as exc:
                self.news_store_error = (
                    "news database is open in another process - close it and "
                    f"reopen Meridian ({exc})")
            except Exception as exc:
                self.news_store_error = (
                    f"news database unavailable: {type(exc).__name__}: {exc}")
        self._news_thread: QtCore.QThread | None = None

        # Fundamentals (gas storage) too: a lock costs only FUND and the
        # EUSTOR-style series.
        self.fund_store = fund_store
        self.fund_store_error: str | None = None
        if self.fund_store is None:
            try:
                self.fund_store = open_fundamentals_store()
            except FundamentalsStoreLockedError as exc:
                self.fund_store_error = (
                    "fundamentals database is open in another process - close it "
                    f"and reopen Meridian ({exc})")
            except Exception as exc:
                self.fund_store_error = (
                    f"fundamentals database unavailable: {type(exc).__name__}: {exc}")
        self._fund_thread: QtCore.QThread | None = None
        self.current_fundamental = DEFAULT_FUNDAMENTAL
        # True while HIST or SEAS is drawing a fundamental, so a bare `SEAS`
        # or F8 stays on it rather than jumping back to API4.
        self.showing_fundamental = False

        # Chart choices that stick between sessions (SEAS view, HIST line or
        # candles, studies) and the drawings made on HIST charts.
        self.settings = QtCore.QSettings("FinalTerminal", "FinalTerminal")   # never PTV3's registry key
        self.drawing_store = DrawingStore(DATA_DIR / "chart_drawings.json")

        self.setWindowTitle(f"{APP_NAME.upper()}  -  {PUBLISHER}")
        self.setWindowIcon(app_icon())
        self.resize(1680, 980)
        self.setStyleSheet(STYLESHEET)

        self._build_ui()
        self._build_shortcuts()
        self.last_analysis = "CRV"
        self.current_instrument = DEFAULT_INSTRUMENT
        self.go_home()

        self.last_poll: PollResult | None = None
        self.last_yahoo_sync = None
        if lake_mode:
            poll = False                     # the collector polls, not the window
            from .lake_mode import LakeWatcher
            self.lake_watcher = LakeWatcher(self)
            self.lake_watcher.reloaded.connect(self._on_lake_reloaded)
            self.collector_label = QtWidgets.QLabel("")
            self.statusBar().addPermanentWidget(self.collector_label)
            self.collector_timer = QtCore.QTimer(self)
            self.collector_timer.setInterval(15_000)
            self.collector_timer.timeout.connect(self._show_collector)
            self.collector_timer.start()
            self._show_collector()
        self.poll_timer = QtCore.QTimer(self)
        self.poll_timer.setInterval(POLL_MINUTES * 60 * 1000)
        self.poll_timer.timeout.connect(self.refresh_live)
        if poll:
            self.poll_timer.start()
            # Once the window is on screen, so a slow board never delays
            # the first paint.
            QtCore.QTimer.singleShot(1500, self.refresh_live)

        # Headlines on their own, faster clock. Each feed also keeps its
        # own interval, so a tick fetches only the feeds that are due.
        self.news_timer = QtCore.QTimer(self)
        self.news_timer.setInterval(NEWS_MINUTES * 60 * 1000)
        self.news_timer.timeout.connect(self.refresh_news)
        if poll and self.news_store is not None:
            self.news_timer.start()
            QtCore.QTimer.singleShot(4000, self.refresh_news)

        # Fundamentals: the Rhine gauge every hour (PEGELONLINE, no key) and
        # gas storage every few hours once an AGSI+ key is set.
        self.fund_timer = QtCore.QTimer(self)
        self.fund_timer.setInterval(FUND_CHECK_MINUTES * 60 * 1000)
        self.fund_timer.timeout.connect(self.refresh_fundamentals)
        if poll and self.fund_store is not None:
            self.fund_timer.start()
            QtCore.QTimer.singleShot(8000, self.refresh_fundamentals)

    # --- construction ----------------------------------------------------
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._build_banner())
        layout.addWidget(self._build_navbar())
        layout.addWidget(self._build_command_bar())
        layout.addWidget(self._build_analysis_bar())

        self.stack = QtWidgets.QStackedWidget()
        self.panels: dict[str, QtWidgets.QWidget] = {
            "MON": MonitorPanel(),
            "CRV": CurvePanel(),
            "HIST": HistoryPanel(settings=self.settings, drawing_store=self.drawing_store),
            "SEAS": SeasonalityPanel(settings=self.settings),
            "SPD": SpreadPanel(),
            "NETBACK": NetbackPanel(),
            "DES": DesPanel(),
            "HELP": HelpPanel(),
            "DAY": IntradayPanel(settings=self.settings),
            "NEWS": NewsPanel(self.news_store, self.news_store_error),
            "FUND": FundamentalsPanel(self.fund_store, self.fund_store_error),
            "SD": SupplyDemandPanel(self.fund_store, self.fund_store_error,
                                    settings=self.settings),
        }
        # The MARKETS pages (WEI, ECO, CMDTY - markets_panels.py) and CN (amber_panels.py).
        for name, cls in AMBER_FUNCTIONS.items():
            self.panels[name] = cls()
        self.news_panel = self.panels["NEWS"]
        self.news_panel.refresh_requested.connect(lambda: self.refresh_news(force=True))
        self.fund_panel = self.panels["FUND"]
        self.fund_panel.command_requested.connect(self.run_text)
        self.fund_panel.sync_requested.connect(lambda: self.refresh_fundamentals(force=True))
        self.sd_panel = self.panels["SD"]
        self.sd_panel.reimport.clicked.connect(lambda: self.refresh_fundamentals(
            force=True, reimport=True))
        for panel in self.panels.values():
            self.stack.addWidget(panel)
            # A toggle or a drawing tool on a panel speaks on the command line.
            signal = getattr(panel, "status", None)
            if isinstance(signal, QtCore.SignalInstance):   # DAY's `status` is a label
                signal.connect(self.set_status)

        # Equity screens take a different argument shape from the
        # commodity ones - they read a different store and carry a symbol
        # rather than an instrument - so they are kept in their own map
        # and routed separately instead of being forced into `panels`.
        self.equity_dashboard = EquityDashboardPanel()
        self.equity_detail = EquityDetailPanel()
        self.equity_panels = {"EQ": self.equity_dashboard,
                              "EQD": self.equity_detail}
        for panel in self.equity_panels.values():
            self.stack.addWidget(panel)

        self.equity_dashboard.symbol_selected.connect(self.show_equity_detail)
        self.equity_dashboard.refresh_requested.connect(self.refresh_equities)
        self.equity_detail.refresh_requested.connect(self.refresh_equity_symbol)
        self.equity_detail.range_changed.connect(self._on_equity_range)
        self.equity_detail.back_requested.connect(self.show_equity_dashboard)

        layout.addWidget(self.stack, 1)

        self.setCentralWidget(central)
        self._build_monitor_dock()

        # Connected only now: adding the first widget to the stack emits
        # currentChanged, and the equity panels must exist before the
        # strip can work out which button to light.
        self.stack.currentChanged.connect(lambda _index: self._sync_navbar())
        self.dock_monitor.visibilityChanged.connect(self.navbar.set_dock_visible)
        self.statusBar().showMessage("Ready")

    def _build_navbar(self) -> QtWidgets.QWidget:
        # Each index once; API4Q / API4Y are on DAY's tenor selector.
        self.navbar = NavBar([(i.key, display_name(i)) for i in listed_instruments()])
        self.navbar.triggered.connect(self._on_nav)
        self.navbar.instrument_chosen.connect(self._on_nav_instrument)
        return self.navbar

    def _build_analysis_bar(self) -> QtWidgets.QWidget:
        """CURVE | SPREADS | SEASONALITY | NETBACK - shown over those four views."""
        bar = QtWidgets.QWidget()
        bar.setObjectName("analysisBar")
        row = QtWidgets.QHBoxLayout(bar)
        row.setContentsMargins(8, 4, 8, 2)
        row.setSpacing(3)
        title = QtWidgets.QLabel("ANALYSIS")
        title.setStyleSheet(f"color: {MUTED}; font-size: 10px; font-weight: bold; padding-right: 6px;")
        row.addWidget(title)
        self.analysis_buttons = {}
        for action in ANALYSIS_VIEWS:
            button = NavButton(action)
            button.clicked.connect(lambda _c=False, key=action.key: self.goto(key))
            self.analysis_buttons[action.key] = button
            row.addWidget(button)
        row.addStretch(1)
        bar.setVisible(False)
        self.analysis_bar = bar
        return bar

    def open_analysis(self) -> None:
        """ANALYSIS / F7: the last view used; pressed again, the next one."""
        order = [a.key for a in ANALYSIS_VIEWS]
        current = self._current_commodity_function()
        if current in order:
            self.goto(order[(order.index(current) + 1) % len(order)])
        else:
            self.goto(self.last_analysis)

    def _sync_analysis_bar(self) -> None:
        function = self._current_commodity_function()
        showing = function in ANALYSIS_KEYS
        self.analysis_bar.setVisible(showing)
        for key, button in self.analysis_buttons.items():
            button.set_active(key == function)

    def _build_banner(self) -> QtWidgets.QWidget:
        banner = QtWidgets.QWidget()
        banner.setObjectName("banner")
        row = QtWidgets.QHBoxLayout(banner)
        row.setContentsMargins(10, 4, 10, 4)

        mark = QtWidgets.QLabel()
        mark.setObjectName("brandMark")
        mark.setPixmap(mark_pixmap(20, self.devicePixelRatioF()))
        brand = QtWidgets.QLabel(APP_NAME.upper())
        brand.setToolTip(f"{APP_NAME} {VERSION} - {TAGLINE}, by {PUBLISHER}")
        brand.setObjectName("brand")
        coverage = self.store.coverage()
        total = int(coverage["rows"].sum()) if not coverage.empty else 0
        last = coverage["last_date"].max() if not coverage.empty else "--"
        detail = QtWidgets.QLabel(
            f"{len(coverage)} instruments   {total:,} curve points   through {last}")
        detail.setStyleSheet(f"color: {MUTED};")

        row.addWidget(mark)
        row.addSpacing(6)
        row.addWidget(brand)
        row.addSpacing(16)
        row.addWidget(detail)
        row.addStretch()
        banner.setStyleSheet(f"background-color: #101317; border-bottom: 1px solid #2a2e35;")
        return banner

    def _build_command_bar(self) -> QtWidgets.QWidget:
        bar = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(bar)
        row.setContentsMargins(10, 6, 10, 6)

        label = QtWidgets.QLabel("CMD")
        label.setObjectName("cmdLabel")
        self.command_input = QtWidgets.QLineEdit()
        self.command_input.setPlaceholderText("API4 CRV GO")
        self.command_input.returnPressed.connect(self._on_command_entered)

        self.status_label = QtWidgets.QLabel("")
        self.status_label.setStyleSheet(f"color: {MUTED};")
        self.status_label.setMinimumWidth(340)
        self.status_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight
                                       | QtCore.Qt.AlignmentFlag.AlignVCenter)

        row.addWidget(label)
        row.addWidget(self.command_input, 1)
        row.addWidget(self.status_label)
        bar.setStyleSheet("background-color: #101317;")
        return bar

    def _build_monitor_dock(self) -> None:
        self.dock_monitor = QtWidgets.QDockWidget("MONITOR", self)
        self.dock_monitor.setObjectName("dockMonitor")
        self.dock_monitor.setAllowedAreas(
            QtCore.Qt.DockWidgetArea.LeftDockWidgetArea
            | QtCore.Qt.DockWidgetArea.RightDockWidgetArea
            | QtCore.Qt.DockWidgetArea.BottomDockWidgetArea)
        self.dock_panel = MonitorPanel()
        self.dock_monitor.setWidget(self.dock_panel)
        self.addDockWidget(QtCore.Qt.DockWidgetArea.BottomDockWidgetArea,
                           self.dock_monitor)
        self.dock_monitor.hide()

    def _build_shortcuts(self) -> None:
        # F2-F12 follow the top bar left to right; F1 is HELP.
        # S&D is mothballed: typing SD still opens it.
        for key, function in (("F1", "HELP"), ("F4", "DES"), ("F5", "HIST"),
                              ("F6", "DAY"), ("F8", "FUND"), ("F12", "NEWS")):
            QtGui.QShortcut(QtGui.QKeySequence(key), self,
                            lambda f=function: self.goto(f))
        QtGui.QShortcut(QtGui.QKeySequence("F2"), self, self.go_home)
        QtGui.QShortcut(QtGui.QKeySequence("F3"), self, lambda: self.show_amber("CMDTY", []))
        QtGui.QShortcut(QtGui.QKeySequence("F7"), self, self.open_analysis)
        QtGui.QShortcut(QtGui.QKeySequence("F11"), self, lambda: self.show_amber("ECO", []))

        QtGui.QShortcut(QtGui.QKeySequence("F9"), self,
                        self.show_equity_dashboard)
        QtGui.QShortcut(QtGui.QKeySequence("F10"), self,
                        lambda: self.show_equity_detail(self.current_symbol))

        # Alt+Home rather than Home: bare Home belongs to the command bar,
        # where it moves the caret to the start of the line.
        QtGui.QShortcut(QtGui.QKeySequence("Alt+Home"), self, self.go_home)
        QtGui.QShortcut(QtGui.QKeySequence("Esc"), self, self.go_back)
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+L"), self,
                        lambda: (self.command_input.setFocus(),
                                 self.command_input.selectAll()))
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+R"), self, self.refresh_current)
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+M"), self, self.toggle_dock)
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Q"), self, self.close)

    # --- command handling -------------------------------------------------
    def _on_command_entered(self) -> None:
        text = self.command_input.text()
        self.command_input.clear()
        if self.run_amber(text):
            return

        # Equities get first refusal, but `parse_equity` only claims a
        # line that is unambiguously theirs - an EQ prefix, a known
        # equity ticker, or a bare range while an equity screen is up.
        # Everything else, including every commodity alias, falls
        # through to the grammar that was already here.
        equity_command = parse_equity(text, current=self._equity_context(),
                                      default_range=self.equity_range)
        if equity_command is not None:
            if equity_command.error:
                self.set_status(equity_command.error, error=True)
                return
            self.run_equity_command(equity_command)
            return

        self.run_text(text)

    # Amber verbs on an equity: tab of the equity detail screen they open.
    _EQUITY_VERBS = {"GP": None, "DES": "Profile", "FA": "Fundamentals", "CN": "CN"}

    def run_amber(self, text: str) -> bool:
        """The amber terminal's commands. Returns True if the line was one.

        WEI, ECO, CMDTY and CN are new words, so nothing PTV3 understood
        changes. Amber's equity verbs (GP, DES, FA, CN) only apply to a
        symbol that is NOT a commodity alias - `API4 DES` is still the
        contract spec and `API4 GP` still HIST - or after an EQ prefix:
        `EQ NVDA FA`, `NVDA DES`, `TSLA GP`, `CN AAPL`.
        """
        tokens = text.strip().upper().split()
        if not tokens:
            return False
        if tokens[0] == "GO":
            tokens = tokens[1:]
        if tokens and tokens[-1] == "GO":
            tokens = tokens[:-1]
        if not tokens:
            return False
        if tokens[0] in AMBER_FUNCTIONS:
            self.show_amber(tokens[0], tokens[1:])
            return True
        if tokens[0] == "EQ":
            tokens = tokens[1:]
        elif resolve(tokens[0]) is not None or is_fundamental(tokens[0]) or "=" in tokens[0]:
            return False
        if len(tokens) >= 2 and tokens[1] in self._EQUITY_VERBS:
            symbol, verb = tokens[0], tokens[1]
            if verb == "CN":
                self.show_amber("CN", [symbol])
                return True
            self.show_equity_detail(symbol)
            tab = self._EQUITY_VERBS[verb]
            tabs = getattr(self.equity_detail, "tabs", None)
            if tab and tabs is not None:
                for i in range(tabs.count()):
                    if tabs.tabText(i) == tab:
                        tabs.setCurrentIndex(i)
            return True
        return False

    def show_amber(self, function: str, args: list[str]) -> None:
        panel = self.panels[function]
        try:
            # The MARKETS pages read their news from the terminal's own news store.
            label = panel.update_view(self.news_store if function in MARKETS_PAGES else None,
                                      None, [], args)
        except Exception as exc:
            self.set_status(f"{function}: {exc}", error=True)
            return
        self.stack.setCurrentWidget(panel)
        self.set_status(label)
        self._sync_navbar()

    def run_text(self, text: str) -> None:
        """A commodity command line - typed, or sent by a screen (FUND)."""
        command = parse(text, current=self._command_context(),
                        fallback=self.current_instrument)
        if command.error:
            self.set_status(command.error, error=True)
            return
        self.run_command(command)

    def _command_context(self) -> str:
        """What a bare function applies to: the fundamental on HIST/SEAS,
        otherwise the commodity instrument."""
        if self.showing_fundamental and self.stack.currentWidget() in (
                self.panels["HIST"], self.panels["SEAS"]):
            return self.current_fundamental
        return self.current_instrument

    def _equity_context(self) -> str | None:
        """The loaded symbol, but only while an equity screen is showing.

        This is what stops a bare `5Y` or `R` being read as an equity
        command when a coal curve has the floor.
        """
        if self.stack.currentWidget() in self.equity_panels.values():
            return self.current_symbol
        return None

    def goto(self, function: str) -> None:
        legs = [] if function in INSTRUMENT_FREE else [self.current_instrument]
        args: list[str] = []
        if function in FUNDAMENTAL_FUNCTIONS and function not in INSTRUMENT_FREE \
                and self._command_context() == self.current_fundamental:
            # F5 / F8 over EU storage: the other view of the same series,
            # keeping the field (NET, TWH, ...).
            legs = [self.current_fundamental]
            last = self.history[-1] if self.history else None
            fund = FUNDAMENTALS_BY_KEY[self.current_fundamental]
            args = [a for a in (last.args if last else []) if field_token(fund, a)]
        elif function in ("HIST", "SEAS") and self.stack.currentWidget() is self.fund_panel:
            # From the storage table, F5 / F8 open the highlighted country.
            selected = self.fund_panel.selected_key()
            if selected:
                legs = [selected]
        self.run_command(Command(function=function, legs=legs, args=args))

    def go_home(self) -> None:
        """WEI, Meridian's opening screen, with the back-stack cleared:
        after Home, Esc stays home instead of walking back."""
        self.history.clear()
        self.show_amber(HOME_FUNCTION, [])

    def toggle_dock(self) -> None:
        visible = not self.dock_monitor.isVisible()
        # Fill it before showing it; otherwise it opens as an empty table
        # and only populates on the next command.
        if visible:
            self.dock_panel.update_view(self.store, self.current_instrument,
                                        [], [])
        self.dock_monitor.setVisible(visible)

    # --- function strip ---------------------------------------------------
    def _on_nav(self, key: str) -> None:
        if key == "HOME":
            self.go_home()
        elif key == "BACK":
            self.go_back()
        elif key == "EQ":
            self.show_equity_dashboard()
        elif key == "EQD":
            self.show_equity_detail(self.current_symbol)
        elif key == "WEI":
            self.go_home()
        elif key in ("ECO", "CMDTY"):
            self.show_amber(key, [])
        elif key == ANALYSIS:
            self.open_analysis()
        elif key == "DOCK":
            self.toggle_dock()
        elif key == "REFRESH":
            self.refresh_current()
        else:
            # Commodity screens and HELP: exactly what their F-key does.
            self.goto(key)
        self._sync_navbar()

    def _current_commodity_function(self) -> str | None:
        current = self.stack.currentWidget()
        return next((name for name, panel in self.panels.items()
                     if panel is current), None)

    def _on_nav_instrument(self, key: str) -> None:
        """Switch instrument from the picker.

        On an instrument screen (CRV, SEAS, ...) the same screen re-runs
        for the new instrument, keeping arguments like `5` or `NS`. From
        the watchlist, help or an equity screen - where switching would
        show nothing new - it opens the curve, which is what typing the
        bare ticker does.
        """
        function = self._current_commodity_function()
        if function not in INSTRUMENT_SCREENS:
            function, args = "DES", []
        else:
            last = self.history[-1] if self.history else None
            args = (list(last.args)
                    if last and last.function == function and not last.is_spread
                    else [])
        self.run_command(Command(function=function, legs=[key], args=args))
        self.command_input.setFocus()

    def _sync_navbar(self) -> None:
        current = self.stack.currentWidget()
        if current is self.equity_dashboard:
            active = "EQ"
        elif current is self.equity_detail:
            active = "EQD"
        else:
            active = self._current_commodity_function()
        self.navbar.set_active(active)
        self._sync_analysis_bar()
        # API4Q typed on the command line shows as API4, its index.
        self.navbar.set_instrument(listed_key(self.current_instrument))
        self.navbar.set_symbol(self.current_symbol)

    def _sync_refreshing(self) -> None:
        self.navbar.set_refreshing(self._thread is not None
                                   or self._equity_thread is not None)

    def go_back(self) -> None:
        # Esc first cancels a half-made drawing or an active chart tool.
        current = self.stack.currentWidget()
        if hasattr(current, "cancel_pending") and current.cancel_pending():
            self.set_status("drawing cancelled")
            return
        # Inside equities, back means up one level rather than into the
        # commodity history stack.
        if self.stack.currentWidget() is self.equity_detail:
            self.show_equity_dashboard()
            return
        if self.stack.currentWidget() is self.equity_dashboard:
            self.go_home()
            return
        if len(self.history) > 1:
            self.history.pop()
            self.run_command(self.history.pop())
        else:
            self.go_home()

    def run_command(self, command: Command, remember: bool = True) -> None:
        if command.legs and command.legs[0] in INSTRUMENTS_BY_KEY:
            self.current_instrument = command.legs[0]
        fundamental = bool(command.legs) and is_fundamental(command.legs[0])
        if fundamental:
            self.current_fundamental = command.legs[0]

        function = command.function
        if function == "REFRESH":
            self.refresh_live()
            return

        # QUAD tiles four panes in the terminal build. The desktop answers
        # the same need with a dock you can drag to another monitor, so
        # honour the intent - open the dock over the curve - and say so
        # rather than silently showing a different screen.
        quad = function == "QUAD"
        if quad:
            function = "CRV"
            self.dock_monitor.setVisible(True)

        panel = self.panels.get(function)
        if panel is None:
            self.set_status(f"unknown function {command.function}", error=True)
            return

        key = command.legs[0] if command.legs else self.current_instrument
        # Fundamentals read their own store: FUND the whole of it, HIST and
        # SEAS one field of one series, shaped like a price series.
        store = self.store
        if function in ("FUND", "SD"):
            store = self.fund_store
        elif fundamental:
            if function not in FUNDAMENTAL_FUNCTIONS:
                self.set_status(f"{key} is a fundamental series - HIST, SEAS or FUND "
                                f"draw it, not {function}", error=True)
                return
            if self.fund_store is None:
                self.set_status(self.fund_store_error or "fundamentals unavailable",
                                error=True)
                return
            store = FundamentalView.for_command(self.fund_store, FUNDAMENTALS_BY_KEY[key],
                                                command.args)
        try:
            label = panel.update_view(store, key, command.legs, command.args)
        except Exception as exc:
            self.set_status(f"{command.function} failed: "
                            f"{type(exc).__name__}: {exc}", error=True)
            return

        self.showing_fundamental = fundamental and function != "FUND"
        if function in ANALYSIS_KEYS:
            self.last_analysis = function
        self.stack.setCurrentWidget(panel)
        # The docked watchlist tracks whatever else is on screen.
        if self.dock_monitor.isVisible():
            self.dock_panel.update_view(self.store, key, command.legs, command.args)
        if quad:
            label += "   |   QUAD: desktop tiles with docks - Ctrl+M toggles"
        self.set_status(label)
        if remember:
            self.history.append(command)
            del self.history[:-30]
        # API4 CRV -> NEWC CRV changes the instrument without changing the
        # widget on show, so currentChanged alone would miss it.
        self._sync_navbar()

    def set_status(self, message: str, error: bool = False) -> None:
        self.last_status = message
        colour = NEGATIVE if error else MUTED
        self.status_label.setStyleSheet(f"color: {colour};")
        self.status_label.setText(message)
        self.statusBar().showMessage(
            f"{datetime.now():%H:%M:%S}   {message}", 0 if error else 8000)

    # --- equities ---------------------------------------------------------
    def run_equity_command(self, command) -> None:
        if command.function == "EQREFRESH":
            self.show_equity_dashboard()
            self.refresh_equities()
            return

        if command.function == "EQD" and command.symbol:
            self.show_equity_detail(command.symbol, command.range_label)
            if command.refresh:
                self.refresh_equity_symbol(command.symbol)
            return

        self.show_equity_dashboard()

    def _equity_store_ready(self) -> bool:
        if self.equity_store is not None:
            return True
        self.set_status(self.equity_store_error or "equities unavailable",
                        error=True)
        return False

    def show_equity_dashboard(self) -> None:
        if not self._equity_store_ready():
            return
        try:
            label = self.equity_dashboard.update_view(self.equity_store)
        except Exception as exc:
            self.set_status(f"EQ failed: {type(exc).__name__}: {exc}", error=True)
            return
        self.stack.setCurrentWidget(self.equity_dashboard)
        self.set_status(label)

    def show_equity_detail(self, symbol: str, range_label: str | None = None) -> None:
        if not self._equity_store_ready():
            return
        self.current_symbol = symbol
        self.equity_range = range_label or self.equity_range
        try:
            label = self.equity_detail.update_view(
                self.equity_store, symbol, self.equity_range)
        except Exception as exc:
            self.set_status(f"EQD {symbol} failed: "
                            f"{type(exc).__name__}: {exc}", error=True)
            return
        self.stack.setCurrentWidget(self.equity_detail)
        self.set_status(label)
        self._sync_navbar()

    def _on_equity_range(self, label: str) -> None:
        self.show_equity_detail(self.current_symbol, label)

    def refresh_current(self) -> None:
        """Ctrl+R refreshes whichever section has the floor."""
        current = self.stack.currentWidget()
        if current is self.equity_detail:
            self.refresh_equity_symbol(self.current_symbol)
        elif current is self.equity_dashboard:
            self.refresh_equities()
        elif current is self.news_panel:
            self.refresh_news(force=True)
        elif current in (self.fund_panel, self.sd_panel) or (
                self.showing_fundamental and current in (self.panels["HIST"],
                                                         self.panels["SEAS"])):
            self.refresh_fundamentals(force=True)
        else:
            self.refresh_live()

    def refresh_equities(self, symbols: list[str] | None = None,
                         deep: bool = False, with_profile: bool = False) -> None:
        if self.lake_mode:
            self._ask_collector({"equity_symbol": symbols[0]} if symbols and len(symbols) == 1 else None)
            return
        if not self._equity_store_ready():
            return
        if self._equity_thread is not None:
            self.set_status("equity refresh already running")
            return

        targets = symbols or list(universe.SYMBOLS)
        self.equity_dashboard.set_busy(True)
        self.equity_detail.set_busy(True)
        self.set_status(f"equity refresh: {len(targets)} symbols ...")

        self._equity_thread = QtCore.QThread(self)
        self._equity_worker = EquityRefreshWorker(
            self.equity_store, targets, deep=deep, with_profile=with_profile)
        self._equity_worker.moveToThread(self._equity_thread)
        self._equity_thread.started.connect(self._equity_worker.run)
        self._equity_worker.progress.connect(self.set_status)
        self._equity_worker.finished.connect(self._on_equity_refresh_finished)
        self._equity_thread.start()
        self._sync_refreshing()

    def refresh_equity_symbol(self, symbol: str) -> None:
        """One symbol, but pulling depth and fundamentals as well."""
        self.refresh_equities([symbol], deep=True, with_profile=True)

    @QtCore.Slot(object)
    def _on_equity_refresh_finished(self, result) -> None:
        self._equity_thread.quit()
        self._equity_thread.wait()
        self._equity_thread = None
        self._sync_refreshing()
        self.equity_dashboard.set_busy(False)
        self.equity_detail.set_busy(False)

        # Redraw whichever equity screen is showing so the new numbers
        # land without the user having to re-issue the command.
        current = self.stack.currentWidget()
        if current is self.equity_dashboard:
            self.equity_dashboard.update_view(self.equity_store)
        elif current is self.equity_detail and self.current_symbol:
            self.equity_detail.update_view(self.equity_store,
                                           self.current_symbol,
                                           self.equity_range)

        failed = bool(result.errors) or not result.ok
        self.set_status(f"equity refresh: {result.summary()}", failed)
        self.status_label.setStyleSheet(
            f"color: {NEGATIVE if failed else POSITIVE};")

    # --- news ---------------------------------------------------------------
    def refresh_news(self, force: bool = False) -> None:
        """Fetch the feeds that are due - all of them with `force`."""
        if self.lake_mode:
            if force:
                self._ask_collector()
            return
        if self.news_store is None:
            if force:
                self.set_status(self.news_store_error or "news unavailable", error=True)
            return
        if self._news_thread is not None:
            if force:
                self.set_status("news refresh already running")
            return
        self.news_panel.set_busy(True)
        if force:
            self.set_status("fetching headlines ...")
        self._news_thread = QtCore.QThread(self)
        self._news_worker = NewsRefreshWorker(self.news_store, force=force)
        self._news_worker.moveToThread(self._news_thread)
        self._news_thread.started.connect(self._news_worker.run)
        self._news_worker.finished.connect(self._on_news_finished)
        self._news_thread.start()

    @QtCore.Slot(object)
    def _on_news_finished(self, result) -> None:
        self._news_thread.quit()
        self._news_thread.wait()
        self._news_thread = None
        self.news_panel.set_busy(False)
        failed = "refresh" in result.failures
        if self.stack.currentWidget() is self.news_panel:
            label = self.news_panel.reload()
            self.set_status(f"{label}   ||   {result.summary()}", failed)
        elif result.new or failed:
            # Elsewhere, a quiet word in the status bar - not the command
            # line, which belongs to the screen on show.
            self.statusBar().showMessage(
                f"{datetime.now():%H:%M:%S}   {result.summary()}   (F12 NEWS)", 15000)

    # --- fundamentals -------------------------------------------------------
    def refresh_fundamentals(self, force: bool = False, reimport: bool = False) -> None:
        """Sync the fundamentals - only what is due, unless forced: the river
        gauges (PEGELONLINE, no key) and gas storage (AGSI+, with a key)."""
        if self.lake_mode:
            if force or reimport:
                self._ask_collector({"reimport": True} if reimport else None)
            return
        if self.fund_store is None:
            if force:
                self.set_status(self.fund_store_error or "fundamentals unavailable",
                                error=True)
            return
        if self._fund_thread is not None:
            if force:
                self.set_status("fundamentals sync already running")
            return
        self.fund_panel.set_busy(True)
        self.sd_panel.reimport.setEnabled(False)
        if reimport:
            self.set_status("re-reading every workbook in supply-demand/ (a few minutes) ...")
        elif force:
            self.set_status("syncing the Rhine gauge"
                            + (" and gas storage ..." if load_api_key() else " ...")
                            + " and checking supply-demand/")
        self._fund_thread = QtCore.QThread(self)
        self._fund_worker = FundSyncWorker(self.fund_store, force=force, reimport=reimport)
        self._fund_worker.moveToThread(self._fund_thread)
        self._fund_thread.started.connect(self._fund_worker.run)
        self._fund_worker.finished.connect(self._on_fund_finished)
        self._fund_thread.start()

    @QtCore.Slot(object)
    def _on_fund_finished(self, result) -> None:
        self._fund_thread.quit()
        self._fund_thread.wait()
        self._fund_thread = None
        self.fund_panel.set_busy(False)
        self.sd_panel.reimport.setEnabled(True)
        failed = not result.ok
        current = self.stack.currentWidget()
        on_fundamental = current in (self.fund_panel, self.sd_panel) or (
            self.showing_fundamental and current in (self.panels["HIST"], self.panels["SEAS"]))
        if on_fundamental and result.rows and self.history:
            self.run_command(self.history[-1], remember=False)
        if on_fundamental:
            self.set_status(result.summary(), failed)
        elif result.rows or failed:
            self.statusBar().showMessage(
                f"{datetime.now():%H:%M:%S}   {result.summary()}   (F8 FUND)", 15000)

    # --- lake mode: the collector updates, the window reads -----------------
    def _ask_collector(self, what: dict | None = None) -> None:
        from .. import collector
        if not collector.is_running():
            collector.start_detached()
            self.set_status("starting the data collector - new data in a minute or two")
        else:
            self.set_status("asked the collector to update now - the screen reloads when it publishes")
        collector.request(what)

    def _show_collector(self) -> None:
        from .. import collector
        from datetime import datetime as _dt, timezone as _tz
        st = collector.read_state()
        running = collector.is_running()

        def local(iso):
            try:
                return _dt.fromisoformat(iso).replace(tzinfo=_tz.utc).astimezone().strftime("%H:%M")
            except (TypeError, ValueError):
                return "--"
        if not running:
            text, colour = "COLLECTOR STOPPED - Ctrl+R starts it", NEGATIVE
        elif st.get("status") == "updating":
            text, colour = f"updating since {local(st.get('cycle_started'))}", ACCENT
        else:
            fails = st.get("failures") or []
            text = (f"data {local(st.get('cycle_finished'))}  next {local(st.get('next_cycle'))}"
                    + (f"  ({len(fails)} source{'s' if len(fails) > 1 else ''} failed)" if fails else ""))
            colour = NEGATIVE if fails else MUTED
        self.collector_label.setText(text + "  ")
        self.collector_label.setStyleSheet(f"color: {colour};")
        self.collector_label.setToolTip("\n".join(f"{k}: {v}" for k, v in (st.get("results") or {}).items()))

    @QtCore.Slot(object)
    def _on_lake_reloaded(self, cons) -> None:
        warmed = cons.pop("warm")
        old = [self.store.conn]
        self.store.reset(cons["main"])
        self.store._curves, self.store._frames = warmed._curves, warmed._frames
        for attr, name in (("fund_store", "fundamentals"), ("news_store", "news"),
                           ("equity_store", "equities")):
            obj = getattr(self, attr)
            if obj is not None:
                old.append(obj.conn)
                obj.conn = cons[name]
        for con in old:
            try:
                con.close()
            except Exception:
                pass
        self.lake_watcher.done()
        self._show_collector()
        # Redraw the screen on show, as a poll did in PTV3. Not remembered.
        current = self.stack.currentWidget()
        try:
            if current is self.news_panel:
                self.news_panel.reload()
            elif current is self.equity_dashboard:
                self.equity_dashboard.update_view(self.equity_store)
            elif current is self.equity_detail and self.current_symbol:
                self.equity_detail.update_view(self.equity_store, self.current_symbol, self.equity_range)
            elif hasattr(current, "reload_data"):
                current.reload_data()
            elif current in self.panels.values() and self.history and not hasattr(current, "fetch"):
                self.run_command(self.history[-1], remember=False)
        except Exception as exc:
            self.set_status(f"redraw after update failed: {exc}", error=True)

    # --- live refresh -----------------------------------------------------
    def refresh_live(self) -> None:
        """Poll every board now. The timer calls this every POLL_MINUTES."""
        if self.lake_mode:
            self._ask_collector()
            return
        if self._thread is not None:
            self.set_status("board poll already running")
            return

        self.set_status("polling eSignal boards ...")
        yahoo_due = (self.last_yahoo_sync is None
                     or (now_utc() - self.last_yahoo_sync).total_seconds()
                     >= YAHOO_SYNC_MINUTES * 60)
        self._thread = QtCore.QThread(self)
        self._worker = RefreshWorker(self.store, with_yahoo=yahoo_due, others={
            "fundamentals": self.fund_store, "news": self.news_store,
            "equities": self.equity_store})
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self.set_status)
        self._worker.finished.connect(self._on_refresh_finished)
        self._thread.start()
        self._sync_refreshing()

    @QtCore.Slot(object, object, object, object, object)
    def _on_refresh_finished(self, result, yahoo=None, prices=None, worldbank=None,
                             after=None) -> None:
        self._thread.quit()
        self._thread.wait()
        self._thread = None
        self._sync_refreshing()
        self.last_poll = result
        if yahoo is not None:
            self.last_yahoo_sync = now_utc()

        # Redraw the commodity screen on show so a 15-minute poll lands
        # without the user re-issuing the command. Not remembered: a timer
        # tick must not grow the back-stack.
        current = self.stack.currentWidget()
        if current in self.panels.values() and self.history:
            self.run_command(self.history[-1], remember=False)

        failed = bool(result.failures) or any(
            r.get("locked") or r.get("error") for r in result.exports.values())
        message = (result.summary() if result.closed
                   else f"eSignal: {result.summary()}")
        if yahoo is not None:
            failed = failed or bool(yahoo.failures or yahoo.refused)
            message += f"   ||   {yahoo.summary()}"
        if prices is not None and prices.summary():
            # Individual misses (a contract Yahoo has no bars for) are
            # shown in the summary; only a failed poll as a whole is red.
            failed = failed or "poll" in prices.failures
            message += f"   ||   {prices.summary()}"
        if worldbank is not None and worldbank.summary():
            # Quiet unless a new month arrived or the check failed.
            failed = failed or bool(worldbank.failures or worldbank.refused)
            message += f"   ||   {worldbank.summary()}"
        if after is not None and after.summary():
            message += f"   ||   {after.summary()}"
        self.set_status(message, failed)
        self.status_label.setStyleSheet(
            f"color: {NEGATIVE if failed else POSITIVE};")

    def closeEvent(self, event) -> None:
        self.poll_timer.stop()
        self.news_timer.stop()
        self.fund_timer.stop()
        for thread in (self._thread, self._equity_thread, self._news_thread,
                       self._fund_thread):
            if thread is not None:
                thread.quit()
                thread.wait(3000)
        self.store.close()
        if self.equity_store is not None:
            self.equity_store.close()
        if self.news_store is not None:
            self.news_store.close()
        if self.fund_store is not None:
            self.fund_store.close()
        super().closeEvent(event)


def apply_app_font(app: QtWidgets.QApplication) -> None:
    """Pick a monospace family that actually exists and set it globally.

    Done in code rather than left to the stylesheet's font-family list so
    that pyqtgraph's axis labels - which read the application font, not
    the QSS - match the rest of the terminal.
    """
    available = set(QtGui.QFontDatabase.families())
    for family in ("Consolas", "Cascadia Mono", "DejaVu Sans Mono",
                   "Courier New"):
        if family in available:
            app.setFont(QtGui.QFont(family, 9))
            return


def main() -> int:
    # Before any window exists: COMMODEX's own taskbar button and icon,
    # not Python's (see branding.py).
    set_app_id()
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(PUBLISHER)
    app.setApplicationVersion(VERSION)
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    apply_app_font(app)

    # The window only reads the lake; the collector (started at logon, or
    # now if it is not running) does every update.
    from .. import collector
    from .lake_mode import build_stores
    collector.start_detached()
    window = MainWindow(lake_mode=True, **build_stores())
    window.show()
    window.command_input.setFocus()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
