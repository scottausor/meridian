"""The COMMODEX Textual application.

A command bar over a single swappable content pane, which is how the
terminals this imitates actually behave: you type a function, the screen
becomes that function, ESC walks back. Screens are Rich renderables
produced by `views.py`, so the whole UI can be rendered headlessly for
testing.
"""
from __future__ import annotations

from datetime import datetime

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Footer, Input, Static

from ..core.command import Command, parse
from ..core.fundamentals import is_fundamental
from ..core.symbols import INSTRUMENTS, INSTRUMENTS_BY_KEY
from ..core.tenor import maturity_label, parse_tenor_token
from ..data import open_store
from ..data.connectors import QUOTE_CONNECTORS
from . import views

DEFAULT_INSTRUMENT = "API4"


class CommodexApp(App):
    CSS_PATH = "commodex.tcss"
    TITLE = "COMMODEX"

    BINDINGS = [
        Binding("f1", "goto('HELP')", "Help"),
        Binding("f2", "goto('MON')", "Monitor"),
        Binding("f3", "goto('CRV')", "Curve"),
        Binding("f4", "goto('SPD')", "Spreads"),
        Binding("f5", "goto('SEAS')", "Seasonality"),
        Binding("f6", "goto('NETBACK')", "Netback"),
        Binding("f7", "goto('DES')", "Specs"),
        Binding("f8", "goto('HIST')", "History"),
        Binding("escape", "back", "Back"),
        Binding("ctrl+l", "focus_command", "Command", show=False),
        Binding("ctrl+r", "refresh_live", "Refresh live", show=False),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, store=None):
        super().__init__()
        self.store = store or open_store()
        self.current_instrument = DEFAULT_INSTRUMENT
        self.history: list[Command] = []
        self.last_status = ""
        self._pane_size = (120, 40)

    # --- layout ---------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield Static(id="banner")
        with Horizontal(id="command-row"):
            yield Static("CMD", id="command-label")
            yield Input(placeholder="API4 CRV GO", id="command")
        yield Static(id="status")
        with VerticalScroll(id="content"):
            yield Static(id="screen")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#banner", Static).update(views.render_banner(self.store))
        self.query_one("#command", Input).focus()
        self.run_command(Command(function="MON", legs=[self.current_instrument]))

    def on_resize(self, event) -> None:
        self._pane_size = (event.size.width, event.size.height)

    # --- command handling ------------------------------------------------
    @on(Input.Submitted, "#command")
    def handle_submit(self, event: Input.Submitted) -> None:
        command = parse(event.value, current=self.current_instrument)
        event.input.value = ""
        if command.error:
            self.set_status(command.error, error=True)
            return
        self.run_command(command)

    def action_goto(self, function: str) -> None:
        self.run_command(Command(function=function,
                                 legs=[self.current_instrument]))

    def action_back(self) -> None:
        if len(self.history) > 1:
            self.history.pop()            # discard current
            self.run_command(self.history.pop(), remember=True)
        else:
            self.action_goto("MON")

    def action_focus_command(self) -> None:
        self.query_one("#command", Input).focus()

    def set_status(self, message: str, error: bool = False) -> None:
        style = "#ff5c5c" if error else "#8a8f98"
        stamp = datetime.now().strftime("%H:%M:%S")
        # Kept on the app as well as in the widget so headless tests can
        # assert on it without reaching into Static internals.
        self.last_status = message
        self.query_one("#status", Static).update(
            f"[{style}]{stamp}  {message}[/{style}]"
        )

    def run_command(self, command: Command, remember: bool = True) -> None:
        if command.legs and command.legs[0] in INSTRUMENTS_BY_KEY:
            self.current_instrument = command.legs[0]

        width, height = self._pane_size
        width = max(width - 8, 60)
        height = max(height - 10, 24)
        screen = self.query_one("#screen", Static)

        try:
            renderable, label = self._build(command, width, height)
        except Exception as exc:                      # keep the UI alive
            self.set_status(f"{command.function} failed: {exc}", error=True)
            return

        screen.update(renderable)
        self.query_one("#content", VerticalScroll).scroll_home(animate=False)
        self.set_status(label)
        if remember:
            self.history.append(command)
            del self.history[:-30]

    def _build(self, command: Command, width: int, height: int):
        """Dispatch a parsed command to its view. Returns (renderable, label)."""
        function = command.function
        key = command.legs[0] if command.legs else self.current_instrument

        if function == "HELP":
            return views.render_help(), "HELP"

        if function == "FUND" or is_fundamental(key):
            return views.render_fundamentals(), "FUND  gas storage (charts: desktop app)"

        if function == "MON":
            return views.render_monitor(self.store, width), "MON  watchlist"

        if function == "CRV":
            method = "pchip"
            for arg in command.args:
                if arg.lower() in ("linear", "pchip", "cubic", "ns", "nelson_siegel"):
                    method = arg.lower()
            return (views.render_curve(self.store, key, width, height, method),
                    f"CRV  {key}  fit={method}")

        if function == "HIST":
            from ..analytics.periods import parse_period
            period = parse_period(command.args)
            rank = next((r for r in (parse_tenor_token(a) for a in command.args)
                         if r is not None), 0)
            return (views.render_history(self.store, key, width, height,
                                          period, rank),
                    f"HIST  {key}  {maturity_label(rank)}  "
                    f"{period.label if period is not None else 'ALL'}")

        if function == "SEAS":
            years = 10
            for arg in command.args:
                if arg.isdigit():
                    years = int(arg)
            return (views.render_seasonality(self.store, key, width, height, years),
                    f"SEAS  {key}  {years}y")

        if function == "SPD":
            legs = command.legs if command.is_spread else []
            years = next((int(a) for a in command.args if a.isdigit()), 10)
            label = (f"SPD  {'-'.join(legs)}  {years}y" if legs
                     else f"SPD  matrix  {years}y")
            return (views.render_spread(self.store, legs, width, height, years),
                    label)

        if function == "NETBACK":
            origin = " ".join(command.args).title() if command.args else "Richards Bay"
            inst = INSTRUMENTS_BY_KEY.get(key)
            if not command.args and inst is not None and inst.port:
                origin = inst.port
            return (views.render_netback(self.store, width, height, origin),
                    f"NETBACK  {origin}")

        if function == "DES":
            return views.render_des(self.store, key), f"DES  {key}"

        if function == "QUAD":
            return views.render_quad(self.store, key, width, height), f"QUAD  {key}"

        if function == "NEWS":
            return (views.render_news(command.legs, command.args, width),
                    "NEWS  (F12 in the desktop app refreshes every 5 min)")

        if function == "REFRESH":
            self.refresh_live()
            return views.render_monitor(self.store, width), "REFRESH  started"

        return views.render_help(), f"unknown function {function}"

    # --- live data -------------------------------------------------------
    def action_refresh_live(self) -> None:
        self.refresh_live()

    @work(thread=True, exclusive=True)
    def refresh_live(self) -> None:
        """Pull fresh boards from eSignal in a worker thread.

        Network work stays off the UI thread; each instrument reports
        independently so one dead page cannot abort the whole refresh.
        """
        from datetime import timezone

        stamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        added_total, failures = 0, []

        for inst in INSTRUMENTS:
            connector = QUOTE_CONNECTORS.get(inst.source)
            if connector is None:
                continue
            self.call_from_thread(self.set_status, f"fetching {inst.key} ...")
            try:
                board = connector.fetch(inst.url)
                if board.empty:
                    failures.append(f"{inst.key}: empty board")
                    continue
                added_total += self.store.add_quotes(inst.key, board,
                                                     source=inst.source,
                                                     scraped_at=stamp)
            except Exception as exc:
                failures.append(f"{inst.key}: {type(exc).__name__}")

        summary = f"live refresh: {added_total} rows added"
        if failures:
            summary += "  |  " + "; ".join(failures)
        self.call_from_thread(self.set_status, summary, bool(failures))


def main() -> None:
    CommodexApp().run()


if __name__ == "__main__":
    main()
