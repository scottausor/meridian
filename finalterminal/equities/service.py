"""What the screens ask for, assembled from provider + store + analytics.

The panels stay thin by calling into here: the dashboard asks for one
frame of tiles, the detail screen asks for one bundle, and neither has
to know whether the numbers came off the wire or out of the cache.

Cache-first is the rule. Every screen renders from DuckDB and a refresh
is an explicit act - the button, `Ctrl+R`, or `commodex eq refresh`.
That keeps the app usable with no connectivity and stops an idle window
from quietly hammering Yahoo.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from . import universe
from .analytics import (
    bar_stats,
    period_returns,
    sparkline_points,
    spread_metrics,
)
from .provider import FetchReport, YahooProvider

# How much history a refresh pulls. Long enough for a 200-day moving
# average and a 5-year chart, short enough that 38 symbols stay quick.
DEFAULT_PERIOD = "5y"
SPARKLINE_DAYS = 90

# Chart range buttons -> (Yahoo period, bar interval).
RANGE_PRESETS: list[tuple[str, str, str]] = [
    ("1M", "1mo", "1d"),
    ("3M", "3mo", "1d"),
    ("6M", "6mo", "1d"),
    ("1Y", "1y", "1d"),
    ("5Y", "5y", "1d"),
    ("MAX", "max", "1d"),
]

RANGE_DAYS = {"1M": 31, "3M": 93, "6M": 186, "1Y": 366, "5Y": 1830, "MAX": None}


# --- company / fundamental field maps -----------------------------------
# (label, Yahoo key, kind). Kinds are rendered by `format_field`.
PROFILE_FIELDS: list[tuple[str, str, str]] = [
    ("Name", "longName", "text"),
    ("Symbol", "symbol", "text"),
    ("Exchange", "fullExchangeName", "text"),
    ("Quote type", "quoteType", "text"),
    ("Currency", "currency", "text"),
    ("Sector", "sector", "text"),
    ("Industry", "industry", "text"),
    ("Country", "country", "text"),
    ("City", "city", "text"),
    ("Employees", "fullTimeEmployees", "int"),
    ("Website", "website", "text"),
    ("IR site", "irWebsite", "text"),
]

VALUATION_FIELDS: list[tuple[str, str, str]] = [
    ("Market cap", "marketCap", "big"),
    ("Enterprise value", "enterpriseValue", "big"),
    ("Trailing P/E", "trailingPE", "ratio"),
    ("Forward P/E", "forwardPE", "ratio"),
    ("PEG", "trailingPegRatio", "ratio"),
    ("Price / book", "priceToBook", "ratio"),
    ("Price / sales", "priceToSalesTrailing12Months", "ratio"),
    ("EV / EBITDA", "enterpriseToEbitda", "ratio"),
    ("Beta", "beta", "ratio"),
]

EARNINGS_FIELDS: list[tuple[str, str, str]] = [
    ("Revenue (ttm)", "totalRevenue", "big"),
    ("Revenue growth", "revenueGrowth", "frac_pct"),
    ("EBITDA", "ebitda", "big"),
    ("Gross margin", "grossMargins", "frac_pct"),
    ("Operating margin", "operatingMargins", "frac_pct"),
    ("Profit margin", "profitMargins", "frac_pct"),
    ("Return on equity", "returnOnEquity", "frac_pct"),
    ("EPS (trailing)", "trailingEps", "num"),
    ("EPS (forward)", "forwardEps", "num"),
    ("Earnings growth", "earningsGrowth", "frac_pct"),
    ("Free cash flow", "freeCashflow", "big"),
    ("Total cash", "totalCash", "big"),
    ("Total debt", "totalDebt", "big"),
    ("Debt / equity", "debtToEquity", "ratio"),
]

SHAREHOLDER_FIELDS: list[tuple[str, str, str]] = [
    ("Dividend rate", "dividendRate", "num"),
    ("Dividend yield", "dividendYield", "yield"),
    ("Payout ratio", "payoutRatio", "frac_pct"),
    ("Ex-dividend date", "exDividendDate", "epoch_date"),
    ("Shares outstanding", "sharesOutstanding", "big"),
    ("Float", "floatShares", "big"),
    ("Held by insiders", "heldPercentInsiders", "frac_pct"),
    ("Held by institutions", "heldPercentInstitutions", "frac_pct"),
    ("Short ratio", "shortRatio", "ratio"),
]

ANALYST_FIELDS: list[tuple[str, str, str]] = [
    ("Recommendation", "recommendationKey", "text"),
    ("Analysts covering", "numberOfAnalystOpinions", "int"),
    ("Target mean", "targetMeanPrice", "num"),
    ("Target high", "targetHighPrice", "num"),
    ("Target low", "targetLowPrice", "num"),
]

FUNDAMENTAL_GROUPS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("Valuation", VALUATION_FIELDS),
    ("Earnings and returns", EARNINGS_FIELDS),
    ("Shareholder", SHAREHOLDER_FIELDS),
    ("Analyst", ANALYST_FIELDS),
]


def format_big(value) -> str:
    """1_234_567_890 -> 1.23B. Market caps are unreadable in full."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "--"
    if number != number:
        return "--"
    sign = "-" if number < 0 else ""
    number = abs(number)
    for cut, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if number >= cut:
            return f"{sign}{number / cut:,.2f}{suffix}"
    return f"{sign}{number:,.2f}"


