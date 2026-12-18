"""Import, sync and summarise fundamental series.

The storage sync is incremental: a region with nothing stored is pulled
back to 2011, otherwise the last REVISION_DAYS are re-asked, because
AGSI+ revises recent days (E estimated becoming C confirmed, late
reports filling in) for a week or two after first publication. GIE
publishes each gas day the following evening (around 18:00 and 19:30
CET), so asking every few hours is plenty.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from ..analytics.seasonality import overlay_summary, year_overlay
from ..core.fundamentals import FUNDAMENTALS, Fundamental
from . import gie, pegel
from .store import FundamentalsStore, utc_now

SYNC_HOURS = 3
REVISION_DAYS = 60
STATUS_TEXT = {"C": "confirmed", "E": "estimated", "N": "no data",
               "P": "day in progress", "": "complete day"}
# A gauge moves by the hour and the feed is cheap. Just under an hour, so
# the window's hourly check never lands a second early and skips a turn.
LEVEL_SYNC_HOURS = 0.9


def storage_series() -> list[Fundamental]:
    return [f for f in FUNDAMENTALS if f.dataset == gie.DATASET]


# --- workbook import ----------------------------------------------------------------
class RegionMismatchError(ValueError):
    """The workbook's numbers are not the region it is being loaded as."""


def check_region(store: FundamentalsStore, region: str, frame: pd.DataFrame,
                 tolerance: float = 0.02) -> None:
    """Refuse a workbook whose stock disagrees with the stored region.

    Compared on the days both have: a Germany export (~250 TWh) loaded as
    EU (~800 TWh) is off by a factor, while a revised day moves a few
    hundredths of a percent. With nothing stored there is nothing to
    check against.
    """
    stored = store.series(gie.DATASET, region, "gas_in_storage")
    if stored.empty or "gas_in_storage" not in frame.columns:
        return
    mine = pd.Series(stored["last"].to_numpy(), index=pd.to_datetime(stored["date"]))
    theirs = pd.Series(frame["gas_in_storage"].to_numpy(), index=pd.to_datetime(frame["date"]))
    both = pd.concat([mine, theirs], axis=1, join="inner").dropna()
    both = both[both.iloc[:, 0].abs() > 0]
    if both.empty:
        return
    gap = float(((both.iloc[:, 1] - both.iloc[:, 0]).abs() / both.iloc[:, 0].abs()).median())
    if gap > tolerance:
        raise RegionMismatchError(
            f"this workbook does not look like {region}: its gas in storage differs "
            f"from the stored {region} series by {gap:.0%} on the {len(both)} days "
            f"both cover - pass the right --region")


@dataclass
class ImportResult:
    region: str
    rows: int
    written: int
    first: date | None
    last: date | None

    def summary(self) -> str:
        if not self.rows:
            return f"{self.region}: nothing in the workbook"
        if self.first is None:                # a trade workbook: values, not days
            return (f"{self.region}: {self.rows:,} trade values"
                    + (f", data to {self.last:%b %Y}" if self.last else ""))
        return (f"{self.region}: {self.rows:,} days {self.first:%Y-%m-%d} .. "
                f"{self.last:%Y-%m-%d}, {self.written:,} values written")


def import_workbook(store: FundamentalsStore, path: Path | str, region: str = "EU",
                    check: bool = True) -> ImportResult:
    frame = gie.read_workbook(path)
    region = region.upper()
    if check:
        check_region(store, region, frame)
    written = store.upsert(gie.DATASET, region, frame, gie.SOURCE_WORKBOOK,
                           protect=(gie.SOURCE_API,))
    first = frame["date"].min().date() if not frame.empty else None
    last = frame["date"].max().date() if not frame.empty else None
    return ImportResult(region, len(frame), written, first, last)


