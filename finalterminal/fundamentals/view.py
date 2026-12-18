"""One fundamental field, shaped like the price store HIST and SEAS read.

The price screens ask their store for `tenor_series(key, rank)` and,
for candles, `ohlc_bars(key)`. Handing them a `FundamentalView` instead
lets them draw EU storage with the same charts, studies and seasonal
views as a price, with no second copy of any screen. `series_meta` tells
them what they are drawing - its unit, and that comparisons are
differences (pp) rather than percentage changes.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..core.fundamentals import Field, Fundamental, field_from_args


@dataclass(frozen=True)
class SeriesMeta:
    key: str                # EUSTOR
    field: str              # FULL
    field_name: str         # "% full"
    title: str              # "EU gas storage - % full"
    short: str              # "EUSTOR % full"
    unit: str               # "%"
    diff_unit: str          # "pp"
    source: str             # "GIE AGSI+"
    flow: bool = False
    relative: bool = False  # see core.fundamentals.Field
    ratio: bool = True

    @property
    def drawing_key(self) -> str:
        return f"{self.key}|{self.field}"

    @property
    def relative_ok(self) -> bool:
        """A percentage change means something: a stock in TWh - not a
        percentage (use pp), a flow that crosses zero or a gauge level."""
        return self.relative


class FundamentalView:
    def __init__(self, store, fund: Fundamental, field: Field):
        self.store = store
        self.fund = fund
        self.field = field
        self.series_meta = SeriesMeta(
            key=fund.key, field=field.code, field_name=field.name,
            title=f"{fund.name} - {field.name}", short=f"{fund.key} {field.name}",
            unit=field.unit, diff_unit=field.diff_unit, source=fund.spec.source,
            flow=field.flow, relative=field.relative, ratio=field.ratio)

    @classmethod
    def for_command(cls, store, fund: Fundamental, args) -> "FundamentalView":
        return cls(store, fund, field_from_args(fund, args))

    def tenor_series(self, key: str, rank: int = 0) -> pd.DataFrame:
        if rank:
            return pd.DataFrame(columns=["date", "last"])
        return self.store.series(self.fund.dataset, self.fund.region, self.field.column)

    def ohlc_bars(self, key: str) -> pd.DataFrame:
        """Daily candles where the dataset keeps a day's first / high / low /
        last (a river gauge), and only for its level fields."""
        empty = pd.DataFrame(columns=["date", "open", "high", "low", "close", "source"])
        candles = self.fund.spec.candles
        if not candles or not self.field.column.startswith("level_"):
            return empty
        frame = self.store.frame(self.fund.dataset, self.fund.region)
        if frame.empty or not set(candles) <= set(frame.columns):
            return empty
        bars = frame[["date", *candles]].copy()
        bars.columns = ["date", "open", "high", "low", "close"]
        bars["date"] = pd.to_datetime(bars["date"])
        bars["source"] = self.fund.spec.source
        return bars.dropna(subset=["close"]).reset_index(drop=True)

    def latest_status(self):
        return self.store.latest_status(self.fund.dataset, self.fund.region)

    def references(self) -> dict:
        """The source's fixed marks for this series (a gauge's GlW, records)."""
        if not hasattr(self.store, "references"):
            return {}
        return self.store.references(self.fund.dataset, self.fund.region)

    def marks(self) -> list[tuple[str, float, str]]:
        """(label, value, code) lines for HIST and SEAS - level fields only."""
        if not self.field.column.startswith("level_"):
            return []
        from .pegel import chart_marks
        return chart_marks(self.references())
