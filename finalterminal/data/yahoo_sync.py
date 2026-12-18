"""Yahoo front months: hourly history sync and the 15-minute price poll.

**History (hourly, `sync_yahoo`).** Yahoo's continuous series changes once
a day, so the desktop app syncs it at most hourly and the CLI on every
`refresh`; a series already current - ending on the latest weekday - is
skipped without a request. A sync replaces the stored series with
Yahoo's (store.sync_curve_history), so revised settlements are picked
up, behind the same guard as `migrate`: a download that would shrink the
history or rewrite more than 1% of it is refused. Old days Yahoo itself
deletes are kept from the store first (`keep_old_days`).

Each sync also asks Yahoo which contract the series currently follows
(GC=F -> GCZ26.CMX), records it in `yahoo_fronts`, and uses that
contract's own gap-free record to repair the recent opens where the two
provably coincide (see connectors/yahoo_history.repair_recent).

**Intraday (every 15 minutes, `poll_yahoo`).** The live price is taken
from that contract, not the continuous ticker, together with the
contract's own previous settlement. Stored as a snapshot in `quotes`
with change = last - previous settlement, so the open is last - change -
the definition the eSignal boards use - and a move is never measured
across a roll: on 2026-09-29 Brent's continuous series had rolled to
Dec'26 (96.92) while its stored open was Nov'26's settle (105.28), a
-8.36 "move"; against Dec'26's own settle (97.83) the move was -0.91.
Yahoo's own "previous close" field is not used - it did not match the
exchange settlements (WTI 94.12 against the 92.60 settle eSignal and
Yahoo's own daily history agree on).
"""
from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from ..core.config import YAHOO_HISTORY_DIR
from ..core.symbols import INSTRUMENTS
from .boards import latest_weekday, market_closed, now_utc, to_local
from .connectors import CURVE_CONNECTORS
from .connectors.excel_curves import merge_future_curve_workbook
from .connectors.yahoo_history import parse_contract
from .migrate import MAX_DROPPED_SHARE, refusal_reason

SOURCE = "yahoo"
# Younger days are Yahoo's to revise; older ones it drops are kept.
SETTLED_DAYS = 30


