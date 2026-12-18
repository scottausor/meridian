"""Data layer. Free sources only.

* Stocks, indices, futures, FX, news, profile, financials: OpenBB + yfinance
* Macro (yields): OpenBB + FRED (needs FRED_API_KEY)
* Filings: OpenBB + SEC EDGAR
* Economic calendar: OpenBB + Nasdaq (free, no key)
* Crypto: ccxt + Binance

All functions are blocking; the UI calls them from worker threads.
"""

from __future__ import annotations

import threading
from datetime import date, timedelta

import pandas as pd

from . import config

_obb = None
_obb_lock = threading.Lock()


def obb():
    """Import OpenBB lazily (first import is slow) and set credentials."""
    global _obb
    with _obb_lock:
        if _obb is None:
            from openbb import obb as _o

            if config.FRED_API_KEY:
                _o.user.credentials.fred_api_key = config.FRED_API_KEY
            _o.user.preferences.output_type = "dataframe"
            _obb = _o
    return _obb


def _df(result) -> pd.DataFrame:
    if isinstance(result, pd.DataFrame):
        return result
    return result.to_df()


# ── Prices ──────────────────────────────────────────────────────────────
def history(symbol: str, years: float = 10) -> pd.DataFrame:
    """Daily OHLCV, adjusted for splits and dividends, oldest first."""
    start = date.today() - timedelta(days=int(365.25 * years) + 5)
    df = _df(
        obb().equity.price.historical(
            symbol,
            start_date=start.isoformat(),
            provider="yfinance",
            interval="1d",
            adjustment="splits_and_dividends",
        )
    )
    df.index = pd.to_datetime(df.index)
    df = df[["open", "high", "low", "close", "volume"]].dropna(subset=["open", "close"])
    return df.sort_index()


def quotes(symbols: list[str]) -> dict[str, tuple[float, float]]:
    """symbol -> (last, % change vs previous close), from two recent daily bars."""
    out: dict[str, tuple[float, float]] = {}
    start = (date.today() - timedelta(days=10)).isoformat()
    df = _df(
        obb().equity.price.historical(
            ",".join(symbols), start_date=start, provider="yfinance", interval="1d"
        )
    )
    if "symbol" not in df.columns:  # single symbol
        df["symbol"] = symbols[0]
    for sym, g in df.groupby("symbol"):
        closes = g["close"].dropna()
        if len(closes) >= 2:
            last, prev = float(closes.iloc[-1]), float(closes.iloc[-2])
            out[sym] = (last, (last / prev - 1) * 100)
        elif len(closes) == 1:
            out[sym] = (float(closes.iloc[-1]), float("nan"))
    return out


def fred_latest(series_ids: list[str]) -> dict[str, tuple[float, float, str]]:
    """series -> (latest, change vs prior obs, as-of date). Empty without a key."""
    if not config.FRED_API_KEY:
        return {}
    out = {}
    start = (date.today() - timedelta(days=200)).isoformat()
    for sid in series_ids:
        try:
            df = _df(obb().economy.fred_series(sid, start_date=start, provider="fred"))
            s = df.iloc[:, 0].dropna()
            if len(s) >= 2:
                out[sid] = (float(s.iloc[-1]), float(s.iloc[-1] - s.iloc[-2]), str(s.index[-1])[:10])
        except Exception:
            pass
    return out


def crypto_quotes() -> tuple[str, dict[str, tuple[float, float]]]:
    """Binance spot tickers via ccxt. Returns (exchange used, {pair: (last, %chg 24h)})."""
    import ccxt

    last_err = None
    for ex_id in config.CRYPTO_EXCHANGES:
        try:
            ex = getattr(ccxt, ex_id)({"enableRateLimit": True, "timeout": 10000})
            out = {}
            for pair, _ in config.CRYPTO:
                t = ex.fetch_ticker(pair)
                out[pair] = (float(t["last"]), float(t.get("percentage") or float("nan")))
            return ex_id, out
        except Exception as e:  # geo-block (451), network, etc.
            last_err = e
    raise RuntimeError(f"crypto unavailable: {last_err}")


