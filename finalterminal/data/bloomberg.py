"""One-off Bloomberg backfill: each market's curve history, as long as it goes.

Scott had temporary Bloomberg Terminal access from 2026-10-16. eSignal
stays the pipeline that keeps the curves going day by day; Bloomberg
only fills the past, once. COMMODEX never needs `blpapi` to run - it is
imported here, inside the functions that talk to the Terminal.

**The history is Bloomberg's generic series.** Spot is `<root>1`, Month+1
`<root>2`, and so on: position by position, the workbooks' own
convention (Scott, 2026-10-16: "the history will always be XO1, XO2,
XO3"). Checked against every captured board day, 1-15 October 2026: a
generic's settlement on day S is exactly COMMODEX's open of the next
trading day for coal (monthly, quarterly, yearly), Brent, ICE WTI, Henry
Hub, TTF, JKM, aluminium, cocoa and the grains (WTI was then ICE's EN;
NYMEX's CL, used since, settles the same but for the day before NYMEX's
expiry). Three caveats:

  * Bloomberg's gold, silver, platinum and palladium generics follow
    the active-month cycle - GC2 was Dec'26 on 2026-10-16 while the
    eSignal board's Month+1 was Nov'26 - so in those files a position
    names a different contract before and after the eSignal days.
  * LME copper (LP) and SGX iron ore (SCO) are on a slightly different
    basis from eSignal's (0.1-0.3%): there is a small step where the
    eSignal days begin.
  * On the day after a contract's last trade a generic still carries
    that contract's final settlement as Spot, where the board has
    already moved on. Kept, as Scott asked.

**Dating.** A settlement on day S is filed under the market's next
trading day - the next date in Bloomberg's own series for that market -
because every COMMODEX price is the day's open (the previous
settlement). The last settlement Bloomberg has is left for the eSignal
capture of the following day.

**Bloomberg's limits.** A Terminal may download only so much per day
and per month. Every series fetched is kept in `data/bloomberg/raw.duckdb`
and never asked for again; at the first sign of a limit the pull stops
with what it has, and can be resumed later.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import pandas as pd

from ..core.config import DATA_DIR

RAW_PATH = DATA_DIR / "bloomberg" / "raw.duckdb"
HOST, PORT = "localhost", 8194
FIELD = "PX_SETTLE"
START = "19500101"
BATCH = 10
SOURCE = "bloomberg"


@dataclass(frozen=True)
class Spec:
    root: str            # Bloomberg root: XO1 Comdty is generic 1 of "XO"
    positions: int       # how deep the curve goes: the eSignal board's depth
    # The start date asked for. Bloomberg's answer depends on it, and not
    # monotonically: CL1 asked from 1950 begins in 2000, from 1970 or 1980
    # in 1985, from 1983 in 1988 (checked 2026-10-16). Every other root
    # returned its earliest data from 1950 - checked from 1960, 1970,
    # 1980, 1990 and 2000 as well.
    start: str = START

    def securities(self) -> list[str]:
        return [f"{self.root}{n} Comdty" for n in range(1, self.positions + 1)]


# COMMODEX key -> Bloomberg generics, deepest first-to-last as the board
# lists them (the board's depth, or Bloomberg's deepest generic if less).
SPECS: dict[str, Spec] = {
    # globalCOAL Richards Bay: Bloomberg keeps generics only for the
    # quarterly, two deep (QRB1 the current quarter, QRB2 the next); the
    # monthly and yearly boards have none, so no history from Bloomberg.
    "GCRBQ": Spec("QRB", 2),
    "API2": Spec("XA", 63), "API2Q": Spec("XE", 21), "API2Y": Spec("TM", 5),
    "API4": Spec("XO", 63), "API4Q": Spec("XS", 21), "API4Y": Spec("BV", 5),
    "NEWC": Spec("XW", 63), "NEWCQ": Spec("FK", 21), "NEWCY": Spec("YJ", 4),
    # WTI is NYMEX (CL, from 1985), not ICE's EN (2006): Scott, 2026-10-16.
    "BRN": Spec("CO", 148), "WTI": Spec("CL", 124, start="19700101"), "HH": Spec("NG", 146),
    "TTF": Spec("TZT", 123), "JKM": Spec("JKL", 61),
    "TIO": Spec("SCO", 39), "CU": Spec("LP", 63), "ALI": Spec("ALE", 60),
    "GC": Spec("GC", 34), "SI": Spec("SI", 32), "PL": Spec("PL", 14), "PA": Spec("PA", 14),
    "CC": Spec("CC", 10), "ICF": Spec("AX", 6),
    "ZC": Spec("C ", 13), "ZW": Spec("W ", 14), "ZS": Spec("S ", 17),
    "ZM": Spec("SM", 20), "ZL": Spec("BO", 20),
}
# The order a pull works through them: Scott's coal first.
ORDER = ["API4", "API2", "NEWC", "API4Q", "API2Q", "NEWCQ", "API4Y", "API2Y", "NEWCY",
         "BRN", "WTI", "HH", "TTF", "JKM", "TIO", "CU", "ALI", "GC", "SI", "PL", "PA",
         "CC", "ICF", "ZC", "ZW", "ZS", "ZM", "ZL", "GCRBQ"]


class BloombergLimit(RuntimeError):
    """Bloomberg said the Terminal's download allowance is used up."""


