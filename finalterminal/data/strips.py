"""The contract summary on CRV: the strips a desk quotes, priced off the boards.

    Prompt Month   the front contract the exchange still trades
    Month +1..+3   the three after it
    Quarter +1..+3 the quarters after the current one
    Prompt Cal     next calendar year
    Cal +1         the year after

**Where a board quotes it, the board's price is used.** The coal indices
publish quarterly and yearly boards of their own (API4Q, API4Y, ...),
whose contracts trade - and settle - separately from the months: on
2026-10-01 API4 Cal-27 was 122.25 on the yearly board, while January to
December averaged a little differently. So a quarter or a year comes
from its own board when there is one, and is the average of its months
only where there is not (TTF, JKM, Henry Hub, Brent, WTI, iron ore) -
which says so in `source`, and needs every month present.

"Prompt" is the board's own front: on 1 October the coal boards still
trade October (ICE lists a month until its last Friday), while TTF's
October expired in September, so its prompt is November. Quarters and
years count from the calendar - the current quarter is left to the
months - which matches what the coal boards list: Q4-26 first, so Q+1
is Q1-27; Cal-27 first, Cal-26 having gone.

Prices are DAY's: the latest poll of the day against the day's open,
with the same capture and stale-change rules (data/boards.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from ..core.symbols import INSTRUMENTS_BY_KEY
from .boards import intraday, now_utc, to_local

TENORS = (
    ("Prompt Month", "M", 0),
    ("Month +1", "M", 1),
    ("Month +2", "M", 2),
    ("Month +3", "M", 3),
    ("Quarter +1", "Q", 1),
    ("Quarter +2", "Q", 2),
    ("Quarter +3", "Q", 3),
    ("Prompt Cal", "Y", 0),
    ("Cal +1", "Y", 1),
)
COLUMNS = ["tenor", "contract", "contract_month", "open", "last", "move", "move_pct",
           "time", "source"]

# Monthly boards whose quarters and years are worth deriving. LME copper's
# board is daily prompts, not calendar months; the Yahoo series are one
# front contract.
DERIVED = ("TTF", "JKM", "HH", "BRN", "WTI", "TIO", "ALI")


@dataclass
class StripFamily:
    monthly: str
    quarterly: str | None = None
    yearly: str | None = None


@dataclass
class StripSummary:
    key: str
    day: date | None
    family: StripFamily
    table: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=COLUMNS))
    polled: pd.Timestamp | None = None

    @property
    def empty(self) -> bool:
        return self.table.empty or self.table["last"].notna().sum() == 0


def strip_family(key: str) -> StripFamily | None:
    """The monthly board and its quarterly / yearly siblings, from any of them.

    `API4`, `API4Q` and `API4Y` all give the API4 family; TTF has only a
    monthly board. None where a summary does not apply.
    """
    inst = INSTRUMENTS_BY_KEY.get(key)
    if inst is None:
        return None
    base = key
    if inst.granularity in ("quarterly", "yearly") and key[:-1] in INSTRUMENTS_BY_KEY:
        base = key[:-1]
    base_inst = INSTRUMENTS_BY_KEY[base]
    if base_inst.source != "esignal" or base_inst.granularity != "monthly":
        return None
    quarterly = f"{base}Q" if f"{base}Q" in INSTRUMENTS_BY_KEY else None
    yearly = f"{base}Y" if f"{base}Y" in INSTRUMENTS_BY_KEY else None
    if quarterly is None and yearly is None and base not in DERIVED:
        return None
    return StripFamily(base, quarterly, yearly)


def _latest_day(store, key: str) -> date | None:
    stamp = store.sql("SELECT max(scraped_at) AS at FROM quotes WHERE instrument = ?",
                      [key])["at"].iloc[0]
    return None if pd.isna(stamp) else to_local(stamp).date()


def _board(store, key: str | None, day: date) -> pd.DataFrame:
    """A board's contracts today: still trading, priced, in month order."""
    if key is None:
        return pd.DataFrame(columns=["contract", "contract_month", "open", "last", "move",
                                     "move_pct", "time"])
    table = intraday(store, key, day).table.copy()
    if table.empty:
        return table
    table["contract_month"] = pd.to_datetime(table["contract_month"])
    this_month = pd.Timestamp(day).to_period("M").to_timestamp()
    table = table[(table["contract_month"] >= this_month) & table["last"].notna()]
    return table.sort_values("contract_month").drop_duplicates("contract_month")


