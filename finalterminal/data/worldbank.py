"""World Bank Pink Sheet: monthly prices for markets with no futures.

Phosphate rock has no exchange contract, so no board and no Yahoo
ticker - the two ways every other price reaches COMMODEX. The World
Bank's "Pink Sheet" (Commodity Price Data, CMO-Historical-Data-Monthly
.xlsx) publishes it monthly, back to 1960, free and without a key. The
series Scott pulled through CommodityPriceAPI (`PR`, AdHoc/Historical
Prices - Mixed/commodity_history/PR.xlsx) is this one: 440 of 440 months
from 1990 identical on 2026-10-02.

Each value is the month's average, filed under the first day of the
month - the month it describes, not the day it was published. The World
Bank updates the sheet in the first days of the next month (September
2026 appeared on 2 October) and now and then revises history (March
2026: phosphate rock corrected for 2023 and 2024), so every sync replaces
the stored series with the sheet's, behind migrate's guard - but with a
wider allowance for revised values, since a two-year correction is 3%
of the series.

The workbook's address carries its edition and changes, so it is read
from the Commodity Markets page each time; the last one seen is the
fallback. An instrument's `url` names its column in the sheet.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd
import requests

from ..core.config import WORLDBANK_DIR
from ..core.symbols import INSTRUMENTS
from .connectors.excel_curves import merge_future_curve_workbook
from .migrate import refusal_reason

SOURCE = "worldbank"
PAGE = "https://www.worldbank.org/en/research/commodity-markets"
FALLBACK_URL = ("https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-"
                "0050012026/related/CMO-Historical-Data-Monthly.xlsx")
SHEET = "Monthly Prices"
HEADERS = {"User-Agent": "COMMODEX (personal research terminal)"}
TIMEOUT = 60
# A revision may rewrite this share of stored months (migrate allows 1%).
MAX_REVISED_SHARE = 0.10

_LINK = re.compile(r"https?://[^\"'\s]+CMO-Historical-Data-Monthly\.xlsx")
_MONTH = re.compile(r"^(\d{4})M(\d{2})$")


def workbook_url(get=requests.get) -> str:
    """The current edition's address, from the Commodity Markets page."""
    try:
        response = get(PAGE, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        found = _LINK.search(response.text)
        if found:
            return found.group(0)
    except requests.RequestException:
        pass
    return FALLBACK_URL


def fetch_workbook(get=requests.get) -> bytes:
    response = get(workbook_url(get), headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.content


def _name(cell) -> str:
    """A column header without the sheet's footnote stars and spacing."""
    return re.sub(r"\s+", " ", str(cell)).replace("*", "").strip().lower()


def read_series(workbook, series: str) -> pd.DataFrame:
    """[date, last] for one column of the Monthly Prices sheet.

    `workbook` is the file's bytes or a path. The sheet has a title block,
    then a row of series names ("Phosphate rock"), a row of units
    ("($/mt)"), and months as "1960M01". Months the World Bank has no
    value for ("…") are left out.
    """
    source = io.BytesIO(workbook) if isinstance(workbook, (bytes, bytearray)) else workbook
    raw = pd.read_excel(source, sheet_name=SHEET, header=None)
    first = raw[0].astype(str).str.match(_MONTH.pattern)
    if not first.any():
        raise ValueError(f"no months in the {SHEET!r} sheet")
    header = raw.iloc[: first.idxmax()]
    wanted = _name(series)
    column = next((j for j in raw.columns
                   if any(_name(v) == wanted for v in header[j].dropna())), None)
    if column is None:
        raise KeyError(f"{series!r} is not a column of the Pink Sheet")
    rows = raw.loc[first, [0, column]]
    out = pd.DataFrame({
        "date": [pd.Timestamp(int(m[:4]), int(m[5:7]), 1) for m in rows[0].astype(str)],
        "last": pd.to_numeric(rows[column], errors="coerce"),
    })
    return out.dropna(subset=["last"]).reset_index(drop=True)


def unit_of(workbook, series: str) -> str | None:
    """The sheet's own unit for a column, "($/mt)" - checked by the tests."""
    source = io.BytesIO(workbook) if isinstance(workbook, (bytes, bytearray)) else workbook
    raw = pd.read_excel(source, sheet_name=SHEET, header=None, nrows=8)
    wanted = _name(series)
    for row in range(len(raw) - 1):
        for j, cell in raw.iloc[row].items():
            if _name(cell) == wanted:
                return str(raw.iloc[row + 1, j]).strip()
    return None


def as_curve(frame: pd.DataFrame) -> pd.DataFrame:
    """The store's shape: one "Spot" point per month."""
    return pd.DataFrame({"date": frame["date"], "maturity": "Spot",
                         "maturity_rank": 0, "last": frame["last"]})


def _instruments(instruments=None):
    return [i for i in (instruments or INSTRUMENTS) if i.source == SOURCE]


def latest_month(store, key: str):
    last = store.sql("SELECT max(date) FROM curve_history "
                     "WHERE instrument = ? AND source = ?", [key, SOURCE]).iloc[0, 0]
    return None if last is None or pd.isna(last) else pd.Timestamp(last)


def is_current(store, key: str, today: date) -> bool:
    """True once last month is stored - nothing newer can exist yet."""
    last = latest_month(store, key)
    previous = (pd.Timestamp(today).to_period("M") - 1).to_timestamp()
    return last is not None and last >= previous


@dataclass
class WorldBankSyncResult:
    synced: dict = field(default_factory=dict)      # key -> diff stats
    current: list = field(default_factory=list)
    refused: dict = field(default_factory=dict)     # key -> reason
    failures: dict = field(default_factory=dict)    # key -> reason
    exports: dict = field(default_factory=dict)     # key -> merge result
    latest: dict = field(default_factory=dict)      # key -> latest month stored

    def summary(self) -> str:
        parts = []
        if self.synced:
            parts.append("World Bank " + ", ".join(
                f"{k} to {self.latest[k]:%b %Y}" for k in self.synced))
        if self.refused:
            parts.append("World Bank REFUSED: " + ", ".join(self.refused))
        if self.failures:
            parts.append("World Bank failed: " + ", ".join(self.failures))
        return "  |  ".join(parts)


def sync_worldbank(store, instruments=None, fetch=None, today: date | None = None,
                   directory: Path | None = None, force: bool = False,
                   progress=None) -> WorldBankSyncResult:
    """Bring each World Bank series up to the latest published month.

    One download serves every series; none is made while all are current
    (last month stored). Each series' mirror is written to
    `historical data/worldbank/<KEY>FutureCurves.xlsx`, the Yahoo
    mirrors' layout.
    """
    instruments = _instruments(instruments)
    today = today or date.today()
    directory = Path(directory or WORLDBANK_DIR)
    result = WorldBankSyncResult()

    todo = []
    for inst in instruments:
        book = directory / f"{inst.key}FutureCurves.xlsx"
        if force or not is_current(store, inst.key, today) or not book.exists():
            todo.append(inst)
        else:
            result.current.append(inst.key)
            result.latest[inst.key] = latest_month(store, inst.key)
    if not todo:
        return result
    if progress:
        progress("checking the World Bank Pink Sheet ...")
    try:
        workbook = (fetch or fetch_workbook)()
    except Exception as exc:
        for inst in todo:
            result.failures[inst.key] = type(exc).__name__
        return result

    for inst in todo:
        try:
            frame = as_curve(read_series(workbook, inst.url))
        except Exception as exc:
            result.failures[inst.key] = f"{type(exc).__name__}: {exc}"
            continue
        if frame.empty:
            result.failures[inst.key] = "no data"
            continue
        stats = store.diff_curve_history(inst.key, frame, source=SOURCE)
        reason = refusal_reason(stats, max_changed_share=MAX_REVISED_SHARE)
        if reason:
            result.refused[inst.key] = reason
            store.log_migration("worldbank_sync", len(frame), 0,
                                f"{inst.key} REFUSED: {reason}")
            continue
        if stats["new"] or stats["changed"] or stats["dropped"]:
            store.sync_curve_history(inst.key, frame, source=SOURCE)
            store.log_migration("worldbank_sync", len(frame), stats["new"],
                                f"{inst.key}: {stats['new']} new, "
                                f"{stats['changed']} revised")
            result.synced[inst.key] = stats
        else:
            result.current.append(inst.key)
        result.latest[inst.key] = pd.Timestamp(frame["date"].max())
        try:
            result.exports[inst.key] = merge_future_curve_workbook(
                directory / f"{inst.key}FutureCurves.xlsx", frame, overwrite=True)
        except Exception as exc:
            result.exports[inst.key] = {"written": False, "locked": False,
                                        "error": f"{type(exc).__name__}: {exc}"}
    return result