class BloombergUnavailable(RuntimeError):
    """No Terminal to talk to (not running, not logged in, no blpapi)."""


# --- the local copy of everything fetched -------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS settles (
    security VARCHAR NOT NULL, date DATE NOT NULL, value DOUBLE,
    PRIMARY KEY (security, date));
CREATE TABLE IF NOT EXISTS fetched (
    security VARCHAR PRIMARY KEY, key VARCHAR, rows INTEGER, first DATE, last DATE,
    through DATE, fetched_at TIMESTAMP, error VARCHAR);
"""


def open_raw(path: Path | None = None) -> duckdb.DuckDBPyConnection:
    path = Path(path or RAW_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(path))
    conn.execute(_SCHEMA)
    return conn


def fetched(raw) -> pd.DataFrame:
    return raw.execute("SELECT * FROM fetched ORDER BY key, security").df()


def series(raw, securities: list[str]) -> pd.DataFrame:
    """[security, date, value] for the given securities."""
    if not securities:
        return pd.DataFrame(columns=["security", "date", "value"])
    marks = ", ".join("?" for _ in securities)
    return raw.execute(f"SELECT security, date, value FROM settles WHERE security IN ({marks}) "
                       "ORDER BY security, date", securities).df()


# --- talking to the Terminal ----------------------------------------------------------
def _session():
    try:
        import blpapi
    except ImportError as exc:
        raise BloombergUnavailable(
            "blpapi is not installed: pip install --index-url="
            "https://blpapi.bloomberg.com/repository/releases/python/simple/ blpapi") from exc
    options = blpapi.SessionOptions()
    options.setServerHost(HOST)
    options.setServerPort(PORT)
    session = blpapi.Session(options)
    if not session.start():
        raise BloombergUnavailable("no Bloomberg Terminal answering on localhost:8194")
    if not session.openService("//blp/refdata"):
        session.stop()
        raise BloombergUnavailable("the Terminal refused //blp/refdata (logged in?)")
    return blpapi, session


def _is_limit(category: str, message: str) -> bool:
    text = f"{category} {message}".lower()
    return "limit" in text or "capacity" in text


def _error_text(element) -> tuple[str, str]:
    category = element.getElementAsString("category") if element.hasElement("category") else ""
    message = element.getElementAsString("message") if element.hasElement("message") else ""
    return category, message


def _request(blpapi, session, securities: list[str], end: str, start: str = START) -> dict:
    """One HistoricalDataRequest: {security: (frame | None, error | None)}."""
    request = session.getService("//blp/refdata").createRequest("HistoricalDataRequest")
    for security in securities:
        request.append("securities", security)
    request.append("fields", FIELD)
    request.set("startDate", start)
    request.set("endDate", end)
    request.set("periodicitySelection", "DAILY")
    request.set("nonTradingDayFillOption", "ACTIVE_DAYS_ONLY")
    session.sendRequest(request)

    out: dict = {}
    idle = 0
    while True:
        event = session.nextEvent(60000)
        if event.eventType() == blpapi.Event.TIMEOUT:
            idle += 1
            if idle >= 10:
                raise TimeoutError("Bloomberg sent nothing for 10 minutes")
            continue
        idle = 0
        for message in event:
            if message.hasElement("responseError"):
                category, text = _error_text(message.getElement("responseError"))
                if _is_limit(category, text):
                    raise BloombergLimit(f"{category}: {text}")
                raise RuntimeError(f"Bloomberg refused the request - {category}: {text}")
            if not message.hasElement("securityData"):
                continue
            data = message.getElement("securityData")
            security = data.getElementAsString("security")
            if data.hasElement("securityError"):
                category, text = _error_text(data.getElement("securityError"))
                if _is_limit(category, text):
                    raise BloombergLimit(f"{category}: {text}")
                out[security] = (None, f"{category}: {text}")
                continue
            exceptions = data.getElement("fieldExceptions") if data.hasElement("fieldExceptions") else None
            if exceptions is not None:
                for k in range(exceptions.numValues()):
                    info = exceptions.getValueAsElement(k).getElement("errorInfo")
                    category, text = _error_text(info)
                    if _is_limit(category, text):
                        raise BloombergLimit(f"{category}: {text}")
            rows = []
            for point in data.getElement("fieldData").values():
                if point.hasElement(FIELD):
                    rows.append((point.getElementAsDatetime("date"), point.getElementAsFloat(FIELD)))
            frame = pd.DataFrame(rows, columns=["date", "value"])
            out[security] = (frame, None if rows else "no settlements")
        if event.eventType() == blpapi.Event.RESPONSE:
            return out


@dataclass
class PullResult:
    fetched: dict = field(default_factory=dict)     # security -> rows
    missing: dict = field(default_factory=dict)     # security -> why
    skipped: int = 0                                # already in the local copy
    stopped: str | None = None                      # why the pull stopped early

    @property
    def points(self) -> int:
        return sum(self.fetched.values())


def pull(keys: list[str] | None = None, through: date | None = None, raw=None,
         progress=print, session_factory=None) -> PullResult:
    """Fetch every series the keys need that the local copy does not hold.

    `through` is the last settlement wanted (yesterday by default). A
    series already fetched is never asked for again. Stops cleanly at
    Bloomberg's limit, keeping everything fetched so far.
    """
    keys = [k for k in (keys or ORDER) if k in SPECS]
    through = through or (date.today() - timedelta(days=1))
    end = through.strftime("%Y%m%d")
    own = raw is None
    raw = raw if raw is not None else open_raw()
    result = PullResult()
    blpapi, session = (session_factory or _session)()
    try:
        done = set(raw.execute("SELECT security FROM fetched").df()["security"])
        for key in keys:
            wanted = SPECS[key].securities()
            todo = [s for s in wanted if s not in done]
            result.skipped += len(wanted) - len(todo)
            if not todo:
                progress(f"{key}: already fetched")
                continue
            progress(f"{key}: {len(todo)} series ...")
            for start in range(0, len(todo), BATCH):
                batch = todo[start:start + BATCH]
                try:
                    answers = _request(blpapi, session, batch, end, SPECS[key].start)
                except BloombergLimit as exc:
                    result.stopped = f"Bloomberg limit reached: {exc}"
                    progress(result.stopped)
                    return result
                for security in batch:
                    frame, error = answers.get(security, (None, "no answer"))
                    _store(raw, key, security, frame, error, through)
                    if frame is not None and not frame.empty:
                        result.fetched[security] = len(frame)
                    else:
                        result.missing[security] = error
                got = sum(result.fetched.get(s, 0) for s in batch)
                progress(f"  {batch[0]} .. {batch[-1]}: {got:,} settlements")
        return result
    finally:
        session.stop()
        if own:
            raw.close()


def _store(raw, key: str, security: str, frame, error, through: date) -> None:
    raw.begin()
    try:
        raw.execute("DELETE FROM settles WHERE security = ?", [security])
        rows = 0
        first = last = None
        if frame is not None and not frame.empty:
            payload = pd.DataFrame({"security": security,
                                    "date": pd.to_datetime(frame["date"]).dt.date,
                                    "value": frame["value"].astype(float)})
            raw.register("_incoming", payload)
            raw.execute("INSERT INTO settles SELECT * FROM _incoming")
            raw.unregister("_incoming")
            rows, first, last = len(payload), payload["date"].min(), payload["date"].max()
        raw.execute("DELETE FROM fetched WHERE security = ?", [security])
        raw.execute("INSERT INTO fetched VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [security, key, rows, first, last, through, datetime.now(), error])
        raw.commit()
    except Exception:
        raw.rollback()
        raise


# --- from settlements to the curve ------------------------------------------------------
def curve_history(raw, key: str) -> pd.DataFrame:
    """(date, maturity_rank, last) from the generics, each settlement filed
    under the market's next trading day.

    The market's trading days are the dates its front generic settled on.
    The last of them has no next day yet; it is left to the eSignal capture.
    """
    spec = SPECS[key]
    securities = spec.securities()
    frame = series(raw, securities)
    if frame.empty:
        return pd.DataFrame(columns=["date", "maturity_rank", "last"])
    frame["date"] = pd.to_datetime(frame["date"])
    rank = {sec: n for n, sec in enumerate(securities)}
    frame["maturity_rank"] = frame["security"].map(rank)
    days = sorted(frame.loc[frame["maturity_rank"] == 0, "date"].unique())
    if len(days) < 2:
        days = sorted(frame["date"].unique())
    following = dict(zip(days[:-1], days[1:]))
    frame["date"] = frame["date"].map(following)
    frame = frame.dropna(subset=["date", "value"])
    out = frame.rename(columns={"value": "last"})[["date", "maturity_rank", "last"]]
    return out.sort_values(["date", "maturity_rank"]).reset_index(drop=True)


# --- into COMMODEX ------------------------------------------------------------------------
def compare(store, key: str, frame: pd.DataFrame) -> dict:
    """Bloomberg's points against what the store already holds, by source:
    {source: (points in both, equal, worst |difference|, example)}."""
    held = store.sql("SELECT date, maturity_rank, last AS held, source FROM curve_history "
                     "WHERE instrument = ?", [key])
    if held.empty or frame.empty:
        return {}
    held["date"] = pd.to_datetime(held["date"])
    both = frame.assign(date=pd.to_datetime(frame["date"])).merge(
        held, on=["date", "maturity_rank"])
    out = {}
    for source, group in both.groupby("source"):
        gap = (group["last"] - group["held"]).abs()
        tolerance = 1e-6 * group["held"].abs().clip(lower=1.0)
        worst = group.loc[gap.idxmax()]
        out[source] = (len(group), int((gap <= tolerance).sum()), float(gap.max()),
                       f"{worst['date']:%Y-%m-%d} {_label(int(worst['maturity_rank']))}: "
                       f"Bloomberg {worst['last']:g}, held {worst['held']:g}")
    return out


def _label(rank: int) -> str:
    from ..core.tenor import maturity_label
    return maturity_label(rank)


def load(store, keys: list[str] | None = None, raw=None, directory=None,
         progress=print) -> dict:
    """Bloomberg's curves into the store, and each board's curve file
    written whole from the result.

    Bloomberg replaces the coal archive wherever both have a point (Scott,
    2026-10-16: "replace with bloomberg values for ICE data, I trust it");
    the archive keeps the positions Bloomberg does not reach, and its
    workbooks themselves are never touched. The eSignal days keep their
    own points - they match Bloomberg exactly. Every overlap is reported
    first, by source.

    Returns {key: {"bloomberg": points, "added": n, "compare": {...},
    "file": path}}.
    """
    from . import curve_files

    keys = [k for k in (keys or ORDER) if k in SPECS]
    own = raw is None
    raw = raw if raw is not None else open_raw()
    out = {}
    try:
        for key in keys:
            frame = curve_history(raw, key)
            if frame.empty:
                progress(f"{key}: nothing fetched yet")
                continue
            report = compare(store, key, frame)
            payload = frame.assign(maturity=frame["maturity_rank"].map(_label))
            staged = payload.assign(date=pd.to_datetime(payload["date"]).dt.date)
            store.conn.register("_bbg", staged)
            try:
                replaced = store.conn.execute(
                    "SELECT count(*) FROM curve_history c WHERE instrument = ? "
                    "AND source = 'excel_curves' AND EXISTS (SELECT 1 FROM _bbg b "
                    "WHERE b.date = c.date AND b.maturity_rank = c.maturity_rank "
                    "AND abs(b.last - c.last) > 1e-9)", [key]).fetchone()[0]
                store.conn.execute(
                    "DELETE FROM curve_history c WHERE instrument = ? AND source = 'excel_curves' "
                    "AND EXISTS (SELECT 1 FROM _bbg b WHERE b.date = c.date "
                    "AND b.maturity_rank = c.maturity_rank)", [key])
            finally:
                store.conn.unregister("_bbg")
            added = store.add_curve_history(key, payload, source=SOURCE)
            history = store.curve_history(key)
            path = curve_files.write(key, history, directory)
            out[key] = {"bloomberg": len(frame), "added": added, "replaced": replaced,
                        "compare": report, "first": frame["date"].min(), "file": path}
            progress(f"{key}: {len(frame):,} Bloomberg points from {frame['date'].min():%Y-%m-%d}, "
                     f"{added:,} stored ({replaced:,} archive values replaced); "
                     f"file {path.name} ({history['date'].nunique():,} days)")
            for source, (n, equal, worst, example) in report.items():
                progress(f"    vs {source}: {equal:,}/{n:,} equal, worst {worst:g} ({example})")
        if out:
            store.log_migration("bloomberg_load", sum(v["bloomberg"] for v in out.values()),
                                sum(v["added"] for v in out.values()),
                                ", ".join(f"{k} +{v['added']}" for k, v in out.items()))
        return out
    finally:
        if own:
            raw.close()
