"""Forward curve and term-structure analytics (CRV / TERM).

Everything here takes a curve as a tidy frame with `maturity_rank` and
`last` columns - the shape the store returns - and is defensive about
depth. The local archive only carries full curves from 2025-05-16
onwards; before that each date holds Spot alone. So every metric returns
None rather than raising when the curve is too shallow to support it,
and the UI shows a dash instead of a wrong number.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.interpolate import CubicSpline, PchipInterpolator
from scipy.optimize import least_squares

MONTHS_PER_YEAR = 12


# --- helpers ------------------------------------------------------------
def _clean(curve: pd.DataFrame) -> pd.DataFrame:
    """Sorted, de-duplicated, non-null curve points."""
    out = curve.dropna(subset=["last"]).copy()
    out = out.drop_duplicates(subset=["maturity_rank"], keep="last")
    return out.sort_values("maturity_rank").reset_index(drop=True)


def price_at(curve: pd.DataFrame, rank: int) -> float | None:
    """Price at an exact tenor, or None if that tenor is not quoted."""
    hit = curve.loc[curve["maturity_rank"] == rank, "last"]
    return float(hit.iloc[0]) if len(hit) else None


# --- shape --------------------------------------------------------------
@dataclass
class CurveShape:
    """Term-structure summary for one curve on one date.

    Spot is held apart from the futures strip throughout. The cash index
    and the prompt future are different instruments that routinely sit
    several dollars apart, and folding that gap into the term structure
    turns a level difference into a fictitious 40%-a-year roll.
    """

    date: pd.Timestamp | None
    instrument: str
    points: int
    spot: float | None = None
    front_rank: int | None = None
    back_rank: int | None = None
    front: float | None = None
    back: float | None = None
    spot_vs_m1: float | None = None
    structure: str = "unknown"
    slope_abs: float | None = None
    slope_pct: float | None = None
    annualised_slope_pct: float | None = None
    m1_m2: float | None = None
    m1_m6: float | None = None
    m1_m12: float | None = None
    front_spread: float | None = None      # first minus second quoted contract
    front_gap_months: int | None = None
    roll_yield_pct: float | None = None
    roll_yield_ann_pct: float | None = None
    contango_share: float | None = None
    notes: list[str] = field(default_factory=list)


def strip(curve: pd.DataFrame) -> pd.DataFrame:
    """The futures strip: everything from Month+1 out, excluding cash."""
    c = _clean(curve)
    return c[c["maturity_rank"] >= 1].reset_index(drop=True)


def on_calendar(curve: pd.DataFrame, months: pd.DataFrame | None) -> pd.DataFrame:
    """A curve placed by calendar month rather than board position.

    Stored curves are by position - the workbooks' convention - which is
    the same thing as months only where a board lists every month. Corn
    lists Mar, May, Jul, Sep, Dec, gold goes half-yearly after two years:
    by position Dec->Mar is "one month" and the roll is annualised three
    times over. Given the contract each position was (`months`, from the
    day's captured opens), `maturity_rank` becomes months from the first
    listed contract and the label the contract itself. Unchanged where
    the contracts are not known.
    """
    if curve.empty or months is None or months.empty:
        return curve
    merged = curve.merge(months, on="maturity_rank", how="left")
    if merged["contract_month"].isna().any():
        return curve
    stamps = pd.to_datetime(merged["contract_month"])
    anchor = pd.Timestamp(months.sort_values("maturity_rank")["contract_month"].iloc[0])
    out = merged.copy()
    out["position"] = out["maturity_rank"]
    out["maturity_rank"] = ((stamps.dt.year - anchor.year) * 12
                            + (stamps.dt.month - anchor.month)).astype(int)
    out["maturity"] = ["Spot" if r == 0 else f"{m:%b'%y}"
                       for r, m in zip(out["maturity_rank"], stamps)]
    return out.sort_values("maturity_rank").reset_index(drop=True)


def describe_curve(curve: pd.DataFrame, instrument: str = "",
                    date=None) -> CurveShape:
    """Classify a forward curve and measure its slope and roll.

    `structure` is "contango" when the curve rises with tenor,
    "backwardation" when it falls, and "mixed" when the sign of
    successive month-on-month steps is not consistent - which is the
    normal state of a coal curve with a seasonal winter hump.

    All term-structure measures are taken on the strip (Month+1 onward);
    Spot is reported separately as `spot` and `spot_vs_m1`.
    """
    full = _clean(curve)
    c = strip(full)
    shape = CurveShape(date=pd.Timestamp(date) if date is not None else None,
                       instrument=instrument, points=len(c))

    shape.spot = price_at(full, 0)

    if len(c) < 2:
        shape.notes.append("curve too shallow for term structure")
        if len(c) == 1:
            shape.front = float(c["last"].iloc[0])
            shape.front_rank = int(c["maturity_rank"].iloc[0])
        elif shape.spot is not None:
            shape.notes.append("spot only - no futures strip on this date")
        return shape

    ranks = c["maturity_rank"].to_numpy(dtype=float)
    prices = c["last"].to_numpy(dtype=float)

    shape.front_rank, shape.back_rank = int(ranks[0]), int(ranks[-1])
    shape.front, shape.back = float(prices[0]), float(prices[-1])
    if shape.spot is not None:
        shape.spot_vs_m1 = shape.spot - shape.front

    span_months = ranks[-1] - ranks[0]
    shape.slope_abs = shape.back - shape.front
    shape.slope_pct = 100.0 * shape.slope_abs / shape.front if shape.front else None
    if span_months > 0 and shape.slope_pct is not None:
        shape.annualised_slope_pct = shape.slope_pct * MONTHS_PER_YEAR / span_months

    steps = np.diff(prices)
    up, down = float((steps > 0).sum()), float((steps < 0).sum())
    shape.contango_share = up / len(steps) if len(steps) else None
    if up and not down:
        shape.structure = "contango"
    elif down and not up:
        shape.structure = "backwardation"
    elif not up and not down:
        shape.structure = "flat"
    else:
        shape.structure = "contango (mixed)" if shape.slope_abs > 0 else "backwardation (mixed)"

    # Calendar spreads anchored on M1, the prompt future - so `m1_m2` is
    # genuinely Month+1 minus Month+2 regardless of whether the archive
    # happens to carry a Spot point that day.
    base = shape.front_rank
    for label, offset in (("m1_m2", 1), ("m1_m6", 5), ("m1_m12", 11)):
        far = price_at(c, base + offset)
        if far is not None:
            setattr(shape, label, shape.front - far)

    # Roll yield, measured between the two front *quoted* contracts rather
    # than ranks 1 and 2. On a monthly board they are the same thing, but a
    # quarterly strip lists contracts three months apart and a yearly strip
    # twelve, so a rank-based step would find nothing and report no roll at
    # all. Annualising by the real gap keeps the three comparable.
    gap = int(ranks[1] - ranks[0])
    nxt = float(prices[1])
    shape.front_spread = shape.front - nxt
    shape.front_gap_months = gap
    if nxt and gap > 0:
        shape.roll_yield_pct = 100.0 * (shape.front - nxt) / nxt
        shape.roll_yield_ann_pct = 100.0 * (
            (shape.front / nxt) ** (MONTHS_PER_YEAR / gap) - 1.0)

    return shape


def curve_table(curve: pd.DataFrame) -> pd.DataFrame:
    """Curve with month-on-month step and cumulative spread vs the front."""
    c = _clean(curve)
    if c.empty:
        return c
    front = c["last"].iloc[0]
    c["step"] = c["last"].diff()
    c["vs_front"] = c["last"] - front
    c["vs_front_pct"] = 100.0 * c["vs_front"] / front if front else np.nan
    return c


# --- curve shifts -------------------------------------------------------
def curve_shift(history: pd.DataFrame, asof=None,
                lookbacks: dict[str, int] | None = None) -> pd.DataFrame:
    """Overlay today's curve against itself 1D / 1W / 1M ago.

    `history` is the full (date, maturity_rank, last) frame. Lookbacks are
    calendar days; the nearest available date at or before the target is
    used, so weekends and holidays resolve to the prior business day.
    """
    lookbacks = lookbacks or {"1D": 1, "1W": 7, "1M": 30}
    if history.empty:
        return pd.DataFrame()

    hist = history.copy()
    hist["date"] = pd.to_datetime(hist["date"])
    asof = pd.Timestamp(asof) if asof is not None else hist["date"].max()

    dates = np.sort(hist["date"].unique())
    base = hist[hist["date"] == asof][["maturity_rank", "last"]]
    out = base.rename(columns={"last": "current"}).set_index("maturity_rank")

    for label, days in lookbacks.items():
        target = asof - pd.Timedelta(days=days)
        earlier = dates[dates <= target]
        if len(earlier) == 0:
            continue
        prior_date = earlier[-1]
        prior = (hist[hist["date"] == prior_date][["maturity_rank", "last"]]
                 .set_index("maturity_rank")["last"])
        out[label] = out["current"] - prior.reindex(out.index)

    return out.reset_index().sort_values("maturity_rank")


# --- fitting and interpolation -----------------------------------------
def nelson_siegel(tenors: np.ndarray, beta0: float, beta1: float,
                   beta2: float, tau: float) -> np.ndarray:
    """Nelson-Siegel level / slope / curvature form.

    Borrowed from rates, and useful here for the same reason: illiquid
    physical forward marks need a smooth, economically-shaped curve with
    only four parameters, rather than a spline that will happily bend
    through every stale print.
    """
    t = np.asarray(tenors, dtype=float)
    t = np.where(t <= 0, 1e-6, t)          # the factor is undefined at 0
    x = t / tau
    decay = (1.0 - np.exp(-x)) / x
    return beta0 + beta1 * decay + beta2 * (decay - np.exp(-x))


def fit_nelson_siegel(ranks, prices) -> dict:
    """Least-squares fit of Nelson-Siegel to a set of forward marks."""
    t = np.asarray(ranks, dtype=float)
    y = np.asarray(prices, dtype=float)
    mask = np.isfinite(t) & np.isfinite(y)
    t, y = t[mask], y[mask]
    if len(t) < 4:
        raise ValueError("Nelson-Siegel needs at least 4 points")

    guess = [y.mean(), y[0] - y[-1], 0.0, max(t.mean(), 1.0)]
    bounds = ([-np.inf, -np.inf, -np.inf, 1e-3],
              [np.inf, np.inf, np.inf, max(t.max(), 1.0) * 4])

    def residual(p):
        return nelson_siegel(t, *p) - y

    fit = least_squares(residual, guess, bounds=bounds, max_nfev=10_000)
    fitted = nelson_siegel(t, *fit.x)
    ss_res = float(np.sum((y - fitted) ** 2))
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    return {
        "beta0": fit.x[0], "beta1": fit.x[1], "beta2": fit.x[2], "tau": fit.x[3],
        "rmse": float(np.sqrt(ss_res / len(y))),
        "r2": 1.0 - ss_res / ss_tot if ss_tot > 0 else np.nan,
        "params": fit.x,
    }


def fit_curve(curve: pd.DataFrame, method: str = "cubic",
               grid: np.ndarray | None = None,
               include_spot: bool = False) -> pd.DataFrame:
    """Smooth or interpolate a curve onto a dense tenor grid.

    Methods:
      linear  - straight lines between marks; never overshoots
      pchip   - shape-preserving cubic; smooth but monotone-respecting
      cubic   - natural cubic spline; smoothest, can overshoot gaps
      ns      - Nelson-Siegel; a fit, not an interpolation, so it will
                not pass through every point. This is the one to use for
                illiquid physical marks.

    Spot is excluded by default: the cash-to-M1 gap is a level break, and
    including it drags every fit down at the short end. Note that
    Nelson-Siegel is a four-parameter shape borrowed from rates and
    cannot represent a seasonal sawtooth - on a coal curve with winter
    humps expect a modest R-squared. Check `fit_nelson_siegel(...)["r2"]`
    before relying on it, and prefer pchip when the marks are liquid.
    """
    c = strip(curve) if not include_spot else _clean(curve)
    if len(c) < 2:
        return pd.DataFrame(columns=["maturity_rank", "fitted"])

    t = c["maturity_rank"].to_numpy(dtype=float)
    y = c["last"].to_numpy(dtype=float)
    grid = np.arange(t.min(), t.max() + 0.25, 0.25) if grid is None else np.asarray(grid)

    if method == "linear":
        fitted = np.interp(grid, t, y)
    elif method == "pchip":
        fitted = PchipInterpolator(t, y)(grid)
    elif method == "cubic":
        if len(t) < 4:
            fitted = np.interp(grid, t, y)
        else:
            fitted = CubicSpline(t, y, bc_type="natural")(grid)
    elif method in ("ns", "nelson_siegel"):
        fit = fit_nelson_siegel(t, y)
        fitted = nelson_siegel(grid, *fit["params"])
    else:
        raise ValueError(f"unknown fit method: {method!r}")

    return pd.DataFrame({"maturity_rank": grid, "fitted": fitted})