def format_field(value, kind: str) -> str:
    """Render one Yahoo field according to its declared kind."""
    if value is None or value == "" or (isinstance(value, float) and value != value):
        return "--"
    if kind == "text":
        return str(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number != number:
        return "--"

    if kind == "big":
        return format_big(number)
    if kind == "int":
        return f"{number:,.0f}"
    if kind == "ratio":
        return f"{number:,.2f}"
    if kind == "frac_pct":
        # Yahoo reports margins and growth as fractions (0.243 = 24.3%).
        return f"{number * 100.0:,.2f}%"
    if kind == "yield":
        # dividendYield has been both a fraction and a percentage across
        # yfinance versions. Anything under 1 is read as a fraction,
        # which misreads only a genuine sub-1% yield reported as a
        # percentage - a 0.4% yield showing as 0.40% either way.
        return f"{(number * 100.0 if number < 1 else number):,.2f}%"
    if kind == "epoch_date":
        try:
            return pd.Timestamp(number, unit="s").strftime("%Y-%m-%d")
        except (ValueError, OverflowError, OSError):
            return "--"
    return f"{number:,.2f}"


def profile_rows(payload: dict,
                 fields: list[tuple[str, str, str]]) -> list[tuple[str, str]]:
    """(label, formatted value) for the fields present in the payload."""
    rows = []
    for label, key, kind in fields:
        if key in payload and payload[key] not in (None, ""):
            rows.append((label, format_field(payload[key], kind)))
    return rows


# --- refresh ------------------------------------------------------------
@dataclass
class RefreshResult:
    quotes: FetchReport | None = None
    bars: FetchReport | None = None
    rows_written: int = 0
    profiles: int = 0
    errors: list[str] = field(default_factory=list)
    backend: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.quotes and self.quotes.succeeded)

    def summary(self) -> str:
        parts = []
        if self.quotes:
            parts.append(f"quotes {self.quotes.succeeded}/{self.quotes.requested}")
        if self.bars:
            parts.append(f"bars {self.bars.succeeded}/{self.bars.requested}")
        if self.rows_written:
            parts.append(f"{self.rows_written:,} new rows")
        if self.profiles:
            parts.append(f"{self.profiles} profiles")
        elapsed = max((r.elapsed for r in (self.quotes, self.bars) if r),
                      default=0.0)
        parts.append(f"{elapsed:.1f}s via {self.backend}")
        text = "  |  ".join(parts)
        failures = {}
        for report in (self.quotes, self.bars):
            if report:
                failures.update(report.failures)
        if failures:
            names = ", ".join(list(failures)[:5])
            more = f" +{len(failures) - 5}" if len(failures) > 5 else ""
            text += f"  |  no data: {names}{more}"
        for error in self.errors:
            text += f"  |  {error}"
        return text


def refresh(store, symbols: list[str] | None = None,
            provider: YahooProvider | None = None,
            period: str = DEFAULT_PERIOD, deep: bool = False,
            with_bars: bool = True, progress=None) -> RefreshResult:
    """Pull quotes (and optionally bars) for `symbols` and cache them.

    `progress` is an optional callable taking a status string, so the
    desktop refresh worker can report what it is doing without this
    module importing Qt.
    """
    symbols = list(symbols or universe.SYMBOLS)
    result = RefreshResult()

    try:
        provider = provider or YahooProvider()
    except Exception as exc:
        result.errors.append(f"{type(exc).__name__}: {exc}")
        return result
    result.backend = provider.backend_name

    def say(message: str) -> None:
        if progress:
            progress(message)

    if with_bars:
        say(f"fetching {len(symbols)} price histories ...")
        try:
            bars, report = provider.histories(symbols, period=period)
            result.bars = report
            if not bars.empty:
                result.rows_written += store.upsert_bars(bars)
        except Exception as exc:
            result.errors.append(f"bars: {type(exc).__name__}: {exc}")

    say(f"fetching {len(symbols)} quotes ...")
    try:
        quotes, report = provider.quote(symbols, deep=deep)
        result.quotes = report
        store.add_quotes(quotes)
    except Exception as exc:
        result.errors.append(f"quotes: {type(exc).__name__}: {exc}")

    return result


def refresh_symbol(store, symbol: str, provider: YahooProvider | None = None,
                   period: str = DEFAULT_PERIOD,
                   with_profile: bool = True) -> RefreshResult:
    """Deep refresh of one symbol: bars, quote with depth, and profile."""
    result = refresh(store, [symbol], provider=provider, period=period,
                     deep=True, with_bars=True)
    if not with_profile or result.errors:
        return result
    try:
        provider = provider or YahooProvider()
        payload = provider.profile(symbol)
        if payload:
            store.put_profile(symbol, payload)
            result.profiles = 1
    except Exception as exc:
        result.errors.append(f"profile: {type(exc).__name__}: {exc}")
    return result