def _row(tenor: str, row, source: str) -> dict:
    return {"tenor": tenor, "contract": row["contract"], "contract_month": row["contract_month"],
            "open": row["open"], "last": row["last"], "move": row["move"],
            "move_pct": row["move_pct"], "time": row["time"], "source": source}


def _average(tenor: str, label: str, start: pd.Timestamp, months: pd.DataFrame,
             count: int) -> dict:
    """A quarter or year as the plain average of its months - all of them, or nothing."""
    wanted = pd.date_range(start, periods=count, freq="MS")
    rows = months.set_index("contract_month").reindex(wanted)
    blank = {"tenor": tenor, "contract": label, "contract_month": start, "open": None,
             "last": None, "move": None, "move_pct": None, "time": "",
             "source": f"needs all {count} months"}
    if rows["last"].isna().any():
        return blank
    open_ = rows["open"].mean() if rows["open"].notna().all() else None
    last = rows["last"].mean()
    move = last - open_ if open_ is not None else None
    return {"tenor": tenor, "contract": label, "contract_month": start, "open": open_,
            "last": last, "move": move,
            "move_pct": 100.0 * move / open_ if open_ else None, "time": "",
            "source": f"avg of {count} months"}


def strip_summary(store, key: str, day: date | None = None) -> StripSummary | None:
    family = strip_family(key)
    if family is None:
        return None
    day = day or _latest_day(store, family.monthly)
    summary = StripSummary(key=family.monthly, day=day, family=family)
    if day is None:
        return summary
    months = _board(store, family.monthly, day)
    quarters = _board(store, family.quarterly, day)
    years = _board(store, family.yearly, day)
    polled = store.sql("SELECT max(scraped_at) AS at FROM quotes WHERE instrument = ?",
                       [family.monthly])["at"].iloc[0]
    summary.polled = None if pd.isna(polled) else to_local(polled)

    rows = []
    prompt = months["contract_month"].iloc[0] if not months.empty else None
    this_quarter = pd.Timestamp(day).to_period("Q").to_timestamp()
    for tenor, kind, step in TENORS:
        if kind == "M":
            if prompt is None:
                continue
            target = prompt + pd.DateOffset(months=step)
            hit = months[months["contract_month"] == target]
            rows.append(_row(tenor, hit.iloc[0], "board") if not hit.empty else
                        {"tenor": tenor, "contract": f"{target:%b'%y}",
                         "contract_month": target, "source": "not listed"})
        elif kind == "Q":
            start = this_quarter + pd.DateOffset(months=3 * step)
            label = f"Q{(start.month - 1) // 3 + 1}-{start:%y}"
            if family.quarterly:
                hit = quarters[quarters["contract_month"] == start]
                rows.append({**_row(tenor, hit.iloc[0], "quarterly board"), "contract": label}
                            if not hit.empty else
                            {"tenor": tenor, "contract": label, "contract_month": start,
                             "source": "not listed"})
            else:
                rows.append(_average(tenor, label, start, months, 3))
        else:
            start = pd.Timestamp(year=day.year + 1 + step, month=1, day=1)
            label = f"Cal-{start:%y}"
            if family.yearly:
                hit = years[years["contract_month"] == start]
                rows.append({**_row(tenor, hit.iloc[0], "yearly board"), "contract": label}
                            if not hit.empty else
                            {"tenor": tenor, "contract": label, "contract_month": start,
                             "source": "not listed"})
            else:
                rows.append(_average(tenor, label, start, months, 12))
    summary.table = pd.DataFrame(rows, columns=COLUMNS)
    for column in ("open", "last", "move", "move_pct"):
        summary.table[column] = pd.to_numeric(summary.table[column], errors="coerce")
    return summary


def default_day() -> date:
    return to_local(now_utc()).date()
