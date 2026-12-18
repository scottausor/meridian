"""Yahoo Finance access, behind one interface and two backends.

`yfinance` is the primary backend because it is the only practical way
to get the things a quote screen actually needs - bid and offer, the
fundamentals block, the company summary - all of which live behind
Yahoo's crumb-authenticated `quoteSummary` endpoint and change shape
often enough that maintaining our own parser is not worth it.

The fallback backend talks to `v8/finance/chart` directly with nothing
but `requests`, which is already a dependency. That endpoint needs no
authentication and returns OHLCV plus a useful metadata block, so the
dashboard, the price chart and the historical table all still work with
yfinance absent. What it cannot give is bid/offer and fundamentals;
those come back as `None` and the UI shows why rather than a zero.

    provider = YahooProvider()
    provider.backend_name        # "yfinance" or "chart-api"
    provider.quote(["AAPL"])     # DataFrame, one row per symbol
    provider.history("AAPL")     # DataFrame of daily bars
    provider.profile("AAPL")     # dict of company/fundamental fields

Every method is total: a symbol that fails returns an empty frame or a
row of `None` with the reason in `error`, because one dead ticker in a
38-name dashboard must not take the other 37 down with it.
"""
from __future__ import annotations

import concurrent.futures
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote as urlquote

import numpy as np
import pandas as pd

# Ranges Yahoo's chart endpoint accepts, shortest first. yfinance takes
# the same strings for `period`, so one vocabulary covers both backends.
RANGES = ["1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"]

BAR_COLUMNS = ["date", "open", "high", "low", "close", "adj_close", "volume"]

QUOTE_COLUMNS = [
    "symbol", "last", "previous_close", "change", "change_pct",
    "open", "day_high", "day_low", "bid", "ask", "bid_size", "ask_size",
    "volume", "avg_volume", "market_cap", "year_high", "year_low",
    "fifty_day_avg", "two_hundred_day_avg", "currency", "exchange",
    "quote_type", "market_state", "quote_time", "source", "error",
]

_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
               "AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/124.0 Safari/537.36")


