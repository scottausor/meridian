"""Chart technicals for HIST: candles, moving averages, bands, RSI, Fibonacci.

Pure pandas, so every number the chart draws can be checked here.

**Candles need a high and a low, and most of the archive has neither.**
The coal archive and the eSignal boards give one price a day - the
settlement - so a daily candle would be a flat dash. Weekly and monthly
candles are honest, though: `to_ohlc` builds them from the daily prices
as first / highest / lowest / last of the period. True daily candles
exist only where a source gives session OHLC - the Yahoo front months
(`Store.ohlc_bars`) - and `resample_bars` aggregates those.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# How candle intervals map to pandas: weeks end on Friday, months at
# month end.
INTERVAL_RULES = {"W": "W-FRI", "M": "ME"}
FIB_RATIOS = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0)


def _series(dates, values) -> pd.Series:
    series = pd.Series(np.asarray(values, dtype=float), index=pd.to_datetime(list(dates)))
    return series[~series.index.duplicated(keep="last")].sort_index().dropna()


def to_ohlc(dates, values, interval: str) -> pd.DataFrame:
    """Candles from one-price-a-day data: first / max / min / last per period.

    `interval` is "W" or "M". Columns: start, end (the period's first and
    last observed dates), open, high, low, close.
    """
    series = _series(dates, values)
    if series.empty:
        return pd.DataFrame(columns=["start", "end", "open", "high", "low", "close"])
    rule = INTERVAL_RULES[interval]
    grouped = series.resample(rule)
    out = pd.DataFrame({
        "open": grouped.first(), "high": grouped.max(),
        "low": grouped.min(), "close": grouped.last(),
    })
    out["start"] = series.index.to_series().resample(rule).min()
    out["end"] = series.index.to_series().resample(rule).max()
    return out.dropna(subset=["open"]).reset_index(drop=True)[
        ["start", "end", "open", "high", "low", "close"]]


def resample_bars(bars: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Session OHLC bars (date, open, high, low, close) as D / W / M candles."""
    columns = ["start", "end", "open", "high", "low", "close"]
    if bars is None or bars.empty:
        return pd.DataFrame(columns=columns)
    frame = bars.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    frame = frame.dropna(subset=["close"]).sort_values("date").set_index("date")
    # A bar missing its open/high/low (some Yahoo days) is drawn from its close.
    for column in ("open", "high", "low"):
        frame[column] = frame[column].fillna(frame["close"])
    frame["high"] = frame[["open", "high", "low", "close"]].max(axis=1)
    frame["low"] = frame[["open", "high", "low", "close"]].min(axis=1)
    if interval == "D":
        out = frame[["open", "high", "low", "close"]].copy()
        out["start"] = out["end"] = out.index
        return out.reset_index(drop=True)[columns]
    rule = INTERVAL_RULES[interval]
    grouped = frame.resample(rule)
    out = pd.DataFrame({
        "open": grouped["open"].first(), "high": grouped["high"].max(),
        "low": grouped["low"].min(), "close": grouped["close"].last(),
    })
    dates = frame.index.to_series()
    out["start"] = dates.resample(rule).min()
    out["end"] = dates.resample(rule).max()
    return out.dropna(subset=["open"]).reset_index(drop=True)[columns]


def sma(series: pd.Series, window: int) -> pd.Series:
    return series.rolling(window, min_periods=window).mean()


def ema(series: pd.Series, window: int) -> pd.Series:
    return series.ewm(span=window, adjust=False, min_periods=window).mean()


def bollinger(series: pd.Series, window: int = 20, k: float = 2.0) -> pd.DataFrame:
    """Middle = SMA, bands = middle +/- k population standard deviations."""
    middle = sma(series, window)
    spread = series.rolling(window, min_periods=window).std(ddof=0)
    return pd.DataFrame({"middle": middle, "upper": middle + k * spread,
                         "lower": middle - k * spread})


def rsi(series: pd.Series, window: int = 14) -> pd.Series:
    """Wilder's RSI: 100 when a window has only gains, 0 when only losses."""
    delta = series.diff()
    gains = delta.clip(lower=0.0)
    losses = -delta.clip(upper=0.0)
    avg_gain = gains.ewm(alpha=1.0 / window, adjust=False, min_periods=window).mean()
    avg_loss = losses.ewm(alpha=1.0 / window, adjust=False, min_periods=window).mean()
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = avg_gain / avg_loss
        out = 100.0 - 100.0 / (1.0 + rs)
    out[(avg_loss == 0) & (avg_gain > 0)] = 100.0
    out[(avg_loss == 0) & (avg_gain == 0)] = 50.0
    return out


def fib_levels(start: float, end: float, ratios=FIB_RATIOS) -> list[tuple[float, float]]:
    """Retracement levels of a move from `start` to `end`.

    0% sits at the end of the move and 100% back at its start: drawn from
    a swing low to a swing high, 61.8% is the level a pull-back would
    retrace to. Returns [(ratio, price), ...].
    """
    return [(ratio, end - (end - start) * ratio) for ratio in ratios]


def measure(x1: float, y1: float, x2: float, y2: float) -> dict:
    """The move between two chart points: change, % change, calendar days."""
    change = y2 - y1
    return {"change": change,
            "change_pct": 100.0 * change / y1 if y1 else None,
            "days": (x2 - x1) / 86400.0}
