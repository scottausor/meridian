"""In-terminal charting via plotext.

plotext keeps its figure in module-level global state, so every builder
here calls `clear_figure()` first and returns a finished ANSI string.
Textual renders that through `Text.from_ansi`.

Pinned to the plotext 5.x API deliberately: 6.0.0 is a ground-up rewrite
(`plot` became `line`, the figure became a singleton) with no settled
documentation yet. See requirements.txt.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import plotext as plt
from rich.text import Text

THEME = "dark"
ACCENT = "orange"
POSITIVE = "green"
NEGATIVE = "red"
MUTED = "gray"
SECONDARY = "cyan"


def _frame(width: int, height: int) -> None:
    plt.clear_figure()
    plt.plotsize(max(width, 40), max(height, 10))
    plt.theme(THEME)


def _render() -> Text:
    return Text.from_ansi(plt.build())


def _date_ticks(dates, count: int = 6) -> tuple[list[float], list[str]]:
    """Evenly spaced tick positions with readable date labels."""
    dates = pd.to_datetime(pd.Series(list(dates)))
    if dates.empty:
        return [], []
    n = len(dates)
    idx = np.unique(np.linspace(0, n - 1, min(count, n)).astype(int))
    span_days = (dates.iloc[-1] - dates.iloc[0]).days
    fmt = "%Y" if span_days > 1500 else "%b %y" if span_days > 200 else "%d %b"
    return [float(i) for i in idx], [dates.iloc[i].strftime(fmt) for i in idx]


def message(text: str, width: int = 80, height: int = 20) -> Text:
    """Placeholder panel when there is nothing to plot."""
    return Text(f"\n  {text}\n", style="dim italic")


# --- curves -------------------------------------------------------------
def curve_chart(curve: pd.DataFrame, width: int, height: int,
                 instrument: str = "", fitted: pd.DataFrame | None = None,
                 fit_label: str = "fit") -> Text:
    """Forward curve by tenor, with an optional fitted overlay."""
    data = curve.dropna(subset=["last"])
    if data.empty:
        return message("no curve data for this date")

    _frame(width, height)
    ranks = data["maturity_rank"].to_numpy(dtype=float)
    plt.plot(ranks, data["last"].to_numpy(dtype=float),
             label="marks", color=ACCENT, marker="braille")

    if fitted is not None and not fitted.empty:
        plt.plot(fitted["maturity_rank"].to_numpy(dtype=float),
                 fitted["fitted"].to_numpy(dtype=float),
                 label=fit_label, color=SECONDARY, marker="braille")

    date_label = ""
    if "date" in data.columns and not data["date"].isna().all():
        date_label = f"  {pd.Timestamp(data['date'].iloc[0]):%Y-%m-%d}"
    plt.title(f"{instrument} forward curve{date_label}")
    plt.xlabel("months forward")
    return _render()


def curve_shift_chart(shift: pd.DataFrame, width: int, height: int,
                       instrument: str = "") -> Text:
    """Curve change versus 1D / 1W / 1M ago, in price terms."""
    if shift.empty:
        return message("no history for curve shifts")

    _frame(width, height)
    ranks = shift["maturity_rank"].to_numpy(dtype=float)
    colors = {"1D": ACCENT, "1W": SECONDARY, "1M": POSITIVE}
    plotted = False
    for label, color in colors.items():
        if label in shift.columns and shift[label].notna().any():
            plt.plot(ranks, shift[label].fillna(0).to_numpy(dtype=float),
                     label=label, color=color, marker="braille")
            plotted = True
    if not plotted:
        return message("no comparable prior curves in the archive")

    plt.horizontal_line(0, color=MUTED)
    plt.title(f"{instrument} curve shift")
    plt.xlabel("months forward")
    plt.ylabel("change")
    return _render()


# --- time series --------------------------------------------------------
def series_chart(dates, values, width: int, height: int, title: str = "",
                  color: str = ACCENT, zero_line: bool = False) -> Text:
    """Generic dated line chart."""
    values = pd.Series(list(values), dtype="float64")
    if values.dropna().empty:
        return message("no data in range")

    _frame(width, height)
    x = np.arange(len(values), dtype=float)
    plt.plot(x, values.to_numpy(), color=color, marker="braille")
    if zero_line:
        plt.horizontal_line(0, color=MUTED)
    positions, labels = _date_ticks(dates)
    if positions:
        plt.xticks(positions, labels)
    plt.title(title)
    return _render()


def spread_chart(spread: pd.DataFrame, width: int, height: int,
                  title: str = "", stats: dict | None = None) -> Text:
    """Spread series with mean and quartile reference lines."""
    if spread.empty or "spread" not in spread.columns:
        return message("no overlapping history for this pair")

    _frame(width, height)
    values = spread["spread"].to_numpy(dtype=float)
    plt.plot(np.arange(len(values), dtype=float), values,
             color=ACCENT, marker="braille")
    plt.horizontal_line(0, color=MUTED)
    if stats:
        plt.horizontal_line(stats["mean"], color=SECONDARY)
        plt.horizontal_line(stats["p05"], color=MUTED)
        plt.horizontal_line(stats["p95"], color=MUTED)

    positions, labels = _date_ticks(spread["date"])
    if positions:
        plt.xticks(positions, labels)
    plt.title(title)
    return _render()


# --- seasonality --------------------------------------------------------
def seasonal_chart(envelope: pd.DataFrame, width: int, height: int,
                    title: str = "", current: pd.Series | None = None,
                    show_extremes: bool = False) -> Text:
    """Seasonal quartile bands by month.

    plotext has no filled-band primitive, so the envelope is drawn as
    lines. Min and max are off by default: one crisis year (coal printed
    452 in March 2022 against a ~95 median) stretches the axis so far
    that the quartile band collapses into a single row of characters.
    The extremes stay available in the table beside the chart.
    """
    if envelope.empty:
        return message("not enough history for a seasonal envelope")

    _frame(width, height)
    x = np.arange(len(envelope), dtype=float)
    bands = [("p75", SECONDARY), ("median", ACCENT), ("p25", SECONDARY)]
    if show_extremes:
        bands = [("max", MUTED), *bands, ("min", MUTED)]
    for column, color in bands:
        if column in envelope.columns:
            plt.plot(x, envelope[column].to_numpy(dtype=float),
                     label=column, color=color, marker="braille")

    if current is not None and not current.empty:
        aligned = current.reindex(envelope.index)
        if aligned.notna().any():
            plt.plot(x, aligned.to_numpy(dtype=float), label="current",
                     color=POSITIVE, marker="braille")

    plt.xticks(list(x), [str(i) for i in envelope.index])
    plt.title(title)
    return _render()


def detrended_chart(index_frame: pd.DataFrame, width: int, height: int,
                     title: str = "") -> Text:
    """Detrended seasonal index around 100."""
    if index_frame.empty:
        return message("not enough history for a detrended index")

    _frame(width, height)
    x = np.arange(len(index_frame), dtype=float)
    plt.bar(list(index_frame.index), index_frame["index"].to_numpy(dtype=float),
            color=ACCENT)
    plt.horizontal_line(100, color=MUTED)
    plt.title(title)
    return _render()
