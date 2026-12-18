"""`python -m finalterminal eq ...` - the equities section without a GUI.

Useful for three things: seeding the cache before the first launch so the
dashboard opens populated, checking that Yahoo is actually reachable from
this machine, and reading the board from a session with no display.

    python -m finalterminal eq refresh              every watchlist symbol
    python -m finalterminal eq refresh NVDA AAPL    just these
    python -m finalterminal eq dash                 print the dashboard
    python -m finalterminal eq quote NVDA           one symbol in detail
    python -m finalterminal eq status               what the cache holds
    python -m finalterminal eq check                can this machine reach Yahoo
"""
from __future__ import annotations

import pandas as pd
from rich.console import Console
from rich.table import Table

from . import service, universe
from .provider import ProviderUnavailable, YahooProvider
from .store import EquityStoreLockedError, open_equity_store

ACCENT = "#ff9f1c"
GOOD = "#3ddc84"
BAD = "#ff5c5c"
DIM = "#8a8f98"


def _signed(value, suffix: str = "") -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return f"[{DIM}]--[/]"
    colour = GOOD if value > 0 else BAD if value < 0 else DIM
    return f"[{colour}]{value:+,.2f}{suffix}[/]"


def _resolve_symbols(raw: list[str] | None) -> list[str]:
    if not raw:
        return list(universe.SYMBOLS)
    return [universe.resolve(token).symbol for token in raw]


def cmd_refresh(args) -> int:
    console = Console()
    symbols = _resolve_symbols(args.symbols)
    deep = bool(args.deep or args.symbols)

    store = open_equity_store()
    try:
        console.print(f"[bold {ACCENT}]equities refresh[/] - {len(symbols)} "
                      f"symbols, {args.period} of history"
                      + (", with depth and profiles" if deep else ""))
        if deep and len(symbols) == 1:
            result = service.refresh_symbol(store, symbols[0],
                                            period=args.period)
        else:
            result = service.refresh(store, symbols, period=args.period,
                                     deep=deep,
                                     progress=lambda m: console.print(f"[{DIM}]{m}[/]"))
        console.print()
        console.print(result.summary())
        for error in result.errors:
            console.print(f"[{BAD}]{error}[/]")

        failures = {}
        for report in (result.quotes, result.bars):
            if report:
                failures.update(report.failures)
        if failures:
            console.print(f"\n[{DIM}]symbols with no data:[/]")
            for symbol, reason in sorted(failures.items()):
                console.print(f"  [{DIM}]{symbol:<10}[/] {reason}")
        return 0 if result.ok else 1
    finally:
        store.close()


def cmd_dash(args) -> int:
    console = Console()
    store = open_equity_store(read_only=True)
    try:
        frame = service.dashboard_frame(store)
        if frame["last"].notna().sum() == 0:
            console.print(f"[{BAD}]nothing cached[/] - run: "
                          f"python -m finalterminal eq refresh")
            return 1

        for name, _ in universe.sections():
            rows = frame[frame["section"] == name]
            if rows.empty:
                continue
            table = Table(title=name, title_style=f"bold {ACCENT}",
                          title_justify="left", header_style=ACCENT,
                          box=None, padding=(0, 2))
            table.add_column("Ticker", style=ACCENT)
            table.add_column("Name")
            table.add_column("Last", justify="right")
            table.add_column("Change", justify="right")
            table.add_column("%", justify="right")
            table.add_column("As of", style=DIM)

            for _, row in rows.iterrows():
                stamp = row["quote_time"]
                table.add_row(
                    row["symbol"],
                    row["name"],
                    universe.format_price(row["last"], row["kind"], row["unit"]),
                    _signed(row["change"]),
                    _signed(row["change_pct"], "%"),
                    ("--" if stamp is None or pd.isna(stamp)
                     else f"{pd.Timestamp(stamp):%Y-%m-%d %H:%M}")
                    + ("  stale" if row["stale"] else ""),
                )
            console.print(table)
            console.print()
        return 0
    finally:
        store.close()


