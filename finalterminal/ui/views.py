"""Renderables for each terminal function.

Each `render_*` returns a Rich renderable the app drops into its content
pane. Keeping them free of Textual widgets means every screen can be
rendered - and eyeballed - from a plain script, which is how they were
checked against the real archive.
"""
from __future__ import annotations

import pandas as pd
from rich.align import Align
from rich.console import Group
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from ..analytics import (
    FreightMatrix,
    curve_shift,
    current_vs_seasonal,
    describe_curve,
    detrended_seasonal_index,
    fit_curve,
    history_stats,
    hub_spread,
    instrument_snapshot,
    netback_table,
    price_history,
    return_distribution,
    reverse_netback_table,
    seasonal_envelope,
    spread_matrix,
    spread_stats,
)
from ..analytics.curve import strip
from ..analytics.seasonality import MONTH_ABBR, return_horizon
from ..core.command import FUNCTION_HELP
from ..core.contracts import contract_spec
from ..core.symbols import INSTRUMENTS, INSTRUMENTS_BY_KEY
from ..core.tenor import maturity_label
from ..core.units import mmbtu_per_tonne, mwh_per_tonne, usd_per_mmbtu
from ..data.strips import strip_summary
from . import charts

ACCENT = "#ff9f1c"
POSITIVE = "#3ddc84"
NEGATIVE = "#ff5c5c"
MUTED = "#8a8f98"
TEXT = "#e8e8e0"
HEAD = f"bold {ACCENT}"


# --- formatting helpers -------------------------------------------------
def num(value, fmt: str = "{:,.2f}") -> Text:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return Text("--", style=MUTED)
    return Text(fmt.format(value))


def signed(value, fmt: str = "{:+,.2f}") -> Text:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return Text("--", style=MUTED)
    style = POSITIVE if value > 0 else NEGATIVE if value < 0 else MUTED
    return Text(fmt.format(value), style=style)


