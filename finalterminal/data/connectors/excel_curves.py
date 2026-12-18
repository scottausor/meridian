"""Historical forward-curve workbook connector.

Ported from `future_curves.py` (now in `0ld/`). Reads the user's own archive under
`historical data/<KEY>FutureCurves.xlsx` - one workbook per instrument
key, holding daily constant-maturity curves from 2015-01-01, 68 tenors
deep (Spot, Month+1 ... Month+67). A new instrument is picked up by
dropping `<KEY>FutureCurves.xlsx` in beside the others, where KEY is its
key in `core/symbols.py`. That archive is the reason seasonality and
percentile valuation are possible at all, so this loader is deliberately
forgiving about layout quirks rather than strict.

File layout:
    Row 0: "Contract Relative" | date  | date  | ...
    Row 1: "Spot"              | price | price | ...
    Row 2: "Month+1"           | price | ...
    ...

Quirk worth knowing: the header row mixes Excel date serials with plain
date *strings* (the tail of each file was appended by a different tool).
`_coerce_dates` handles both; the original `errors="coerce"` behaviour is
preserved so a bad cell drops one column instead of failing the load.
"""
from pathlib import Path

import numpy as np
import pandas as pd

from ...core.config import LEGACY_CURVE_DIR
from ...core.tenor import maturity_rank
from .base import CURVE_HISTORY_COLUMNS, CurveHistoryConnector


def historical_file_path(instrument_key: str, directory: Path | None = None) -> Path:
    directory = directory or LEGACY_CURVE_DIR
    return directory / f"{instrument_key}FutureCurves.xlsx"


def _coerce_dates(values) -> pd.Series:
    """Parse a header row holding a mix of datetimes and date strings."""
    series = pd.Series(list(values))
    parsed = pd.to_datetime(series, errors="coerce", format="mixed")
    # Any leftover strings that "mixed" could not infer get a second pass.
    if parsed.isna().any():
        retry = pd.to_datetime(series[parsed.isna()], errors="coerce")
        parsed = parsed.fillna(retry)
    return parsed


def load_future_curve_history(path) -> pd.DataFrame:
    """Returns columns: date, maturity, maturity_rank, last."""
    raw = pd.read_excel(path, header=None)
    dates = _coerce_dates(raw.iloc[0, 1:])
    maturities = raw.iloc[1:, 0].astype(str)

    # Reshape wide (68 tenors x 3,025 dates) to long with numpy rather than
    # DataFrame.melt: pandas 3.0 melt fails on frames this wide, and the
    # block copy it does would be needlessly slow anyway.
    grid = raw.iloc[1:, 1:].to_numpy()
    n_maturities, n_dates = grid.shape

    long = pd.DataFrame({
        "date": np.tile(dates.to_numpy(), n_maturities),
        "maturity": np.repeat(maturities.to_numpy(), n_dates),
        "last": pd.to_numeric(pd.Series(grid.ravel(order="C")), errors="coerce"),
    })
    long["maturity_rank"] = long["maturity"].map(maturity_rank)
    long = long.dropna(subset=["date", "last"])
    # A row whose label is not Spot / Month+N (blank, "M1", "Notes") has
    # no place on a curve. Dropped rather than stored as tenor 999; if a
    # real tenor row was mislabelled, the points it loses trip migrate's
    # guard and the workbook is refused with a reason instead.
    long = long[long["maturity_rank"] != 999]
    # An exact zero in these exports is an unquoted tenor, not a price:
    # all three coal workbooks carry 57 of them, at Month+63..67 through
    # July 2025, where the back of the curve had not been listed yet.
    # Kept, they read as the curve collapsing to zero. Only exact zeros
    # go - a negative settlement is real (WTI, April 2020) and stays.
    long = long[long["last"] != 0]
    return (
        long[CURVE_HISTORY_COLUMNS]
        .sort_values(["date", "maturity_rank"])
        .reset_index(drop=True)
    )