def cmd_quote(args) -> int:
    console = Console()
    symbol = universe.resolve(args.symbol).symbol
    store = open_equity_store(read_only=True)
    try:
        bundle = service.detail(store, symbol, args.range)
        equity, quote, stats = bundle.equity, bundle.quote, bundle.stats

        if not quote and not bundle.has_bars:
            console.print(f"[{BAD}]nothing cached for {symbol}[/] - run: "
                          f"python -m finalterminal eq refresh {symbol}")
            return 1

        # A symbol that was fetched but came back empty - a delisted or
        # never-listed ticker - still gets its table and its note
        # printed, because the note is the answer. The exit code is what
        # reports the absence, so a script can tell the difference.
        has_price = (quote.get("last") is not None
                     and not pd.isna(quote.get("last")))
        exit_code = 0 if (has_price or bundle.has_bars) else 1

        console.print(f"[bold {ACCENT}]{equity.symbol}[/]  {equity.name}   "
                      f"[{DIM}]{equity.kind}[/]")
        price = universe.format_price(quote.get("last") or stats.get("last"),
                                      equity.kind, equity.unit)
        console.print(f"  {price}   {_signed(quote.get('change'))}   "
                      f"{_signed(quote.get('change_pct'), '%')}")
        console.print()

        table = Table(box=None, header_style=ACCENT, padding=(0, 2))
        table.add_column("Field", style=DIM)
        table.add_column("Value", justify="right")

        def price_of(value):
            return universe.format_price(value, equity.kind, equity.unit)

        pairs = [
            ("Previous close", price_of(quote.get("previous_close"))),
            ("Open", price_of(quote.get("open"))),
            ("Day range", f"{price_of(quote.get('day_low'))} .. "
                          f"{price_of(quote.get('day_high'))}"),
            ("52-week range", f"{price_of(quote.get('year_low'))} .. "
                              f"{price_of(quote.get('year_high'))}"),
            ("Bid", price_of(quote.get("bid"))),
            ("Offer", price_of(quote.get("ask"))),
            ("Spread (bps)",
             f"{bundle.spread['spread_bps']:,.1f}" if bundle.spread else "--"),
            ("Volume", f"{quote.get('volume'):,.0f}"
             if quote.get("volume") else "--"),
            ("Market cap", service.format_big(quote.get("market_cap"))),
            ("Currency", str(quote.get("currency") or equity.currency)),
            ("Exchange", str(quote.get("exchange") or "--")),
            ("50-day MA", price_of(stats.get("ma50"))),
            ("200-day MA", price_of(stats.get("ma200"))),
            ("Annualised vol", f"{stats['annualised_vol_pct']:,.1f}%"
             if stats.get("annualised_vol_pct") else "--"),
            ("Max drawdown", f"{stats['max_drawdown_pct']:,.1f}%"
             if stats.get("max_drawdown_pct") else "--"),
            ("Bars cached", f"{stats.get('bars', 0):,}"),
        ]
        for label, value in pairs:
            table.add_row(label, value)
        console.print(table)

        if not bundle.returns.empty:
            console.print()
            returns = Table(title="Returns", title_style=f"bold {ACCENT}",
                            title_justify="left", box=None,
                            header_style=ACCENT, padding=(0, 2))
            returns.add_column("Period", style=ACCENT)
            returns.add_column("From", style=DIM)
            returns.add_column("Change %", justify="right")
            for _, row in bundle.returns.iterrows():
                stamp = row["from_date"]
                returns.add_row(
                    row["period"],
                    "--" if pd.isna(stamp) else f"{pd.Timestamp(stamp):%Y-%m-%d}",
                    _signed(row["change_pct"], "%"))
            console.print(returns)

        if equity.note:
            console.print(f"\n[{ACCENT}]note[/] {equity.note}")
        if exit_code:
            console.print(f"\n[{BAD}]no price data for {symbol}[/]"
                          + (f" - {quote['error']}" if quote.get("error") else ""))
        return exit_code
    finally:
        store.close()


def cmd_status(args) -> int:
    console = Console()
    store = open_equity_store(read_only=True)
    try:
        console.print(f"[bold {ACCENT}]equities cache[/]")
        console.print(f"  bars     : {store.count('equity_bars'):,}")
        console.print(f"  quotes   : {store.count('equity_quotes'):,}")
        console.print(f"  profiles : {store.count('equity_profile'):,}")

        coverage = store.coverage()
        if coverage.empty:
            console.print(f"\n[{BAD}]empty[/] - run: "
                          f"python -m finalterminal eq refresh")
            return 1
        console.print()
        console.print(coverage.to_string(index=False))

        missing = sorted(set(universe.SYMBOLS) - set(coverage["symbol"]))
        if missing:
            console.print(f"\n[{DIM}]never fetched:[/] {', '.join(missing)}")
        return 0
    finally:
        store.close()