# --- API sync -------------------------------------------------------------------------
@dataclass
class SyncResult:
    rows: dict[str, int] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    no_key: bool = False
    label: str = "storage"

    @property
    def ok(self) -> bool:
        return not self.no_key and not self.failures

    def summary(self) -> str:
        if self.no_key:
            return f"{self.label}: no AGSI API key (python -m finalterminal fund key)"
        parts = []
        if self.rows:
            unit = ("region" if self.label == "storage" else "gauge") + ("" if len(self.rows) == 1 else "s")
            parts.append(f"{self.label}: {len(self.rows)} {unit}, "
                         f"{sum(self.rows.values()):,} values")
        if self.skipped and not self.rows:
            parts.append(f"{self.label}: up to date")
        if self.failures:
            first = next(iter(self.failures.items()))
            parts.append(f"{self.label}: {len(self.failures)} failed ({first[0]}: {first[1]})")
        return "   ".join(parts) or f"{self.label}: nothing to do"


@dataclass
class CombinedSync:
    """Every dataset's sync, as one result for the window's status line."""

    parts: list[SyncResult] = field(default_factory=list)

    @property
    def rows(self) -> dict[str, int]:
        return {k: v for part in self.parts for k, v in part.rows.items()}

    @property
    def failures(self) -> dict[str, str]:
        return {k: v for part in self.parts for k, v in part.failures.items()}

    @property
    def ok(self) -> bool:
        # A missing AGSI key is a note, not a failure: the gauges need none.
        return not self.failures

    def summary(self) -> str:
        return "   ||   ".join(part.summary() for part in self.parts)


def _due(status: dict, now: datetime, hours: float) -> bool:
    """Asked more than `hours` ago - less five minutes, so an hourly timer
    that fires a moment early does not skip a whole turn."""
    last = status.get("last_attempt")
    return last is None or (now - pd.Timestamp(last).to_pydatetime()
                            >= timedelta(hours=hours) - timedelta(minutes=5))


def sync_storage(store: FundamentalsStore, client=None, regions=None, full: bool = False,
                 force: bool = False, today: date | None = None,
                 api_key: str | None = None, hours: float = SYNC_HOURS) -> SyncResult:
    """Pull what is due from the AGSI+ API into the store.

    `regions` defaults to every registered storage region. A region is
    due when it was last asked more than `hours` ago (or `force`). Its
    first successful API sync - or `full` - pulls everything from 2011,
    even if a workbook already filled the recent years.
    """
    result = SyncResult()
    if client is None:
        key = api_key or gie.load_api_key()
        if not key:
            result.no_key = True
            return result
        client = gie.AgsiClient(key)
    today = today or date.today()
    now = utc_now()
    wanted = [r.upper() for r in regions] if regions else [f.region for f in storage_series()]
    status = store.sync_status(gie.DATASET)
    for region in wanted:
        if not (force or full) and not _due(status.get(region, {}), now, hours):
            result.skipped.append(region)
            continue
        last = store.last_date(gie.DATASET, region)
        never = status.get(region, {}).get("last_success") is None
        start = (gie.FIRST_DAY if full or never or last is None
                 else last - timedelta(days=REVISION_DAYS))
        attempted = utc_now()
        try:
            frame = client.storage(region, start, today)
            written = store.upsert(gie.DATASET, region, frame, gie.SOURCE_API)
        except Exception as exc:
            message = gie.redact(f"{type(exc).__name__}: {exc}",
                                 getattr(client, "api_key", None))[:300]
            store.record_sync(gie.DATASET, region, attempted, ok=False, error=message)
            result.failures[region] = message
            if isinstance(exc, gie.AgsiKeyError):
                break                         # a refused key fails every region alike
            continue
        store.record_sync(gie.DATASET, region, attempted, ok=True, rows=written)
        result.rows[region] = written
    return result


# --- river gauges (PEGELONLINE) ----------------------------------------------------------
class GaugeMismatchError(ValueError):
    """The file names one gauge and is being loaded as another."""


