"""One CSV per commodity: the whole curve history, a row a day.

`historical data/curves/<KEY>FutureCurves.csv` is the historical
workbooks' layout turned on its side (Scott, 2026-10-16): one row per
day, columns `date, Spot, Month+1, Month+2 ...` - the day's open by
position. It holds everything COMMODEX has for that board - Bloomberg's
history (data/bloomberg.py), Scott's coal archive, and every day the
eSignal capture adds - so analysis needs one file and no joins.

CSV rather than xlsx: a new day is one appended line, where a workbook
would be rewritten whole every morning (31 files, tens of MB - and the
kind of mass rewrite Acronis has rolled back before); rows rather than
columns, because Excel stops at 16,384 columns and corn alone has
16,900 trading days since 1959. It opens in Excel and in pandas
(`pd.read_csv(path, index_col="date", parse_dates=True)`).

A day is rewritten in place when a later poll changes it (a contract
priced late re-positions the day, `repair_opens`), and the header widens
when a board lists more contracts than the file has columns; both
rewrite the file, which is rare. The files are git-ignored: Bloomberg's
data stays off GitHub and travels by OneDrive.
"""
from __future__ import annotations

import csv
from pathlib import Path

import pandas as pd

from ..core.config import CURVES_DIR
from ..core.tenor import maturity_label, maturity_rank


RECHECK_DAYS = 7          # how far back a sync compares the file with the store


def path_for(key: str, directory: Path | None = None) -> Path:
    return Path(directory or CURVES_DIR) / f"{key}FutureCurves.csv"


def _wide(frame: pd.DataFrame, width: int | None = None) -> pd.DataFrame:
    """(date, maturity_rank, last) -> one row per date, Spot / Month+N columns."""
    data = frame[["date", "maturity_rank", "last"]].copy()
    data["date"] = pd.to_datetime(data["date"])
    wide = data.pivot_table(index="date", columns="maturity_rank", values="last", aggfunc="last")
    deepest = int(data["maturity_rank"].max()) + 1 if not data.empty else 0
    wide = wide.reindex(columns=range(max(deepest, width or 0)))
    wide.columns = [maturity_label(int(r)) for r in wide.columns]
    wide.index = wide.index.strftime("%Y-%m-%d")
    wide.index.name = "date"
    return wide.sort_index()


def write(key: str, frame: pd.DataFrame, directory: Path | None = None) -> Path:
    """Write the whole file from (date, maturity_rank, last)."""
    path = path_for(key, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".csv.tmp")
    _wide(frame).to_csv(temp, float_format="%.10g")
    temp.replace(path)
    return path


def read(path_or_key, directory: Path | None = None) -> pd.DataFrame:
    """The file back as (date, maturity_rank, last)."""
    path = Path(path_or_key)
    if not path.suffix:
        path = path_for(str(path_or_key), directory)
    wide = pd.read_csv(path, index_col="date", parse_dates=True)
    long = wide.stack().rename("last").reset_index()
    long.columns = ["date", "label", "last"]
    long["maturity_rank"] = long["label"].map(maturity_rank)
    # An empty cell is a position nobody priced that day (pandas 3 keeps
    # it through stack()), not a point.
    return (long.dropna(subset=["maturity_rank", "last"])
            .astype({"maturity_rank": int})[["date", "maturity_rank", "last"]]
            .sort_values(["date", "maturity_rank"]).reset_index(drop=True))


def _header(path: Path) -> list[str]:
    with path.open(newline="", encoding="utf-8") as fh:
        return next(csv.reader(fh), [])


def _tail(path: Path) -> list[str]:
    """The file's last rows as text (the header left out)."""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - 65536))
        lines = fh.read().decode("utf-8").strip().splitlines()
    return lines[1:]        # the header, or a row cut by the seek


def _last_date(path: Path) -> str | None:
    lines = _tail(path)
    return lines[-1].split(",", 1)[0] if lines else None


def _stale_days(path: Path, recent: pd.DataFrame) -> pd.DataFrame:
    """The days of `recent` whose row in the file is missing or different."""
    if recent.empty:
        return recent
    rows = _wide(recent, len(_header(path)) - 1).to_csv(
        header=False, float_format="%.10g").splitlines()
    stale = {r.split(",", 1)[0] for r in set(rows) - set(_tail(path))}
    return recent[pd.to_datetime(recent["date"]).dt.strftime("%Y-%m-%d").isin(stale)]


def upsert(key: str, days: pd.DataFrame, directory: Path | None = None) -> dict:
    """Put these days into the file: appended when they are newer than its
    last row and fit its columns, otherwise the file is rewritten with
    them replacing what it had for those dates."""
    path = path_for(key, directory)
    days = days[["date", "maturity_rank", "last"]].dropna(subset=["last"])
    if days.empty:
        return {"path": path, "written": False, "appended": 0, "rewritten": False}
    if not path.exists():
        write(key, days, directory)
        return {"path": path, "written": True, "appended": 0, "rewritten": True}

    header = _header(path)
    width = len(header) - 1
    incoming = _wide(days, width)
    last = _last_date(path)
    fits = len(incoming.columns) <= width
    if fits and (last is None or incoming.index.min() > last):
        with path.open("a", newline="", encoding="utf-8") as fh:
            incoming.to_csv(fh, header=False, float_format="%.10g")
        return {"path": path, "written": True, "appended": len(incoming), "rewritten": False}

    existing = read(path)
    keep = existing[~existing["date"].dt.strftime("%Y-%m-%d").isin(incoming.index)]
    merged = pd.concat([keep, days.assign(date=pd.to_datetime(days["date"]))])
    write(key, merged, directory)
    return {"path": path, "written": True, "appended": 0, "rewritten": True}


def export_day(store, key: str, day, directory: Path | None = None) -> dict:
    """The store's curve for one day into the file - or, when the file does
    not exist yet, the instrument's whole history."""
    path = path_for(key, directory)
    if not path.exists():
        history = store.curve_history(key)
        if history.empty:
            return {"path": path, "written": False, "appended": 0, "rewritten": False}
        write(key, history, directory)
        return {"path": path, "written": True, "appended": 0, "rewritten": True}
    curve = store.curve_on(key, day)
    if curve.empty:
        return {"path": path, "written": False, "appended": 0, "rewritten": False}
    return upsert(key, curve, directory)


def sync(store, key: str, directory: Path | None = None, day=None) -> dict:
    """Bring the file level with the store: the whole history if the file
    is new, otherwise every day the store has past the file's last row and
    any day of its last week that differs - so a day added or corrected
    while the file was open in Excel is caught up by a later poll - and
    `day` itself, however old, rewritten if the file already had it.

    Returns {"path", "written", "appended", "rewritten", "locked", "error"}.
    """
    path = path_for(key, directory)
    result = {"path": path, "written": False, "appended": 0, "rewritten": False,
              "locked": False, "error": None}
    try:
        if not path.exists():
            history = store.curve_history(key)
            if not history.empty:
                write(key, history, directory)
                result.update(written=True, rewritten=True)
            return result
        last = _last_date(path)
        start = (pd.Timestamp(last) - pd.Timedelta(days=RECHECK_DAYS)) if last else None
        days = _stale_days(path, store.curve_history(key, start=start))
        if day is not None and start is not None and pd.Timestamp(day) < start:
            days = pd.concat([store.curve_on(key, day), days])
        if days.empty:
            return result
        result.update(upsert(key, days, directory))
    except PermissionError:
        result["locked"] = True
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result
