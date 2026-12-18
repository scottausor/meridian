"""Live eSignal boards: 15-minute snapshots, daily opens, and their curve files.

One `poll_boards` call fetches every board, stores the snapshot, records
the day's opening prices when the capture window is open, derives the
curve points, and adds the day to the board's curve file
(`historical data/curves/<KEY>FutureCurves.csv`, data/curve_files.py).
Until 2026-10-16 the opens went to xlsx workbooks in
`historical data/esignal/` (now `historical data/0ld/esignal/`), and the CSVs
carry everything in them plus Bloomberg's history. The desktop app calls it
at start-up and every `POLL_MINUTES`; `python -m finalterminal refresh` calls
it once.

What "the open" is, and when a board can be trusted to show it, was
established from the boards themselves rather than assumed:

**open = last - change.** `change` is measured from the previous
settlement, so `last - change` *is* the previous settlement: the price
the day opens against, the same whenever in the session it is read. A
contract that has not traded yet carries no `change` at all, and its
`last` is still the previous settlement - so a missing change counts as
zero. On the coal boards almost no row ever carries a change; there the
open is simply `last`.

**Only during the day.** In the evening the boards replace `last` with
that day's new settlement - which is *tomorrow's* open. Every evening
snapshot on record matched the NEXT trading day's column of the
historical workbooks exactly (65/65, 64/64, 64/64), and every afternoon
snapshot matched the same day's. The flip came after 18:41 and before
21:14 Zurich time. So a day's open is taken only from a poll made
between midnight and `OPEN_WINDOW_END`, on a weekday. Later polls still
feed the intraday view, and the first capture of a day is never
overwritten - later in-window polls cross-check it instead.

**Only a change from today.** Just after midnight the boards show the
new settlement as `last` but still carry the previous day's `change` for
contracts that traded - for about half an hour on 2026-09-30, long
enough for a launch at 00:37 to record 47 wrong opens (API2 Oct'26
137.90 for 137.30). So `last - change` is used only when the contract's
printed trade time falls on the trade date (`board_opens`); a contract
whose change is older is left for a later poll, never recorded wrong.
`repair_opens` re-reads a day from the stored polls with this rule.

**Nothing at the weekend.** From Saturday 00:00 to Monday 00:00 Zurich
the markets do not quote, so `poll_boards` (and the Yahoo price poll)
fetches and stores nothing: no snapshot, no open, no curve point. A
board read then only repeats Friday's close (Scott, 2026-10-03). The
screens show Friday's session meanwhile - `market_day`. Monday 00:00 is
also when CME's week starts (Sunday 18:00 New York).

**Nothing on an exchange holiday.** A closed exchange settles nothing, so
the day's open would repeat the last one: on Thanksgiving 2026 nineteen
boards recorded the same curve on 26 and 27 November. Each board's own
calendar (`core/holidays`) leaves such a day out, as the archive does.

**A contract that expires overnight is not today's Spot.** On 2026-12-18
JKM's board still listed the expired Jan'27 at 00:15, when the day was
recorded, and dropped it at 02:00: Spot was a dead price and every tenor
one month out. Polling around the clock made that possible - a first poll
at breakfast only ever saw the board after the roll. So a front that has
left the board by `ROLL_BY` is taken out of the day's record.

**Tenors by position.** Spot is the first listed contract, Month+1 the
second, and so on. That is the historical workbooks' convention -
checked, not assumed: API4 on 2026-09-29 matched the live board 63/63 by
position and 5/62 by calendar month.
"""
from __future__ import annotations

import concurrent.futures
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from ..core.holidays import holiday
from ..core.symbols import INSTRUMENTS, INSTRUMENTS_BY_KEY
from . import curve_files
from .connectors import QUOTE_CONNECTORS

MARKET_TZ = ZoneInfo("Europe/Zurich")
# Latest local time a poll may record the day's open. The earliest the
# evening flip was seen was after 18:41; 18:00 keeps a margin.
OPEN_WINDOW_END = time(18, 0)
# An expired contract leaves its board overnight, after the first whole
# board of the day may already have been recorded (`drop_expired_front`).
ROLL_BY = time(8, 0)        # a front gone by then was never today's front
ROLL_POLLS = 3              # boards in a row without it, so a glitch is not a roll
POLL_MINUTES = 5   # PTV3: 15. Final Terminal polls three times as often.