def import_levels(store: FundamentalsStore, path: Path | str, region: str | None = None,
                  write_mirror: bool = True) -> ImportResult:
    """A PEGELONLINE export (or COMMODEX's own daily copy) into the store.

    The gauge comes from the file or sheet name (`pegelonline-kaub-W-...`)
    unless given; a file that names a different gauge is refused. Days the
    live feed already delivered are left alone.
    """
    frame, named, is_daily = pegel.read_file(path)
    region = (region or named or "").upper()
    if not region:
        raise GaugeMismatchError(
            f"{Path(path).name}: which gauge is it? Pass --region "
            f"({', '.join(g.region for g in pegel.gauges())})")
    if named and named != region:
        raise GaugeMismatchError(f"{Path(path).name} is {named}, not {region}")
    if region not in {g.region for g in pegel.gauges()}:
        raise GaugeMismatchError(f"{region} is not a registered gauge")
    days = frame if is_daily else pegel.daily_levels(frame)
    source = pegel.SOURCE_MIRROR if is_daily else pegel.SOURCE_EXPORT
    written = store.upsert(pegel.DATASET, region, days, source, protect=(pegel.SOURCE_API,))
    if write_mirror:
        pegel.write_mirror(store, region)
    first = pd.Timestamp(days["date"].min()).date() if not days.empty else None
    last = pd.Timestamp(days["date"].max()).date() if not days.empty else None
    return ImportResult(region, len(days), written, first, last)


def sync_levels(store: FundamentalsStore, client=None, regions=None, force: bool = False,
                hours: float = LEVEL_SYNC_HOURS, write_mirror: bool = True) -> SyncResult:
    """The last 31 days of every gauge from PEGELONLINE (no key needed).

    The window's first day is cut off mid-day by the API, so it is only
    stored when nothing else has that day. The gauge's reference marks
    (GlW, mean water, records ...) are refreshed on the way.
    """
    result = SyncResult(label="Rhine")
    client = client or pegel.PegelClient()
    now = utc_now()
    wanted = [r.upper() for r in regions] if regions else [g.region for g in pegel.gauges()]
    status = store.sync_status(pegel.DATASET)
    for region in wanted:
        if not force and not _due(status.get(region, {}), now, hours):
            result.skipped.append(region)
            continue
        attempted = utc_now()
        try:
            days = pegel.daily_levels(client.measurements(region, "W"))
            try:
                flow = pegel.daily_mean(client.measurements(region, "Q"), "discharge_mean")
            except Exception:
                flow = pd.DataFrame(columns=["date", "discharge_mean"])
            if not flow.empty:
                days = days.merge(flow, on="date", how="left")
            if not days.empty:
                first = pd.Timestamp(days["date"].min()).date()
                have = store.conn.execute(
                    "SELECT 1 FROM observations WHERE dataset = ? AND region = ? AND date = ? "
                    "AND field = 'level_mean'", [pegel.DATASET, region, first]).fetchone()
                if have:
                    days = days[pd.to_datetime(days["date"]).dt.date != first]
            written = store.upsert(pegel.DATASET, region, days, pegel.SOURCE_API)
            try:
                store.set_references(pegel.DATASET, region,
                                     pegel.reference_marks(client.station(region)))
            except Exception:
                pass                              # the marks are a nicety; the levels matter
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"[:300]
            store.record_sync(pegel.DATASET, region, attempted, ok=False, error=message)
            result.failures[region] = message
            continue
        store.record_sync(pegel.DATASET, region, attempted, ok=True, rows=written)
        result.rows[region] = written
        if write_mirror:
            pegel.write_mirror(store, region)
    return result


def sync_all(store: FundamentalsStore, force: bool = False,
             reimport: bool = False) -> CombinedSync:
    """What the desktop app runs every hour: storage (with a key), the gauges,
    and any supply-demand workbook that changed since it was last read -
    all of them again with `reimport`. A forced sync does not re-read
    unchanged workbooks: that takes minutes and changes nothing."""
    from . import trade
    return CombinedSync([sync_storage(store, force=force), sync_levels(store, force=force),
                         trade.scan(store, force=reimport)])


