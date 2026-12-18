"""Instrument registry.

Ported from the original `instruments.py` (now in `0ld/`). The eSignal symbol mappings
are the hard-won part and are carried over unchanged, then enriched with
the metadata the netback, CV and spread engines need.

Only instruments with a working data source are listed. Every URL here
was fetched and parsed before being added.

Two things to know about the keys:

  * **Granularity gets its own key.** AFR, AFRQ and AFRY all publish a
    row labelled "Jan'27" at different prices (121.20 / 120.93 / 119.23
    on 2026-08-31), because the quarterly and yearly strips label a
    period by its first month. The store's quote key is
    (instrument, scraped_at, month), so sharing a key would silently
    collapse three different contracts into one.
  * **`cv_kcal_nar` is None for anything that is not coal.** Crude is
    priced per barrel and gas per MMBtu or MWh, so a calorific basis is
    meaningless there and the CV paths skip those instruments.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Instrument:
    key: str                    # DB key and command-bar ticker
    name: str                   # display name
    source: str                 # connector registry key
    url: str

    exchange: str = "ICE"
    currency: str = "USD"
    unit: str = "MT"            # price is per this unit
    cv_kcal_nar: float | None = 6000.0   # None when not coal
    incoterm: str = ""
    port: str = ""
    region: str = ""
    asset_class: str = "coal"
    granularity: str = "monthly"         # monthly | quarterly | yearly
    aliases: tuple[str, ...] = field(default_factory=tuple)
    # Multiply a price by this to get it per metric tonne, in
    # `tonne_currency`. None where a tonne is not the unit the market
    # thinks in (a troy ounce of gold) or needs a density to reach (a
    # gallon of gasoline).
    tonne_factor: float | None = None
    tonne_currency: str = ""

    @property
    def is_coal(self) -> bool:
        return self.asset_class == "coal"

    @property
    def has_curve(self) -> bool:
        """False for front-month-only series, where CRV would be one point,
        and for a monthly reference price with no futures at all."""
        return self.source not in ("yahoo", "worldbank")

    @property
    def is_monthly_price(self) -> bool:
        """One price a month (a month's average), not a daily settlement."""
        return self.source == "worldbank"

    @property
    def per_tonne(self) -> tuple[float, str] | None:
        """(factor, currency) turning this instrument's price into /tonne."""
        if self.unit.upper() in ("MT", "T", "TONNE"):
            return 1.0, self.currency
        if self.tonne_factor:
            return self.tonne_factor, self.tonne_currency or self.currency
        return None

    @property
    def converts_to_tonne(self) -> bool:
        """True when a per-tonne figure adds something - not already /t."""
        return self.per_tonne is not None and self.per_tonne[0] != 1.0

    @property
    def spread_family(self) -> str:
        """Instruments it is meaningful to spread against each other.

        Gas and LNG share a family because JKM against Henry Hub is a
        real trade - the Atlantic-to-Pacific LNG arb. Coal against
        copper is arithmetically fine (both USD/MT) but is not a spread
        anyone runs, so the families keep them apart.
        """
        return "gas" if self.asset_class in ("gas", "lng") else self.asset_class

    @property
    def price_unit(self) -> str:
        return f"{self.currency}/{self.unit}"


def _yahoo(key: str, name: str, ticker: str, currency: str, unit: str,
           asset_class: str, exchange: str, tonne_basis: str | None,
           aliases: tuple[str, ...]) -> Instrument:
    """A Yahoo Finance continuous front-month series.

    `url` carries the Yahoo ticker - it is what the connector fetches.
    The ticker itself is also an alias, so `GC=F HIST` works as typed.
    `tonne_basis` names the conversion in core.units.PER_TONNE_FACTOR;
    "USc" prices (Yahoo reports the grains, softs and soy oil in US
    cents - its currency code is USX) are brought to dollars there too.
    """
    from .units import PER_TONNE_FACTOR

    factor = None
    if tonne_basis:
        factor = PER_TONNE_FACTOR[tonne_basis] * (0.01 if currency == "USc" else 1.0)
    return Instrument(
        key=key, name=name, source="yahoo", url=ticker, exchange=exchange,
        currency=currency, unit=unit, cv_kcal_nar=None,
        region="Northwest Europe" if key == "TTF.Y" else "US",
        asset_class=asset_class, aliases=(ticker, *aliases),
        tonne_factor=factor, tonne_currency="USD" if factor else "",
    )


def _esignal_future(key: str, name: str, query: str, currency: str, unit: str,
                    asset_class: str, exchange: str, region: str, tonne_basis: str | None,
                    aliases: tuple[str, ...]) -> Instrument:
    """A futures board on eSignal's quote page - the whole listed curve."""
    from .units import PER_TONNE_FACTOR

    factor = None
    if tonne_basis:
        factor = PER_TONNE_FACTOR[tonne_basis] * (0.01 if currency == "USc" else 1.0)
    return Instrument(
        key=key, name=name, source="esignal",
        url=f"https://quotes.esignal.com/esignalprod/quote.action?{query}",
        exchange=exchange, currency=currency, unit=unit, cv_kcal_nar=None, region=region,
        asset_class=asset_class, aliases=aliases, tonne_factor=factor,
        tonne_currency="USD" if factor else "")


def _coal_strip(base_key: str, base_name: str, root: str, port: str,
                 region: str, incoterm: str, aliases: tuple[str, ...]):
    """The monthly, quarterly and yearly boards for one coal index."""
    url = "https://quotes.esignal.com/esignalprod/quote.action?symbol={}-ICE"
    return [
        Instrument(key=base_key, name=f"{base_name} (monthly)", source="esignal",
                   url=url.format(root), port=port, region=region,
                   incoterm=incoterm, granularity="monthly",
                   aliases=(root, *aliases)),
        Instrument(key=f"{base_key}Q", name=f"{base_name} (quarterly)",
                   source="esignal", url=url.format(f"{root}Q"), port=port,
                   region=region, incoterm=incoterm, granularity="quarterly",
                   aliases=(f"{root}Q",)),
        Instrument(key=f"{base_key}Y", name=f"{base_name} (yearly)",
                   source="esignal", url=url.format(f"{root}Y"), port=port,
                   region=region, incoterm=incoterm, granularity="yearly",
                   aliases=(f"{root}Y",)),
    ]


INSTRUMENTS = [
    # --- Coal: monthly / quarterly / yearly strips ----------------------
    *_coal_strip("API4", "API4 - Richards Bay Coal", "AFR", "Richards Bay",
                 "South Africa", "FOB", ("RB", "RICHARDSBAY")),
    *_coal_strip("API2", "API2 - ARA Coal", "ATW", "ARA",
                 "Northwest Europe", "CIF", ("ARA", "ROTTERDAM")),
    *_coal_strip("GCRB", "globalCOAL Richards Bay", "GCF", "Richards Bay",
                 "South Africa", "FOB", ("GCRICHARDSBAY",)),
    *_coal_strip("NEWC", "Newcastle Coal", "NCF", "Newcastle",
                 "Australia", "FOB", ("NEWCASTLE", "GCNEWC")),

    # --- Bulks -----------------------------------------------------------
    Instrument(
        key="TIO", name="Iron Ore 62% Fe CFR China", source="esignal",
        url="https://quotes.esignal.com/esignalprod/quote.action?symbol=TIO%3D1",
        exchange="SGX", currency="USD", unit="MT", cv_kcal_nar=None,
        incoterm="CFR", port="Qingdao", region="China",
        asset_class="iron_ore", aliases=("IRONORE", "IO", "FE62"),
    ),
    Instrument(
        key="CU", name="Copper LME 3-month", source="esignal",
        url="https://quotes.esignal.com/esignalprod/quote.action?symbol=OCD-LME",
        exchange="LME", currency="USD", unit="MT", cv_kcal_nar=None,
        region="Global", asset_class="metals", aliases=("COPPER", "OCD"),
    ),

    # --- Crude -----------------------------------------------------------
    Instrument(
        key="BRN", name="Brent Crude", source="esignal",
        url="https://quotes.esignal.com/esignalprod/quote.action?symbol=BRN-ICE",
        exchange="ICE", currency="USD", unit="bbl", cv_kcal_nar=None,
        region="North Sea", asset_class="crude", aliases=("BRENT",),
    ),
    # NYMEX since 2026-10-16 (was ICE's WBS): Scott wanted NYMEX, and its
    # history is longer - CL1 from 1985 on Bloomberg, ICE's from 2006.
    # The two settle alike except the day before NYMEX's expiry, when
    # ICE's contract has already stopped. `?symbol=CL=1`, like Henry Hub's.
    Instrument(
        key="WTI", name="WTI Crude", source="esignal",
        url="https://quotes.esignal.com/esignalprod/quote.action?symbol=CL%3D1",
        exchange="NYMEX", currency="USD", unit="bbl", cv_kcal_nar=None,
        region="US", asset_class="crude", aliases=("CL", "NYMEXWTI"),
    ),

    # --- Gas and LNG -----------------------------------------------------
    # Henry Hub deliberately uses ?symbol=NG=1, not ?s=NG: the search
    # endpoint returns NOVAGOLD RESOURCES INC (NYSE ticker NG) as its
    # first row, which would be stored as a gas price.
    Instrument(
        key="HH", name="Henry Hub Natural Gas", source="esignal",
        url="https://quotes.esignal.com/esignalprod/quote.action?symbol=NG%3D1",
        exchange="NYMEX", currency="USD", unit="MMBtu", cv_kcal_nar=None,
        region="US", asset_class="gas", aliases=("HENRYHUB", "NATGAS", "NG"),
    ),
    Instrument(
        key="TTF", name="Dutch TTF Natural Gas", source="esignal",
        url="https://quotes.esignal.com/esignalprod/quote.action?s=TTF",
        exchange="ICE", currency="EUR", unit="MWh", cv_kcal_nar=None,
        region="Northwest Europe", asset_class="gas", aliases=("DUTCHTTF",),
    ),
    Instrument(
        key="JKM", name="LNG Japan/Korea Marker", source="esignal",
        url="https://quotes.esignal.com/esignalprod/quote.action?s=JKM",
        exchange="ICE", currency="USD", unit="MMBtu", cv_kcal_nar=None,
        region="North Asia", asset_class="lng", aliases=("LNG",),
    ),

    # --- Yahoo Finance continuous front months --------------------------
    # Daily history back to 2000 (Brent 2007, TTF 2017), one price per day:
    # the front contract, as "Spot" - the archive's own convention. The
    # four that eSignal also covers are separate instruments suffixed .Y,
    # because Yahoo's are the NYMEX listings and roll on different days
    # (Brent's BZ=F rolled on 2026-09-29, a -7.8% step that is not a move).
    # See data/connectors/yahoo_history.py for how closes become opens.
    *[_yahoo(*spec) for spec in (
        # key      name                          ticker    ccy    unit        asset class    exchange  per-tonne         aliases
        ("BRN.Y", "Brent Crude (NYMEX, Yahoo)", "BZ=F", "USD", "bbl", "crude", "NYMEX", None, ("BZ",)),
        ("WTI.Y", "WTI Crude (NYMEX, Yahoo)", "CL=F", "USD", "bbl", "crude", "NYMEX", None, ()),
        ("TTF.Y", "Dutch TTF Gas (NYMEX, Yahoo)", "TTF=F", "EUR", "MWh", "gas", "NYMEX", None, ()),
        ("HH.Y", "Henry Hub Gas (NYMEX, Yahoo)", "NG=F", "USD", "MMBtu", "gas", "NYMEX", None, ()),
        ("HO", "Heating Oil (NY Harbor ULSD)", "HO=F", "USD", "gal", "oil_products", "NYMEX", None, ("HEATINGOIL", "ULSD")),
        ("RBOB", "RBOB Gasoline", "RB=F", "USD", "gal", "oil_products", "NYMEX", None, ("GASOLINE",)),
        ("GOLD", "Gold", "GC=F", "USD", "troy oz", "precious", "COMEX", None, ("XAU",)),
        ("SILVER", "Silver", "SI=F", "USD", "troy oz", "precious", "COMEX", None, ("XAG",)),
        ("PLAT", "Platinum", "PL=F", "USD", "troy oz", "precious", "NYMEX", None, ("PLATINUM", "XPT")),
        ("PALL", "Palladium", "PA=F", "USD", "troy oz", "precious", "NYMEX", None, ("PALLADIUM", "XPD")),
        ("HG", "Copper (COMEX)", "HG=F", "USD", "lb", "metals", "COMEX", "lb", ("COMEXCOPPER",)),
        ("CORN", "Corn", "ZC=F", "USc", "bu", "grains", "CBOT", "bu corn", ()),
        ("OATS", "Oats", "ZO=F", "USc", "bu", "grains", "CBOT", "bu oats", ("OAT", "ZO")),
        ("WHEAT", "KC HRW Wheat (Kansas City)", "KE=F", "USc", "bu", "grains", "CBOT", "bu wheat", ("KE", "HRW", "KCWHEAT")),
        ("RICE", "Rough Rice", "ZR=F", "USD", "cwt", "grains", "CBOT", "cwt", ("ROUGHRICE", "ZR")),
        ("SOYMEAL", "Soybean Meal", "ZM=F", "USD", "short ton", "oilseeds", "CBOT", "short ton", ("MEAL",)),
        ("SOYOIL", "Soybean Oil", "ZL=F", "USc", "lb", "oilseeds", "CBOT", "lb", ("BEANOIL",)),
        ("SOY", "Soybeans", "ZS=F", "USc", "bu", "oilseeds", "CBOT", "bu soybeans", ("SOYBEAN", "SOYBEANS", "BEANS")),
        ("COCOA", "Cocoa", "CC=F", "USD", "MT", "softs", "ICE US", None, ()),
        ("COFFEE", "Coffee (Arabica)", "KC=F", "USc", "lb", "softs", "ICE US", "lb", ("KC", "ARABICA")),
        ("SUGAR", "Sugar No. 11", "SB=F", "USc", "lb", "softs", "ICE US", "lb", ("SB", "SUGAR11")),
    )],

    # --- eSignal futures boards: metals and ags (added 2026-10-02) -------
    # The whole curve and intraday moves. Nine are the same exchange
    # contracts as a Yahoo series above and are its board twin (see
    # MARKET_TWINS): one instrument on screen, two sources underneath.
    # CBOT wheat (SRW), B3 coffee and aluminium have no Yahoo twin - the
    # Yahoo wheat is Kansas City HRW, the Yahoo coffee ICE's Coffee "C".
    # The `?s=` search pages also list a stock of the same ticker (Planet
    # Labs on PL, Zscaler on ZS ...); the connector drops it.
    *[_esignal_future(*spec) for spec in (
        # key    name                           query              ccy    unit         class        exchange  region    per-tonne      aliases
        ("GC", "Gold (COMEX)", "s=gc", "USD", "troy oz", "precious", "COMEX", "US", None, ()),
        ("SI", "Silver (COMEX)", "s=si", "USD", "troy oz", "precious", "COMEX", "US", None, ()),
        ("PL", "Platinum (NYMEX)", "s=pl", "USD", "troy oz", "precious", "NYMEX", "US", None, ()),
        ("PA", "Palladium (NYMEX)", "s=pa", "USD", "troy oz", "precious", "NYMEX", "US", None, ()),
        ("ALI", "Aluminium (COMEX)", "symbol=ALI", "USD", "MT", "metals", "COMEX", "Global", None,
         ("ALUMINIUM", "ALUMINUM", "ALU")),
        ("CC", "Cocoa (ICE US)", "symbol=CC", "USD", "MT", "softs", "ICE US", "Global", None, ()),
        ("ICF", "Arabica Coffee (B3 Brazil)", "symbol=ICF-BMF", "USD", "60kg bag", "softs", "B3",
         "Brazil", "bag 60kg", ("B3COFFEE", "BRCOFFEE", "COFFEEB3")),
        ("ZC", "Corn (CBOT)", "s=zc", "USc", "bu", "grains", "CBOT", "US", "bu corn", ()),
        ("ZW", "Wheat (CBOT SRW)", "s=zw", "USc", "bu", "grains", "CBOT", "US", "bu wheat",
         ("SRW", "CBOTWHEAT", "CHICAGOWHEAT")),
        ("ZS", "Soybeans (CBOT)", "s=zs", "USc", "bu", "oilseeds", "CBOT", "US", "bu soybeans", ()),
        ("ZM", "Soybean Meal (CBOT)", "s=zm", "USD", "short ton", "oilseeds", "CBOT", "US",
         "short ton", ()),
        ("ZL", "Soybean Oil (CBOT)", "s=zl", "USc", "lb", "oilseeds", "CBOT", "US", "lb", ()),
    )],

    # --- Monthly reference prices: no futures market (added 2026-10-02) -----
    # The World Bank Pink Sheet's monthly average, back to 1960 - see
    # data/worldbank.py. `url` names the column in the sheet.
    Instrument(
        key="PR", name="Phosphate Rock (North Africa)", source="worldbank",
        url="Phosphate rock", exchange="World Bank", currency="USD", unit="MT",
        cv_kcal_nar=None, incoterm="FOB", region="North Africa",
        asset_class="fertilizers", aliases=("PHOSPHATE", "PHOSROCK", "PHOSPHATEROCK")),
]

# The same exchange contracts from two sources: the Yahoo front-month
# series (history to 2000) and the eSignal board (curve, intraday). Shown
# as one instrument - the Yahoo key, the name Scott types - with CRV, DAY
# and MON drawn from the board and HIST / SEAS from either (a toggle,
# Yahoo by default). Their data is never mixed: each keeps its own key.
MARKET_TWINS = {"GOLD": "GC", "SILVER": "SI", "PLAT": "PL", "PALL": "PA", "COCOA": "CC",
                "CORN": "ZC", "SOY": "ZS", "SOYMEAL": "ZM", "SOYOIL": "ZL"}
TWIN_OF = {board: listed for listed, board in MARKET_TWINS.items()}

INSTRUMENTS_BY_KEY = {inst.key: inst for inst in INSTRUMENTS}

_ALIAS_INDEX = {
    alias.upper(): inst
    for inst in INSTRUMENTS
    for alias in (inst.key, *inst.aliases)
}


def resolve(ticker: str) -> Instrument | None:
    """Look up an instrument by key or alias, case-insensitively.

    The command bar accepts `API4`, `AFR` or `RICHARDSBAY` for the same
    thing, so parsing never has to care which the user typed.
    """
    if not ticker:
        return None
    return _ALIAS_INDEX.get(ticker.strip().upper())


def by_asset_class(asset_class: str) -> list[Instrument]:
    return [i for i in INSTRUMENTS if i.asset_class == asset_class]


def monthly_instruments() -> list[Instrument]:
    """The monthly boards - the sensible default for the watchlist."""
    return [i for i in INSTRUMENTS if i.granularity == "monthly"]


def listed_instruments() -> list[Instrument]:
    """What the picker and the watchlist list: each market once.

    The coal indices' quarterly and yearly boards (API4Q, API4Y, ...) are
    reached from their index - DAY's tenor selector, CRV's contract
    summary - or typed as tickers; listing all three per index tripled the
    coal rows for no extra information. Likewise a board twin (GC behind
    GOLD) is reached through its market.
    """
    return [i for i in monthly_instruments() if i.key not in TWIN_OF]


def market_pair(key: str) -> tuple[str, str] | None:
    """(Yahoo key, board key) for a market with both sources, from either."""
    if key in MARKET_TWINS:
        return key, MARKET_TWINS[key]
    if key in TWIN_OF:
        return TWIN_OF[key], key
    return None


def listed_key(key: str) -> str:
    """The key the picker shows for any of a market's keys: API4Q -> API4,
    GC -> GOLD."""
    base = board_family(key).get("M", key)
    return TWIN_OF.get(base, base)


def board_family(key: str) -> dict[str, str]:
    """{"M": monthly, "Q": quarterly, "Y": yearly} board keys for an index,
    from any of its boards. Just {"M": key} where there is only one."""
    # A market with a board twin: its boards are the twin's (GOLD -> GC).
    key = MARKET_TWINS.get(key, key)
    inst = INSTRUMENTS_BY_KEY.get(key)
    if inst is None:
        return {}
    base = key[:-1] if (inst.granularity in ("quarterly", "yearly")
                        and key[:-1] in INSTRUMENTS_BY_KEY) else key
    family = {"M": base}
    for code in ("Q", "Y"):
        if f"{base}{code}" in INSTRUMENTS_BY_KEY:
            family[code] = f"{base}{code}"
    return family


def display_name(inst: Instrument) -> str:
    """The index's name without "(monthly)" where it stands for all its boards."""
    return inst.name.removesuffix(" (monthly)")
