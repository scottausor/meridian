"""Yahoo Finance continuous front-month history, on the archive's convention.

Yahoo's `=F` tickers give one bar per trading day for the front
contract, back to 2000 for most. Two things have to happen before those
bars can sit beside the workbooks and the eSignal captures:

**A close becomes the next day's open.** The workbooks file under day D
the settlement published the evening before - what D opened at. Yahoo
dates a bar by the session it settles. So each close is filed under the
date of the *next* bar in Yahoo's own series: no guessing about holidays
or weekends, because Yahoo's calendar says which day came next. Checked
against the eSignal captures on 2026-09-29: Yahoo's 28 Sep closes for
WTI (92.60) and Brent (105.28) were exactly COMMODEX's 29 Sep opens.

**The newest bar's price is never used.** During a session the last bar
is live, not a settlement. Only its date is used - as the day the
previous close opened. So the series always ends at the latest session
Yahoo knows of, carrying a settled price.

Everything else is Yahoo's: native units (cents per bushel for corn),
and the front contract as it rolls - a roll shows as a step in the
series, as it does in the archive's own Spot row.
"""
from __future__ import annotations

import re

import pandas as pd

from ...core.tenor import MONTH_CODES
from .base import CURVE_HISTORY_COLUMNS, CurveHistoryConnector

# Yahoo names a futures contract ROOT + month code + 2-digit year +
# .EXCHANGE: GCZ26.CMX, BZZ26.NYM, PLF27.NYM, SBH27.NYB. The root is
# matched lazily so PLF27 splits as PL/F/27, not PLF/2/7.
_CONTRACT = re.compile(r"^([A-Z]+?)([FGHJKMNQUVXZ])(\d{2})\.[A-Z]+$")


def parse_contract(code: str | None):
    """(root, first day of the contract month, "Dec'26") - or Nones."""
    match = _CONTRACT.match(code or "")
    if match is None:
        return None, None, None
    root, letter, yy = match.groups()
    month = pd.Timestamp(year=2000 + int(yy), month=MONTH_CODES[letter], day=1)
    return root, month, month.strftime("%b'%y")


def completed(bars: pd.DataFrame) -> pd.Series:
    """Closes of settled sessions: every bar but the newest, which may be live."""
    if bars is None or len(bars) < 2:
        return pd.Series(dtype="float64")
    series = bars[["date", "close"]].copy()
    series["date"] = pd.to_datetime(series["date"]).dt.normalize()
    series = series.drop_duplicates("date", keep="last").sort_values("date")
    return series.set_index("date")["close"].iloc[:-1]


def repair_recent(opens: pd.DataFrame, continuous_bars: pd.DataFrame,
                  contract_bars: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Fix the recent opens from the front contract, where provably safe.

    Yahoo's continuous series occasionally drops a session the exchange
    traded - GC=F had no bar for Monday 2026-09-28 although GCZ26 settled
    at 4,168.40 that day - and the next session then inherits a stale
    close as its open (4,321.20, Friday's). The front contract's own
    history has every session.

    It may only be used where the continuous series *is* that contract:
    walking back from the latest session both have settled, their closes
    must match exactly. From the first mismatch back - a roll - the
    continuous series is left alone. Returns (opens, points changed).
    """
    mine, theirs = completed(continuous_bars), completed(contract_bars)
    common = mine.index.intersection(theirs.index).sort_values()
    if common.empty or abs(mine[common[-1]] - theirs[common[-1]]) > 1e-9:
        return opens, 0                       # latest day differs: mid-roll

    start = common[-1]
    for day in reversed(common[:-1]):
        if abs(mine[day] - theirs[day]) > 1e-9:
            break
        start = day

    fixes = closes_to_opens(contract_bars)
    fixes = fixes[pd.to_datetime(fixes["date"]) > start]
    if fixes.empty:
        return opens, 0
    merged = opens.copy()
    merged["date"] = pd.to_datetime(merged["date"])
    current = merged.set_index("date")["last"]
    changed = 0
    for row in fixes.itertuples(index=False):
        day = pd.Timestamp(row.date)
        if day not in current.index or abs(current[day] - row.last) > 1e-9:
            changed += 1
    kept = merged[~merged["date"].isin(pd.to_datetime(fixes["date"]))]
    repaired = (pd.concat([kept, fixes], ignore_index=True)
                .sort_values("date").reset_index(drop=True))
    return repaired[CURVE_HISTORY_COLUMNS], changed


def closes_to_opens(bars: pd.DataFrame) -> pd.DataFrame:
    """Daily bars (date, close) -> Spot opens (date, maturity, rank, last)."""
    if bars is None or bars.empty:
        return pd.DataFrame(columns=CURVE_HISTORY_COLUMNS)
    series = bars[["date", "close"]].copy()
    series["date"] = pd.to_datetime(series["date"]).dt.normalize()
    series = (series.dropna(subset=["date"])
              .drop_duplicates("date", keep="last").sort_values("date"))
    opens = pd.DataFrame({
        "date": series["date"].iloc[1:].to_numpy(),        # the next session
        "last": series["close"].iloc[:-1].to_numpy(),      # opened at this close
    })
    # Exact zeros are gaps in Yahoo's data, not prices; negatives are real
    # (WTI, 2020-04-20, -37.63) and stay.
    opens = opens[opens["last"].notna() & (opens["last"] != 0)]
    opens["maturity"] = "Spot"
    opens["maturity_rank"] = 0
    return opens[CURVE_HISTORY_COLUMNS].reset_index(drop=True)


class YahooHistoryConnector(CurveHistoryConnector):
    source_name = "yahoo"
    description = "Yahoo Finance continuous front-month futures (daily)"

    def __init__(self, provider=None):
        self._provider = provider

    @property
    def provider(self):
        # Reuses the equities section's Yahoo client - one place that knows
        # how to talk to Yahoo, with its yfinance / chart-API fallback.
        if self._provider is None:
            from ...equities.provider import YahooProvider
            self._provider = YahooProvider(workers=6)
        return self._provider

    def fetch_bars(self, ticker: str, period: str = "max") -> pd.DataFrame:
        return self.provider.history(ticker, period=period, interval="1d")

    def fetch_history(self, ticker: str) -> pd.DataFrame:
        """`ticker` is the instrument's `url`, e.g. "GC=F"."""
        return closes_to_opens(self.fetch_bars(ticker))

    def front_contract(self, ticker: str) -> str | None:
        """The contract a continuous ticker currently follows: GC=F -> GCZ26.CMX."""
        code = (self.provider.profile(ticker) or {}).get("underlyingSymbol")
        return code if parse_contract(code)[0] else None

    def history_repaired(self, ticker: str, contract: str | None, with_bars: bool = False):
        """Full continuous history, recent opens repaired from `contract`.

        Returns (opens, points repaired) - and the continuous series' own
        OHLC bars as a third item with `with_bars`, for HIST's daily
        candles. With no contract, or when the contract cannot be
        fetched, the continuous history as-is.
        """
        continuous = self.fetch_bars(ticker)
        opens, repaired = closes_to_opens(continuous), 0
        if contract:
            try:
                recent = self.fetch_bars(contract, period="1mo")
            except Exception:
                recent = None
            if recent is not None:
                opens, repaired = repair_recent(opens, continuous, recent)
        return (opens, repaired, continuous) if with_bars else (opens, repaired)
