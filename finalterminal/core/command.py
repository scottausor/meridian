"""Command-bar grammar: `<TICKER> <FUNCTION> [ARGS] GO`.

Deliberately forgiving, the way a real terminal command line is: the
trailing GO is optional, case is ignored, a bare ticker opens its curve,
and a bare function re-runs on whatever instrument is loaded. Tickers
resolve through the alias table, so API4, AFR and RICHARDSBAY are one
and the same.

Spread syntax uses a hyphen between two tickers: `API2-API4 SPD`.

Fundamental series (`EUSTOR`, `DESTOR` - see core/fundamentals.py) are
tickers too, but only HIST, SEAS and FUND draw them.

Lives in `core` rather than beside a front-end because the Textual
terminal and the PySide6 desktop app parse the same grammar.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .fundamentals import is_fundamental, resolve_fundamental
from .symbols import INSTRUMENTS_BY_KEY, market_pair, resolve


def default_function(key: str) -> str:
    """What a bare ticker opens: its curve, or its history if it has none.

    The Yahoo front-month series have one price per day, so CRV would
    draw a single point; HIST is the useful screen for them - and for a
    fundamental series, which has no curve at all.
    """
    if is_fundamental(key):
        return "HIST"
    if market_pair(key) is not None:
        return "CRV"                  # a market with an eSignal board has a curve
    inst = INSTRUMENTS_BY_KEY.get(key)
    return "CRV" if inst is None or inst.has_curve else "HIST"

# function -> (canonical name, aliases)
FUNCTIONS: dict[str, tuple[str, ...]] = {
    "CRV": ("CURVE", "TERM", "FWD"),
    "HIST": ("GP", "PX", "HISTORY", "CHART"),
    "SEAS": ("SEASON", "SEASONAL"),
    "SPD": ("SPREAD", "SPREADS"),
    "NETBACK": ("NB", "ARB", "FREIGHT"),
    "DES": ("PHYS", "SPEC", "SPECS", "HP"),
    "MON": ("WATCH", "WATCHLIST", "BOARD", "Q"),
    "HELP": ("H", "KEYS", "?"),
    "QUAD": ("4", "GRID"),
    "REFRESH": ("RELOAD", "R"),
    "DAY": ("INTRADAY", "INTRA", "ID", "MOVE", "MOVES"),
    "NEWS": ("N", "TOP", "HEADLINES", "HL"),
    "FUND": ("FUNDAMENTALS", "FA", "FUNDS"),
    "SD": ("SND", "S&D", "TRADE", "FLOWS", "CUSTOMS"),
}

# Functions that are not about one instrument: a bare `NEWS` shows every
# headline rather than the loaded instrument's. `API4 NEWS` still narrows
# to coal, because the instrument was typed.
INSTRUMENT_FREE = frozenset({"NEWS", "FUND", "SD"})

# The screens that can draw a fundamental series. Anything else typed
# against one (EUSTOR CRV) is refused rather than drawn empty.
FUNDAMENTAL_FUNCTIONS = frozenset({"HIST", "SEAS", "FUND"})

_ALIAS_TO_FUNCTION = {
    alias: canonical
    for canonical, aliases in FUNCTIONS.items()
    for alias in (canonical, *aliases)
}

FUNCTION_HELP = {
    "CRV": "Forward curve, term structure, roll yield and curve shifts",
    "HIST": "Price history through time - `API4 HIST 5` for five years",
    "SEAS": "Seasonal envelope, detrended index and return distribution",
    "SPD": "Inter-hub and calendar spreads with percentile valuation",
    "NETBACK": "Freight-adjusted netbacks and lane arbitrage",
    "DES": "Contract specification and physical description",
    "MON": "Watchlist of every instrument with prompt price and structure",
    "QUAD": "Four-pane layout (terminal); opens the watchlist dock on desktop",
    "HELP": "This screen",
    "REFRESH": "Poll every eSignal board now (also runs every 5 minutes)",
    "DAY": "Intraday - every contract's move since the day's open, polled every 5 min",
    "NEWS": "Headlines - wires, commodity press, coal searches; `NEWS COAL`, `API4 NEWS`",
    "FUND": "Fundamentals - EU gas storage by country; `EUSTOR SEAS`, `DESTOR HIST NET`",
    "SD": "Supply & demand - customs trade flows as stacked bars; `SD COAL IMPORTS CHINA`",
}


@dataclass
class Command:
    function: str = "MON"
    legs: list[str] = field(default_factory=list)
    args: list[str] = field(default_factory=list)
    raw: str = ""
    error: str | None = None

    @property
    def ticker(self) -> str | None:
        return self.legs[0] if self.legs else None

    @property
    def is_spread(self) -> bool:
        return len(self.legs) > 1


def _resolve_legs(token: str) -> tuple[list[str], str | None]:
    """Split `API2-API4` into resolved instrument keys."""
    parts = [p for p in token.split("-") if p]
    keys, unknown = [], []
    for part in parts:
        inst = resolve(part) or resolve_fundamental(part)
        if inst is None:
            unknown.append(part)
        else:
            keys.append(inst.key)
    if unknown:
        return keys, f"unknown instrument: {', '.join(unknown)}"
    if len(keys) > 1 and any(is_fundamental(k) for k in keys):
        return keys, "a fundamental series cannot be spread"
    return keys, None


def _check_fundamental(cmd: Command) -> Command:
    if cmd.legs and is_fundamental(cmd.legs[0]) and cmd.function not in FUNDAMENTAL_FUNCTIONS:
        cmd.error = (f"{cmd.legs[0]} is a fundamental series - "
                     f"HIST, SEAS or FUND draw it, not {cmd.function}")
    return cmd


def parse(text: str, current: str | None = None,
          fallback: str | None = None) -> Command:
    """Parse a command line into a `Command`.

    `current` is the instrument already on screen, used when the user
    types a bare function like `SEAS`. When that is a fundamental series
    and the function cannot draw one - `CRV` typed over EU storage -
    `fallback` (the commodity last loaded) is used instead.
    """
    raw = (text or "").strip()
    cmd = Command(raw=raw)
    if not raw:
        cmd.error = "empty command"
        return cmd

    tokens = raw.upper().split()
    if tokens and tokens[-1] == "GO":
        tokens = tokens[:-1]
    if not tokens:
        cmd.error = "no command before GO"
        return cmd

    # A single token is either a function or a ticker.
    if len(tokens) == 1:
        token = tokens[0]
        if token in _ALIAS_TO_FUNCTION:
            cmd.function = _ALIAS_TO_FUNCTION[token]
            if current and cmd.function not in INSTRUMENT_FREE:
                cmd.legs = [_bare_leg(cmd.function, current, fallback)]
            return _check_fundamental(cmd)
        legs, error = _resolve_legs(token)
        if error:
            cmd.error = error
            return cmd
        cmd.legs = legs
        cmd.function = "SPD" if len(legs) > 1 else default_function(legs[0])
        return cmd

    # Otherwise: <legs> <function> [args...], or <function> <args...>
    head, *rest = tokens
    if (head in _ALIAS_TO_FUNCTION and resolve(head) is None
            and resolve_fundamental(head) is None):
        cmd.function = _ALIAS_TO_FUNCTION[head]
        cmd.args = rest
        if current and cmd.function not in INSTRUMENT_FREE:
            cmd.legs = [_bare_leg(cmd.function, current, fallback)]
        return _check_fundamental(cmd)

    legs, error = _resolve_legs(head)
    if error:
        cmd.error = error
        return cmd
    cmd.legs = legs

    function_token = rest[0] if rest else ""
    if function_token not in _ALIAS_TO_FUNCTION and len(legs) == 1 and is_fundamental(legs[0]):
        # `DESTOR NET`, `EUSTOR 5`: arguments straight after the ticker
        # go to its default screen.
        cmd.function = default_function(legs[0])
        cmd.args = rest
        return cmd
    if function_token not in _ALIAS_TO_FUNCTION:
        cmd.error = f"unknown function: {function_token or '(none)'}"
        return cmd
    cmd.function = _ALIAS_TO_FUNCTION[function_token]
    cmd.args = rest[1:]
    return _check_fundamental(cmd)


def _bare_leg(function: str, current: str, fallback: str | None) -> str:
    if is_fundamental(current) and function not in FUNDAMENTAL_FUNCTIONS and fallback:
        return fallback
    return current