# --- reads for the screens ----------------------------------------------
DASHBOARD_COLUMNS = ["symbol", "name", "section", "kind", "unit", "currency",
                     "last", "change", "change_pct", "previous_close",
                     "day_high", "day_low", "volume", "market_cap",
                     "year_high", "year_low", "quote_time", "source", "error",
                     "note", "stale"]


def dashboard_frame(store, symbols: list[str] | None = None,
                    stale_after_hours: float = 24.0) -> pd.DataFrame:
    """One row per tile, cached values only - never touches the network.

    Where the live quote is missing (never fetched, or the symbol is
    dead) the last stored daily bar is used instead and the row is
    flagged stale, so a tile shows Friday's close rather than nothing.
    """
    equities = ([universe.resolve(s) for s in symbols] if symbols
                else list(universe.UNIVERSE))
    equities = [e for e in equities if e is not None]
    wanted = [e.symbol for e in equities]

    quotes = store.latest_quotes(wanted)
    by_symbol = ({row["symbol"]: row for _, row in quotes.iterrows()}
                 if not quotes.empty else {})

    now = pd.Timestamp(datetime.now(timezone.utc).replace(tzinfo=None))
    rows = []
    for equity in equities:
        quote = by_symbol.get(equity.symbol, {})
        row = {
            "symbol": equity.symbol,
            "name": equity.name,
            "section": equity.section,
            "kind": equity.kind,
            "unit": equity.unit,
            "currency": quote.get("currency") or equity.currency,
            "note": equity.note,
        }
        for column in ("last", "change", "change_pct", "previous_close",
                       "day_high", "day_low", "volume", "market_cap",
                       "year_high", "year_low", "quote_time", "source",
                       "error"):
            row[column] = quote.get(column)

        quote_time = row.get("quote_time")
        age_hours = None
        if quote_time is not None and pd.notna(quote_time):
            age_hours = (now - pd.Timestamp(quote_time)).total_seconds() / 3600.0
        row["stale"] = age_hours is None or age_hours > stale_after_hours

        if row.get("last") is None or pd.isna(row.get("last")):
            fallback = store.bars(equity.symbol, limit=2)
            if not fallback.empty:
                row["last"] = float(fallback["close"].iloc[-1])
                row["previous_close"] = (float(fallback["close"].iloc[-2])
                                         if len(fallback) > 1 else None)
                if row["previous_close"]:
                    row["change"] = row["last"] - row["previous_close"]
                    row["change_pct"] = 100.0 * (
                        row["last"] / row["previous_close"] - 1.0)
                row["quote_time"] = fallback["date"].iloc[-1]
                row["source"] = "cached bar"
                row["stale"] = True
        rows.append(row)

    return pd.DataFrame(rows, columns=DASHBOARD_COLUMNS)


def dashboard_sparklines(store, symbols: list[str] | None = None,
                         days: int = SPARKLINE_DAYS,
                         width: int = 64) -> dict[str, list[float]]:
    """Down-sampled close series per tile."""
    wanted = list(symbols or universe.SYMBOLS)
    series = store.sparklines(wanted, days=days)
    return {symbol: sparkline_points(values, width)
            for symbol, values in series.items() if len(values) > 1}


@dataclass
class Detail:
    """Everything the detail screen draws, gathered in one read."""

    equity: universe.Equity
    bars: pd.DataFrame
    quote: dict
    profile: dict
    stats: dict
    returns: pd.DataFrame
    spread: dict
    range_label: str

    @property
    def has_bars(self) -> bool:
        return self.bars is not None and not self.bars.empty

    @property
    def summary_text(self) -> str:
        return (self.profile.get("longBusinessSummary")
                or self.profile.get("description") or "")


def detail(store, symbol: str, range_label: str = "1Y") -> Detail:
    """Assemble the detail screen's data from cache."""
    equity = universe.resolve(symbol)
    days = RANGE_DAYS.get(range_label, 366)

    bars = store.bars(equity.symbol)
    if not bars.empty and days:
        cutoff = pd.Timestamp(bars["date"].max()) - pd.Timedelta(days=days)
        windowed = bars[bars["date"] >= cutoff]
        # Keep the full series rather than show a two-point chart when
        # the cache is younger than the requested window.
        if len(windowed) > 2:
            bars = windowed.reset_index(drop=True)

    quotes = store.latest_quotes([equity.symbol])
    quote = ({} if quotes.empty
             else {k: (None if pd.isna(v) else v)
                   for k, v in quotes.iloc[0].to_dict().items()})

    return Detail(
        equity=equity,
        bars=bars,
        quote=quote,
        profile=store.profile(equity.symbol),
        stats=bar_stats(bars),
        # Period returns always run on the whole cached series, not the
        # visible window - a "1Y" return must not change because the
        # chart is zoomed to a month.
        returns=period_returns(store.bars(equity.symbol)),
        spread=spread_metrics(quote.get("bid"), quote.get("ask"),
                              quote.get("last")),
        range_label=range_label,
    )
