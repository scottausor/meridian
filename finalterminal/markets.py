"""MARKETS data (WEI, ECO, CMDTY), fetched by the background collector and
published to `lake/markets/` for the app to read.

    lake/markets/history.parquet   10 years of daily OHLCV for every WEI / CMDTY ticker
    lake/markets/quotes.parquet    one row per ticker: page, section, name, exchange,
                                   last, change, 1D / 1W / 1M / YTD %
    lake/markets/eco.parquet       economic calendar, next 7 days
    lake/markets/cot.parquet       CFTC Commitments of Traders index
    lake/markets/eia.parquet       EIA weekly stocks via FRED (needs FRED_API_KEY)

Prices: Yahoo Finance (yfinance), delayed 10-30 min for futures. Crypto last
price: ccxt (Binance). ECO / COT: OpenBB, as in the amber terminal.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .amber import config as amber

# page -> [(section, [(ticker, name, exchange)])]  - the amber terminal's grouping
WEI_SECTIONS = [
    ("INDICES", [(s, n, "") for s, n in amber.WORLD["INDICES"]]),
    ("FUTURES", [(s, n, "") for s, n in amber.WORLD["FUTURES"]]),
    ("FX", [(s, n, "") for s, n in amber.WORLD["FX"]]),
    ("10Y YIELDS", [(s, n, "") for s, n in amber.WORLD["10Y YIELDS"]]),
    ("CRYPTO", [("BTC-USD", "Bitcoin", ""), ("ETH-USD", "Ethereum", "")]),
]
CMDTY_SECTIONS = [(g, list(items)) for g, items in amber.COMMODITIES.items()]
PAGES = {"WEI": WEI_SECTIONS, "CMDTY": CMDTY_SECTIONS}
CRYPTO_PAIRS = {"BTC-USD": "BTC/USDT", "ETH-USD": "ETH/USDT"}
YIELD_TICKERS = {"^TNX"}


def all_tickers() -> list[str]:
    seen = []
    for sections in PAGES.values():
        for _, items in sections:
            for t, _, _ in items:
                if t not in seen:
                    seen.append(t)
    return seen


def _download(tickers: list[str], period: str) -> pd.DataFrame:
    import yfinance as yf
    raw = yf.download(tickers, period=period, interval="1d", group_by="ticker",
                      auto_adjust=False, threads=True, progress=False)
    frames = []
    for t in tickers:
        try:
            sub = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
        except KeyError:
            continue
        sub = sub.dropna(subset=["Close"])
        if sub.empty:
            continue
        frames.append(pd.DataFrame({
            "symbol": t, "date": pd.to_datetime(sub.index).tz_localize(None).normalize(),
            "open": sub["Open"].to_numpy(float), "high": sub["High"].to_numpy(float),
            "low": sub["Low"].to_numpy(float), "close": sub["Close"].to_numpy(float),
            "volume": sub.get("Volume", pd.Series(np.nan, index=sub.index)).to_numpy(float)}))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["symbol", "date", "open", "high", "low", "close", "volume"])


def _write_frame(df: pd.DataFrame, dest: Path) -> int:
    from .data.lake import _write
    con = duckdb.connect()
    con.register("df", df)
    try:
        return _write(con, "SELECT * FROM df", dest)
    finally:
        con.close()


def _read(dest: Path) -> pd.DataFrame:
    if not dest.exists():
        return pd.DataFrame()
    with duckdb.connect() as con:
        return con.execute(f"SELECT * FROM read_parquet('{dest.as_posix()}')").df()


def update_prices(lake: Path, full: bool = False) -> str:
    """History (10y when `full` or missing, else the last 5 days; merged in) and quotes."""
    out = lake / "markets"
    hist_path = out / "history.parquet"
    tickers = all_tickers()
    history = _read(hist_path)
    full = full or history.empty
    fresh = _download(tickers, "10y" if full else "5d")
    if fresh.empty:
        raise RuntimeError("Yahoo returned no prices")
    if not history.empty:
        # Always merged, never replaced: Yahoo at times answers a 10-year request
        # with one bar, or leaves a ticker out (Cotton, 2026-12-18). Only the last
        # days, where a provisional bar can be withdrawn, follow the download.
        cut = fresh.groupby("symbol")["date"].min().clip(
            lower=fresh["date"].max() - pd.Timedelta(days=7))
        newer = history["date"] >= history["symbol"].map(cut)
        keep = history[~newer.fillna(False).astype(bool)]
        fresh = pd.concat([keep, fresh], ignore_index=True)
    fresh = fresh.sort_values(["symbol", "date"]).drop_duplicates(["symbol", "date"], keep="last")
    _write_frame(fresh, hist_path)

    crypto = {}
    try:
        from .amber import data as amber_data
        ex, cq = amber_data.crypto_quotes()
        crypto = {t: cq[p] for t, p in CRYPTO_PAIRS.items() if p in cq}
    except Exception:
        pass                         # Yahoo's BTC-USD / ETH-USD bars still price them

    rows = []
    year_start = pd.Timestamp(date.today().year, 1, 1)
    by_sym = {s: g.set_index("date")["close"] for s, g in fresh.groupby("symbol")}
    for page, sections in PAGES.items():
        for order, (section, items) in enumerate(sections):
            for t, name, exch in items:
                c = by_sym.get(t)
                row = {"page": page, "section": section, "section_order": order, "symbol": t,
                       "name": name, "exchange": exch, "last": np.nan, "change": np.nan,
                       "chg_1d": np.nan, "chg_1w": np.nan, "chg_1m": np.nan, "chg_ytd": np.nan,
                       "asof": None, "unit": "bp" if t in YIELD_TICKERS else "%"}
                if c is not None and len(c) >= 2:
                    last = float(c.iloc[-1])
                    pct = lambda n: (last / float(c.iloc[-1 - n]) - 1) * 100 if len(c) > n else np.nan
                    prior = c[c.index < year_start]
                    # Crypto trades every day: a week is 7 bars, not 5.
                    week, month = (7, 30) if t in CRYPTO_PAIRS else (5, 21)
                    row.update(last=last, chg_1d=pct(1), chg_1w=pct(week), chg_1m=pct(month),
                               chg_ytd=(last / float(prior.iloc[-1]) - 1) * 100 if len(prior) else np.nan,
                               asof=c.index[-1].date().isoformat())
                    row["change"] = (last - float(c.iloc[-2])) * (100 if t in YIELD_TICKERS else 1)
                if t in crypto:
                    last, pct24 = crypto[t]
                    row.update(last=last, chg_1d=pct24, change=np.nan)
                rows.append(row)
    if amber.FRED_API_KEY:
        try:
            from .amber import data as amber_data
            fr = amber_data.fred_latest([s for s, _ in amber.FRED_YIELDS])
            for sid, name in amber.FRED_YIELDS:
                if sid in fr:
                    v, d, asof = fr[sid]
                    rows.append({"page": "WEI", "section": "10Y YIELDS", "section_order": 3, "symbol": sid,
                                 "name": name, "exchange": "FRED", "last": v, "change": d * 100,
                                 "asof": asof[:10], "unit": "bp"})
        except Exception:
            pass
    quotes = pd.DataFrame(rows)
    quotes["fetched_at"] = datetime.now(timezone.utc).replace(tzinfo=None)
    _write_frame(quotes, out / "quotes.parquet")
    return f"markets: {quotes['last'].notna().sum()}/{len(quotes)} priced" + (" (10y history)" if full else "")


def update_slow(lake: Path, state: dict) -> list[str]:
    """ECO hourly; COT and EIA every 6 hours (hourly retry after a failure)."""
    from .amber import data as amber_data
    out, notes, now = lake / "markets", [], time.time()

    def due(key, every):
        return now - state.get(key, 0) >= every

    if due("eco", 3600):
        try:
            src, df = amber_data.eco_calendar(days=7)
            df = df.astype(object).where(df.notna(), None).astype(str).replace("None", "")
            df["provider"] = src
            _write_frame(df, out / "eco.parquet")
            state["eco"] = now
            notes.append(f"ECO {len(df)} ({src})")
        except Exception as exc:
            notes.append(f"ECO failed: {' '.join(str(exc).split())[:80]}")
    if due("cot", 6 * 3600 if state.get("cot_ok") else 3600):
        try:
            df = amber_data.cot()
            _write_frame(df, out / "cot.parquet")
            state.update(cot=now, cot_ok=True)
            notes.append(f"COT {len(df)}")
        except Exception as exc:
            state.update(cot=now, cot_ok=False)
            notes.append(f"COT failed: {' '.join(str(exc).split())[:80]}")
    if amber.FRED_API_KEY and due("eia", 6 * 3600):
        try:
            rows = amber_data.fred_weekly(amber.EIA_VIA_FRED + amber.SPOT_VIA_FRED)
            _write_frame(pd.DataFrame(rows, columns=["name", "unit", "value", "chg", "asof"]),
                         out / "eia.parquet")
            state["eia"] = now
            notes.append("EIA")
        except Exception as exc:
            notes.append(f"EIA failed: {' '.join(str(exc).split())[:80]}")
    return notes


# --- news for a ticker ---------------------------------------------------------------
# symbol -> (news topic, words). The page shows headlines naming any of the
# words (whole words, any case), topped up with the topic's latest when few match.
NEWS_KEYS: dict[str, tuple[str, list[str]]] = {
    "^GSPC": ("MACRO", ["S&P 500", "S&P", "Wall Street", "US stocks"]),
    "^IXIC": ("MACRO", ["Nasdaq", "tech stocks", "Wall Street"]),
    "^DJI": ("MACRO", ["Dow", "Dow Jones", "Wall Street"]),
    "^RUT": ("MACRO", ["Russell 2000", "small caps", "small-cap"]),
    "^STOXX50E": ("MACRO", ["Euro Stoxx", "European stocks", "eurozone", "ECB"]),
    "^FTSE": ("MACRO", ["FTSE", "UK stocks", "Bank of England", "Britain"]),
    "^GDAXI": ("MACRO", ["DAX", "German", "Germany", "Bundesbank"]),
    "^N225": ("MACRO", ["Nikkei", "Japan", "Japanese", "BOJ"]),
    "^HSI": ("CHINA", ["Hang Seng", "Hong Kong", "China", "Chinese"]),
    "ES=F": ("MACRO", ["S&P 500", "S&P", "Wall Street", "futures"]),
    "NQ=F": ("MACRO", ["Nasdaq", "tech stocks"]),
    "DX-Y.NYB": ("MACRO", ["dollar", "Fed", "Federal Reserve"]),
    "EURUSD=X": ("MACRO", ["euro", "ECB", "Lagarde"]),
    "GBPUSD=X": ("MACRO", ["sterling", "pound", "Bank of England"]),
    "USDJPY=X": ("MACRO", ["yen", "BOJ", "Bank of Japan"]),
    "USDCNY=X": ("CHINA", ["yuan", "renminbi", "PBOC"]),
    "^TNX": ("MACRO", ["Treasury", "Treasuries", "yields", "bond", "Fed"]),
    "BTC-USD": ("MACRO", ["bitcoin", "crypto", "cryptocurrency"]),
    "ETH-USD": ("MACRO", ["ether", "ethereum", "crypto"]),
    "CL=F": ("OIL", ["crude", "oil", "WTI", "OPEC", "OPEC+"]),
    "BZ=F": ("OIL", ["Brent", "crude", "oil", "OPEC", "OPEC+"]),
    "HO=F": ("OIL", ["heating oil", "diesel", "distillate", "distillates", "gasoil"]),
    "RB=F": ("OIL", ["gasoline", "RBOB", "refinery", "refineries"]),
    "NG=F": ("GAS", ["natural gas", "Henry Hub", "LNG", "gas"]),
    "TTF=F": ("GAS", ["TTF", "European gas", "gas storage", "LNG", "gas"]),
    "GC=F": ("PRECIOUS", ["gold", "bullion"]),
    "SI=F": ("PRECIOUS", ["silver"]),
    "HG=F": ("METALS", ["copper"]),
    "ALI=F": ("METALS", ["aluminium", "aluminum"]),
    "PL=F": ("PRECIOUS", ["platinum"]),
    "PA=F": ("PRECIOUS", ["palladium"]),
    "ZC=F": ("AGS", ["corn", "maize"]),
    "ZW=F": ("AGS", ["wheat"]),
    "KE=F": ("AGS", ["wheat"]),
    "ZS=F": ("AGS", ["soybean", "soybeans", "soy", "soymeal"]),
    "LE=F": ("AGS", ["cattle", "beef"]),
    "GF=F": ("AGS", ["cattle", "beef"]),
    "HE=F": ("AGS", ["hogs", "hog", "pork"]),
    "KC=F": ("AGS", ["coffee", "arabica", "robusta"]),
    "CC=F": ("AGS", ["cocoa"]),
    "SB=F": ("AGS", ["sugar"]),
    "CT=F": ("AGS", ["cotton"]),
    "OJ=F": ("AGS", ["orange juice"]),
}
# ECO: an event's country -> (index ticker drawn, news words)
ECO_COUNTRY = {
    "US": ("^GSPC", ["Fed", "Federal Reserve", "inflation", "jobs", "payrolls", "CPI", "US economy"]),
    "EU": ("^STOXX50E", ["ECB", "eurozone", "euro zone"]),
    "EZ": ("^STOXX50E", ["ECB", "eurozone", "euro zone"]),
    "DE": ("^GDAXI", ["Germany", "German", "Bundesbank"]),
    "GB": ("^FTSE", ["Bank of England", "Britain", "UK"]),
    "UK": ("^FTSE", ["Bank of England", "Britain", "UK"]),
    "JP": ("^N225", ["Japan", "BOJ", "Bank of Japan"]),
    "CN": ("^HSI", ["China", "Chinese", "PBOC"]),
    "HK": ("^HSI", ["Hong Kong", "China"]),
}


def news_regex(words: list[str]) -> str:
    import re
    return r"(?i)(^|[^A-Za-z0-9])(" + "|".join(re.escape(w) for w in words) + r")($|[^A-Za-z0-9])"


def ticker_news(conn, topic: str | None, words: list[str], limit: int = 80) -> pd.DataFrame:
    """Newest headlines naming any of `words`; the `topic`'s latest fill in when
    fewer than 12 match. `conn` is the news store's connection (news_items)."""
    frames = []
    if words:
        frames.append(conn.execute(
            "SELECT * FROM news_items WHERE regexp_matches(title, ?) OR regexp_matches(coalesce(summary, ''), ?) "
            "ORDER BY published_at DESC LIMIT ?", [news_regex(words), news_regex(words), limit * 2]).df())
    if topic and (not frames or len(frames[0]) < 12):
        frames.append(conn.execute(
            "SELECT * FROM news_items WHERE topics LIKE ? ORDER BY published_at DESC LIMIT ?",
            [f"%,{topic},%", limit]).df())
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    key = "title_key" if "title_key" in out else "title"
    out = out.drop_duplicates(key).sort_values("published_at", ascending=False)
    return out.head(limit).reset_index(drop=True)
