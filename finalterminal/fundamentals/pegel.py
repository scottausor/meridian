"""River water levels from the WSV's PEGELONLINE - the Rhine at Kaub first.

PEGELONLINE is the federal waterways administration's gauge service; the
ELWIS gauge pages (elwis.de, "Pegeleinzeln:KAUB") show the same numbers,
fetched from it. Its REST API is public and needs no key:

    https://www.pegelonline.wsv.de/webservices/rest-api/v2/stations/KAUB/W/measurements.json?start=P31D

but it only reaches back **31 days** - so the history comes from an
export (the portal's download: `timestamp, value` every 15 minutes, 2000
onwards) and the API tops it up. `W` is the water level in cm above the
gauge zero, `Q` the discharge in m³/s. Readings are unvalidated raw data.

Everything is kept as **daily** figures on the Berlin calendar (the
gauge's own): the mean - the day's level as the market quotes it - the
low, the high, the first and the last reading, and how many readings
there were. The day still in progress is marked `P` (partial) and
replaced as the day fills in.

A copy of the daily history is written to `historical data/pegel/<GAUGE>.csv`
after every import and sync: a few hundred KB that git carries to another
computer, where `fund import` rebuilds the store from it.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ..core.config import LEGACY_CURVE_DIR
from ..core.fundamentals import FUNDAMENTALS

DATASET = "wsv_level"
API_BASE = "https://www.pegelonline.wsv.de/webservices/rest-api/v2"
WINDOW = "P31D"                        # as far back as the API goes
LOCAL_TZ = "Europe/Berlin"
SOURCE_API = "pegelonline_api"
SOURCE_EXPORT = "pegelonline_export"
SOURCE_MIRROR = "commodex_mirror"
MIRROR_DIR = LEGACY_CURVE_DIR / "pegel"
DAILY_COLUMNS = ["level_open", "level_max", "level_min", "level_close", "level_mean",
                 "readings"]

# PEGELONLINE's characteristic values, in English. `chart` marks the ones
# drawn as lines; TuGLW (fairway depth at GlW) is used for the depth estimate.
MARKS = {
    "NNW": ("record low", True),
    "GlW": ("equivalent low water (GlW)", True),
    "MNW": ("mean low water", False),
    "MW": ("mean water", True),
    "MHW": ("mean high water", False),
    "M_I": ("high-water mark I", True),
    "M_II": ("high-water mark II - navigation stops", True),
    "HSW": ("highest navigable water", False),
    "HHW": ("record high", False),
    "TuGLW": ("fairway depth at GlW", False),
}


def gauges() -> list:
    return [f for f in FUNDAMENTALS if f.dataset == DATASET]


# --- readings -> days ------------------------------------------------------------------
def _local(stamps: pd.Series) -> pd.Series:
    """Naive Berlin time. The API gives offsets (+02:00 in summer, +01:00
    in winter); the export gives local wall-clock time already.

    The 31-day window straddles the DST change twice a year, so it then
    carries both offsets at once. pandas *raises* on mixed offsets rather
    than coercing them to NaT, which is why the failure has to be caught
    rather than detected by looking for NaT - going through UTC is the
    documented way to read them.
    """
    try:
        parsed = pd.to_datetime(stamps, errors="coerce", utc=False)
        unreadable = bool((parsed.isna() & stamps.notna()).any())
    except ValueError:                  # mixed offsets across a DST change
        parsed, unreadable = None, True
    if unreadable:
        parsed = pd.to_datetime(stamps, errors="coerce", utc=True)
    if getattr(parsed.dt, "tz", None) is not None:
        return parsed.dt.tz_convert(LOCAL_TZ).dt.tz_localize(None)
    return parsed


def daily_levels(readings: pd.DataFrame) -> pd.DataFrame:
    """15-minute (timestamp, value) readings -> one row per local day."""
    if readings is None or readings.empty:
        return pd.DataFrame(columns=["date", "status", "updated_at", *DAILY_COLUMNS])
    frame = readings.copy()
    frame["timestamp"] = _local(frame["timestamp"])
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    frame = frame.dropna().sort_values("timestamp")
    frame = frame.drop_duplicates("timestamp", keep="last")
    frame["date"] = frame["timestamp"].dt.normalize()
    grouped = frame.groupby("date")
    days = pd.DataFrame({
        "level_open": grouped["value"].first(),
        "level_max": grouped["value"].max(),
        "level_min": grouped["value"].min(),
        "level_close": grouped["value"].last(),
        "level_mean": grouped["value"].mean().round(2),
        "readings": grouped["value"].size(),
        "updated_at": grouped["timestamp"].max(),
    }).reset_index()
    days["status"] = ""
    if not days.empty:
        last = days.index[-1]
        # The newest day is still filling in unless its last reading is the
        # day's last quarter-hour.
        if days.at[last, "updated_at"].time() < datetime.strptime("23:45", "%H:%M").time():
            days.at[last, "status"] = "P"
    return days[["date", "status", "updated_at", *DAILY_COLUMNS]]


def daily_mean(readings: pd.DataFrame, column: str) -> pd.DataFrame:
    """Any other series (discharge) as a daily mean."""
    if readings is None or readings.empty:
        return pd.DataFrame(columns=["date", column])
    frame = readings.copy()
    frame["timestamp"] = _local(frame["timestamp"])
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    frame = frame.dropna()
    frame["date"] = frame["timestamp"].dt.normalize()
    return (frame.groupby("date")["value"].mean().round(2)
            .rename(column).reset_index())


# --- files ------------------------------------------------------------------------------
def _find(columns, *names):
    lowered = {str(c).strip().lower(): c for c in columns}
    return next((lowered[n] for n in names if n in lowered), None)


def gauge_from_name(*names: str) -> str | None:
    """The registered gauge a file or sheet name mentions (`pegelonline-kaub-W-...`)."""
    text = " ".join(n.lower() for n in names if n)
    found = [g.region for g in gauges() if g.region.lower() in text]
    return found[0] if len(found) == 1 else None


def read_file(path: Path | str) -> tuple[pd.DataFrame, str | None, bool]:
    """A PEGELONLINE export (15-minute readings) or COMMODEX's own daily copy.

    Returns (frame, gauge named in the file or sheet name, is_daily): a
    daily copy comes back as days already, an export as readings.
    """
    path = Path(path)
    if path.suffix.lower() in (".csv", ".txt"):
        raw = pd.read_csv(path, sep=None, engine="python")
        sheets = []
    else:
        book = pd.ExcelFile(path)
        sheets = book.sheet_names
        raw = book.parse(sheets[0])
    gauge = gauge_from_name(path.stem, *sheets)
    if "level_mean" in raw.columns and "date" in raw.columns:
        raw["date"] = pd.to_datetime(raw["date"])
        if "updated_at" in raw.columns:
            raw["updated_at"] = pd.to_datetime(raw["updated_at"], errors="coerce")
        raw["status"] = raw.get("status", "").fillna("") if "status" in raw else ""
        return raw, gauge, True
    stamp = _find(raw.columns, "timestamp", "zeitpunkt", "datum", "date", "time")
    value = _find(raw.columns, "value", "wert", "wasserstand", "w")
    if stamp is None or value is None:
        raise ValueError(f"{path.name}: expected PEGELONLINE's timestamp / value columns, "
                         f"found {list(raw.columns)[:6]}")
    readings = raw[[stamp, value]].rename(columns={stamp: "timestamp", value: "value"})
    return readings, gauge, False


def write_mirror(store, region: str, directory: Path | None = None) -> Path | None:
    """The daily history as CSV beside the curve archive - what git carries.

    Only rewritten when something changed, so an idle day leaves the file
    (and `git status`) alone.
    """
    frame = store.frame(DATASET, region)
    if frame.empty:
        return None
    columns = ["date", "status", *[c for c in (*DAILY_COLUMNS, "discharge_mean")
                                   if c in frame.columns]]
    out = frame[columns].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out["status"] = out["status"].fillna("")
    if "readings" in out.columns:
        out["readings"] = out["readings"].astype("Int64")
    directory = Path(directory or MIRROR_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{region}.csv"
    text = out.to_csv(index=False, float_format="%.2f", lineterminator="\n")
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return path
    path.write_text(text, encoding="utf-8")
    return path


# --- the API -----------------------------------------------------------------------------
class PegelClient:
    """PEGELONLINE's REST API: public, no key. Retried on timeouts."""

    RETRIES = 3

    def __init__(self, session=None, timeout: float = 60.0, pause: float = 0.3):
        if session is None:
            import requests
            session = requests.Session()
        self.session = session
        self.timeout = timeout
        self.pause = pause

    def _get(self, path: str, params: dict | None = None):
        for attempt in range(self.RETRIES):
            try:
                response = self.session.get(
                    f"{API_BASE}/{path}", params=params or {}, timeout=self.timeout,
                    headers={"User-Agent": "COMMODEX (personal research terminal)"})
                status = getattr(response, "status_code", 200)
                if status >= 500 or status == 429:
                    raise ConnectionError(f"HTTP {status}")
                response.raise_for_status()
                return response.json()
            except Exception as exc:
                transient = type(exc).__name__ in ("ReadTimeout", "ConnectTimeout", "Timeout",
                                                   "ConnectionError", "ChunkedEncodingError")
                if not transient or attempt == self.RETRIES - 1:
                    raise
                time.sleep(2.0 * (attempt + 1) if self.pause else 0)

    def measurements(self, gauge: str, series: str = "W", start: str = WINDOW) -> pd.DataFrame:
        rows = self._get(f"stations/{gauge}/{series}/measurements.json", {"start": start})
        return pd.DataFrame(rows or [], columns=["timestamp", "value"])

    def station(self, gauge: str) -> dict:
        return self._get(f"stations/{gauge}.json", {
            "includeTimeseries": "true", "includeCurrentMeasurement": "true",
            "includeCharacteristicValues": "true"})