def _f(value):
    """Anything to a float or None, without raising on Yahoo's junk."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number != number else number


def _empty_quote(symbol: str, source: str, error: str | None = None) -> dict:
    row = {column: None for column in QUOTE_COLUMNS}
    row["symbol"] = symbol
    row["source"] = source
    row["error"] = error
    return row


def _normalise_bars(frame: pd.DataFrame) -> pd.DataFrame:
    """Coerce any OHLCV frame into BAR_COLUMNS with a plain date column."""
    if frame is None or len(frame) == 0:
        return pd.DataFrame(columns=BAR_COLUMNS)

    data = frame.copy()
    if isinstance(data.columns, pd.MultiIndex):
        # yfinance returns (field, ticker) or (ticker, field) depending on
        # group_by; either way one level is the field names we know.
        known = {"open", "high", "low", "close", "adj close", "volume"}
        level = 0 if {str(v).lower() for v in data.columns.get_level_values(0)} & known else 1
        data.columns = data.columns.get_level_values(level)

    data = data.rename(columns={str(c): str(c).strip().lower().replace(" ", "_")
                                for c in data.columns})
    if "date" not in data.columns:
        index = data.index
        if isinstance(index, pd.DatetimeIndex) and index.tz is not None:
            index = index.tz_convert(None) if index.tz is not None else index
        data = data.reset_index(drop=True)
        data["date"] = pd.to_datetime(pd.Series(index)).dt.tz_localize(None)
    data["date"] = pd.to_datetime(data["date"], errors="coerce")
    if data["date"].dt.tz is not None:
        data["date"] = data["date"].dt.tz_localize(None)

    if "adj_close" not in data.columns:
        data["adj_close"] = data.get("close")
    for column in BAR_COLUMNS:
        if column not in data.columns:
            data[column] = np.nan

    data = data[BAR_COLUMNS].dropna(subset=["date"])
    data = data[data["close"].notna()]
    data = data.drop_duplicates(subset=["date"], keep="last")
    return data.sort_values("date").reset_index(drop=True)


# --- backends -----------------------------------------------------------
class Backend:
    name = "base"
    supports_quote_depth = False        # bid/offer
    supports_fundamentals = False

    def history(self, symbol: str, period: str, interval: str) -> pd.DataFrame:
        raise NotImplementedError

    def quote(self, symbol: str, deep: bool) -> dict:
        raise NotImplementedError

    def profile(self, symbol: str) -> dict:
        return {}


class YFinanceBackend(Backend):
    """The full-fat backend. Needs `pip install yfinance`."""

    name = "yfinance"
    supports_quote_depth = True
    supports_fundamentals = True

    def __init__(self):
        import yfinance                     # noqa: F401  (probe, then keep)
        self._yf = yfinance
        self._tickers: dict[str, object] = {}

    def _ticker(self, symbol: str):
        if symbol not in self._tickers:
            self._tickers[symbol] = self._yf.Ticker(symbol)
        return self._tickers[symbol]

    def history(self, symbol: str, period: str, interval: str) -> pd.DataFrame:
        # auto_adjust=False keeps the raw close - the number the screen
        # quotes - alongside the split/dividend-adjusted one used for
        # return maths. yfinance's default would silently give only the
        # adjusted series under the name "Close".
        frame = self._ticker(symbol).history(period=period, interval=interval,
                                             auto_adjust=False, actions=False)
        return _normalise_bars(frame)

    def quote(self, symbol: str, deep: bool = False) -> dict:
        row = _empty_quote(symbol, self.name)
        ticker = self._ticker(symbol)

        try:
            fast = ticker.fast_info
            row.update({
                "last": _f(fast.get("lastPrice")),
                "previous_close": _f(fast.get("previousClose")),
                "open": _f(fast.get("open")),
                "day_high": _f(fast.get("dayHigh")),
                "day_low": _f(fast.get("dayLow")),
                "volume": _f(fast.get("lastVolume")),
                "avg_volume": _f(fast.get("threeMonthAverageVolume")),
                "market_cap": _f(fast.get("marketCap")),
                "year_high": _f(fast.get("yearHigh")),
                "year_low": _f(fast.get("yearLow")),
                "fifty_day_avg": _f(fast.get("fiftyDayAverage")),
                "two_hundred_day_avg": _f(fast.get("twoHundredDayAverage")),
                "currency": fast.get("currency"),
                "exchange": fast.get("exchange"),
                "quote_type": fast.get("quoteType"),
            })
        except Exception as exc:
            row["error"] = f"fast_info: {type(exc).__name__}"

        if deep:
            try:
                info = ticker.info or {}
                row.update({
                    "bid": _f(info.get("bid")),
                    "ask": _f(info.get("ask")),
                    "bid_size": _f(info.get("bidSize")),
                    "ask_size": _f(info.get("askSize")),
                    "market_state": info.get("marketState"),
                    "avg_volume": _f(info.get("averageVolume")) or row["avg_volume"],
                })
                for key, column in (("regularMarketPrice", "last"),
                                    ("regularMarketPreviousClose", "previous_close"),
                                    ("regularMarketOpen", "open"),
                                    ("regularMarketDayHigh", "day_high"),
                                    ("regularMarketDayLow", "day_low"),
                                    ("regularMarketVolume", "volume"),
                                    ("marketCap", "market_cap"),
                                    ("currency", "currency")):
                    value = info.get(key)
                    if value is not None and row.get(column) is None:
                        row[column] = _f(value) if column != "currency" else value
            except Exception as exc:
                row["error"] = f"{row['error'] or ''} info: {type(exc).__name__}".strip()

        return _finish_quote(row)

    def profile(self, symbol: str) -> dict:
        try:
            return dict(self._ticker(symbol).info or {})
        except Exception:
            return {}


class ChartApiBackend(Backend):
    """`v8/finance/chart` only - no auth, no dependencies beyond requests.

    Enough for prices and history. It will also try once to pick up a
    cookie and crumb so the `v7/finance/quote` endpoint (which does carry
    bid and offer) becomes available; if that handshake fails the backend
    keeps working without depth rather than erroring.
    """

    name = "chart-api"
    CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
    QUOTE = "https://query1.finance.yahoo.com/v7/finance/quote"
    CRUMB = "https://query1.finance.yahoo.com/v1/test/getcrumb"
    COOKIE_SEEDS = ("https://fc.yahoo.com", "https://finance.yahoo.com")

    def __init__(self, timeout: int = 15):
        import requests
        self._requests = requests
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": _USER_AGENT,
                                     "Accept": "application/json"})
        self._crumb: str | None = None
        self._crumb_tried = False

    @property
    def supports_quote_depth(self) -> bool:
        return self._ensure_crumb() is not None

    def _ensure_crumb(self) -> str | None:
        """One best-effort cookie+crumb handshake, cached either way."""
        if self._crumb_tried:
            return self._crumb
        self._crumb_tried = True
        for seed in self.COOKIE_SEEDS:
            try:
                # fc.yahoo.com answers 404 but sets the cookie we need,
                # so the status code is deliberately not checked.
                self.session.get(seed, timeout=self.timeout)
            except Exception:
                continue
            try:
                response = self.session.get(self.CRUMB, timeout=self.timeout)
                text = (response.text or "").strip()
                if response.status_code == 200 and text and "<" not in text:
                    self._crumb = text
                    return self._crumb
            except Exception:
                continue
        return None

    def _chart(self, symbol: str, rng: str, interval: str) -> dict | None:
        url = self.CHART.format(urlquote(symbol, safe=""))
        params = {"range": rng, "interval": interval,
                  "includePrePost": "false", "events": "div,split"}
        response = self.session.get(url, params=params, timeout=self.timeout)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        payload = response.json().get("chart") or {}
        results = payload.get("result") or []
        return results[0] if results else None

    def history(self, symbol: str, period: str, interval: str) -> pd.DataFrame:
        result = self._chart(symbol, period, interval)
        if not result:
            return pd.DataFrame(columns=BAR_COLUMNS)

        stamps = result.get("timestamp") or []
        indicators = result.get("indicators") or {}
        quote = (indicators.get("quote") or [{}])[0]
        adjusted = (indicators.get("adjclose") or [{}])[0].get("adjclose")

        frame = pd.DataFrame({
            "date": pd.to_datetime(pd.Series(stamps, dtype="float64"),
                                   unit="s", utc=True).dt.tz_convert(None),
            "open": quote.get("open"),
            "high": quote.get("high"),
            "low": quote.get("low"),
            "close": quote.get("close"),
            "adj_close": adjusted if adjusted is not None else quote.get("close"),
            "volume": quote.get("volume"),
        })
        # Daily bars are stamped at the session open in exchange time; the
        # date is what matters, so the time component is dropped.
        if interval.endswith("d") or interval.endswith("wk") or interval.endswith("mo"):
            frame["date"] = frame["date"].dt.normalize()
        return _normalise_bars(frame)

    def quote(self, symbol: str, deep: bool = False) -> dict:
        row = _empty_quote(symbol, self.name)
        try:
            result = self._chart(symbol, "5d", "1d")
        except Exception as exc:
            row["error"] = f"chart: {type(exc).__name__}"
            return _finish_quote(row)
        if not result:
            row["error"] = "no data returned for this symbol"
            return _finish_quote(row)

        meta = result.get("meta") or {}
        row.update({
            "last": _f(meta.get("regularMarketPrice")),
            "previous_close": _f(meta.get("previousClose")
                                 or meta.get("chartPreviousClose")),
            "day_high": _f(meta.get("regularMarketDayHigh")),
            "day_low": _f(meta.get("regularMarketDayLow")),
            "volume": _f(meta.get("regularMarketVolume")),
            "year_high": _f(meta.get("fiftyTwoWeekHigh")),
            "year_low": _f(meta.get("fiftyTwoWeekLow")),
            "fifty_day_avg": _f(meta.get("fiftyDayAverage")),
            "two_hundred_day_avg": _f(meta.get("twoHundredDayAverage")),
            "currency": meta.get("currency"),
            "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
            "quote_type": meta.get("instrumentType"),
        })

        # The meta block has no open, and on some symbols no previous
        # close either. Both are recoverable from the bars in the same
        # response, which is why 5 days are requested rather than 1.
        bars = _normalise_bars(pd.DataFrame({
            "date": pd.to_datetime(pd.Series(result.get("timestamp") or [],
                                             dtype="float64"),
                                   unit="s", utc=True).dt.tz_convert(None),
            **{k: (result.get("indicators", {}).get("quote") or [{}])[0].get(k)
               for k in ("open", "high", "low", "close", "volume")},
        }))
        if not bars.empty:
            row["open"] = row["open"] or _f(bars["open"].iloc[-1])
            if row["last"] is None:
                row["last"] = _f(bars["close"].iloc[-1])
            if row["previous_close"] is None and len(bars) > 1:
                row["previous_close"] = _f(bars["close"].iloc[-2])

        if deep:
            self._add_depth(symbol, row)
        return _finish_quote(row)

    def _add_depth(self, symbol: str, row: dict) -> None:
        crumb = self._ensure_crumb()
        if crumb is None:
            row["error"] = row["error"] or "bid/offer needs yfinance (crumb unavailable)"
            return
        try:
            response = self.session.get(
                self.QUOTE, params={"symbols": symbol, "crumb": crumb},
                timeout=self.timeout)
            response.raise_for_status()
            results = ((response.json().get("quoteResponse") or {}).get("result")
                       or [])
            if not results:
                return
            info = results[0]
            row.update({
                "bid": _f(info.get("bid")),
                "ask": _f(info.get("ask")),
                "bid_size": _f(info.get("bidSize")),
                "ask_size": _f(info.get("askSize")),
                "market_state": info.get("marketState"),
                "market_cap": row["market_cap"] or _f(info.get("marketCap")),
                "avg_volume": row["avg_volume"] or _f(
                    info.get("averageDailyVolume3Month")),
            })
        except Exception:
            # Depth is a bonus on this backend; losing it must not lose
            # the price that was already fetched successfully.
            row["error"] = row["error"] or "bid/offer unavailable on chart-api"

    def profile(self, symbol: str) -> dict:
        crumb = self._ensure_crumb()
        if crumb is None:
            return {}
        try:
            response = self.session.get(
                self.QUOTE, params={"symbols": symbol, "crumb": crumb},
                timeout=self.timeout)
            response.raise_for_status()
            results = ((response.json().get("quoteResponse") or {}).get("result")
                       or [])
            return dict(results[0]) if results else {}
        except Exception:
            return {}


def _finish_quote(row: dict) -> dict:
    """Fill in change and change % from whatever the backend supplied."""
    last, previous = row.get("last"), row.get("previous_close")
    if last is not None and previous:
        row["change"] = last - previous
        row["change_pct"] = 100.0 * (last / previous - 1.0)
    row["quote_time"] = datetime.now(timezone.utc).replace(tzinfo=None)
    return row


# --- the provider -------------------------------------------------------
@dataclass
class FetchReport:
    """What a batch fetch managed and what it did not."""

    requested: int = 0
    succeeded: int = 0
    failures: dict[str, str] = None
    elapsed: float = 0.0
    backend: str = ""

    def __post_init__(self):
        if self.failures is None:
            self.failures = {}

    @property
    def failed(self) -> int:
        return len(self.failures)

    def summary(self) -> str:
        text = (f"{self.succeeded}/{self.requested} symbols via "
                f"{self.backend} in {self.elapsed:.1f}s")
        if self.failures:
            sample = ", ".join(list(self.failures)[:4])
            more = f" +{self.failed - 4}" if self.failed > 4 else ""
            text += f"  |  {self.failed} failed: {sample}{more}"
        return text


class ProviderUnavailable(RuntimeError):
    """Neither backend could be constructed."""


class YahooProvider:
    """Symbol in, DataFrame out. Picks the best backend available."""

    def __init__(self, backend: Backend | None = None, workers: int = 8,
                 prefer: str | None = None):
        self.workers = max(1, workers)
        self.backend = backend or self._pick_backend(prefer)

    @staticmethod
    def _pick_backend(prefer: str | None = None) -> Backend:
        order = [YFinanceBackend, ChartApiBackend]
        if prefer == "chart-api":
            order.reverse()
        problems = []
        for factory in order:
            try:
                return factory()
            except Exception as exc:
                problems.append(f"{factory.name}: {type(exc).__name__}: {exc}")
        raise ProviderUnavailable(
            "no Yahoo backend could start - " + "; ".join(problems))

    @property
    def backend_name(self) -> str:
        return self.backend.name

    @property
    def has_depth(self) -> bool:
        """Whether bid and offer are obtainable at all right now."""
        return bool(self.backend.supports_quote_depth)

    @property
    def has_fundamentals(self) -> bool:
        return bool(self.backend.supports_fundamentals)

    # -- batching ---------------------------------------------------------
    def _map(self, symbols, work) -> tuple[dict, FetchReport]:
        """Run `work` over symbols in parallel, collecting failures.

        Network latency dominates here - 38 serial round trips to Yahoo
        is the difference between a dashboard that refreshes in two
        seconds and one that refreshes in thirty.
        """
        symbols = list(symbols)
        report = FetchReport(requested=len(symbols), backend=self.backend_name)
        results: dict = {}
        started = time.monotonic()

        if not symbols:
            return results, report

        with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(self.workers, len(symbols))) as pool:
            futures = {pool.submit(work, symbol): symbol for symbol in symbols}
            for future in concurrent.futures.as_completed(futures):
                symbol = futures[future]
                try:
                    results[symbol] = future.result()
                except Exception as exc:
                    report.failures[symbol] = f"{type(exc).__name__}: {exc}"

        report.elapsed = time.monotonic() - started
        report.succeeded = len(results)
        return results, report

    # -- public API -------------------------------------------------------
    def quote(self, symbols, deep: bool = False) -> tuple[pd.DataFrame, FetchReport]:
        """One row per symbol, in the order asked for."""
        results, report = self._map(
            symbols, lambda s: self.backend.quote(s, deep=deep))

        rows = []
        for symbol in symbols:
            row = results.get(symbol)
            if row is None:
                # `_finish_quote` rather than a bare `_empty_quote`: a
                # fetch that failed still happened at a time, and the
                # stamp is what separates "asked and got nothing" from
                # "never asked" on the dashboard.
                row = _finish_quote(_empty_quote(
                    symbol, self.backend_name,
                    report.failures.get(symbol, "fetch failed")))
            rows.append(row)
            # A row that came back with nothing in it is a failure even
            # though no exception was raised - a delisted ticker returns
            # a clean, empty response.
            if row.get("last") is None and symbol not in report.failures:
                report.failures[symbol] = row.get("error") or "no price returned"
                report.succeeded -= 1

        return pd.DataFrame(rows, columns=QUOTE_COLUMNS), report

    def history(self, symbol: str, period: str = "1y",
                interval: str = "1d") -> pd.DataFrame:
        frame = self.backend.history(symbol, period, interval)
        frame = _normalise_bars(frame)
        frame.insert(0, "symbol", symbol)
        return frame

    def histories(self, symbols, period: str = "1y",
                  interval: str = "1d") -> tuple[pd.DataFrame, FetchReport]:
        """Bars for many symbols, stacked into one long frame."""
        results, report = self._map(
            symbols, lambda s: self.backend.history(s, period, interval))

        frames = []
        for symbol, frame in results.items():
            if frame is None or frame.empty:
                report.failures[symbol] = "no bars returned"
                report.succeeded -= 1
                continue
            frame = frame.copy()
            frame.insert(0, "symbol", symbol)
            frames.append(frame)

        if not frames:
            return pd.DataFrame(columns=["symbol", *BAR_COLUMNS]), report
        return pd.concat(frames, ignore_index=True), report

    def profile(self, symbol: str) -> dict:
        return self.backend.profile(symbol)