_OPEN_COLUMNS = ["instrument", "trade_date", "contract_month", "symbol",
                 "open", "last", "change", "captured_at"]


def now_utc() -> datetime:
    """Naive UTC to the second - the store keeps every timestamp in UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def to_local(stamp) -> pd.Timestamp:
    """A naive-UTC timestamp as Zurich local time."""
    return pd.Timestamp(stamp).tz_localize("UTC").tz_convert(MARKET_TZ)


def market_closed(stamp_utc) -> bool:
    """True from Saturday 00:00 to Monday 00:00 Zurich: nothing is polled."""
    return to_local(stamp_utc).weekday() >= 5


def latest_weekday(day: date) -> date:
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def market_day(stamp_utc=None) -> date:
    """The day the screens show: today, or Friday at the weekend."""
    return latest_weekday(to_local(stamp_utc or now_utc()).date())


def open_trade_date(captured_at_utc) -> date | None:
    """The trading day whose open a poll at this moment can record, or None.

    None on weekends, and from `OPEN_WINDOW_END` onwards, when the
    boards may already show the next day's open.
    """
    local = to_local(captured_at_utc)
    if local.weekday() >= 5 or local.time() >= OPEN_WINDOW_END:
        return None
    return local.date()


def local_day_bounds(day: date) -> tuple[datetime, datetime]:
    """A Zurich calendar day as a [start, end) range in naive UTC."""
    start = pd.Timestamp(datetime.combine(day, time(0))).tz_localize(MARKET_TZ)
    end = start + pd.Timedelta(days=1)
    return (start.tz_convert("UTC").tz_localize(None).to_pydatetime(),
            end.tz_convert("UTC").tz_localize(None).to_pydatetime())


# --- whose day a board's change belongs to -------------------------------------
# The time printed beside each contract is the board's own clock, with no
# date: UK time on the ICE boards (a Brent trade at 19:53:27 was on the
# board at 21:03 Zurich), New York time on NYMEX Henry Hub (18:27:02 at
# 00:37 Zurich). A CME day starts at 18:00 New York on the evening before,
# so a Henry Hub trade is shifted six hours to find its trading day.
# (zone the board prints its times in, hours to add to reach the trading
# day). CME Globex markets start the next trading day in the evening:
# 18:00 New York for NYMEX / COMEX (+6), 19:00 Chicago for the CBOT grains
# (+5). ICE US cocoa and B3 coffee trade within their calendar day.
_NEW_YORK_GLOBEX = ("America/New_York", 6)
_CHICAGO_GRAINS = ("America/Chicago", 5)
BOARD_CLOCKS = {"HH": _NEW_YORK_GLOBEX, "WTI": _NEW_YORK_GLOBEX,
                **{k: _NEW_YORK_GLOBEX for k in ("GC", "SI", "PL", "PA", "ALI")},
                **{k: _CHICAGO_GRAINS for k in ("ZC", "ZW", "ZS", "ZM", "ZL")},
                "CC": ("America/New_York", 0),
                "ICF": ("America/Sao_Paulo", 0)}
DEFAULT_BOARD_CLOCK = ("Europe/London", 0)
CLOCK_SLACK = timedelta(minutes=10)
_BOARD_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def trade_day(time_text, polled_at, instrument: str | None = None) -> date | None:
    """The trading day a board's printed time belongs to, or None.

    The time is today's on the board's clock unless that would put it in
    the future - then it is yesterday's.
    """
    match = _BOARD_TIME.match(str(time_text or "").strip())
    if match is None:
        return None
    hour, minute, second = (int(g or 0) for g in match.groups())
    if hour > 23 or minute > 59 or second > 59:
        return None
    zone, roll_hours = BOARD_CLOCKS.get(instrument, DEFAULT_BOARD_CLOCK)
    now = (pd.Timestamp(polled_at).tz_localize("UTC").tz_convert(ZoneInfo(zone))
           .tz_localize(None).to_pydatetime())
    traded = datetime(now.year, now.month, now.day, hour, minute, second)
    if traded > now + CLOCK_SLACK:
        traded -= timedelta(days=1)
    return (traded + timedelta(hours=roll_hours)).date()


def board_opens(snapshot: pd.DataFrame, trade_date: date, polled_at=None,
                instrument: str | None = None) -> pd.DataFrame:
    """The priced contracts of one board, in position order, with opens.

    `snapshot` holds rows from `quotes`: contract_month, symbol, last,
    change and time. Contracts before the trade date's month (expired
    rows the board still lists, often unpriced) are dropped, as are rows
    without a price.

    A contract's open is `last - change` only when its change is today's:
    the board says when the contract last traded, and that trade has to
    fall on `trade_date`. Overnight the boards put the new settlement in
    `last` well before they clear yesterday's `change` - at 00:37 Zurich
    on 2026-09-30 API2 Oct'26 showed last 137.30 (the settlement, the
    true open) with change -0.60 (the day before's), and last - change
    gave 137.90. Such a contract gets no open (NaN) from this poll; a
    later one will have it. A contract with no change is the settlement
    itself: its last is the open. Without `polled_at` or a time column
    every change is taken as today's, as before.
    """
    columns = ["contract_month", "symbol", "last", "change", "open", "position"]
    if snapshot is None or snapshot.empty:
        return pd.DataFrame(columns=columns)
    board = snapshot[snapshot["last"].notna()
                     & snapshot["contract_month"].notna()].copy()
    # A price with no trade time at all is a contract the board re-listed
    # after it expired: on 2026-10-02 eSignal showed Brent Nov'26 (expired
    # 30 Sep) at its last settlement, 103.53, time "--", for half an hour.
    # Live contracts always carry a time - a trade's, or the untraded stamp.
    if "time" in board.columns and not (instrument in INSTRUMENTS_BY_KEY
                                        and INSTRUMENTS_BY_KEY[instrument].source == "yahoo"):
        stamped = board["time"].map(lambda t: _BOARD_TIME.match(str(t or "").strip()) is not None)
        board = board[stamped | board["time"].isna()]
    board["contract_month"] = pd.to_datetime(board["contract_month"])
    month0 = pd.Timestamp(trade_date).to_period("M").to_timestamp()
    board = board[board["contract_month"] >= month0]
    board = (board.sort_values("contract_month", kind="stable")
             .drop_duplicates("contract_month", keep="first"))
    board["change"] = pd.to_numeric(board["change"], errors="coerce")
    traded = board["change"].notna()
    # A Yahoo snapshot's change is COMMODEX's own, against the contract's
    # previous settlement (data/yahoo_sync.contract_snapshot), and its time
    # is the poll's, not a trade's: always today's, nothing to check.
    yahoo = (instrument in INSTRUMENTS_BY_KEY
             and INSTRUMENTS_BY_KEY[instrument].source == "yahoo")
    if polled_at is not None and "time" in board.columns and not yahoo:
        todays = board["time"].map(lambda t: trade_day(t, polled_at, instrument) == trade_date)
        trusted = ~traded | todays.astype(bool)
    else:
        trusted = pd.Series(True, index=board.index)
    board["open"] = (board["last"] - board["change"].fillna(0.0)).where(trusted)
    board["position"] = range(len(board))
    return board[columns].reset_index(drop=True)


@dataclass
class OpenCapture:
    """What one poll did about one instrument's open."""

    instrument: str
    trade_date: date | None
    recorded: int = 0           # contracts recorded for the first time
    confirmed: int = 0          # contracts matching an earlier capture
    discrepancies: int = 0      # contracts differing from an earlier capture
    deferred: int = 0           # left for a later poll: change not yet today's
    ignored: int = 0            # appeared ahead of the day's front: a dead re-listing
    rolled: int = 0             # expired overnight: taken out of the day again
    max_difference: float = 0.0
    reason: str = ""            # why nothing was recorded, when nothing was


def drop_expired_front(store, instrument: str, trade: date, scraped_at,
                       board_months, known_months) -> list:
    """Take contracts that left the board overnight out of the day's opens.

    Only the front can expire, so only recorded contracts ahead of the
    board's first one count, and the rest of the board must still be there.
    They must be missing from the last `ROLL_POLLS` boards in a row, and
    gone by `ROLL_BY`: a contract delisted during the day was that
    morning's Spot and stays. Returns the contract months removed.
    """
    board_months, known_months = set(board_months), set(known_months)
    if not board_months:
        return []
    gone = sorted(m for m in known_months if m < min(board_months))
    if not gone or len(gone) == len(known_months):
        return []
    start, _ = local_day_bounds(trade)
    polls = store.sql(
        "SELECT scraped_at, min(contract_month) AS front FROM quotes "
        "WHERE instrument = ? AND scraped_at >= ? AND scraped_at <= ? "
        "  AND last IS NOT NULL AND contract_month IS NOT NULL "
        "GROUP BY scraped_at ORDER BY scraped_at DESC", [instrument, start, scraped_at])
    absent = []
    for row in polls.itertuples():
        if pd.Timestamp(row.front) <= gone[-1]:
            break
        absent.append(row.scraped_at)
    if len(absent) < ROLL_POLLS or to_local(absent[-1]).time() >= ROLL_BY:
        return []
    for month in gone:
        store.conn.execute(
            "DELETE FROM daily_opens WHERE instrument = ? AND trade_date = ? "
            "AND contract_month = ?", [instrument, trade, month.date()])
    return gone


def record_opens(store, instrument: str, scraped_at) -> OpenCapture:
    """Record the day's opens from a stored snapshot, if the window is open.

    The first capture of a trading day fixes each contract's open; later
    captures fill only contracts that were missing (unpriced earlier) and
    otherwise just cross-check. A discrepancy means the board changed its
    reference during the window - worth knowing, never worth silently
    overwriting a value the workbook may already hold.
    """
    trade = open_trade_date(scraped_at)
    capture = OpenCapture(instrument, trade)
    if trade is None:
        local = to_local(scraped_at)
        capture.reason = ("weekend" if local.weekday() >= 5 else
                          f"after {OPEN_WINDOW_END:%H:%M} - the boards may "
                          f"already show tomorrow's open")
        return capture

    closed = holiday(instrument, trade)
    if closed:
        # No settlement today: an open would only repeat the last one.
        capture.reason = f"exchange closed - {closed}"
        return capture

    snapshot = store.sql(
        "SELECT contract_month, symbol, last, change, time FROM quotes "
        "WHERE instrument = ? AND scraped_at = ?", [instrument, scraped_at])
    opens = board_opens(snapshot, trade, polled_at=scraped_at, instrument=instrument)
    if opens.empty:
        capture.reason = "board had no priced contracts"
        return capture
    # Not yet trustworthy (yesterday's change still on the board): the
    # whole board waits for a later poll. Recording the trustworthy part
    # first gave the curve its positions from a partial board - on
    # 2026-10-02 at 00:13 only Brent's untraded back months were recorded,
    # so a 2028 contract became "Spot" - and a board is whole within two
    # hours of midnight on every day stored (latest 01:48).
    capture.deferred = int(opens["open"].isna().sum())
    if capture.deferred:
        capture.reason = (f"{capture.deferred} contracts still show yesterday's change - "
                          f"the board is recorded once it is whole")
        return capture

    known = store.sql(
        "SELECT contract_month, open FROM daily_opens "
        "WHERE instrument = ? AND trade_date = ?", [instrument, trade])
    if not known.empty:
        known["contract_month"] = pd.to_datetime(known["contract_month"])
        expired = drop_expired_front(store, instrument, trade, scraped_at,
                                     opens["contract_month"], known["contract_month"])
        if expired:
            capture.rolled = len(expired)
            known = known[~known["contract_month"].isin(expired)]
        # A contract appearing later in the day ahead of the day's front is
        # a dead one the board briefly re-listed (Brent Nov'26 on 1 Oct,
        # with the untraded stamp): it would take the Spot position.
        ahead = opens["contract_month"] < known["contract_month"].min()
        capture.ignored = int(ahead.sum())
        opens = opens[~ahead]
        both = opens.merge(known, on="contract_month", suffixes=("", "_known"))
        differences = (both["open"] - both["open_known"]).abs()
        capture.confirmed = int((differences <= 1e-9).sum())
        capture.discrepancies = int((differences > 1e-9).sum())
        capture.max_difference = float(differences.max()) if len(differences) else 0.0
        opens = opens[~opens["contract_month"].isin(known["contract_month"])]

    if not opens.empty:
        payload = opens.assign(instrument=instrument, trade_date=trade,
                               captured_at=pd.Timestamp(scraped_at))
        payload["contract_month"] = payload["contract_month"].dt.date
        store.conn.register("_opens_in", payload[_OPEN_COLUMNS])
        try:
            store.conn.execute(
                "INSERT INTO daily_opens SELECT * FROM _opens_in "
                "ON CONFLICT (instrument, trade_date, contract_month) DO NOTHING")
        finally:
            store.conn.unregister("_opens_in")
        capture.recorded = len(opens)
    return capture


def opens_frame(store, instrument: str) -> pd.DataFrame:
    """Captured opens as (date, maturity_rank, last) - the workbook shape."""
    return store.sql(
        "SELECT trade_date AS date, "
        "       CAST(row_number() OVER (PARTITION BY trade_date "
        "                               ORDER BY contract_month) - 1 AS INTEGER) "
        "         AS maturity_rank, "
        "       open AS last "
        "FROM daily_opens WHERE instrument = ? ORDER BY trade_date, contract_month",
        [instrument])


def repair_opens(store, trade_date: date, directory: Path | None = None,
                 write_workbooks: bool = True, instruments=None,
                 dry_run: bool = False) -> dict[str, list]:
    """Re-capture one day's opens by replaying its stored polls.

    Every poll of the day's capture window goes back through
    `record_opens` in order - the live rule exactly, so a repair can never
    disagree with a capture: the whole board or nothing, no contract
    ahead of the day's front, no row without a trade time. Where the
    replay differs from the record the record is replaced (an open with
    no trustworthy reading at all is removed - a gap is honest, a wrong
    price is not), the day's curve points are rebuilt by position from the
    whole board, and with `write_workbooks` that day's column in each
    changed curve file is rewritten. `dry_run` reports without writing.

    Returns {instrument: [(contract_month, old or None, new or None), ...]},
    and {instrument: [("positions", ...)]} where only the curve was wrong.
    """
    start, _ = local_day_bounds(trade_date)
    window_end = (pd.Timestamp(datetime.combine(trade_date, OPEN_WINDOW_END))
                  .tz_localize(MARKET_TZ).tz_convert("UTC").tz_localize(None)
                  .to_pydatetime())
    polls = store.sql(
        "SELECT DISTINCT instrument, scraped_at FROM quotes WHERE source = 'esignal' "
        "AND scraped_at >= ? AND scraped_at < ? ORDER BY scraped_at", [start, window_end])
    if instruments:
        polls = polls[polls["instrument"].isin(list(instruments))]
    changes: dict[str, list] = {}
    for instrument, rows in polls.groupby("instrument"):
        before = store.sql(
            "SELECT contract_month, open FROM daily_opens WHERE instrument = ? "
            "AND trade_date = ?", [instrument, trade_date])
        before = {pd.Timestamp(r.contract_month): float(r.open) for r in before.itertuples()}
        store.conn.execute("BEGIN TRANSACTION")
        try:
            store.conn.execute("DELETE FROM daily_opens WHERE instrument = ? AND trade_date = ?",
                               [instrument, trade_date])
            for at in rows["scraped_at"]:
                record_opens(store, instrument, at)
            after = store.sql(
                "SELECT contract_month, open FROM daily_opens WHERE instrument = ? "
                "AND trade_date = ?", [instrument, trade_date])
            after = {pd.Timestamp(r.contract_month): float(r.open) for r in after.itertuples()}
            diff = [(month.date(), before.get(month), after.get(month))
                    for month in sorted(set(before) | set(after))
                    if before.get(month) is None or after.get(month) is None
                    or abs(before[month] - after[month]) > 1e-9]
            # The curve can be wrong with every open right: positions taken
            # from a partial board. Compare the stored points with the
            # positions the whole record gives.
            expected = [after[m] for m in sorted(after)]
            stored = store.sql(
                "SELECT maturity_rank, last FROM curve_history WHERE instrument = ? "
                "AND date = ? AND source = 'esignal_board' ORDER BY maturity_rank",
                [instrument, trade_date])
            misplaced = any(
                rank >= len(expected) or abs(expected[rank] - value) > 1e-9
                for rank, value in zip(stored["maturity_rank"], stored["last"]))
            if diff or misplaced:
                changes[instrument] = diff or [("positions", len(stored), len(expected))]
            if dry_run or not (diff or misplaced):
                store.conn.execute("ROLLBACK")
                continue
            store.conn.execute(
                "DELETE FROM curve_history WHERE instrument = ? AND date = ? "
                "AND source = 'esignal_board'", [instrument, trade_date])
            store.conn.execute("COMMIT")
        except Exception:
            store.conn.execute("ROLLBACK")
            raise
        store.derive_curve_history(instrument)
        if write_workbooks:
            curve_files.sync(store, instrument, directory, day=trade_date)
    if changes and not dry_run:
        store.log_migration("repair_opens", sum(len(v) for v in changes.values()),
                            0, f"{trade_date}: " + ", ".join(
                                f"{k} {len(v)}" for k, v in sorted(changes.items())))
    return changes


@dataclass
class PollResult:
    started_at: datetime
    finished_at: datetime | None = None
    boards: dict = field(default_factory=dict)       # key -> rows fetched
    failures: dict = field(default_factory=dict)     # key -> reason
    quotes_added: int = 0
    opens: dict = field(default_factory=dict)        # key -> OpenCapture
    derived: int = 0
    exports: dict = field(default_factory=dict)      # key -> merge result
    closed: bool = False                             # the weekend: nothing polled

    @property
    def trade_date(self) -> date | None:
        return open_trade_date(self.started_at)

    def summary(self) -> str:
        if self.closed:
            return ("weekend - markets closed: nothing polled or recorded until "
                    "Monday 00:00 Zurich")
        local = to_local(self.started_at)
        parts = [f"boards {len(self.boards)}/{len(self.boards) + len(self.failures)} "
                 f"at {local:%H:%M}"]
        recorded = sum(1 for c in self.opens.values() if c.recorded)
        if self.trade_date is None:
            reason = next((c.reason for c in self.opens.values() if c.reason), "")
            parts.append(f"opens not captured ({reason})" if reason
                         else "opens not captured")
        elif recorded:
            parts.append(f"opens captured for {recorded} instruments")
        else:
            parts.append(f"opens for {self.trade_date:%d %b} already captured")
        written = sum(1 for r in self.exports.values() if r.get("written"))
        locked = [k for k, r in self.exports.items() if r.get("locked")]
        if written:
            parts.append(f"{written} curve files updated")
        if locked:
            parts.append(f"close in Excel to update: {', '.join(locked)}")
        waiting = sum(c.deferred for c in self.opens.values())
        if waiting and self.trade_date is not None:
            parts.append(f"{waiting} opens wait for today's board "
                         f"(still showing yesterday's changes)")
        rolled = [k for k, c in self.opens.items() if c.rolled]
        if rolled:
            parts.append(f"expired overnight, front rolled: {', '.join(rolled)}")
        clashes = [k for k, c in self.opens.items() if c.discrepancies]
        if clashes:
            parts.append(f"opens moved since first capture: {', '.join(clashes)}")
        if self.failures:
            parts.append("failed: " + ", ".join(self.failures))
        return "  |  ".join(parts)


def poll_boards(store, instruments=None, connectors=None, now=None,
                directory: Path | None = None, progress=None,
                workers: int = 4) -> PollResult:
    """Fetch every board once and carry the results all the way to Excel.

    `connectors` and `now` exist for tests; in use they default to the
    registered eSignal connector and the clock. Network fetches run in
    parallel; every database write happens on the calling thread, one
    board at a time.
    """
    connectors = connectors or QUOTE_CONNECTORS
    # By default only instruments that have a live board; the Yahoo
    # front-month series are daily and kept current by data/yahoo_sync.
    instruments = (list(instruments) if instruments else
                   [i for i in INSTRUMENTS if i.source in connectors])
    stamp = (now or now_utc()).replace(microsecond=0)
    result = PollResult(started_at=stamp)
    if market_closed(stamp):
        # The weekend: no board is fetched, nothing is written.
        result.closed = True
        result.finished_at = now_utc()
        return result

    def say(message: str) -> None:
        if progress:
            progress(message)

    jobs = [(inst, connectors.get(inst.source)) for inst in instruments]
    for inst, connector in jobs:
        if connector is None:
            result.failures[inst.key] = f"no connector for '{inst.source}'"

    say(f"polling {len(jobs)} boards ...")
    fetched: dict[str, pd.DataFrame] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(connector.fetch, inst.url): inst
                   for inst, connector in jobs if connector is not None}
        for future in concurrent.futures.as_completed(futures):
            inst = futures[future]
            try:
                board = future.result()
            except Exception as exc:
                result.failures[inst.key] = type(exc).__name__
                continue
            if board is None or board.empty:
                result.failures[inst.key] = "empty board"
            else:
                fetched[inst.key] = board

    for key in [i.key for i in instruments if i.key in fetched]:
        board = fetched[key]
        result.boards[key] = len(board)
        result.quotes_added += store.add_quotes(
            key, board, source=INSTRUMENTS_BY_KEY[key].source, scraped_at=stamp)
        result.opens[key] = record_opens(store, key, stamp)
        capture = result.opens[key]
        if (capture.recorded or capture.rolled) and capture.trade_date is not None:
            # New opens for the day can change every position after them
            # (a contract priced only later sits mid-board): the day's
            # board-derived points are rebuilt, never left half-old.
            store.conn.execute(
                "DELETE FROM curve_history WHERE instrument = ? AND date = ? "
                "AND source = 'esignal_board'", [key, capture.trade_date])

    result.derived = store.derive_curve_history()

    say("writing curve files ...")
    for key in result.boards:
        capture = result.opens.get(key)
        day = (capture.trade_date if capture is not None
               and (capture.recorded or capture.rolled) else None)
        # New days appended, a re-positioned day rewritten; a file left
        # open in Excel catches up on a later poll (sync compares a week).
        result.exports[key] = curve_files.sync(store, key, directory, day=day)
    result.finished_at = now_utc()
    return result


