"""Command grammar for the equities section.

Kept entirely separate from `core.command` so the commodity grammar is
untouched. The router tries this parser first and falls through to the
commodity one when `parse_equity` returns `None`, which it does for
anything that is not unambiguously ours.

    EQ                    the dashboard
    EQ NVDA               detail screen for Nvidia
    EQ NVDA 5Y            same, five-year chart
    EQ NVDA REFRESH       re-pull that one symbol, then show it
    EQ REFRESH            re-pull every dashboard tile
    NVDA                  bare ticker, when it is not a commodity alias

**Commodity aliases win a bare token.** `CL` stays WTI crude and `NG`
stays Henry Hub, even though Yahoo would answer both (Colgate-Palmolive
and NovaGold). The explicit `EQ CL` form reaches the equity. Anything
else would change what an existing command does, and the commodity side
is not moving.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import universe
from .service import RANGE_PRESETS

# Words that put us in the equities section explicitly.
SECTION_WORDS = {"EQ", "EQUITY", "EQUITIES", "STOCK", "STOCKS", "SHARES"}
DASHBOARD_WORDS = {"DASH", "DASHBOARD", "EQMON", "TILES"}
REFRESH_WORDS = {"REFRESH", "RELOAD", "R", "PULL"}
DETAIL_WORDS = {"DES", "INFO", "DETAIL", "QUOTE", "Q"}

RANGE_LABELS = {label for label, _, _ in RANGE_PRESETS}

FUNCTION_HELP = {
    "EQ": "Equity dashboard - every watchlist tile with price and change",
    "EQD": "Detail screen - chart, quote, company profile, fundamentals",
    "EQREFRESH": "Re-pull quotes and history from Yahoo",
}


@dataclass
class EquityCommand:
    function: str = "EQ"                    # EQ | EQD | EQREFRESH
    symbol: str | None = None
    range_label: str = "1Y"
    refresh: bool = False
    args: list[str] = field(default_factory=list)
    raw: str = ""
    error: str | None = None


def _take_range(tokens: list[str]) -> tuple[str | None, list[str]]:
    """Pull a range label out of the token list if one is present."""
    for index, token in enumerate(tokens):
        if token in RANGE_LABELS:
            return token, tokens[:index] + tokens[index + 1:]
    return None, tokens


def _take_refresh(tokens: list[str]) -> tuple[bool, list[str]]:
    for index, token in enumerate(tokens):
        if token in REFRESH_WORDS:
            return True, tokens[:index] + tokens[index + 1:]
    return False, tokens


def parse_equity(text: str, current: str | None = None,
                 default_range: str = "1Y") -> EquityCommand | None:
    """Parse an equity command, or return None if this is not one.

    `current` is the symbol already on the detail screen, so a bare
    `EQ 5Y` re-ranges what is loaded.
    """
    raw = (text or "").strip()
    if not raw:
        return None

    tokens = raw.upper().split()
    if tokens and tokens[-1] == "GO":
        tokens = tokens[:-1]
    if not tokens:
        return None

    head = tokens[0]
    explicit = head in SECTION_WORDS or head in DASHBOARD_WORDS

    if explicit:
        rest = tokens[1:]
    else:
        # A bare token only belongs to us when it is a known equity
        # ticker. `resolve(strict=True)` refuses to invent one, which is
        # what keeps arbitrary typos out of the equity branch.
        #
        # The exception is a bare range or refresh word, which is ours
        # only when an equity screen is already open - the caller passes
        # `current` to say so. That is what makes `5Y` re-range the
        # loaded chart and `R` re-pull it, without stealing those words
        # while a commodity screen has the floor.
        bare_modifier = head in RANGE_LABELS or head in REFRESH_WORDS
        if universe.resolve(head, strict=True) is None:
            if not (bare_modifier and current):
                return None
        rest = tokens

    command = EquityCommand(raw=raw, range_label=default_range)
    command.refresh, rest = _take_refresh(rest)
    found_range, rest = _take_range(rest)
    if found_range:
        command.range_label = found_range

    # Drop filler words like the DES in `EQ NVDA DES`.
    rest = [t for t in rest if t not in DETAIL_WORDS and t not in DASHBOARD_WORDS]
    command.args = rest

    if not rest:
        # `EQ` alone is the dashboard; `EQ REFRESH` refreshes it. But a
        # bare range or refresh with a symbol already loaded should stay
        # on that symbol rather than jumping back to the grid.
        if current and (found_range or (command.refresh and not explicit)):
            command.function = "EQD"
            command.symbol = current
            return command
        command.function = "EQREFRESH" if command.refresh else "EQ"
        return command

    symbol_token = rest[0]
    if head in DASHBOARD_WORDS and universe.resolve(symbol_token, strict=True) is None:
        command.error = f"unknown dashboard argument: {symbol_token}"
        return command

    equity = universe.resolve(symbol_token)
    if equity is None:
        command.error = f"unknown symbol: {symbol_token}"
        return command

    command.function = "EQD"
    # The registry's casing wins for known tickers; for an ad-hoc symbol
    # Yahoo is case-insensitive, so the uppercased token is fine.
    command.symbol = equity.symbol
    return command
