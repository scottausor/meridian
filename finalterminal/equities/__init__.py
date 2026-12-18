"""Equities: Yahoo-sourced stocks, indices, crypto and FX.

Self-contained by design. Nothing here imports the commodity DuckDB
store, the eSignal connectors, the curve analytics or the commodity
panels, and nothing here writes to any of them.

The single point of contact is `core.config.DATA_DIR`, read to decide
where the equities database lives so that moving the data directory
moves both halves together. That import does transitively pull in
`core/__init__.py`, and with it `core.symbols` and `core.command` - but
those only declare dataclasses and lookup tables, so it costs a
namespace and nothing else.

    from finalterminal.equities import open_equity_store, refresh, dashboard_frame

    with equity_store_session() as store:
        refresh(store)
        print(dashboard_frame(store))
"""
from .analytics import (
    bar_stats,
    max_drawdown,
    moving_average,
    period_returns,
    realised_volatility,
    sparkline_points,
    spread_metrics,
)
from .command import EquityCommand, parse_equity
from .provider import (
    FetchReport,
    ProviderUnavailable,
    YahooProvider,
)
from .service import (
    RANGE_PRESETS,
    Detail,
    RefreshResult,
    dashboard_frame,
    dashboard_sparklines,
    detail,
    format_big,
    format_field,
    profile_rows,
    refresh,
    refresh_symbol,
)
from .store import (
    EQUITIES_DB_PATH,
    EquityStore,
    EquityStoreLockedError,
    equity_store_session,
    open_equity_store,
)
from .universe import (
    UNIVERSE,
    Equity,
    format_price,
    resolve,
    sections,
)

__all__ = [
    "bar_stats", "max_drawdown", "moving_average", "period_returns",
    "realised_volatility", "sparkline_points", "spread_metrics",
    "EquityCommand", "parse_equity",
    "FetchReport", "ProviderUnavailable", "YahooProvider",
    "RANGE_PRESETS", "Detail", "RefreshResult", "dashboard_frame",
    "dashboard_sparklines", "detail", "format_big", "format_field",
    "profile_rows", "refresh", "refresh_symbol",
    "EQUITIES_DB_PATH", "EquityStore", "EquityStoreLockedError",
    "equity_store_session", "open_equity_store",
    "UNIVERSE", "Equity", "format_price", "resolve", "sections",
]
