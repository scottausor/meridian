"""Statistics derived from a bar series.

Everything here takes the normalised OHLCV frame the provider and store
both produce - columns `date, open, high, low, close, adj_close, volume`
- and returns plain dictionaries or frames. No UI, no network, no
DuckDB, so each function is testable on a synthetic series.

Two conventions worth stating:

**Returns use `adj_close`, levels use `close`.** A 4-for-1 split is a
75% drop in the raw close and no return at all. Anything that compounds
- period returns, volatility, drawdown - therefore runs on the adjusted
series, while anything the screen quotes as a price shows the raw close,
because that is the number the exchange printed.

**Windows are calendar-based, not bar-based.** "3M" means the last close
on or before the date three months ago, not the close 63 bars back.
Crypto trades 365 days a year and equities about 252, so a fixed bar
count would silently mean different things per asset.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# label -> pandas DateOffset kwargs. YTD is handled separately.
PERIODS: list[tuple[str, dict]] = [
    ("1D", {"days": 1}),
    ("1W", {"weeks": 1}),
    ("1M", {"months": 1}),
    ("3M", {"months": 3}),
    ("6M", {"months": 6}),
    ("YTD", {}),
    ("1Y", {"years": 1}),
    ("3Y", {"years": 3}),
    ("5Y", {"years": 5}),
]


def _series(bars: pd.DataFrame, column: str = "adj_close") -> pd.Series:
    """A clean, date-indexed float series, or an empty one."""
    if bars is None or bars.empty or column not in bars.columns:
        return pd.Series(dtype="float64")
    frame = bars[["date", column]].dropna()
    if frame.empty:
        return pd.Series(dtype="float64")
    series = pd.Series(frame[column].to_numpy(dtype="float64"),
                       index=pd.to_datetime(frame["date"]))
    return series[~series.index.duplicated(keep="last")].sort_index()


def _as_of(series: pd.Series, when: pd.Timestamp):
    """The last observation on or before `when`, or None."""
    window = series[series.index <= when]
    return float(window.iloc[-1]) if not window.empty else None


def period_returns(bars: pd.DataFrame) -> pd.DataFrame:
    """Percentage change over each window in PERIODS.

    Windows that reach past the start of the data are returned as NaN
    rather than measured from the first available bar - a "5Y" that
    quietly means "since we started collecting three weeks ago" is worse
    than no number.
    """
    series = _series(bars)
    rows = []
    if series.empty:
        return pd.DataFrame(columns=["period", "change", "change_pct", "from_date"])

    latest_date = series.index[-1]
    latest = float(series.iloc[-1])

    for label, offset in PERIODS:
        if label == "YTD":
            start = pd.Timestamp(year=latest_date.year, month=1, day=1)
        else:
            start = latest_date - pd.DateOffset(**offset)

        # Refuse a window the archive cannot actually cover. One bar of
        # slack absorbs the usual case where the series starts on a
        # Monday and the anniversary falls on the weekend before.
        if start < series.index[0] - pd.Timedelta(days=4):
            rows.append({"period": label, "change": np.nan,
                         "change_pct": np.nan, "from_date": pd.NaT})
            continue

        base = _as_of(series, start)
        if base is None or base == 0:
            rows.append({"period": label, "change": np.nan,
                         "change_pct": np.nan, "from_date": pd.NaT})
            continue

        window = series[series.index <= start]
        rows.append({
            "period": label,
            "change": latest - base,
            "change_pct": 100.0 * (latest / base - 1.0),
            "from_date": window.index[-1],
        })
    return pd.DataFrame(rows)


def realised_volatility(bars: pd.DataFrame, window: int | None = None,
                        periods_per_year: int = 252) -> float | None:
    """Annualised standard deviation of daily log returns, in percent."""
    series = _series(bars)
    if window:
        series = series.tail(window + 1)
    values = series.to_numpy(dtype="float64")
    values = values[values > 0]
    if values.size < 3:
        return None
    returns = np.diff(np.log(values))
    if returns.size < 2:
        return None
    return float(np.std(returns, ddof=1) * np.sqrt(periods_per_year) * 100.0)


def max_drawdown(bars: pd.DataFrame) -> dict:
    """Deepest peak-to-trough fall in the window, and when it happened."""
    series = _series(bars)
    if series.size < 2:
        return {}
    running_peak = series.cummax()
    drawdown = series / running_peak - 1.0
    trough_at = drawdown.idxmin()
    peak_at = series[:trough_at].idxmax()
    return {
        "max_drawdown_pct": float(drawdown.min() * 100.0),
        "peak_date": peak_at,
        "peak": float(series.loc[peak_at]),
        "trough_date": trough_at,
        "trough": float(series.loc[trough_at]),
        "current_drawdown_pct": float(drawdown.iloc[-1] * 100.0),
    }


def moving_average(bars: pd.DataFrame, window: int,
                   column: str = "close") -> pd.Series:
    """Simple moving average, NaN until the window is full."""
    series = _series(bars, column)
    if series.empty:
        return series
    return series.rolling(window=window, min_periods=window).mean()


def bar_stats(bars: pd.DataFrame) -> dict:
    """The headline block for one symbol's history window."""
    if bars is None or bars.empty:
        return {}

    closes = _series(bars, "close")
    adjusted = _series(bars, "adj_close")
    if closes.empty:
        return {}

    last = float(closes.iloc[-1])
    previous = float(closes.iloc[-2]) if closes.size > 1 else None
    values = closes.to_numpy(dtype="float64")
    low, high = float(values.min()), float(values.max())
    span = high - low

    volumes = bars["volume"].dropna() if "volume" in bars else pd.Series(dtype=float)

    stats = {
        "last": last,
        "last_date": closes.index[-1],
        "previous_close": previous,
        "change": last - previous if previous is not None else None,
        "change_pct": (100.0 * (last / previous - 1.0)
                       if previous else None),
        "first": float(values[0]),
        "first_date": closes.index[0],
        "bars": int(closes.size),
        "high": high,
        "high_date": closes.idxmax(),
        "low": low,
        "low_date": closes.idxmin(),
        "range_position": 100.0 * (last - low) / span if span > 0 else None,
        "mean": float(values.mean()),
        "median": float(np.median(values)),
        "annualised_vol_pct": realised_volatility(bars),
        "avg_volume": float(volumes.mean()) if not volumes.empty else None,
        "last_volume": float(volumes.iloc[-1]) if not volumes.empty else None,
    }

    # The split-adjusted window return is the honest one to quote next to
    # a chart that spans a corporate action.
    if adjusted.size > 1 and float(adjusted.iloc[0]) != 0:
        stats["window_return_pct"] = 100.0 * (
            float(adjusted.iloc[-1]) / float(adjusted.iloc[0]) - 1.0)

    for window in (50, 200):
        average = moving_average(bars, window)
        value = (float(average.iloc[-1])
                 if not average.empty and pd.notna(average.iloc[-1]) else None)
        stats[f"ma{window}"] = value
        stats[f"vs_ma{window}_pct"] = (100.0 * (last / value - 1.0)
                                       if value else None)

    stats.update(max_drawdown(bars))
    return stats


def spread_metrics(bid, ask, last=None) -> dict:
    """Absolute and relative bid/offer spread, guarding a crossed book."""
    try:
        bid_value, ask_value = float(bid), float(ask)
    except (TypeError, ValueError):
        return {}
    if bid_value <= 0 or ask_value <= 0 or ask_value < bid_value:
        return {}
    mid = 0.5 * (bid_value + ask_value)
    spread = ask_value - bid_value
    result = {"mid": mid, "spread": spread,
              "spread_bps": 10_000.0 * spread / mid if mid else None}
    try:
        if last is not None and float(last) > 0:
            result["last_vs_mid"] = float(last) - mid
    except (TypeError, ValueError):
        pass
    return result


def sparkline_points(series: pd.Series, width: int = 64) -> list[float]:
    """Down-sample a close series to at most `width` points.

    A tile 120 pixels wide cannot show 250 bars, and asking Qt to draw
    them all across 38 tiles is wasted work. Sampling by position keeps
    the first and last points exact, which is what the eye checks.
    """
    values = pd.Series(series).dropna().to_numpy(dtype="float64")
    if values.size <= width:
        return [float(v) for v in values]
    indices = np.linspace(0, values.size - 1, width).round().astype(int)
    return [float(values[i]) for i in indices]