# --- intraday -------------------------------------------------------------
@dataclass
class Intraday:
    instrument: str
    day: date
    table: pd.DataFrame          # one row per contract, position order
    path: pd.DataFrame           # every poll today: local time, contract, last
    polls: int
    first_poll: pd.Timestamp | None
    last_poll: pd.Timestamp | None
    captured: int                # contracts whose open was captured

    @property
    def empty(self) -> bool:
        return self.table.empty


def intraday(store, instrument: str, day: date | None = None) -> Intraday:
    """Today's move per contract - latest poll against the day's open.

    The open is the captured one where it exists. Where it does not - the
    app was first opened after the capture window - it falls back to the
    latest board's own last - change and says so in `open_source`: for
    the coal boards after the evening flip that fallback is the day's
    settlement, so the move reads as zero. At the weekend `day` defaults
    to Friday, the last session there is.
    """
    day = day or market_day()
    start, end = local_day_bounds(day)
    polls = store.sql(
        "SELECT scraped_at, contract_month, month, symbol, last, change, "
        "       high, low, time FROM quotes "
        "WHERE instrument = ? AND scraped_at >= ? AND scraped_at < ? "
        "  AND last IS NOT NULL AND contract_month IS NOT NULL "
        "ORDER BY scraped_at", [instrument, start, end])
    columns = ["position", "contract", "contract_month", "open", "last", "move",
               "move_pct", "high", "low", "time", "open_source"]
    if polls.empty:
        return Intraday(instrument, day, pd.DataFrame(columns=columns),
                        pd.DataFrame(columns=["local_time", "contract_month", "last"]),
                        0, None, None, 0)

    latest_at = polls["scraped_at"].max()
    latest = polls[polls["scraped_at"] == latest_at]
    table = board_opens(latest, day, polled_at=latest_at, instrument=instrument).merge(
        latest[["contract_month", "month", "high", "low", "time"]]
        .assign(contract_month=lambda f: pd.to_datetime(f["contract_month"]))
        .drop_duplicates("contract_month"),
        on="contract_month", how="left")

    captured = store.sql(
        "SELECT contract_month, open AS captured_open FROM daily_opens "
        "WHERE instrument = ? AND trade_date = ?", [instrument, day])
    if not captured.empty:
        captured["contract_month"] = pd.to_datetime(captured["contract_month"])
        table = table.merge(captured, on="contract_month", how="left")
    else:
        table["captured_open"] = float("nan")
    has_captured = table["captured_open"].notna()
    # Yahoo contracts carry the previous settlement in the snapshot itself
    # (change = last - that contract's own settle), so their open needs no
    # capture window to be trustworthy.
    fallback = ("quote" if INSTRUMENTS_BY_KEY.get(instrument) is not None
                and INSTRUMENTS_BY_KEY[instrument].source == "yahoo" else "board")
    table["open_source"] = has_captured.map({True: "captured", False: fallback})
    table["open"] = table["captured_open"].where(has_captured, table["open"])
    table["move"] = table["last"] - table["open"]
    table["move_pct"] = 100.0 * table["move"] / table["open"].where(table["open"] != 0)
    # LME copper's board gives "--" for every month; the symbol-derived
    # contract month is the only label it has.
    table["contract"] = table["month"].replace("--", pd.NA).fillna(
        table["contract_month"].dt.strftime("%b'%y"))

    path = polls[["scraped_at", "contract_month", "last"]].copy()
    path["contract_month"] = pd.to_datetime(path["contract_month"])
    path["local_time"] = [to_local(s).tz_localize(None) for s in path["scraped_at"]]

    return Intraday(
        instrument=instrument, day=day, table=table[columns],
        path=path[["local_time", "contract_month", "last"]],
        polls=int(polls["scraped_at"].nunique()),
        first_poll=to_local(polls["scraped_at"].min()),
        last_poll=to_local(latest_at),
        captured=int(has_captured.sum()),
    )


