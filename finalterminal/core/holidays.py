"""The weekdays a board's exchange does not settle.

A closed exchange publishes no settlement, so the day has no open of its
own: recorded, it repeats the one before and leaves a flat day in the
history. The archive has no row for such days; since 2026-12-18 the
eSignal capture skips them too (`data/boards.record_opens`).

Which calendar a board follows was read off the archive (2021-2026), not
off the exchanges' names: TTF and JKM's boards settle on New York time
and hold still on US holidays. Full closures only - a half day settles.
"""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

from pandas.tseries.holiday import (
    AbstractHolidayCalendar, Easter, GoodFriday, Holiday, MO, DateOffset, EasterMonday, USLaborDay,
    USMartinLutherKingJr, USMemorialDay, USPresidentsDay, USThanksgivingDay,
    nearest_workday, next_monday, next_monday_or_tuesday, sunday_to_monday)
from pandas.tseries.offsets import Day

from .symbols import INSTRUMENTS_BY_KEY

_NEW_YEAR = Holiday("New Year", month=1, day=1, observance=sunday_to_monday)
_CHRISTMAS = Holiday("Christmas", month=12, day=25, observance=sunday_to_monday)

RULES = {
    "US": [_NEW_YEAR, USMartinLutherKingJr, USPresidentsDay, GoodFriday, USMemorialDay,
           Holiday("Juneteenth", month=6, day=19, start_date="2022-01-01",
                   observance=nearest_workday),
           Holiday("Independence Day", month=7, day=4, observance=nearest_workday),
           USLaborDay, USThanksgivingDay,
           Holiday("Christmas", month=12, day=25, observance=nearest_workday)],
    "ICE": [_NEW_YEAR, GoodFriday, _CHRISTMAS],
    "LME": [Holiday("New Year", month=1, day=1, observance=next_monday), GoodFriday, EasterMonday,
            Holiday("Early May", month=5, day=1, offset=DateOffset(weekday=MO(1))),
            Holiday("Spring", month=5, day=31, offset=DateOffset(weekday=MO(-1))),
            Holiday("Summer", month=8, day=31, offset=DateOffset(weekday=MO(-1))),
            Holiday("Christmas", month=12, day=25, observance=next_monday),
            Holiday("Boxing Day", month=12, day=26, observance=next_monday_or_tuesday)],
    "SGX": [_NEW_YEAR],
    # Not Carnival Monday, 24 or 31 December: the archive has most of those.
    "B3": [Holiday("New Year", month=1, day=1),
           Holiday("Carnival Tuesday", month=1, day=1, offset=[Easter(), Day(-47)]),
           GoodFriday,
           Holiday("Tiradentes", month=4, day=21), Holiday("Labour Day", month=5, day=1),
           Holiday("Corpus Christi", month=1, day=1, offset=[Easter(), Day(60)]),
           Holiday("Independence", month=9, day=7), Holiday("Aparecida", month=10, day=12),
           Holiday("All Souls", month=11, day=2), Holiday("Republic", month=11, day=15),
           Holiday("Black Awareness", month=11, day=20, start_date="2024-01-01"),
           Holiday("Christmas", month=12, day=25)],
}
_BY_EXCHANGE = {"NYMEX": "US", "COMEX": "US", "CBOT": "US", "ICE US": "US"}
_BY_KEY = {"TTF": "US", "JKM": "US"}       # boards settling on New York time


def calendar_of(instrument: str) -> str | None:
    inst = INSTRUMENTS_BY_KEY.get(instrument)
    if inst is None:
        return None
    name = _BY_KEY.get(instrument) or _BY_EXCHANGE.get(inst.exchange, inst.exchange)
    return name if name in RULES else None


@lru_cache(maxsize=None)
def _days(calendar: str, year: int) -> dict[date, str]:
    # A few days either side: an observed day can fall in the next year.
    found = AbstractHolidayCalendar(name=calendar, rules=RULES[calendar]).holidays(
        date(year, 1, 1) - timedelta(days=10), date(year, 12, 31) + timedelta(days=10),
        return_name=True)
    return {stamp.date(): name for stamp, name in found.items() if stamp.year == year}


def holiday(instrument: str, day: date) -> str | None:
    """The holiday that closes this instrument's board on `day`, or None."""
    calendar = calendar_of(instrument)
    return _days(calendar, day.year).get(day) if calendar else None