def merge_future_curve_workbook(path, frame: pd.DataFrame,
                                overwrite: bool = False, replace_dates=None) -> dict:
    """Merge (date, maturity_rank, last) points into a workbook in this layout.

    Creates the workbook if it does not exist. By default existing values
    are never changed: a point already present with a different value is
    left as it is and counted in `conflicts`, because the workbook is the
    record a person may have corrected by hand - right for the eSignal
    opens, which can never be fetched again. With `overwrite`, differing
    values are replaced and counted in `corrected` instead: right for a
    mirror of a source that can always be re-fetched, such as Yahoo's
    history, where the source's correction should win. Rows are extended
    when a deeper curve appears, and date columns are kept in order.

    The file is written to a temporary name and swapped in, so a crash
    mid-write cannot leave a half-written workbook. If the workbook is
    open in Excel the swap is refused by Windows; that is reported as
    `locked` rather than raised, and the points are simply written on the
    next attempt.

    `replace_dates` makes those dates' columns exactly `frame`'s: values
    corrected and any cell the frame no longer has blanked - for
    COMMODEX re-recording its own capture of a day (a curve once
    positioned from a partial board), never for a hand-kept history.
    """
    import os
    from datetime import datetime as _datetime

    import openpyxl

    from ...core.tenor import maturity_label

    path = Path(path)
    result = {"path": str(path), "new_points": 0, "new_dates": 0,
              "conflicts": 0, "corrected": 0, "removed": 0, "written": False,
              "locked": False, "error": None}
    incoming = frame.copy()
    incoming["date"] = pd.to_datetime(incoming["date"]).dt.normalize()
    incoming = incoming.dropna(subset=["last"])

    existing: dict = {}
    if path.exists():
        raw = pd.read_excel(path, header=None)
        labels = raw.iloc[1:, 0].astype(str)
        if (labels.map(maturity_rank) == 999).any():
            # Not a layout this module wrote - refuse rather than rewrite
            # something a person built by hand.
            result["error"] = f"unrecognised row labels in {path.name}; not rewritten"
            return result
        for row in load_future_curve_history(path).itertuples(index=False):
            existing[(pd.Timestamp(row.date).normalize(), int(row.maturity_rank))] = row.last

    merged = dict(existing)
    replace = {pd.Timestamp(d).normalize() for d in (replace_dates or [])}
    if replace:
        wanted = {(row.date, int(row.maturity_rank)) for row in incoming.itertuples(index=False)}
        for key in [k for k in existing if k[0] in replace and k not in wanted]:
            del merged[key]
            result["removed"] += 1
    for row in incoming.itertuples(index=False):
        key = (row.date, int(row.maturity_rank))
        if key not in existing:
            merged[key] = float(row.last)
            result["new_points"] += 1
        elif abs(existing[key] - float(row.last)) > 1e-9:
            if overwrite or key[0] in replace:
                merged[key] = float(row.last)
                result["corrected"] += 1
            else:
                result["conflicts"] += 1

    if not result["new_points"] and not result["corrected"] and not result["removed"]:
        return result

    old_dates = {d for d, _ in existing}
    dates = sorted({d for d, _ in merged})
    result["new_dates"] = len(set(dates) - old_dates)
    max_rank = max(rank for _, rank in merged)

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.cell(1, 1, "Contract Relative")
    column = {}
    for index, day in enumerate(dates, start=2):
        cell = sheet.cell(1, index, _datetime(day.year, day.month, day.day))
        cell.number_format = "yyyy-mm-dd"
        column[day] = index
    for rank in range(max_rank + 1):
        sheet.cell(rank + 2, 1, maturity_label(rank))
    for (day, rank), value in merged.items():
        sheet.cell(rank + 2, column[day], value)
    sheet.column_dimensions["A"].width = 18
    sheet.freeze_panes = "B2"

    temp = path.with_name(f".{path.stem}.writing.xlsx")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        book.save(temp)
        os.replace(temp, path)
        result["written"] = True
    except PermissionError:
        result["locked"] = True
    except OSError as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass
    return result


class ExcelCurveConnector(CurveHistoryConnector):
    source_name = "excel_curves"
    description = "Local historical forward-curve workbooks (2015 onwards)"

    def __init__(self, directory: Path | None = None):
        self.directory = directory or LEGACY_CURVE_DIR

    def available(self) -> bool:
        return self.directory.exists()

    def path_for(self, instrument_key: str) -> Path:
        return historical_file_path(instrument_key, self.directory)

    def fetch_history(self, instrument_key: str) -> pd.DataFrame:
        path = self.path_for(instrument_key)
        if not path.exists():
            return pd.DataFrame(columns=CURVE_HISTORY_COLUMNS)
        return load_future_curve_history(path)