def latest_moves(store, day: date | None = None) -> dict[str, dict]:
    """Each instrument's front contract now, against the day's open.

    One query for every instrument - the watchlist asks for all 40 at
    once. The front is position 0 of the latest poll today; its open is
    the captured one where it exists, else last - change from that same
    poll. Instruments not polled today are absent. At the weekend, Friday's.
    """
    day = day or market_day()
    start, end = local_day_bounds(day)
    latest = store.sql(
        "SELECT q.instrument, q.scraped_at, q.contract_month, q.month, q.symbol, "
        "       q.last, q.change, q.time FROM quotes q "
        "JOIN (SELECT instrument, max(scraped_at) AS at FROM quotes "
        "      WHERE scraped_at >= ? AND scraped_at < ? GROUP BY instrument) m "
        "  ON q.instrument = m.instrument AND q.scraped_at = m.at "
        "WHERE q.last IS NOT NULL AND q.contract_month IS NOT NULL",
        [start, end])
    if latest.empty:
        return {}
    captured = store.sql(
        "SELECT instrument, contract_month, open FROM daily_opens WHERE trade_date = ?",
        [day])
    captured["contract_month"] = pd.to_datetime(captured["contract_month"])
    opens = {(r.instrument, r.contract_month): r.open for r in captured.itertuples()}

    moves = {}
    for key, snapshot in latest.groupby("instrument"):
        board = board_opens(snapshot, day, polled_at=snapshot["scraped_at"].iloc[0],
                            instrument=key)
        if board.empty:
            continue
        front = board.iloc[0]
        open_ = opens.get((key, front["contract_month"]), front["open"])
        move = front["last"] - open_
        label = snapshot.loc[pd.to_datetime(snapshot["contract_month"])
                             == front["contract_month"], "month"]
        moves[key] = {
            "last": float(front["last"]), "open": float(open_),
            "move": float(move),
            "move_pct": 100.0 * move / open_ if open_ else None,
            "contract": (label.iloc[0] if not label.empty and pd.notna(label.iloc[0])
                         and label.iloc[0] != "--"
                         else f"{front['contract_month']:%b'%y}"),
            "polled": to_local(snapshot["scraped_at"].iloc[0]),
        }
    return moves


def next_poll_in(last_finished: datetime | None) -> timedelta | None:
    if last_finished is None:
        return None
    due = last_finished + timedelta(minutes=POLL_MINUTES)
    return max(due - now_utc(), timedelta(0))


__all__ = ["MARKET_TZ", "OPEN_WINDOW_END", "POLL_MINUTES", "OpenCapture",
           "PollResult", "Intraday", "board_opens",
           "intraday", "latest_moves", "latest_weekday", "local_day_bounds",
           "market_closed", "market_day", "next_poll_in", "now_utc",
           "open_trade_date", "opens_frame", "poll_boards", "record_opens",
           "repair_opens", "trade_day",
           "to_local"]
