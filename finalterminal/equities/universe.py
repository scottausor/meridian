"""The equity watchlist and how to address it.

Deliberately a separate registry from `core.symbols`. A commodity
instrument carries a port, an incoterm and a calorific value; an equity
carries none of those and instead needs a sector, a currency and the
knowledge that `^TNX` is a yield in percent rather than a price in
dollars. Forcing both through one dataclass would leave most of the
fields `None` on both sides.

Symbols are Yahoo tickers stored verbatim, including the `^` index
prefix, the `-USD` crypto suffix and the `=X` FX suffix - those are part
of the ticker, not decoration, and Yahoo will not answer without them.

Anything not listed here is still queryable: `resolve()` falls back to
building an ad-hoc `Equity` for whatever was typed, so `EQ SHEL` works
without an edit here. The registry exists to give the dashboard its
sections and to supply display names the API does not always return.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Section order is the dashboard's row order.
MAG7 = "Magnificent 7"
OTHER = "Other equities"
INDICES = "Indices"
CRYPTO = "Crypto"
FX = "FX"
SEMIS = "Tech / semiconductors"
CLOUD = "Cloud / SaaS"
DEFENCE = "AI / defense"
ENERGY = "Energy"

SECTION_ORDER = [MAG7, OTHER, INDICES, CRYPTO, FX, SEMIS, CLOUD, DEFENCE,
                 ENERGY]


@dataclass(frozen=True)
class Equity:
    symbol: str                 # Yahoo ticker, verbatim
    name: str
    section: str = OTHER
    kind: str = "equity"        # equity | index | crypto | fx | future
    currency: str = "USD"
    unit: str = ""              # "%" for yields; blank means a currency price
    note: str = ""              # shown on the detail screen when set
    aliases: tuple[str, ...] = field(default_factory=tuple)

    @property
    def has_fundamentals(self) -> bool:
        """Whether company fundamentals mean anything for this symbol.

        An index, a currency pair and a coin have no sector, no P/E and
        no employee count. The profile screen says so rather than
        drawing a table of dashes.
        """
        return self.kind == "equity"

    @property
    def display(self) -> str:
        return f"{self.symbol}  {self.name}"


UNIVERSE: list[Equity] = [
    # --- Magnificent 7 ---------------------------------------------------
    Equity("NVDA", "Nvidia", MAG7),
    Equity("AAPL", "Apple", MAG7),
    Equity("MSFT", "Microsoft", MAG7),
    Equity("GOOGL", "Alphabet", MAG7, aliases=("GOOG", "GOOGLE", "ALPHABET")),
    Equity("AMZN", "Amazon", MAG7, aliases=("AMAZON",)),
    Equity("META", "Meta Platforms", MAG7, aliases=("FB", "FACEBOOK")),
    Equity("TSLA", "Tesla", MAG7, aliases=("TESLA",)),

    # --- Other equities --------------------------------------------------
    Equity("PLTR", "Palantir", OTHER, aliases=("PALANTIR",)),
    Equity("UBER", "Uber", OTHER),
    # SpaceX is privately held and has never listed. SPCX was the ticker
    # of a SPAC (CF Acquisition Corp VIII) that has since been redeemed,
    # so Yahoo will most likely return nothing for it. Kept because it
    # was asked for, and flagged so that an empty tile reads as expected
    # rather than as a broken feed.
    Equity("SPCX", "SpaceX", OTHER, aliases=("SPACEX",),
           note="SpaceX is privately held and has no listed ordinary "
                "shares. SPCX was a since-redeemed SPAC ticker, so Yahoo "
                "will usually return no data for it. The nearest listed "
                "proxy is DXYZ (Destiny Tech100), a closed-end fund "
                "holding a SpaceX stake."),

    # --- Indices ---------------------------------------------------------
    Equity("^GSPC", "S&P 500", INDICES, kind="index",
           aliases=("SPX", "SP500", "SANDP")),
    Equity("^IXIC", "Nasdaq Composite", INDICES, kind="index",
           aliases=("NASDAQ", "COMP", "IXIC")),
    Equity("^KS11", "KOSPI", INDICES, kind="index", currency="KRW",
           aliases=("KOSPI", "KS11")),
    Equity("^N225", "Nikkei 225", INDICES, kind="index", currency="JPY",
           aliases=("NIKKEI", "N225")),
    Equity("^DJI", "Dow Jones", INDICES, kind="index",
           aliases=("DOW", "DJIA", "DJI")),
    Equity("^VIX", "Volatility Index", INDICES, kind="index", unit="pts",
           aliases=("VIX",),
           note="30-day implied volatility on S&P 500 options, quoted in "
                "annualised percentage points. It is a calculated level, "
                "not a price, and cannot be bought directly."),
    Equity("^TNX", "US 10Y Yield", INDICES, kind="index", unit="%",
           aliases=("US10Y", "TNX", "UST10Y"),
           note="Quoted as a yield in percent, not a price. A rising "
                "line means Treasury prices fell."),

    # --- Crypto ----------------------------------------------------------
    Equity("BTC-USD", "Bitcoin", CRYPTO, kind="crypto",
           aliases=("BTC", "BITCOIN")),
    Equity("ETH-USD", "Ethereum", CRYPTO, kind="crypto",
           aliases=("ETH", "ETHEREUM")),
    Equity("SOL-USD", "Solana", CRYPTO, kind="crypto",
           aliases=("SOL", "SOLANA")),
    Equity("XRP-USD", "XRP", CRYPTO, kind="crypto", aliases=("XRP", "RIPPLE")),

    # --- FX --------------------------------------------------------------
    # ZAR=X is quoted USD/ZAR - rand per dollar - so a rising line is a
    # weakening rand. EURUSD=X runs the other way, dollars per euro.
    Equity("ZAR=X", "USD/ZAR", FX, kind="fx", currency="ZAR",
           aliases=("USDZAR", "ZAR"),
           note="Rand per US dollar. A rising line is a weaker rand."),
    Equity("EURUSD=X", "EUR/USD", FX, kind="fx",
           aliases=("EURUSD", "EUR")),
    # DXY is an index level, not a rate, so it keeps index formatting.
    Equity("DX-Y.NYB", "US Dollar Index (DXY)", FX, kind="index",
           aliases=("DXY", "DOLLARINDEX", "USDX")),

    # --- Tech / semiconductors ------------------------------------------
    Equity("AMD", "AMD", SEMIS),
    Equity("MU", "Micron", SEMIS, aliases=("MICRON",)),
    Equity("AVGO", "Broadcom", SEMIS, aliases=("BROADCOM",)),
    Equity("TSM", "TSMC", SEMIS, aliases=("TSMC",)),
    Equity("QCOM", "Qualcomm", SEMIS, aliases=("QUALCOMM",)),

    # --- Cloud / SaaS ----------------------------------------------------
    Equity("CRM", "Salesforce", CLOUD, aliases=("SALESFORCE",)),
    Equity("NOW", "ServiceNow", CLOUD, aliases=("SERVICENOW",)),
    Equity("CRWD", "CrowdStrike", CLOUD, aliases=("CROWDSTRIKE",)),

    # --- AI / defense ----------------------------------------------------
    Equity("ORCL", "Oracle", DEFENCE, aliases=("ORACLE",)),
    Equity("IBM", "IBM", DEFENCE),
    Equity("RKLB", "Rocket Lab", DEFENCE, aliases=("ROCKETLAB",)),
    Equity("LMT", "Lockheed Martin", DEFENCE, aliases=("LOCKHEED",)),

    # --- Energy ----------------------------------------------------------
    Equity("XOM", "ExxonMobil", ENERGY, aliases=("EXXON", "EXXONMOBIL")),
    Equity("CVX", "Chevron", ENERGY, aliases=("CHEVRON",)),
]

BY_SYMBOL = {eq.symbol: eq for eq in UNIVERSE}

_ALIAS_INDEX = {
    alias.upper(): eq
    for eq in UNIVERSE
    for alias in (eq.symbol, *eq.aliases)
}

SYMBOLS = [eq.symbol for eq in UNIVERSE]


def _guess_kind(symbol: str) -> str:
    """Classify an unlisted symbol from Yahoo's suffix conventions."""
    upper = symbol.upper()
    if upper.startswith("^"):
        return "index"
    if upper.endswith("=X"):
        return "fx"
    if upper.endswith("=F"):
        return "future"
    if any(upper.endswith(f"-{fiat}") for fiat in ("USD", "EUR", "GBP", "USDT")):
        return "crypto"
    return "equity"