def import_file(store: FundamentalsStore, path: Path | str, region: str | None = None,
                check: bool = True, write_mirror: bool = True) -> ImportResult:
    """`fund import`: an AGSI+ storage export, a PEGELONLINE gauge file, or a
    McCloskey trade workbook (named for its dataset: coal_trade_data_*.xlsx ...)."""
    from . import trade
    name = Path(path).name.lower()
    for code, spec in trade.TRADE_DATASETS.items():
        if Path(name).match(spec.pattern.lower()):
            done = trade.import_workbook(store, path, code)
            last = done["last_month"]
            return ImportResult(spec.name, done["rows"], done["rows"], None, last)
    try:
        pegel_file = pegel.read_file(path)
    except Exception:
        pegel_file = None
    if pegel_file is not None and (pegel_file[1] or (region or "").upper()
                                   in {g.region for g in pegel.gauges()}):
        return import_levels(store, path, region, write_mirror=write_mirror)
    return import_workbook(store, path, region or "EU", check=check)


def level_snapshot(store: FundamentalsStore, fund: Fundamental,
                   envelope_years: int = 5) -> dict | None:
    """One row of the gauge table: the latest reading, the day, the year, the marks."""
    frame = store.frame(fund.dataset, fund.region)
    if frame.empty or "level_mean" not in frame.columns:
        return None
    frame["date"] = pd.to_datetime(frame["date"])
    mean = pd.Series(frame["level_mean"].to_numpy(), index=frame["date"]).dropna()
    if mean.empty:
        return None
    latest = mean.index.max()
    day, close, updated_at, status = store.latest_reading(fund.dataset, fund.region,
                                                          "level_close")
    overlay = year_overlay(mean, envelope_years=envelope_years, compare=1)
    seasonal = overlay_summary(overlay)
    references = store.references(fund.dataset, fund.region)
    glw = references.get("GlW", {}).get("value")
    record = references.get("NNW", {}).get("value")
    envelope = overlay.attrs.get("envelope_years", [])
    current = float(mean.iloc[-1])
    return {
        "key": fund.key,
        "region": fund.region_name,
        "date": latest.date(),
        "reading_at": pd.Timestamp(updated_at) if updated_at is not None else pd.NaT,
        "latest": float(close) if close is not None else np.nan,
        "mean": current,
        "chg_1d": current - _value_on(mean, latest - pd.Timedelta(days=1)),
        "chg_7d": current - _value_on(mean, latest - pd.Timedelta(days=7)),
        "y1": seasonal.get("y1"),
        "vs_y1": current - seasonal["y1"] if seasonal.get("y1") is not None else np.nan,
        "avg5": seasonal.get("env_avg"),
        "vs_avg5": (current - seasonal["env_avg"]
                    if seasonal.get("env_avg") is not None else np.nan),
        "min5": seasonal.get("env_min"),
        "max5": seasonal.get("env_max"),
        "position": seasonal.get("range_position"),
        "envelope": (f"{envelope[0]}-{envelope[-1]}" if len(envelope) > 1 else
                     str(envelope[0]) if envelope else ""),
        "glw": glw,
        "vs_glw": (float(close) - glw) if glw is not None and close is not None else np.nan,
        "depth": pegel.fairway_depth(float(close) if close is not None else np.nan,
                                     references),
        "record_low": record,
        "below_record": bool(record is not None and close is not None and close < record),
        "status": status or "",
    }


def levels_overview(store: FundamentalsStore, envelope_years: int = 5) -> pd.DataFrame:
    rows = [row for fund in pegel.gauges()
            if (row := level_snapshot(store, fund, envelope_years)) is not None]
    return pd.DataFrame(rows)


# --- the overview (FUND) ------------------------------------------------------------------
def _value_on(series: pd.Series, day: pd.Timestamp):
    """The value on `day`, or the last one before it."""
    upto = series[series.index <= day]
    return float(upto.iloc[-1]) if not upto.empty else np.nan


