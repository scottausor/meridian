"""Contract-month and maturity-label handling.

Two different ways of labelling a point on a forward curve coexist in
this project and must not be confused:

  * A *dated* contract - "Dec'31", symbol "AFR 31Z-ICE". This is what the
    eSignal board returns. It expires.
  * A *constant-maturity* point - "Spot", "Month+1" ... "Month+67". This
    is what the historical workbooks store: the price N months out from
    spot on a given date. It never expires, which is what makes it
    usable for seasonality and roll-yield history.

`parse_month` is carried over unchanged from the original utils.py.
"""
import re
from datetime import datetime

import pandas as pd

# Standard futures month codes.
MONTH_CODES = {
    "F": 1, "G": 2, "H": 3, "J": 4, "K": 5, "M": 6,
    "N": 7, "Q": 8, "U": 9, "V": 10, "X": 11, "Z": 12,
}
CODE_BY_MONTH = {v: k for k, v in MONTH_CODES.items()}

# eSignal uses two orderings, and both appear in this project's boards:
#   year-then-code  "AFR 31Z-ICE", "OCD 26U-LME"
#   code-then-year  "TTF V26", "JKM V26", "TIO Q26=1"
# Copper depends on this: its board leaves the month column as "--", so the
# symbol is the only place the contract month exists.
_SYMBOL_YEAR_FIRST = re.compile(r"^\s*([A-Z]+)\s*(\d{2})([FGHJKMNQUVXZ])(?![A-Z0-9])")
_SYMBOL_CODE_FIRST = re.compile(r"^\s*([A-Z]+)\s+([FGHJKMNQUVXZ])(\d{2})(?![A-Z0-9])")


def parse_month(month_str: str):
    """Parse a contract month like "Mar'26" into a Timestamp (1st of month)."""
    try:
        return pd.Timestamp(datetime.strptime(month_str.strip(), "%b'%y"))
    except (ValueError, AttributeError):
        return pd.NaT


def parse_esignal_symbol(symbol: str):
    """Parse an eSignal contract symbol into (root, Timestamp of month).

    Handles both orderings - "AFR 31Z-ICE" and "TTF V26". Returns
    (None, NaT) when the symbol matches neither, which happens for cash
    and index rows on some boards.
    """
    if not isinstance(symbol, str):
        return None, pd.NaT

    match = _SYMBOL_YEAR_FIRST.match(symbol)
    if match is not None:
        root, yy, code = match.groups()
    else:
        match = _SYMBOL_CODE_FIRST.match(symbol)
        if match is None:
            return None, pd.NaT
        root, code, yy = match.groups()

    return root, pd.Timestamp(year=2000 + int(yy), month=MONTH_CODES[code], day=1)


def maturity_rank(label: str) -> int:
    """Sort key for a constant-maturity label. "Spot" is 0, "Month+N" is N.

    Unrecognised labels sort last (999) rather than raising, so a stray
    row in a workbook cannot break a whole curve load. That includes a
    blank label cell, which pandas 3 hands over as a float NaN rather
    than text; and surrounding spaces are ignored, since "Spot " typed
    by hand plainly means Spot.
    """
    if not isinstance(label, str):
        return 999
    label = label.strip()
    if label == "Spot":
        return 0
    if label.startswith("Month+"):
        try:
            return int(label.removeprefix("Month+"))
        except ValueError:
            return 999
    return 999


def maturity_label(rank: int) -> str:
    """Inverse of `maturity_rank`."""
    return "Spot" if rank == 0 else f"Month+{rank}"


def parse_tenor_token(token: str) -> int | None:
    """Read a tenor out of a command argument, or None if it is not one.

    Accepts SPOT, CASH, M0, M12 and MONTH+12. A bare number is
    deliberately *not* a tenor: on the HIST command line a bare number
    means a lookback in years, so a tenor has to be written `M12`.
    """
    if not isinstance(token, str):
        return None
    text = token.strip().upper()
    if text in ("SPOT", "CASH"):
        return 0
    if text.startswith("MONTH+"):
        text = "M" + text.removeprefix("MONTH+")
    if text.startswith("M") and text[1:].isdigit():
        return int(text[1:])
    return None