def cmd_check(args) -> int:
    """Can this machine actually reach Yahoo, and via which backend."""
    console = Console()
    console.print(f"[bold {ACCENT}]Yahoo connectivity check[/]")

    try:
        import yfinance
        console.print(f"  [{GOOD}]yfinance[/] {yfinance.__version__} installed")
    except Exception:
        console.print(f"  [{DIM}]yfinance not installed[/] - falling back to "
                      f"the chart API (no bid/offer, no fundamentals)")

    try:
        provider = YahooProvider()
    except ProviderUnavailable as exc:
        console.print(f"  [{BAD}]{exc}[/]")
        return 1
    console.print(f"  backend  : [{ACCENT}]{provider.backend_name}[/]")

    symbol = args.symbol or "AAPL"
    console.print(f"  probing  : {symbol}")
    quotes, report = provider.quote([symbol], deep=True)
    row = quotes.iloc[0]

    if row["last"] is None or pd.isna(row["last"]):
        console.print(f"  [{BAD}]no price returned[/] - {row['error'] or 'unknown'}")
        console.print(f"\n[{DIM}]If this times out rather than erroring, the "
                      f"connection is being blocked before it reaches Yahoo - "
                      f"check a firewall, VPN or DNS filter rather than the "
                      f"code.[/]")
        return 1

    console.print(f"  [{GOOD}]price[/]    : {row['last']:,.2f} "
                  f"{row['currency'] or ''}")
    depth = ("--" if row["bid"] is None or pd.isna(row["bid"])
             else f"{row['bid']:,.2f} / {row['ask']:,.2f}")
    console.print(f"  bid/offer: {depth}")
    console.print(f"  {report.summary()}")

    bars = provider.history(symbol, period="1mo")
    console.print(f"  history  : {len(bars)} daily bars"
                  + (f", latest {pd.Timestamp(bars['date'].max()):%Y-%m-%d}"
                     if not bars.empty else ""))
    return 0


def register(subparsers) -> None:
    """Attach the `eq` command group to the main parser."""
    parser = subparsers.add_parser("eq", help="equities: Yahoo stocks, "
                                              "indices, crypto and FX")
    group = parser.add_subparsers(dest="eq_action")

    refresh = group.add_parser("refresh", help="pull quotes and history")
    refresh.add_argument("symbols", nargs="*",
                         help="tickers to refresh (default: the whole watchlist)")
    refresh.add_argument("--period", default=service.DEFAULT_PERIOD,
                         help="how much history to pull (default: 5y)")
    refresh.add_argument("--deep", action="store_true",
                         help="also pull bid/offer (implied when symbols are named)")

    group.add_parser("dash", help="print the dashboard")
    group.add_parser("status", help="what the equities cache holds")

    quote = group.add_parser("quote", help="one symbol in detail")
    quote.add_argument("symbol")
    quote.add_argument("--range", default="1Y",
                       choices=[label for label, _, _ in service.RANGE_PRESETS])

    check = group.add_parser("check", help="test Yahoo connectivity")
    check.add_argument("symbol", nargs="?", default="AAPL")


HANDLERS = {
    "refresh": cmd_refresh,
    "dash": cmd_dash,
    "status": cmd_status,
    "quote": cmd_quote,
    "check": cmd_check,
    None: cmd_dash,
}


def main(args) -> int:
    """Dispatch an `eq` subcommand, reporting a lock rather than raising."""
    handler = HANDLERS.get(getattr(args, "eq_action", None), cmd_dash)
    try:
        return handler(args)
    except EquityStoreLockedError as exc:
        console = Console(stderr=True)
        console.print(f"[{BAD}]The equities database is in use by another "
                      f"process.[/]")
        console.print("\nDuckDB allows a single read-write connection, so a "
                      "running COMMODEX\nwindow holds it. Close the window, "
                      "or use the Refresh button there.")
        console.print(f"\n[{DIM}]{exc}[/]")
        return 1