def resolve(ticker: str, strict: bool = False) -> Equity | None:
    """Look up a symbol by ticker or alias, case-insensitively.

    Falls back to an ad-hoc `Equity` for anything not in the registry, so
    arbitrary Yahoo tickers stay queryable - which is the point of the
    search box. Pass `strict=True` to get `None` instead, which is what
    the command router uses to decide whether a bare token belongs to
    equities or should be handed on to the commodity parser.
    """
    if not ticker:
        return None
    key = ticker.strip().upper()
    known = _ALIAS_INDEX.get(key)
    if known is not None or strict:
        return known
    symbol = ticker.strip()
    return Equity(symbol=symbol, name=symbol.upper(), section=OTHER,
                  kind=_guess_kind(symbol))


def sections() -> list[tuple[str, list[Equity]]]:
    """The universe grouped for the dashboard, in declaration order."""
    grouped: dict[str, list[Equity]] = {name: [] for name in SECTION_ORDER}
    for equity in UNIVERSE:
        grouped.setdefault(equity.section, []).append(equity)
    return [(name, grouped[name]) for name in SECTION_ORDER if grouped[name]]


def price_decimals(value, kind: str = "equity") -> int:
    """How many decimals a quote of this size deserves.

    Yahoo hands back everything from Bitcoin at six figures to XRP under
    a dollar, so a fixed 2dp either loses information or pads it out with
    zeros. FX is the exception that is quoted to four places regardless
    of magnitude.
    """
    if kind == "fx":
        return 4
    try:
        magnitude = abs(float(value))
    except (TypeError, ValueError):
        return 2
    if magnitude != magnitude or magnitude == 0:
        return 2
    if magnitude < 1:
        return 6
    if magnitude < 10 and kind == "crypto":
        return 4
    return 2


def format_price(value, kind: str = "equity", unit: str = "") -> str:
    """Format a quote the way its own magnitude and kind want it."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "--"
    if number != number:                       # NaN
        return "--"
    text = f"{number:,.{price_decimals(number, kind)}f}"
    return f"{text}%" if unit == "%" else text
