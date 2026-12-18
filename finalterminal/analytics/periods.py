"""HIST's windows: 1M 3M 6M YTD 1Y 2Y 5Y ALL, or a range of dates.

A window is measured back from the series' own last date, not from
today - a monthly price (phosphate rock) or a market shut for a holiday
still shows a full month. On the command line:

    API4 HIST 3M                    the last three months
    API4 HIST YTD                   since 1 January of the last date's year
    API4 HIST 10Y   API4 HIST 18M   any number of years or months
    API4 HIST 5                     a bare number is years, as before
    API4 HIST 2020-01-01 2022-12-31 a range; one date runs to the end
    API4 HIST ALL                   the whole history

The chart always holds the whole history (a 200-week average needs it)
and opens on the window; the statistics are the window's.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pandas as pd

PERIODS = ("1M", "3M", "6M", "YTD", "1Y", "2Y", "5Y", "ALL")
_SPAN = re.compile(r"^(\d{1,3})([MY])$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Period:
    code: str                                  # "3M", "YTD", "ALL", "10Y" ... or "RANGE"
    start: pd.Timestamp | None = None          # RANGE only
    end: pd.Timestamp | None = None            # RANGE only; None runs to the last date

    @property
    def label(self) -> str:
        if self.code != "RANGE":
            return self.code
        end = f"{self.end:%Y-%m-%d}" if self.end is not None else "end"
        return f"{self.start:%Y-%m-%d} to {end}"

    def bounds(self, first, last) -> tuple[pd.Timestamp, pd.Timestamp]:
        """[start, end] of the window for a series running first..last."""
        first, last = pd.Timestamp(first), pd.Timestamp(last)
        if self.code == "ALL":
            return first, last
        if self.code == "RANGE":
            start = max(first, self.start) if self.start is not None else first
            end = min(last, self.end) if self.end is not None else last
            return start, end
        if self.code == "YTD":
            return max(first, pd.Timestamp(last.year, 1, 1)), last
        number, unit = _SPAN.match(self.code).groups()
        offset = (pd.DateOffset(months=int(number)) if unit == "M"
                  else pd.DateOffset(years=int(number)))
        return max(first, last - offset), last

    def to_setting(self) -> str:
        if self.code != "RANGE":
            return self.code
        end = f"{self.end:%Y-%m-%d}" if self.end is not None else ""
        return f"{self.start:%Y-%m-%d}:{end}"


def parse_period(tokens) -> Period | None:
    """The window a command's arguments ask for, or None if they don't."""
    dates = []
    for token in tokens or ():
        text = str(token).strip().upper()
        if text in PERIODS or _SPAN.match(text):
            return Period(text)
        if text.isdigit() and 0 < int(text) < 100:
            return Period(f"{int(text)}Y")          # `HIST 5`, as it always meant
        if _DATE.match(text):
            try:
                dates.append(pd.Timestamp(text))
            except ValueError:
                continue
    if dates:
        dates = sorted(dates[:2])
        return Period("RANGE", dates[0], dates[1] if len(dates) > 1 else None)
    return None


def from_setting(text) -> Period | None:
    """A period saved by `to_setting` back, or None for anything else."""
    if not text:
        return None
    text = str(text)
    if ":" in text:
        start, _, end = text.partition(":")
        try:
            return Period("RANGE", pd.Timestamp(start), pd.Timestamp(end) if end else None)
        except ValueError:
            return None
    return parse_period([text])


def window(frame: pd.DataFrame, period: Period | None) -> tuple[pd.DataFrame, pd.Timestamp | None,
                                                                 pd.Timestamp | None]:
    """The rows of a (date, ...) frame inside the period, and its bounds."""
    if frame.empty or period is None or period.code == "ALL":
        return frame, None, None
    dates = pd.to_datetime(frame["date"])
    start, end = period.bounds(dates.min(), dates.max())
    inside = frame[(dates >= start) & (dates <= end)].reset_index(drop=True)
    return inside, start, end