# ── Commodities ─────────────────────────────────────────────────────────
def performance(symbols: list[str]) -> dict[str, dict[str, float]]:
    """symbol -> last price and 1D / 1W / 1M / YTD % changes (daily closes)."""
    start = date(date.today().year - 1, 12, 15).isoformat()
    df = _df(obb().equity.price.historical(",".join(symbols), start_date=start, provider="yfinance"))
    if "symbol" not in df.columns:
        df["symbol"] = symbols[0]
    df.index = pd.to_datetime(df.index)
    out = {}
    for sym, g in df.groupby("symbol"):
        c = g["close"].dropna()
        if len(c) < 2:
            continue
        last = float(c.iloc[-1])
        chg = lambda n: (last / float(c.iloc[-1 - n]) - 1) * 100 if len(c) > n else float("nan")
        prior_year = c[c.index.year < date.today().year]
        ytd = (last / float(prior_year.iloc[-1]) - 1) * 100 if len(prior_year) else float("nan")
        out[sym] = {"last": last, "1D": chg(1), "1W": chg(5), "1M": chg(21), "YTD": ytd}
    return out


def cot() -> pd.DataFrame:
    """CFTC Commitments of Traders index (0-100 within lookback) for commodities."""
    frames = []
    for ac in ("hard_commodities", "soft_commodities"):
        frames.append(
            _df(obb().cftc.cot_index(asset_class=ac, lookback_weeks=config.COT_LOOKBACK_WEEKS, provider="cftc"))
        )
    return pd.concat(frames, ignore_index=True)


def fred_weekly(series: list[tuple[str, str, str]]) -> list[tuple[str, str, float, float, str]]:
    """(name, unit, latest, change vs prior obs, as-of) for FRED series. Needs key."""
    if not config.FRED_API_KEY:
        return []
    start = (date.today() - timedelta(days=60)).isoformat()
    out = []
    for sid, name, unit in series:
        try:
            df = _df(obb().economy.fred_series(sid, start_date=start, provider="fred"))
            s = df.iloc[:, 0].dropna()
            if len(s) >= 2:
                out.append((name, unit, float(s.iloc[-1]), float(s.iloc[-1] - s.iloc[-2]), str(s.index[-1])[:10]))
        except Exception as e:
            out.append((name, unit, float("nan"), float("nan"), f"error: {type(e).__name__}"))
    return out


# ── Company ─────────────────────────────────────────────────────────────
def profile(symbol: str) -> dict:
    df = _df(obb().equity.profile(symbol, provider="yfinance"))
    return df.iloc[0].dropna().to_dict() if len(df) else {}


def filings(symbol: str, limit: int = 12) -> pd.DataFrame:
    return _df(obb().equity.fundamental.filings(symbol, provider="sec", limit=limit))


def financials(symbol: str) -> dict[str, pd.DataFrame]:
    f = obb().equity.fundamental
    out = {}
    for name, fn in (("INCOME", f.income), ("BALANCE", f.balance), ("CASH FLOW", f.cash)):
        try:
            out[name] = _df(fn(symbol, provider="yfinance", period="annual", limit=4))
        except Exception as e:
            out[name] = pd.DataFrame({"error": [str(e)]})
    return out


def news(symbol: str, limit: int = 25) -> pd.DataFrame:
    return _df(obb().news.company(symbol, provider="yfinance", limit=limit))


def eco_calendar(days: int = 7) -> tuple[str, pd.DataFrame]:
    """Try Nasdaq (global); fall back to BLS (+ FRED releases if a key is set)."""
    s = date.today().isoformat()
    e = (date.today() + timedelta(days=days)).isoformat()
    cal = obb().economy.calendar

    def get(provider):
        df = _df(cal(provider=provider, start_date=s, end_date=e))
        df = df.reset_index()
        df["date"] = pd.to_datetime(df["date"], utc=False).astype(str).str[:16]
        if "source" not in df.columns:
            df["source"] = provider.upper()
        return df

    try:
        return "Nasdaq", get("nasdaq")
    except Exception:
        pass
    frames, used = [], []
    for p in ["bls"] + (["fred"] if config.FRED_API_KEY else []):
        try:
            frames.append(get(p))
            used.append(p.upper())
        except Exception:
            pass
    if not frames:
        raise RuntimeError("no economic calendar provider responded")
    out = pd.concat(frames, ignore_index=True).sort_values("date")
    return " + ".join(used), out