def label(value, style: str = MUTED) -> Text:
    """Text cell that shows a dash for None/NaN.

    NaN cannot be caught with `or` - it is truthy - so missing index
    names would otherwise render as the string "nan".
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return Text("--", style=MUTED)
    return Text(str(value), style=style)


def pct_bar(pct, width: int = 12) -> Text:
    """Percentile as a small inline gauge - cheap to scan down a column."""
    if pct is None or pd.isna(pct):
        return Text("--", style=MUTED)
    filled = int(round(width * pct / 100.0))
    style = NEGATIVE if pct >= 80 else POSITIVE if pct <= 20 else ACCENT
    bar = "█" * filled + "·" * (width - filled)
    return Text(f"{bar} {pct:5.1f}", style=style)


def _table(title: str = "", *columns) -> Table:
    table = Table(title=title or None, title_style=HEAD, header_style=HEAD,
                  border_style="#2a2e35", expand=False, pad_edge=False)
    for col in columns:
        if isinstance(col, tuple):
            table.add_column(col[0], justify=col[1] if len(col) > 1 else "left")
        else:
            table.add_column(col)
    return table


def _stale_note(matrix: FreightMatrix) -> Text:
    style = NEGATIVE if matrix.is_stale else MUTED
    flag = "STALE" if matrix.is_stale else "ok"
    return Text(f"freight marks as of {matrix.as_of} ({flag}) "
                f"- edit finalterminal/config/freight.yaml", style=style)


# --- screens ------------------------------------------------------------
def render_help() -> Group:
    syntax = _table("Command syntax", ("Example", "left"), ("Meaning", "left"))
    for example, meaning in [
        ("API4 CRV GO", "Forward curve for API4 (GO is optional)"),
        ("API4", "Bare ticker opens its curve"),
        ("SEAS", "Re-run a function on the instrument already loaded"),
        ("API2-API4 SPD", "Spread screen for a pair"),
        ("API4 SEAS 10", "Seasonality with a 10-year lookback"),
        ("API4 CRV NS", "Curve with a Nelson-Siegel fit overlay"),
        ("RICHARDS BAY", "Aliases resolve: AFR, RB and RICHARDSBAY are API4"),
    ]:
        syntax.add_row(Text(example, style=ACCENT), meaning)

    functions = _table("Functions", ("Code", "left"), ("Does", "left"))
    for code, description in FUNCTION_HELP.items():
        functions.add_row(Text(code, style=ACCENT), description)

    keys = _table("Keys", ("Key", "left"), ("Action", "left"))
    for key, action in [
        ("F1", "Help"), ("F2", "Monitor / watchlist"), ("F3", "Curve"),
        ("F4", "Spreads and netbacks"), ("F5", "Seasonality"),
        ("F6", "Four-pane layout"),
        ("ESC", "Back to the previous screen"),
        ("Ctrl+L", "Focus the command bar"), ("Ctrl+Q", "Quit"),
    ]:
        keys.add_row(Text(key, style=ACCENT), action)

    return Group(syntax, Text(), functions, Text(), keys)


def render_monitor(store, width: int = 100) -> Group:
    table = _table("", ("Ticker", "left"), ("Instrument", "left"),
                   ("Unit", "left"), ("Spot", "right"), ("1D", "right"),
                   ("Front", "right"), ("Front spd", "right"), ("Gap", "right"),
                   ("Structure", "left"), ("Roll % ann", "right"),
                   ("Seas %ile", "left"), ("As of", "left"))

    for inst in INSTRUMENTS:
        snap = instrument_snapshot(store, inst.key)
        shape = snap["shape"]
        table.add_row(
            Text(inst.key, style=HEAD),
            inst.name.split(" - ")[-1],
            Text(inst.price_unit, style=MUTED),
            num(snap["spot"], "{:,.3f}"),
            signed(snap["change"], "{:+,.3f}"),
            num(shape.front, "{:,.3f}"),
            signed(shape.front_spread, "{:+,.3f}"),
            num(shape.front_gap_months, "{:,.0f}"),
            Text(shape.structure, style=MUTED),
            signed(shape.roll_yield_ann_pct, "{:+.2f}"),
            pct_bar(snap["seasonal_pctile"]),
            Text(f"{pd.Timestamp(snap['date']):%Y-%m-%d}" if snap["date"] else "--",
                 style=MUTED),
        )

    note = Text("1D is the change in M1, the prompt future. Spot is the cash "
                "index and exists only for the coal hubs with an Excel "
                "archive, so it can carry an older date than the curve.",
                style=MUTED)
    return Group(table, Text(), note)


def render_curve(store, key: str, width: int, height: int,
                  method: str = "pchip") -> Group:
    from ..core.symbols import MARKET_TWINS
    key = MARKET_TWINS.get(key, key)          # GOLD's curve is its eSignal board's
    curve = store.curve_on(key)
    if curve.empty:
        return Group(Text(f"no curve data for {key}", style=NEGATIVE))

    date = curve["date"].iloc[0]
    shape = describe_curve(curve, key, date)

    fitted = None
    if shape.points >= 4:
        try:
            fitted = fit_curve(curve, method=method)
        except (ValueError, RuntimeError):
            fitted = None

    chart = charts.curve_chart(curve, width, max(height - 18, 12),
                                instrument=key, fitted=fitted, fit_label=method)

    metrics = _table("", ("Metric", "left"), ("Value", "right"))
    metrics.add_row("Spot (cash)", num(shape.spot))
    metrics.add_row("M1 (prompt)", num(shape.front))
    metrics.add_row("Spot vs M1", signed(shape.spot_vs_m1))
    metrics.add_row("Back (M%s)" % shape.back_rank, num(shape.back))
    metrics.add_row("Structure", Text(shape.structure, style=ACCENT))
    metrics.add_row("Slope M1->back", signed(shape.slope_abs))
    metrics.add_row("Slope annualised", signed(shape.annualised_slope_pct, "{:+.2f}%"))
    metrics.add_row("M1-M2", signed(shape.m1_m2))
    metrics.add_row("M1-M6", signed(shape.m1_m6))
    metrics.add_row("M1-M12", signed(shape.m1_m12))
    metrics.add_row("Roll yield", signed(shape.roll_yield_pct, "{:+.3f}%/mo"))
    metrics.add_row("Roll annualised", signed(shape.roll_yield_ann_pct, "{:+.2f}%"))
    metrics.add_row("Contango share",
                    num(shape.contango_share * 100 if shape.contango_share else None,
                        "{:.0f}%"))
    metrics.add_row("Tenors quoted", num(shape.points, "{:.0f}"))

    strip_df = strip(curve).head(14)
    ladder = _table("", ("Tenor", "left"), ("Price", "right"), ("Step", "right"))
    front = strip_df["last"].iloc[0] if not strip_df.empty else None
    for _, row in strip_df.iterrows():
        ladder.add_row(
            row["maturity"],
            num(row["last"]),
            signed(row["last"] - front if front is not None else None),
        )

    shift = curve_shift(store.curve_history(key), asof=date)
    shift_chart = charts.curve_shift_chart(shift, width, max(height - 18, 10),
                                            instrument=key)

    side_by_side = Table.grid(padding=(0, 3))
    side_by_side.add_column()
    side_by_side.add_column()
    side_by_side.add_row(metrics, ladder)

    notes = Text()
    if shape.notes:
        notes = Text("  ".join(shape.notes), style=MUTED)

    parts = [chart, notes, Rule(style="#2a2e35"), side_by_side]
    summary = strip_summary(store, key)
    if summary is not None and not summary.empty:
        decimals = 3 if summary.table["last"].abs().max() < 100 else 2
        contracts = _table(f"Contract summary  {summary.family.monthly}",
                           ("Tenor", "left"), ("Contract", "left"), ("Last", "right"),
                           ("Chg", "right"), ("Chg %", "right"), ("From", "left"))
        for row in summary.table.itertuples():
            contracts.add_row(row.tenor, row.contract, num(row.last, "{:,.%df}" % decimals),
                              signed(row.move, "{:+,.%df}" % decimals),
                              signed(row.move_pct, "{:+.2f}%"), Text(row.source, style=MUTED))
        parts += [Rule(style="#2a2e35"), contracts]
    return Group(*parts, Rule(style="#2a2e35"), shift_chart)


def render_history(store, key: str, width: int, height: int,
                    period=None, rank: int = 0) -> Group:
    """Plain price history for one constant-maturity series, over a
    period (analytics/periods.py; a bare number of years also works)."""
    from ..analytics.periods import Period, window as period_window

    if isinstance(period, int):
        period = Period(f"{period}Y")
    frame, _, _ = period_window(price_history(store, key, rank=rank), period)
    tenor = maturity_label(rank)
    window = period.label if period is not None else "ALL"

    if frame.empty:
        return Group(Text(f"no {tenor} history for {key}", style=NEGATIVE))

    stats = history_stats(frame)
    chart = charts.series_chart(frame["date"], frame["last"], width,
                                max(height - 16, 12),
                                title=f"{key} {tenor}   {window}")

    summary = _table("", ("Metric", "left"), ("Value", "right"))
    summary.add_row("Last", num(stats["last"]))
    summary.add_row("Change", signed(stats["change"]))
    summary.add_row("Change %", signed(stats["change_pct"], "{:+,.2f}%"))
    summary.add_row("", "")
    summary.add_row(Text("Window", style=HEAD), "")
    summary.add_row("From", Text(f"{stats['from']:%Y-%m-%d}", style=MUTED))
    summary.add_row("To", Text(f"{stats['to']:%Y-%m-%d}", style=MUTED))
    summary.add_row("Observations", num(stats["n"], "{:,.0f}"))

    range_table = _table("", ("Metric", "left"), ("Value", "right"))
    range_table.add_row("High", num(stats["max"]))
    range_table.add_row("High on", Text(f"{stats['max_date']:%Y-%m-%d}", style=MUTED))
    range_table.add_row("Low", num(stats["min"]))
    range_table.add_row("Low on", Text(f"{stats['min_date']:%Y-%m-%d}", style=MUTED))
    range_table.add_row("Position in range", pct_bar(stats["range_position"]))
    range_table.add_row("", "")
    range_table.add_row("Mean", num(stats["mean"]))
    range_table.add_row("Median", num(stats["median"]))
    range_table.add_row("p05 / p95",
                        Text(f"{stats['p05']:,.2f} / {stats['p95']:,.2f}"))
    range_table.add_row("Annualised vol", num(stats["annualised_vol_pct"], "{:,.1f}%"))

    grid = Table.grid(padding=(0, 3))
    grid.add_column()
    grid.add_column()
    grid.add_row(summary, range_table)

    note = Text()
    if rank > 0:
        note = Text("Tenors beyond Spot only exist in the archive from "
                    "2025-05-16.", style=MUTED)
    return Group(chart, Rule(style="#2a2e35"), grid, note)


def render_seasonality(store, key: str, width: int, height: int,
                        years: int = 10) -> Group:
    spot = store.tenor_series(key, 0)
    if spot.empty:
        return Group(Text(f"no history for {key}", style=NEGATIVE))

    envelope = seasonal_envelope(spot, years=years)
    detrended = detrended_seasonal_index(spot, years=years)
    current = current_vs_seasonal(spot, years=years)

    # This year's monthly averages, relabelled to match the envelope index
    # so the overlay lines up month for month.
    series = pd.Series(spot["last"].to_numpy(), index=pd.to_datetime(spot["date"]))
    this_year = series[series.index.year == series.index.max().year]
    overlay = this_year.groupby(this_year.index.month).mean()
    overlay.index = [MONTH_ABBR[m - 1] for m in overlay.index]

    chart = charts.seasonal_chart(envelope, width, max(height - 20, 12),
                                   title=f"{key} spot seasonality ({years}y)",
                                   current=overlay)

    band = _table("", ("Month", "left"), ("Min", "right"), ("p25", "right"),
                  ("Median", "right"), ("p75", "right"), ("Max", "right"),
                  ("Yrs", "right"), ("Index", "right"))
    for month in envelope.index:
        idx = detrended["index"].get(month) if not detrended.empty else None
        band.add_row(
            Text(str(month), style=ACCENT),
            num(envelope.loc[month, "min"]), num(envelope.loc[month, "p25"]),
            num(envelope.loc[month, "median"]), num(envelope.loc[month, "p75"]),
            num(envelope.loc[month, "max"]),
            num(envelope.loc[month, "n_years"], "{:.0f}"),
            num(idx, "{:.1f}"),
        )

    summary = _table("", ("Now", "left"), ("Value", "right"))
    if current:
        summary.add_row("Latest", num(current.get("value")))
        summary.add_row("Month", Text(str(current.get("month")), style=ACCENT))
        summary.add_row("Median for month", num(current.get("median")))
        summary.add_row("vs median", signed(current.get("vs_median")))
        summary.add_row("Percentile", pct_bar(current.get("percentile")))
        summary.add_row("Years in sample", num(current.get("n_years"), "{:.0f}"))

    horizon, span = return_horizon(spot["date"])
    dist = return_distribution(spot, horizon)
    if dist:
        summary.add_row("", "")
        summary.add_row(Text(f"{span} returns", style=HEAD), "")
        summary.add_row("Median", signed(dist["median"], "{:+.2f}%"))
        summary.add_row("p05 / p95",
                        Text(f"{dist['p05']:+.1f}% / {dist['p95']:+.1f}%"))
        summary.add_row("Up hit rate", num(dist["hit_rate_up"], "{:.1f}%"))
        summary.add_row("Latest", signed(dist["latest"], "{:+.2f}%"))

    grid = Table.grid(padding=(0, 3))
    grid.add_column()
    grid.add_column()
    grid.add_row(band, summary)

    note = Text("Index is the detrended seasonal shape, 100 = that year's own "
                "mean, so trend cannot masquerade as seasonality.", style=MUTED)
    return Group(chart, Rule(style="#2a2e35"), grid, Text(), note)


def render_spread(store, legs: list[str], width: int, height: int,
                   lookback_years: float | None = 10) -> Group:
    if len(legs) < 2:
        matrix = spread_matrix(store, rank=0, lookback_years=lookback_years)
        if matrix.empty:
            return Group(Text("no overlapping history", style=NEGATIVE))
        table = _table("Hub spread matrix (spot)", ("Pair", "left"),
                       ("Spread", "right"), ("Percentile", "left"),
                       ("Z", "right"), ("Mean", "right"), ("Min", "right"),
                       ("Max", "right"), ("Obs", "right"))
        for _, row in matrix.iterrows():
            table.add_row(
                Text(row["pair"], style=HEAD), signed(row["spread"]),
                pct_bar(row["pctile"]), signed(row["z"], "{:+.2f}"),
                signed(row["mean"]), num(row["min"]), num(row["max"]),
                num(row["n"], "{:,.0f}"),
            )
        hint = Text("Type a pair for detail, e.g. API4-API2 SPD GO", style=MUTED)
        return Group(table, Text(), hint)

    leg_a, leg_b = legs[0], legs[1]
    frame = hub_spread(store, leg_a, leg_b, rank=0)
    if frame.empty:
        return Group(Text(f"no overlapping history for {leg_a}-{leg_b}",
                          style=NEGATIVE))

    unit_a = frame.attrs.get("unit_a", "?")
    unit_b = frame.attrs.get("unit_b", "?")
    if not frame.attrs.get("comparable", True):
        # Mixing EUR/MWh with USD/MMBtu produces a plausible-looking
        # number that means nothing, so refuse rather than plot it.
        return Group(
            Text(f"{leg_a} is quoted in {unit_a}, {leg_b} in {unit_b}.",
                 style=NEGATIVE),
            Text("Their difference mixes currency and energy basis, so no "
                 "spread is shown.", style=MUTED))

    rank = int(frame["rank"].iloc[0])
    tenor = "spot" if rank == 0 else f"M{rank}"
    stats = spread_stats(frame, lookback_years=lookback_years)
    chart = charts.spread_chart(
        frame.tail(int(lookback_years * 253)) if lookback_years else frame,
        width, max(height - 16, 12),
        title=f"{leg_a} - {leg_b}   {tenor}   ({unit_a})", stats=stats)

    detail = _table("", ("Metric", "left"), ("Value", "right"))
    detail.add_row("Tenor", Text(tenor, style=ACCENT))
    detail.add_row("Unit", Text(unit_a, style=MUTED))
    detail.add_row("Current", signed(stats["current"]))
    detail.add_row("Percentile", pct_bar(stats["percentile"]))
    detail.add_row("Z-score", signed(stats["zscore"], "{:+.2f}"))
    detail.add_row("Mean", signed(stats["mean"]))
    detail.add_row("Median", signed(stats["median"]))
    detail.add_row("Std dev", num(stats["std"]))
    detail.add_row("p05 / p95",
                   Text(f"{stats['p05']:+.2f} / {stats['p95']:+.2f}"))
    detail.add_row("Range", Text(f"{stats['min']:+.2f} .. {stats['max']:+.2f}"))
    detail.add_row("Observations", num(stats["n"], "{:,.0f}"))
    detail.add_row("Since", Text(f"{stats['from']:%Y-%m-%d}", style=MUTED))

    legs_table = _table("", ("Leg", "left"), ("Price", "right"), ("CV", "right"))
    for leg in (leg_a, leg_b):
        inst = INSTRUMENTS_BY_KEY.get(leg)
        detail_curve = store.curve_on(leg)
        price = float(detail_curve["last"].iloc[0]) if not detail_curve.empty else None
        legs_table.add_row(Text(leg, style=HEAD), num(price),
                           num(inst.cv_kcal_nar if inst else None, "{:,.0f}"))

    grid = Table.grid(padding=(0, 3))
    grid.add_column()
    grid.add_column()
    grid.add_row(detail, legs_table)
    return Group(chart, Rule(style="#2a2e35"), grid)


def render_netback(store, width: int, height: int,
                    origin: str = "Richards Bay") -> Group:
    matrix = FreightMatrix()
    prices = {}
    for inst in INSTRUMENTS:
        curve = store.curve_on(inst.key)
        if not curve.empty:
            prices[inst.key] = float(curve["last"].iloc[0])

    out = netback_table(prices, origin, matrix)
    lanes = _table(f"Lanes out of {origin}", ("Destination", "left"),
                   ("Vessel", "left"), ("Freight", "right"), ("FOB", "right"),
                   ("Laid-in", "right"), ("Mkt idx", "left"),
                   ("Mkt price", "right"), ("Arb", "right"))
    if out.empty:
        lanes.add_row(Text("no FOB mark for this origin", style=NEGATIVE),
                      "", "", "", "", "", "", "")
    else:
        for _, row in out.iterrows():
            lanes.add_row(
                Text(str(row["destination"]), style=HEAD),
                str(row["vessel"]), num(row["freight"]), num(row["fob"]),
                num(row["laid_in_effective"]),
                label(row.get("destination_index")),
                num(row.get("destination_price")),
                signed(row.get("arb")),
            )

    back = reverse_netback_table(prices, "ARA", matrix)
    netbacks = _table("Netbacks into ARA (from API2)", ("Origin", "left"),
                      ("Vessel", "left"), ("Freight", "right"),
                      ("Netback FOB", "right"), ("Own index", "left"),
                      ("Market", "right"), ("Netback vs mkt", "right"))
    if not back.empty:
        for _, row in back.iterrows():
            netbacks.add_row(
                Text(str(row["origin"]), style=HEAD), str(row["vessel"]),
                num(row["freight"]), num(row["netback_fob"]),
                label(row.get("origin_index")),
                num(row.get("origin_price")), signed(row.get("vs_market")),
            )

    routes = _table("Freight matrix", ("Origin", "left"), ("Destination", "left"),
                    ("Vessel", "left"), ("USD/t", "right"))
    for route in matrix.routes:
        routes.add_row(route.origin, route.destination, route.vessel,
                       num(route.rate))

    return Group(lanes, Text(), netbacks, Text(), routes, Text(),
                 _stale_note(matrix))


def render_des(store, key: str) -> Group:
    inst = INSTRUMENTS_BY_KEY.get(key)
    if inst is None:
        return Group(Text(f"unknown instrument {key}", style=NEGATIVE))
    spec = contract_spec(key)

    physical = _table("Physical", ("Field", "left"), ("Value", "left"))
    physical.add_row("Name", inst.name)
    physical.add_row("Asset class", inst.asset_class)
    physical.add_row("Granularity", inst.granularity)
    physical.add_row("Region", inst.region or "--")
    physical.add_row("Port", inst.port or "--")
    physical.add_row("Incoterm", inst.incoterm or "--")
    physical.add_row("Currency / unit", inst.price_unit)
    physical.add_row("Calorific basis",
                     f"{inst.cv_kcal_nar:,.0f} kcal/kg NAR" if inst.cv_kcal_nar
                     else "n/a (not coal)")
    physical.add_row("Aliases", ", ".join(inst.aliases) or "--")
    physical.add_row("Source", inst.source)

    # CV conversion only means anything for coal, which is priced per
    # tonne; crude is already per barrel and gas per MMBtu or MWh.
    curve = store.curve_on(key)
    price = float(curve["last"].iloc[0]) if not curve.empty else None

    if inst.cv_kcal_nar:
        energy = _table("Energy equivalence", ("Basis", "left"), ("Per tonne", "right"))
        energy.add_row("MMBtu", num(mmbtu_per_tonne(inst.cv_kcal_nar), "{:.4f}"))
        energy.add_row("MWh thermal", num(mwh_per_tonne(inst.cv_kcal_nar), "{:.4f}"))
        if price is not None:
            energy.add_row("", "")
            energy.add_row(Text("At current front", style=HEAD),
                           num(price, "${:,.2f}/t"))
            energy.add_row("USD/MMBtu",
                           num(usd_per_mmbtu(price, inst.cv_kcal_nar), "${:.3f}"))
    else:
        energy = _table("Quotation", ("Field", "left"), ("Value", "right"))
        energy.add_row("Quoted in", Text(inst.price_unit, style=ACCENT))
        energy.add_row("Calorific conversion", Text("not applicable", style=MUTED))
        if price is not None:
            energy.add_row("Front price", num(price, "{:,.3f}"))

    contract = _table("Contract", ("Field", "left"), ("Value", "left"))
    if spec is None:
        contract.add_row("Spec", Text("not configured", style=NEGATIVE))
    else:
        contract.add_row("Exchange", spec.exchange)
        contract.add_row("Code", spec.contract_code)
        contract.add_row("Description", spec.description)
        contract.add_row("Lot size", f"{spec.lot_size:,.0f} {spec.lot_unit}")
        contract.add_row("Tick size", f"{spec.tick_size} {spec.currency}")
        contract.add_row("Tick value", f"{spec.tick_value:,.2f} {spec.currency}/lot")
        contract.add_row("Settlement", spec.settlement)
        contract.add_row("Listing", spec.listing)
        contract.add_row(
            "Verified",
            Text("yes", style=POSITIVE) if spec.verified
            else Text("NO - defaults, confirm against the exchange", style=NEGATIVE),
        )

    grid = Table.grid(padding=(0, 3))
    grid.add_column()
    grid.add_column()
    grid.add_row(physical, contract)
    return Group(grid, Text(), energy)


def render_quad(store, key: str, width: int, height: int) -> Group:
    """Four compact panes: monitor, curve, seasonality, spread matrix."""
    half_w = max(width // 2 - 6, 40)
    pane_h = max(height // 2 - 6, 10)

    curve = store.curve_on(key)
    curve_pane = charts.curve_chart(curve, half_w, pane_h, instrument=key)

    spot = store.tenor_series(key, 0)
    envelope = seasonal_envelope(spot, years=10)
    seas_pane = charts.seasonal_chart(envelope, half_w, pane_h,
                                       title=f"{key} seasonality 10y")

    monitor = render_monitor(store)
    matrix = spread_matrix(store, rank=0, lookback_years=10)
    spread_pane = _table("Spreads", ("Pair", "left"), ("Level", "right"),
                         ("%ile", "left"))
    for _, row in matrix.iterrows():
        spread_pane.add_row(Text(row["pair"], style=HEAD),
                            signed(row["spread"]), pct_bar(row["pctile"], 8))

    top = Table.grid(padding=(0, 2))
    top.add_column()
    top.add_column()
    top.add_row(Panel(monitor, title="MON", border_style="#2a2e35"),
                Panel(curve_pane, title=f"CRV {key}", border_style="#2a2e35"))

    bottom = Table.grid(padding=(0, 2))
    bottom.add_column()
    bottom.add_column()
    bottom.add_row(Panel(seas_pane, title="SEAS", border_style="#2a2e35"),
                   Panel(spread_pane, title="SPD", border_style="#2a2e35"))

    return Group(top, bottom)


def render_news(legs: list[str], args: list[str], width: int = 150,
                limit: int = 60) -> Group:
    """Stored headlines, newest first - read-only, no fetching.

    The news store is its own file; while the desktop app runs it holds
    it, and this says so instead of failing.
    """
    from ..news import NewsStoreLockedError, open_news_store, resolve_filter
    from ..news import topics as news_topics
    from ..news.cli import render_headlines

    topic, search = resolve_filter(legs, args)
    try:
        store = open_news_store(read_only=True)
    except NewsStoreLockedError:
        return Group(Text("The news store is in use by the COMMODEX desktop app - "
                          "use its NEWS screen (F12).", style=NEGATIVE))
    try:
        frame = store.headlines(topic=topic, search=search, limit=limit)
    finally:
        store.close()
    title = f"NEWS  {news_topics.label(topic)}" + (f"  '{search}'" if search else "")
    if frame.empty:
        return Group(Text(f"{title}: no headlines stored yet - run "
                          "`python -m finalterminal news` to fetch them.", style=MUTED))
    return Group(render_headlines(frame, title, width=width),
                 Text("Refreshed by the desktop app every 5 minutes, or by "
                      "`python -m finalterminal news`.", style=MUTED))


def render_fundamentals() -> Group:
    """The gas-storage table (FUND). Charts for EUSTOR & co. are desktop-only."""
    from ..fundamentals import FundamentalsStoreLockedError, open_fundamentals_store
    from ..fundamentals.cli import levels_table, overview_table

    try:
        store = open_fundamentals_store(read_only=True)
    except FundamentalsStoreLockedError:
        return Group(Text("The fundamentals store is in use by the COMMODEX desktop app - "
                          "use its FUND screen (Ctrl+F).", style=NEGATIVE))
    try:
        tables = [t for t in (levels_table(store), overview_table(store)) if t is not None]
    finally:
        store.close()
    if not tables:
        return Group(Text("No fundamentals yet - `python -m finalterminal fund sync`, "
                          "`fund import <file>` or `fund key`.", style=MUTED))
    return Group(*tables, Text("HIST and SEAS draw KAUB, EUSTOR, DESTOR ... in the desktop app.",
                               style=MUTED))


def render_banner(store) -> Align:
    coverage = store.coverage()
    rows = len(coverage)
    total = int(coverage["rows"].sum()) if not coverage.empty else 0
    last = coverage["last_date"].max() if not coverage.empty else "--"
    text = Text.assemble(
        ("COMMODEX", f"bold {ACCENT}"),
        ("  |  ", MUTED),
        (f"{rows} instruments  {total:,} curve points  through {last}", TEXT),
    )
    return Align.left(text)