def keep_old_days(incoming: pd.DataFrame, stored: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """`incoming` plus the few old days only the store still has.

    In December 2026 Yahoo deleted 17 Sunday bars of 2000-2001 from ZR=F.
    The download was then shorter than the store, so the guard refused it
    every hour and RICE stopped at 11 December. Only gaps inside the
    download's own range, older than `SETTLED_DAYS` and at most
    `MAX_DROPPED_SHARE` of the store, are filled: a truncated download
    comes back as it was, for the guard to refuse.
    """
    if incoming is None or incoming.empty or stored is None or stored.empty:
        return incoming, 0
    days = pd.to_datetime(incoming["date"]).dt.normalize()
    held = stored.assign(date=pd.to_datetime(stored["date"]).dt.normalize())
    if days.min() > held["date"].min():
        return incoming, 0
    missing = held[~held["date"].isin(days)
                   & (held["date"] < days.max() - pd.Timedelta(days=SETTLED_DAYS))]
    if missing.empty or len(missing) > MAX_DROPPED_SHARE * len(held):
        return incoming, 0
    columns = [c for c in incoming.columns if c in missing.columns]
    merged = pd.concat([incoming.assign(date=days), missing[columns]], ignore_index=True)
    return merged.sort_values("date").reset_index(drop=True), len(missing)


def is_current(store, key: str, today: date) -> bool:
    last = store.sql("SELECT max(date) FROM curve_history "
                     "WHERE instrument = ? AND source = ?", [key, SOURCE]).iloc[0, 0]
    if last is None or pd.isna(last):
        return False
    return pd.Timestamp(last).date() >= latest_weekday(today)


def stored_front(store, key: str) -> str | None:
    row = store.sql("SELECT contract FROM yahoo_fronts WHERE instrument = ?", [key])
    return None if row.empty else row.iloc[0, 0]


def _yahoo_instruments(instruments):
    return [i for i in (instruments or INSTRUMENTS) if i.source == SOURCE]


# --- history ----------------------------------------------------------------
@dataclass
class YahooSyncResult:
    synced: dict = field(default_factory=dict)      # key -> diff stats
    current: list = field(default_factory=list)     # skipped, already current
    refused: dict = field(default_factory=dict)     # key -> reason
    failures: dict = field(default_factory=dict)    # key -> reason
    exports: dict = field(default_factory=dict)     # key -> merge result
    repaired: dict = field(default_factory=dict)    # key -> points repaired
    kept: dict = field(default_factory=dict)        # key -> old days Yahoo dropped
    fronts: dict = field(default_factory=dict)      # key -> contract
    bars: dict = field(default_factory=dict)        # key -> OHLC bars stored

    def summary(self) -> str:
        parts = []
        if self.synced:
            added = sum(s["new"] for s in self.synced.values())
            parts.append(f"Yahoo {len(self.synced)} updated (+{added:,} days)")
        if self.current:
            parts.append(f"{len(self.current)} current")
        fixed = {k: n for k, n in self.repaired.items() if n}
        if fixed:
            parts.append("repaired from contract: " +
                         ", ".join(f"{k} {n}" for k, n in fixed.items()))
        if self.kept:
            parts.append("old days kept that Yahoo dropped: " +
                         ", ".join(f"{k} {n}" for k, n in self.kept.items()))
        if self.refused:
            parts.append("REFUSED: " + ", ".join(self.refused))
        if self.failures:
            parts.append("failed: " + ", ".join(self.failures))
        locked = [k for k, r in self.exports.items() if r.get("locked")]
        if locked:
            parts.append(f"close in Excel: {', '.join(locked)}")
        return "  |  ".join(parts) if parts else "Yahoo: nothing to do"


def _fetch_one(connector, inst):
    """(opens, repaired, contract, bars) for one instrument."""
    contract = None
    if hasattr(connector, "front_contract"):
        try:
            contract = connector.front_contract(inst.url)
        except Exception:
            contract = None
    bars = None
    if hasattr(connector, "history_repaired"):
        opens, repaired, bars = connector.history_repaired(inst.url, contract, with_bars=True)
    else:
        opens, repaired = connector.fetch_history(inst.url), 0
    return opens, repaired, contract, bars


def sync_yahoo(store, instruments=None, connector=None, today: date | None = None,
               directory: Path | None = None, force: bool = False,
               progress=None, workers: int = 6) -> YahooSyncResult:
    instruments = _yahoo_instruments(instruments)
    connector = connector or CURVE_CONNECTORS[SOURCE]
    today = today or to_local(now_utc()).date()
    directory = Path(directory or YAHOO_HISTORY_DIR)
    result = YahooSyncResult()

    todo = []
    for inst in instruments:
        book = directory / f"{inst.key}FutureCurves.xlsx"
        if (force or not is_current(store, inst.key, today) or not book.exists()
                or stored_front(store, inst.key) is None):
            todo.append(inst)
        else:
            result.current.append(inst.key)
    if not todo:
        return result
    if progress:
        progress(f"fetching {len(todo)} Yahoo histories ...")

    fetched = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(_fetch_one, connector, inst): inst for inst in todo}
        for future in concurrent.futures.as_completed(futures):
            inst = futures[future]
            try:
                opens, repaired, contract, bars = future.result()
            except Exception as exc:
                result.failures[inst.key] = type(exc).__name__
                continue
            if opens is None or opens.empty:
                result.failures[inst.key] = "no data"
            else:
                fetched[inst.key] = (opens, repaired, contract, bars)

    for inst in todo:
        if inst.key not in fetched:
            continue
        frame, repaired, contract, bars = fetched[inst.key]
        result.repaired[inst.key] = repaired
        if contract:
            result.fronts[inst.key] = contract
            store.conn.execute("DELETE FROM yahoo_fronts WHERE instrument = ?", [inst.key])
            store.conn.execute("INSERT INTO yahoo_fronts VALUES (?, ?, ?, ?)",
                               [inst.key, inst.url, contract, now_utc()])

        frame, kept = keep_old_days(frame, store.sql(
            "SELECT date, maturity, maturity_rank, last FROM curve_history "
            "WHERE instrument = ? AND source = ?", [inst.key, SOURCE]))
        if kept:
            result.kept[inst.key] = kept
        stats = store.diff_curve_history(inst.key, frame, source=SOURCE)
        reason = refusal_reason(stats)
        if reason:
            result.refused[inst.key] = reason
            store.log_migration("yahoo_sync", len(frame), 0,
                                f"{inst.key} REFUSED: {reason}")
            continue
        # The session bars behind HIST's daily candles - same download,
        # same guard (a refused download never gets this far).
        if (bars is not None and not bars.empty
                and {"open", "high", "low", "close"} <= set(bars.columns)):
            bars, _ = keep_old_days(bars, store.sql(
                "SELECT date, open, high, low, close FROM ohlc_bars "
                "WHERE instrument = ? AND source = ?", [inst.key, SOURCE]))
            result.bars[inst.key] = store.replace_ohlc_bars(inst.key, bars, source=SOURCE)
        if stats["new"] or stats["changed"] or stats["dropped"]:
            store.sync_curve_history(inst.key, frame, source=SOURCE)
            store.log_migration("yahoo_sync", len(frame), stats["new"],
                                f"{inst.key}: {stats['new']} new, "
                                f"{stats['changed']} revised, {repaired} repaired")
            result.synced[inst.key] = stats
        else:
            result.current.append(inst.key)
        try:
            # A mirror of Yahoo, not a one-off record: corrections win.
            result.exports[inst.key] = merge_future_curve_workbook(
                directory / f"{inst.key}FutureCurves.xlsx", frame, overwrite=True)
        except Exception as exc:
            result.exports[inst.key] = {"written": False, "locked": False,
                                        "error": f"{type(exc).__name__}: {exc}"}
    return result