def reference_marks(station: dict) -> list[dict]:
    """The water level's characteristic values as reference marks."""
    series = next((t for t in station.get("timeseries", []) if t.get("shortname") == "W"), {})
    marks = []
    for value in series.get("characteristicValues", []) or []:
        code = value.get("shortname")
        if code not in MARKS or value.get("value") is None:
            continue
        note = None
        if value.get("occurrences"):
            note = "on " + ", ".join(value["occurrences"])
        elif value.get("timespanStart"):
            note = f"{value['timespanStart'][:4]}-{value.get('timespanEnd', '')[:4]}"
        marks.append({"code": code, "name": MARKS[code][0], "value": float(value["value"]),
                      "unit": value.get("unit", "cm"), "note": note})
    return marks


def chart_marks(references: dict) -> list[tuple[str, float, str]]:
    """(label, value, code) for the lines drawn on HIST and SEAS."""
    out = []
    for code, (name, drawn) in MARKS.items():
        mark = references.get(code)
        if drawn and mark and mark.get("value") is not None:
            label = {"NNW": f"record low {mark['value']:g}",
                     "GlW": f"GlW {mark['value']:g}",
                     "MW": f"mean {mark['value']:g}",
                     "M_I": f"HW mark I {mark['value']:g}",
                     "M_II": f"HW mark II {mark['value']:g}"}.get(code, name)
            out.append((label, float(mark["value"]), code))
    return out


def fairway_depth(level: float, references: dict) -> float | None:
    """Rough navigable depth, cm: the depth guaranteed at GlW (TuGLW) moved
    by how far the level sits above or below GlW. An estimate - the real
    depth varies along the stretch - but it is the number a barge loads to."""
    glw, depth = references.get("GlW"), references.get("TuGLW")
    if not glw or not depth or level is None or not np.isfinite(level):
        return None
    return float(depth["value"] + (level - glw["value"]))
