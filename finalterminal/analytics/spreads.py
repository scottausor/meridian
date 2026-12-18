"""Spread and arbitrage analytics (SPD / ARB).

Covers the three families a coal desk actually watches:

  * Inter-hub  - API4 vs API2 (South Africa into Europe), API4 vs
                 Newcastle (Atlantic vs Pacific), API2 vs Newcastle.
  * Calendar   - M1-M2, M1-M6, and butterflies off the front.
  * Valuation  - where any of the above sits against its own history,
                 as a percentile and a z-score.

Every spread is returned as a time series rather than a single number,
because "API4-API2 is minus nine dollars" only means something next to
the range it has traded in.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..core.symbols import INSTRUMENTS, INSTRUMENTS_BY_KEY
from ..core.units import cv_adjust
from .seasonality import percentile_of


def _tenor_frame(store, instrument: str, rank: int) -> pd.DataFrame:
    cached = getattr(store, "tenor_frame", None)     # Final Terminal's LakeStore
    if cached is not None:
        return cached(instrument, rank)
    df = store.tenor_series(instrument, rank=rank)
    if df.empty:
        return df
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date")["last"].rename(instrument).to_frame()


def common_rank(store, leg_a: str, leg_b: str, preferred: int = 0) -> int | None:
    """Lowest constant maturity both legs actually quote.

    Boards do not share a front month: on 2026-08-31 WTI's nearest
    priced contract was 2 months out and Brent's 3, because Brent trades
    further forward. Asking both for rank 1 returns nothing. Falling back
    to the lowest rank they have in common keeps the comparison honest -
    both legs are still the same number of months forward.
    """
    rows = store.sql(
        "SELECT a.maturity_rank AS rank FROM "
        "  (SELECT DISTINCT maturity_rank FROM curve_history "
        "    WHERE instrument = ? AND last IS NOT NULL) a "
        "JOIN (SELECT DISTINCT maturity_rank FROM curve_history "
        "    WHERE instrument = ? AND last IS NOT NULL) b "
        "  ON a.maturity_rank = b.maturity_rank "
        "ORDER BY a.maturity_rank", [leg_a, leg_b])
    if rows.empty:
        return None
    available = rows["rank"].tolist()
    return preferred if preferred in available else available[0]


def hub_spread(store, leg_a: str, leg_b: str, rank: int = 0,
                cv_normalise: bool = False, target_cv: float = 6000.0,
                fallback_rank: bool = True) -> pd.DataFrame:
    """Time series of `leg_a - leg_b` at one constant maturity.

    With `cv_normalise`, both legs are first rescaled to `target_cv` so
    hubs quoted on different calorific bases are compared like for like.
    Only coal carries a calorific basis, so crude and gas legs are left
    alone.

    When `fallback_rank` is set and the requested tenor is missing for
    either leg, the lowest tenor they share is used instead. The chosen
    rank is returned in the frame's `rank` column.
    """
    if fallback_rank:
        resolved = common_rank(store, leg_a, leg_b, preferred=rank)
        if resolved is None:
            return pd.DataFrame()
        rank = resolved

    a = _tenor_frame(store, leg_a, rank)
    b = _tenor_frame(store, leg_b, rank)
    if a.empty or b.empty:
        return pd.DataFrame()

    merged = a.join(b, how="inner").dropna()
    if merged.empty:
        return pd.DataFrame()

    if cv_normalise:
        for leg in (leg_a, leg_b):
            inst = INSTRUMENTS_BY_KEY.get(leg)
            # Only coal has a calorific basis; crude and gas are skipped
            # rather than rescaled by a meaningless ratio.
            if (inst is not None and inst.cv_kcal_nar
                    and inst.cv_kcal_nar != target_cv):
                merged[leg] = cv_adjust(merged[leg], inst.cv_kcal_nar, target_cv)

    unit_a, unit_b = _unit_of(leg_a), _unit_of(leg_b)
    basis = tonne_basis(leg_a, leg_b)
    if basis:
        # Different mass units, both exact per tonne: bring both legs to
        # currency/t before subtracting. On 2026-09-29 COMEX copper opened
        # at 6.5660 USD/lb = 14,475.55 USD/t against LME's 14,479.46 - a
        # spread of -3.91, where raw subtraction would give -14,472.9.
        for leg in (leg_a, leg_b):
            merged[leg] = merged[leg] * INSTRUMENTS_BY_KEY[leg].per_tonne[0]
        unit_a = unit_b = f"{basis}/MT (converted)"

    merged["spread"] = merged[leg_a] - merged[leg_b]
    merged["ratio"] = merged[leg_a] / merged[leg_b]
    merged["rank"] = rank
    merged.attrs["comparable"] = units_comparable(leg_a, leg_b)
    merged.attrs["converted"] = bool(basis)
    merged.attrs["unit_a"] = unit_a
    merged.attrs["unit_b"] = unit_b
    return merged.reset_index()


def _unit_of(key: str) -> str:
    inst = INSTRUMENTS_BY_KEY.get(key)
    return inst.price_unit if inst else "?"


def same_family(leg_a: str, leg_b: str) -> bool:
    """Whether two instruments belong to the same tradeable complex."""
    a, b = INSTRUMENTS_BY_KEY.get(leg_a), INSTRUMENTS_BY_KEY.get(leg_b)
    if a is None or b is None:
        return False
    return a.spread_family == b.spread_family


def tonne_basis(leg_a: str, leg_b: str) -> str | None:
    """The currency both legs can be priced per tonne in, when units differ.

    COMEX copper is quoted in USD/lb and LME copper in USD/t: different
    units, but both convert exactly to USD/t, so the spread is real once
    converted. Returns None when the units already match (no conversion
    needed) or either leg has no exact per-tonne form.
    """
    a, b = INSTRUMENTS_BY_KEY.get(leg_a), INSTRUMENTS_BY_KEY.get(leg_b)
    if a is None or b is None or a.price_unit == b.price_unit:
        return None
    pa, pb = a.per_tonne, b.per_tonne
    if pa and pb and pa[1] == pb[1]:
        return pa[1]
    return None


def units_comparable(leg_a: str, leg_b: str) -> bool:
    """Whether subtracting one leg from the other means anything.

    TTF is quoted in EUR/MWh and JKM in USD/MMBtu, so their difference
    is arithmetic without meaning - 69.81 minus 22.71 mixes two
    currencies and two energy bases. Callers should refuse to present a
    spread when this returns False. Legs in different mass units that
    convert exactly to the same currency per tonne are comparable:
    `hub_spread` converts them.
    """
    return _unit_of(leg_a) == _unit_of(leg_b) or tonne_basis(leg_a, leg_b) is not None


def calendar_spread(history: pd.DataFrame, near: int = 1, far: int = 2) -> pd.DataFrame:
    """Time series of the M{near} - M{far} spread from curve history."""
    if history.empty:
        return pd.DataFrame()
    hist = history.copy()
    hist["date"] = pd.to_datetime(hist["date"])
    wide = hist.pivot_table(index="date", columns="maturity_rank", values="last")
    if near not in wide.columns or far not in wide.columns:
        return pd.DataFrame()
    out = pd.DataFrame({
        "date": wide.index,
        "near": wide[near].to_numpy(),
        "far": wide[far].to_numpy(),
    }).dropna()
    out["spread"] = out["near"] - out["far"]
    return out.reset_index(drop=True)


def butterfly(history: pd.DataFrame, wing1: int = 1, body: int = 2,
               wing2: int = 3) -> pd.DataFrame:
    """M{w1} - 2*M{body} + M{w2}: curvature at the front of the curve."""
    if history.empty:
        return pd.DataFrame()
    hist = history.copy()
    hist["date"] = pd.to_datetime(hist["date"])
    wide = hist.pivot_table(index="date", columns="maturity_rank", values="last")
    needed = [wing1, body, wing2]
    if any(r not in wide.columns for r in needed):
        return pd.DataFrame()
    sub = wide[needed].dropna()
    return pd.DataFrame({
        "date": sub.index,
        "fly": sub[wing1].to_numpy() - 2 * sub[body].to_numpy() + sub[wing2].to_numpy(),
    }).reset_index(drop=True)


def spread_stats(series, lookback_years: float | None = None) -> dict:
    """Percentile, z-score and range for a spread series.

    `series` may be a Series indexed by date or a frame with `date` and
    `spread` columns.
    """
    if isinstance(series, pd.DataFrame):
        if series.empty or "spread" not in series:
            return {}
        values = pd.Series(series["spread"].to_numpy(),
                           index=pd.to_datetime(series["date"]))
    else:
        values = series.dropna()

    values = values.dropna()
    if values.empty:
        return {}

    if lookback_years is not None:
        cutoff = values.index.max() - pd.DateOffset(years=lookback_years)
        values = values[values.index > cutoff]
        if values.empty:
            return {}

    arr = values.to_numpy(dtype=float)
    current = float(arr[-1])
    mean, std = float(arr.mean()), float(arr.std(ddof=1)) if len(arr) > 1 else 0.0

    return {
        "current": current,
        "date": values.index[-1],
        "n": int(len(arr)),
        "from": values.index[0],
        "mean": mean,
        "median": float(np.median(arr)),
        "std": std,
        "min": float(arr.min()),
        "max": float(arr.max()),
        "p05": float(np.percentile(arr, 5)),
        "p25": float(np.percentile(arr, 25)),
        "p75": float(np.percentile(arr, 75)),
        "p95": float(np.percentile(arr, 95)),
        "percentile": percentile_of(current, arr),
        "zscore": (current - mean) / std if std > 0 else float("nan"),
    }


def spread_matrix(store, instruments: list[str] | None = None, rank: int = 0,
                   lookback_years: float | None = 5) -> pd.DataFrame:
    """All pairwise spreads with their historical valuation.

    One row per ordered pair, so API4-API2 and API2-API4 both appear -
    a desk thinks in whichever direction it is positioned.

    Defaults to the monthly boards only. Including the quarterly and
    yearly strips would trip the pair count from 90 to 342 and fill the
    screen with API4 against its own quarterly, which is a calendar
    spread rather than a hub spread. Pairs whose units differ are skipped
    outright: EUR/MWh minus USD/MMBtu is not a spread.
    """
    explicit = instruments is not None
    if not explicit:
        instruments = [i.key for i in INSTRUMENTS
                       if i.granularity == "monthly"]
    rows = []
    for a in instruments:
        for b in instruments:
            if a == b or not units_comparable(a, b):
                continue
            if not explicit and not same_family(a, b):
                continue
            frame = hub_spread(store, a, b, rank=rank)
            if frame.empty:
                continue
            stats = spread_stats(frame, lookback_years=lookback_years)
            if not stats:
                continue
            rows.append({
                "pair": f"{a}-{b}",
                "leg_a": a,
                "leg_b": b,
                "unit": frame.attrs.get("unit_a", _unit_of(a)),
                "tenor": int(frame["rank"].iloc[0]),
                "spread": stats["current"],
                "pctile": stats["percentile"],
                "z": stats["zscore"],
                "mean": stats["mean"],
                "min": stats["min"],
                "max": stats["max"],
                "n": stats["n"],
                "date": stats["date"],
            })
    return pd.DataFrame(rows)


def rolling_correlation(store, leg_a: str, leg_b: str, rank: int = 0,
                         window: int = 60) -> pd.DataFrame:
    """Rolling correlation of daily returns - how tightly two hubs move."""
    a = _tenor_frame(store, leg_a, rank)
    b = _tenor_frame(store, leg_b, rank)
    if a.empty or b.empty:
        return pd.DataFrame()
    merged = a.join(b, how="inner").dropna()
    if len(merged) < window:
        return pd.DataFrame()
    returns = merged.pct_change().dropna()
    corr = returns[leg_a].rolling(window).corr(returns[leg_b])
    return pd.DataFrame({"date": corr.index, "corr": corr.to_numpy()}).dropna()