# --- intraday -----------------------------------------------------------------
@dataclass
class YahooPollResult:
    prices: dict = field(default_factory=dict)      # key -> (contract, last, change)
    failures: dict = field(default_factory=dict)
    quotes_added: int = 0
    closed: bool = False                            # the weekend: nothing polled

    def summary(self) -> str:
        if self.closed:
            return ""
        text = f"Yahoo prices {len(self.prices)}/{len(self.prices) + len(self.failures)}"
        if self.failures:
            text += " (failed: " + ", ".join(self.failures) + ")"
        return text


def contract_snapshot(inst, contract: str, bars: pd.DataFrame, stamp) -> pd.DataFrame | None:
    """One board-shaped row for a Yahoo contract from its recent daily bars.

    The newest bar is the current (or latest) session: its close is the
    last price, its open/high/low the session's. The bar before it is the
    same contract's previous settlement, so change = last - that.

    If the newest bar is older than the latest weekday - cocoa at 08:00
    Zurich, before ICE US opens - the contract has not traded today: its
    last is the previous settlement and its change zero, the same reading
    as an eSignal row with no change. Otherwise yesterday's move would be
    shown as today's. At weekends the latest weekday is Friday, so
    Friday's move stays on screen, as it does on the boards.
    """
    if bars is None or len(bars) < 2:
        return None
    frame = bars.copy()
    frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
    frame = frame.dropna(subset=["close"]).drop_duplicates("date", keep="last")
    frame = frame.sort_values("date")
    if len(frame) < 2:
        return None
    today, previous = frame.iloc[-1], frame.iloc[-2]
    local = to_local(stamp)
    traded = today["date"].date() >= latest_weekday(local.date())
    last = float(today["close"])
    settle = float(previous["close"]) if traded else last

    def session(column):
        value = today.get(column)
        return float(value) if traded and pd.notna(value) else None

    _, _, label = parse_contract(contract)
    return pd.DataFrame([{
        "description": inst.name, "symbol": contract, "month": label,
        "last": last, "change": last - settle,
        "chg_pct": 100.0 * (last / settle - 1.0) if settle else None,
        "open": session("open"), "high": session("high"), "low": session("low"),
        "time": f"{local:%H:%M}",
    }])


def poll_yahoo(store, instruments=None, connector=None, now=None,
               workers: int = 6) -> YahooPollResult:
    """Price every Yahoo front contract once and store the snapshots.

    Not at the weekend (boards.market_closed): nothing is requested or
    stored from Saturday 00:00 to Monday 00:00 Zurich."""
    instruments = _yahoo_instruments(instruments)
    connector = connector or CURVE_CONNECTORS[SOURCE]
    stamp = (now or now_utc()).replace(microsecond=0)
    result = YahooPollResult()
    if market_closed(stamp):
        result.closed = True
        return result

    contracts = {}
    for inst in instruments:
        contract = stored_front(store, inst.key)
        if contract is None and hasattr(connector, "front_contract"):
            try:
                contract = connector.front_contract(inst.url)
            except Exception:
                contract = None
        if contract:
            contracts[inst.key] = (inst, contract)
        else:
            result.failures[inst.key] = "front contract unknown"

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(connector.fetch_bars, contract, "5d"): key
                   for key, (inst, contract) in contracts.items()}
        bars = {}
        for future in concurrent.futures.as_completed(futures):
            key = futures[future]
            try:
                bars[key] = future.result()
            except Exception as exc:
                result.failures[key] = type(exc).__name__

    for key, frame in bars.items():
        inst, contract = contracts[key]
        row = contract_snapshot(inst, contract, frame, stamp)
        if row is None:
            result.failures[key] = "too few bars"
            continue
        result.quotes_added += store.add_quotes(key, row, source=SOURCE, scraped_at=stamp)
        result.prices[key] = (contract, float(row["last"].iloc[0]),
                              float(row["change"].iloc[0]))
    return result
