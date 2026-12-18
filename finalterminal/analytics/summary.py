"""Cross-instrument summaries shared by both front-ends.

The watchlist has to answer the same question in the terminal and in the
desktop app - where is each hub, which way is its curve, and is that
level normal for the time of year - so the computation lives here rather
than in either view.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..core.symbols import INSTRUMENTS, INSTRUMENTS_BY_KEY, listed_instruments, market_pair
from .curve import describe_curve, on_calendar, strip
from .seasonality import current_vs_seasonal, observations_per_year


def _last_change(frame: pd.DataFrame) -> float | None:
    if len(frame) < 2:
        return None
    return float(frame["last"].iloc[-1]) - float(frame["last"].iloc[-2])


def instrument_snapshot(store, key: str, seasonal_years: int = 10) -> dict:
    """Headline numbers for one instrument.

    Rank 0 ("Spot") is the first listed contract, not a cash index - the
    historical workbooks' convention, confirmed against the live boards
    (API4, 2026-09-29: 63/63 tenors by position). Spot is read from its
    own series with its own `spot_date`, since a day can hold a partial
    curve, and the daily change is measured on the front strip contract.
    """
    positional = store.curve_on(key)
    date = positional["date"].iloc[0] if not positional.empty else None
    # Measured by calendar month where the day's contracts are known (a
    # board that skips months - corn, gold's long end); stored by position.
    instrument = INSTRUMENTS_BY_KEY.get(key)
    monthly = instrument is None or instrument.granularity == "monthly"
    months = (store.contract_months(key, date)
              if monthly and hasattr(store, "contract_months") else None)
    shape = describe_curve(on_calendar(positional, months), key, date)

    spot_series = store.tenor_series(key, 0)
    spot = float(spot_series["last"].iloc[-1]) if not spot_series.empty else None
    spot_date = spot_series["date"].iloc[-1] if not spot_series.empty else None

    # The daily change on the front strip contract - looked up by its
    # stored position, whatever calendar month it is.
    front_strip = strip(positional)
    front_rank = int(front_strip["maturity_rank"].iloc[0]) if not front_strip.empty else 1
    change = _last_change(store.tenor_series(key, front_rank))
    if change is None:
        change = _last_change(spot_series)

    seasonal = current_vs_seasonal(spot_series, years=seasonal_years)

    return {
        "key": key,
        "name": instrument.name if instrument else key,
        "short_name": instrument.name.split(" - ")[-1] if instrument else key,
        "date": date,
        "shape": shape,
        "spot": spot,
        "spot_date": spot_date,
        "change": change,
        "seasonal_pctile": seasonal.get("percentile"),
        "spot_series": spot_series,
    }


def monitor_frame(store, seasonal_years: int = 10, day=None) -> pd.DataFrame:
    """One row per instrument, ready to drop into a table.

    Spot is the day's open; Last and Today % come from the latest poll
    (every 15 minutes), so the row shows where the day started and where
    it is now - an open alone would hide the day's move.
    """
    from ..data.boards import latest_moves

    moves = latest_moves(store, day)          # day: today (Zurich) unless given
    rows = []
    # Each index once: API4's quarterly and yearly boards are on DAY and CRV.
    for instrument in listed_instruments():
        # A market with an eSignal board (GOLD: GC) reads the board - its
        # curve and today's move - once the board has been polled; the
        # seasonal percentile stays on the long Yahoo history.
        pair = market_pair(instrument.key)
        board = pair[1] if pair else None
        use_board = board is not None and (board in moves or not store.curve_on(board).empty)
        data = INSTRUMENTS_BY_KEY[board] if use_board else instrument
        snap = instrument_snapshot(store, data.key, seasonal_years)
        if use_board:
            snap["seasonal_pctile"] = current_vs_seasonal(
                store.tenor_series(instrument.key, 0), years=seasonal_years).get("percentile")
        shape = snap["shape"]
        move = moves.get(data.key, {})
        # A monthly average (phosphate rock): its last step is a month, not
        # a day, and there is no front contract - 1D stays empty.
        if data.is_monthly_price:
            snap["change"] = None
        rows.append({
            "key": instrument.key,
            "name": instrument.name.split(" - ")[-1],
            "asset_class": instrument.asset_class,
            "unit": data.price_unit,
            "spot": snap["spot"],
            "last_price": move.get("last"),
            "today_pct": move.get("move_pct"),
            "polled": (f"{move['contract']} {move['polled']:%H:%M}"
                       if move else None),
            "per_tonne": (snap["spot"] * data.per_tonne[0]
                          if data.converts_to_tonne and snap["spot"] is not None
                          else None),
            "change": snap["change"],
            "m1": shape.front,
            # Front spread rather than strict M1-M2: quarterly and yearly
            # strips have no rank-adjacent contract.
            "front_spread": shape.front_spread,
            "gap": shape.front_gap_months,
            # A front-month-only series has no curve to have a structure.
            "structure": (shape.structure if data.has_curve
                          else "monthly average" if data.is_monthly_price
                          else "front month only"),
            # Annualised, because a quarterly roll spans three months and a
            # yearly roll twelve - the raw figures are not comparable.
            "roll": shape.roll_yield_ann_pct,
            "seasonal_pctile": snap["seasonal_pctile"],
            "date": pd.Timestamp(snap["date"]).strftime("%Y-%m-%d") if snap["date"] else None,
        })
    return pd.DataFrame(rows)


def price_history(store, key: str, rank: int = 0,
                   years: float | None = None) -> pd.DataFrame:
    """One constant-maturity series through time, optionally windowed.

    `rank` 0 is the cash index; 12 is the Month+12 forward. Note the
    archive only carries tenors beyond Spot from 2025-05-16, so asking
    for ten years of M12 returns about a year of data.
    """
    frame = store.tenor_series(key, rank)
    if frame.empty:
        return frame
    frame = frame.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    if years:
        cutoff = frame["date"].max() - pd.DateOffset(years=years)
        frame = frame[frame["date"] > cutoff]
    return frame.reset_index(drop=True)


def history_stats(frame: pd.DataFrame) -> dict:
    """Range, change and realised volatility for a price history."""
    if frame.empty or "last" not in frame:
        return {}
    values = frame["last"].to_numpy(dtype=float)
    dates = pd.to_datetime(frame["date"])
    first, last = float(values[0]), float(values[-1])

    returns = np.diff(np.log(values[values > 0])) if (values > 0).all() else np.array([])
    # Annualised by the series' own frequency: 252 a year for daily
    # settlements, 12 for a monthly average (phosphate rock).
    per_year = observations_per_year(dates)
    vol = float(np.std(returns, ddof=1) * np.sqrt(per_year) * 100) if returns.size > 1 else None

    high_idx, low_idx = int(np.argmax(values)), int(np.argmin(values))
    span = float(values.max() - values.min())
    return {
        "first": first,
        "last": last,
        "from": dates.iloc[0],
        "to": dates.iloc[-1],
        "n": int(len(values)),
        "change": last - first,
        "change_pct": 100.0 * (last / first - 1.0) if first else None,
        "min": float(values.min()),
        "max": float(values.max()),
        "min_date": dates.iloc[low_idx],
        "max_date": dates.iloc[high_idx],
        "mean": float(values.mean()),
        "median": float(np.median(values)),
        "p05": float(np.percentile(values, 5)),
        "p95": float(np.percentile(values, 95)),
        # Where the latest print sits inside the window's own range.
        "range_position": 100.0 * (last - values.min()) / span if span > 0 else None,
        "annualised_vol_pct": vol,
    }


def prompt_prices(store) -> dict[str, float]:
    """Current spot per instrument, for the netback screens."""
    prices = {}
    for instrument in INSTRUMENTS:
        curve = store.curve_on(instrument.key)
        if not curve.empty:
            prices[instrument.key] = float(curve["last"].iloc[0])
    return prices
