"""Seasonality and historical distributions (SEAS).

This is where the local archive earns its keep: an unbroken daily spot
series per hub from 2015-01-01, which is long enough for genuine 5-, 10-
and (once it exists) 20-year seasonal envelopes.

Two views of seasonality are offered because they answer different
questions:

  * The *envelope* shows where price has actually traded by month. It
    mixes seasonality with trend, so a decade of coal inflation widens
    the band and drags the median up.
  * The *detrended index* strips each year's own mean out first, leaving
    only the within-year shape. That is the one to trade off.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _as_series(data, value_col: str = "last") -> pd.Series:
    """Accept either a (date, last) frame or an indexed Series."""
    if isinstance(data, pd.Series):
        series = data.copy()
    else:
        series = pd.Series(data[value_col].to_numpy(),
                           index=pd.to_datetime(data["date"]))
    series.index = pd.to_datetime(series.index)
    return series.dropna().sort_index()


def observations_per_year(dates) -> int:
    """252 for daily prices, 52 weekly, 12 monthly - from the median gap.

    Phosphate rock is one average a month (data/worldbank.py): its
    volatility annualises by 12, and a "21-day" return there would be
    21 months. Daily series - weekends and holidays included - have a
    median gap of one day, so nothing changes for them.
    """
    stamps = pd.Series(pd.to_datetime(pd.Series(dates))).dropna().sort_values()
    if len(stamps) < 3:
        return 252
    gap = stamps.diff().dt.days.median()
    if gap >= 25:
        return 12
    if gap >= 6:
        return 52
    return 252


def return_horizon(dates) -> tuple[int, str]:
    """(observations, label) for SEAS's return distribution: about a
    month - 21 trading days, or one observation of a monthly series."""
    per_year = observations_per_year(dates)
    if per_year == 12:
        return 1, "1-month"
    if per_year == 52:
        return 4, "4-week"
    return 21, "21-day"


def _window(series: pd.Series, years: int | None) -> pd.Series:
    if years is None:
        return series
    cutoff = series.index.max() - pd.DateOffset(years=years)
    return series[series.index > cutoff]


def seasonal_envelope(data, years: int | None = 5, by: str = "month",
                       value_col: str = "last") -> pd.DataFrame:
    """Min / p25 / median / p75 / max by calendar period.

    `by` is "month" or "week". `years` limits the lookback; None uses the
    whole archive. `n_years` is reported per period so a band built from
    three observations is not mistaken for a robust one.
    """
    series = _window(_as_series(data, value_col), years)
    if series.empty:
        return pd.DataFrame()

    frame = pd.DataFrame({"value": series.to_numpy()}, index=series.index)
    if by == "month":
        frame["period"] = frame.index.month
    elif by == "week":
        frame["period"] = frame.index.isocalendar().week.astype(int).to_numpy()
    else:
        raise ValueError("by must be 'month' or 'week'")
    frame["year"] = frame.index.year

    grouped = frame.groupby("period")["value"]
    out = pd.DataFrame({
        "min": grouped.min(),
        "p25": grouped.quantile(0.25),
        "median": grouped.median(),
        "mean": grouped.mean(),
        "p75": grouped.quantile(0.75),
        "max": grouped.max(),
        "n": grouped.size(),
        "n_years": frame.groupby("period")["year"].nunique(),
    })
    if by == "month":
        out.index = pd.Index([MONTH_ABBR[m - 1] for m in out.index], name="month")
    return out


def current_vs_seasonal(data, years: int | None = 5,
                         value_col: str = "last") -> dict:
    """Where the latest price sits inside its own seasonal band."""
    series = _as_series(data, value_col)
    if series.empty:
        return {}
    latest_date, latest = series.index[-1], float(series.iloc[-1])

    window = _window(series, years)
    same_month = window[window.index.month == latest_date.month]
    # Exclude the current observation so it is not ranked against itself.
    same_month = same_month[same_month.index != latest_date]
    if same_month.empty:
        return {"date": latest_date, "value": latest, "percentile": None}

    return {
        "date": latest_date,
        "value": latest,
        "month": MONTH_ABBR[latest_date.month - 1],
        "percentile": percentile_of(latest, same_month.to_numpy()),
        "median": float(same_month.median()),
        "vs_median": latest - float(same_month.median()),
        "min": float(same_month.min()),
        "max": float(same_month.max()),
        "n_years": int(same_month.index.year.nunique()),
    }


def detrended_seasonal_index(data, years: int | None = 10,
                              value_col: str = "last") -> pd.DataFrame:
    """Average within-year shape, as an index where 100 = annual mean.

    Each year is divided by its own mean before averaging, so a decade of
    price inflation cannot masquerade as a December peak.
    """
    series = _window(_as_series(data, value_col), years)
    if series.empty:
        return pd.DataFrame()

    frame = pd.DataFrame({"value": series.to_numpy()}, index=series.index)
    frame["year"] = frame.index.year
    frame["month"] = frame.index.month
    frame["ratio"] = 100.0 * frame["value"] / frame.groupby("year")["value"].transform("mean")

    grouped = frame.groupby("month")["ratio"]
    out = pd.DataFrame({
        "index": grouped.mean(),
        "median": grouped.median(),
        "p25": grouped.quantile(0.25),
        "p75": grouped.quantile(0.75),
        "n_years": frame.groupby("month")["year"].nunique(),
    })
    out.index = pd.Index([MONTH_ABBR[m - 1] for m in out.index], name="month")
    return out


def monthly_return_matrix(data, value_col: str = "last") -> pd.DataFrame:
    """Year x month percentage returns, for the SEAS heatmap."""
    series = _as_series(data, value_col)
    if series.empty:
        return pd.DataFrame()

    monthly = series.resample("ME").last()
    returns = 100.0 * monthly.pct_change()
    frame = pd.DataFrame({
        "ret": returns.to_numpy(),
        "year": returns.index.year,
        "month": returns.index.month,
    }).dropna(subset=["ret"])

    matrix = frame.pivot_table(index="year", columns="month", values="ret")
    matrix.columns = [MONTH_ABBR[m - 1] for m in matrix.columns]
    # Compound the months rather than adding them - summing percentage
    # returns overstates a down year badly (2023 sums to -60% but actually
    # compounds to -49%).
    growth = (1.0 + matrix / 100.0).prod(axis=1, skipna=True)
    matrix["Year"] = 100.0 * (growth - 1.0)
    return matrix


def return_distribution(data, horizon_days: int = 21,
                         value_col: str = "last", change: str = "pct") -> dict:
    """Descriptive stats for overlapping N-day returns.

    Overlapping windows understate the true standard error, so treat the
    tails as indicative rather than a confidence interval. `change="diff"`
    measures N-day differences instead - the right yardstick for a level
    that is itself a percentage, such as storage % full.
    """
    series = _as_series(data, value_col)
    if len(series) <= horizon_days:
        return {}
    if change == "diff":
        returns = series - series.shift(horizon_days)
    else:
        returns = 100.0 * (series / series.shift(horizon_days) - 1.0)
    returns = returns.dropna()
    if returns.empty:
        return {}

    values = returns.to_numpy()
    return {
        "horizon_days": horizon_days,
        "n": int(len(values)),
        "mean": float(np.mean(values)),
        "median": float(np.median(values)),
        "std": float(np.std(values, ddof=1)),
        "p05": float(np.percentile(values, 5)),
        "p25": float(np.percentile(values, 25)),
        "p75": float(np.percentile(values, 75)),
        "p95": float(np.percentile(values, 95)),
        "min": float(values.min()),
        "max": float(values.max()),
        "hit_rate_up": float((values > 0).mean() * 100.0),
        "latest": float(values[-1]),
        "latest_percentile": percentile_of(values[-1], values),
    }


# --- year overlay: the "traditional" seasonal chart ---------------------------
# A non-leap reference year: every year is laid on its 365 calendar days,
# 29 February dropped, so the same date lines up across years.
_REFERENCE_DAYS = pd.date_range("2001-01-01", "2001-12-31", freq="D")


def _on_reference_year(series: pd.Series, carried_in: float | None = None,
                       to_date: bool = False) -> pd.Series:
    """One year's prices on the 365-day reference calendar.

    Weekends and holidays carry the last price forward, as a chart of the
    year would. The days before the year's first print carry the previous
    year's last price (`carried_in`) - 1 January is a holiday, not a gap.
    A past year runs to 31 December; the current one (`to_date`) stops at
    its latest print.
    """
    series = series[~((series.index.month == 2) & (series.index.day == 29))]
    if series.empty:
        return pd.Series(np.nan, index=_REFERENCE_DAYS)
    days = pd.to_datetime({"year": 2001, "month": series.index.month,
                           "day": series.index.day})
    on_ref = pd.Series(series.to_numpy(), index=pd.DatetimeIndex(days))
    on_ref = on_ref[~on_ref.index.duplicated(keep="last")]
    filled = on_ref.reindex(_REFERENCE_DAYS).ffill()
    if carried_in is not None and np.isfinite(carried_in):
        filled = filled.fillna({day: carried_in for day in
                                filled.index[filled.index < on_ref.index.min()]})
    if to_date:
        filled[filled.index > on_ref.index.max()] = np.nan
    return filled


def year_overlay(data, envelope_years: int = 5, compare: int = 2,
                 value_col: str = "last") -> pd.DataFrame:
    """The current year against the years before it, day by day.

    One row per calendar day (0 = 1 Jan ... 364 = 31 Dec) with:
      current           this year to date (the latest year in the data)
      y1 .. y<compare>  the previous years, whole
      env_min/env_max   the range of the `envelope_years` years before this
                        one, per calendar day
      env_avg           their average; env_n how many years had a price

    `attrs` carries the years: current_year, compare_years, envelope_years.
    """
    series = _as_series(data, value_col)
    if series.empty:
        return pd.DataFrame()
    current_year = int(series.index.max().year)
    frame = pd.DataFrame({"day": np.arange(len(_REFERENCE_DAYS)),
                          "label": _REFERENCE_DAYS.strftime("%d %b"),
                          "month": _REFERENCE_DAYS.month})
    by_year = {}
    for year in range(current_year - max(envelope_years, compare), current_year + 1):
        before = series[series.index.year < year]
        by_year[year] = _on_reference_year(
            series[series.index.year == year],
            carried_in=float(before.iloc[-1]) if not before.empty else None,
            to_date=year == current_year).to_numpy()

    frame["current"] = by_year[current_year]
    for k in range(1, compare + 1):
        frame[f"y{k}"] = by_year.get(current_year - k, np.full(len(frame), np.nan))
    envelope_list = [y for y in range(current_year - envelope_years, current_year)
                     if y in by_year and np.isfinite(by_year[y]).any()]
    # One column per past year; pandas skips the gaps (a year that starts
    # in March has no January) and gives NaN where no year has a price.
    past = pd.DataFrame({y: by_year[y] for y in envelope_list}, index=frame.index)
    frame["env_min"] = past.min(axis=1)
    frame["env_max"] = past.max(axis=1)
    frame["env_avg"] = past.mean(axis=1)
    frame["env_n"] = past.notna().sum(axis=1)
    frame.attrs.update(current_year=current_year,
                       compare_years=[current_year - k for k in range(1, compare + 1)],
                       envelope_years=envelope_list)
    return frame


def overlay_summary(overlay: pd.DataFrame) -> dict:
    """Where today sits: against the same day in earlier years and the envelope."""
    if overlay.empty or overlay["current"].notna().sum() == 0:
        return {}
    row = overlay.loc[overlay["current"].last_valid_index()]
    out = {"label": row["label"], "current": float(row["current"])}
    for column in [c for c in overlay.columns if c.startswith("y") and c[1:].isdigit()]:
        value = row[column]
        out[column] = None if pd.isna(value) else float(value)
    for column in ("env_min", "env_max", "env_avg"):
        out[column] = None if pd.isna(row[column]) else float(row[column])
    if out.get("y1") is not None:
        out["vs_y1"] = out["current"] - out["y1"]
    if out.get("env_avg") is not None:
        out["vs_avg"] = out["current"] - out["env_avg"]
    if out.get("y1"):
        out["vs_y1_pct"] = 100.0 * (out["current"] / out["y1"] - 1.0)
    if out.get("env_avg"):
        out["vs_avg_pct"] = 100.0 * (out["current"] / out["env_avg"] - 1.0)
    low, high = out.get("env_min"), out.get("env_max")
    if low is not None and high is not None and high > low:
        out["range_position"] = 100.0 * (out["current"] - low) / (high - low)
    return out


def overlay_monthly(overlay: pd.DataFrame) -> pd.DataFrame:
    """The overlay averaged by month, for the table under the chart."""
    if overlay.empty:
        return pd.DataFrame()
    value_columns = [c for c in overlay.columns
                     if c == "current" or (c.startswith("y") and c[1:].isdigit())]
    grouped = overlay.groupby("month")
    out = grouped[value_columns + ["env_avg"]].mean()
    out["env_min"] = grouped["env_min"].min()
    out["env_max"] = grouped["env_max"].max()
    out.index = pd.Index([MONTH_ABBR[m - 1] for m in out.index], name="month")
    return out


def percentile_of(value: float, sample) -> float:
    """Percentile rank of `value` within `sample`, 0-100."""
    arr = np.asarray(sample, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return float("nan")
    return float((arr <= value).mean() * 100.0)
