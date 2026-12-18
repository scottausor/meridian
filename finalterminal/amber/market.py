"""US market hours (NYSE), shared by both front ends."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

# NYSE full-day closures and 1pm early closes, 2026-2027.
NYSE_HOLIDAYS = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
    date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
    date(2027, 11, 25), date(2027, 12, 24),
}
NYSE_EARLY_CLOSE = {date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26)}



def market_status(now: datetime) -> str:
    d, t = now.date(), now.time()
    if now.weekday() >= 5 or d in NYSE_HOLIDAYS:
        return "US MKT CLOSED"
    close = time(13, 0) if d in NYSE_EARLY_CLOSE else time(16, 0)
    if time(9, 30) <= t < close:
        return "US MKT OPEN" + (" (early close 13:00)" if close.hour == 13 else "")
    if time(4, 0) <= t < time(9, 30):
        return "US PRE-MARKET"
    if close <= t < time(20, 0):
        return "US AFTER-HOURS"
    return "US MKT CLOSED"