def region_snapshot(store: FundamentalsStore, fund: Fundamental,
                    envelope_years: int = 5) -> dict | None:
    """One row of the storage overview: today, the week, last year, the range."""
    frame = store.frame(fund.dataset, fund.region)
    if frame.empty or "full" not in frame.columns or frame["full"].notna().sum() == 0:
        return None
    frame["date"] = pd.to_datetime(frame["date"])
    full = pd.Series(frame["full"].to_numpy(), index=frame["date"]).dropna()
    latest = full.index.max()
    overlay = year_overlay(full, envelope_years=envelope_years, compare=1)
    seasonal = overlay_summary(overlay)
    last_row = frame[frame["date"] == latest].iloc[-1]

    def column(name):
        return pd.Series(frame[name].to_numpy(), index=frame["date"]).dropna() \
            if name in frame.columns else pd.Series(dtype=float)

    net = column("net_injection")
    net_7d = net[net.index > latest - pd.Timedelta(days=7)]
    current = float(full.iloc[-1])
    envelope = overlay.attrs.get("envelope_years", [])
    return {
        "key": fund.key,
        "region": fund.region_name,
        "date": latest.date(),
        "status": str(last_row.get("status") or ""),
        "full": current,
        "chg_1d": current - _value_on(full, latest - pd.Timedelta(days=1)),
        "chg_7d": current - _value_on(full, latest - pd.Timedelta(days=7)),
        "y1": seasonal.get("y1"),
        "vs_y1": current - seasonal["y1"] if seasonal.get("y1") is not None else np.nan,
        "avg5": seasonal.get("env_avg"),
        "vs_avg5": (current - seasonal["env_avg"]
                    if seasonal.get("env_avg") is not None else np.nan),
        "min5": seasonal.get("env_min"),
        "max5": seasonal.get("env_max"),
        "position": seasonal.get("range_position"),
        "envelope": (f"{envelope[0]}-{envelope[-1]}" if len(envelope) > 1 else
                     str(envelope[0]) if envelope else ""),
        "twh": _value_on(column("gas_in_storage"), latest),
        "capacity": _value_on(column("working_gas_volume"), latest),
        "net": float(net.iloc[-1]) if not net.empty and net.index[-1] == latest else np.nan,
        "net_7d": float(net_7d.mean()) if not net_7d.empty else np.nan,
    }


# A region whose last reported day is this far behind the newest one has
# stopped reporting: the UK left AGSI+ after 2020, Ireland's only site
# closed in 2016. Their history still draws on HIST and SEAS.
STALE_DAYS = 30


def storage_overview(store: FundamentalsStore, envelope_years: int = 5) -> pd.DataFrame:
    """Every region reporting: EU first, then by working gas capacity.

    `attrs["not_reporting"]` lists the ones that stopped, as
    (key, name, last gas day), for a footnote.
    """
    rows = [row for fund in storage_series()
            if (row := region_snapshot(store, fund, envelope_years)) is not None]
    if not rows:
        return pd.DataFrame()
    frame = pd.DataFrame(rows)
    newest = max(frame["date"])
    stale = frame["date"].map(lambda d: (newest - d).days > STALE_DAYS)
    gone = [(r.key, r.region, r.date) for r in frame[stale].itertuples()]
    frame = frame[~stale].copy()
    frame["_eu"] = frame["key"] != "EUSTOR"
    frame = frame.sort_values(["_eu", "capacity"], ascending=[True, False],
                              na_position="last")
    frame = frame.drop(columns="_eu").reset_index(drop=True)
    frame.attrs["not_reporting"] = sorted(gone, key=lambda g: g[2], reverse=True)
    return frame


def not_reporting_note(frame: pd.DataFrame) -> str:
    gone = frame.attrs.get("not_reporting", []) if frame is not None else []
    if not gone:
        return ""
    return "Not reporting: " + ", ".join(
        f"{key} ({name}, last {day:%b %Y})" for key, name, day in gone)
