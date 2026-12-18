"""Fundamental series: what they are called on the command line.

A fundamental is a non-price series - European gas storage first - that
the HIST and SEAS screens draw the way they draw a price. This module is
only the registry (names, units, aliases), so the grammar in
`core.command` can resolve `EUSTOR` without importing a database. The
data lives in `commodex.fundamentals` and its own `fundamentals.duckdb`.

Two layers, mirroring instrument + tenor:

  * a **series** is a dataset for one region - `EUSTOR` is gas storage
    for the EU, `DESTOR` for Germany. It is the ticker.
  * a **field** is which number of it - `FULL` (% full, the default),
    `TWH`, `NET` injection ... - typed as an argument, the way `M12`
    picks a tenor: `DESTOR HIST NET`, `EUSTOR SEAS YOY TWH`.

Comparisons are differences, never percentages: storage at 71 % against
a 5-year average of 85 % is "-14 pp", which is how the market quotes it
(a "-16.5 %" of a percentage would read as a different number). A water
level is measured from an arbitrary gauge zero - Kaub read -4 cm on
30 Sep 2026 - so a percentage change of one means nothing at all.

Datasets so far: GIE AGSI+ gas storage (`EUSTOR`, `DESTOR`, ...) and the
Rhine water level at Kaub from the WSV's PEGELONLINE (`KAUB`).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Field:
    code: str               # command-line token, e.g. FULL
    column: str             # the stored field name
    name: str               # display name
    unit: str               # axis unit
    diff_unit: str          # how a difference is labelled (pp for a %)
    aliases: tuple[str, ...] = ()
    flow: bool = False      # a daily rate rather than a level
    # A percentage change means something: a stock in TWh, not a % (use
    # pp), not a flow that crosses zero, not a level from a gauge zero.
    relative: bool = False
    # Each year over its own mean (SEAS's seasonal index) means something:
    # needs a true zero, so not a water level.
    ratio: bool = True


@dataclass(frozen=True)
class Dataset:
    code: str
    name: str
    source: str
    url: str
    fields: tuple[Field, ...]
    default_field: str
    # Daily candles: the stored columns that make (open, high, low, close).
    candles: tuple[str, str, str, str] | None = None

    def field(self, code: str) -> Field:
        return next(f for f in self.fields if f.code == code)


@dataclass(frozen=True)
class Fundamental:
    key: str                # command-bar ticker, e.g. EUSTOR
    name: str               # "EU gas storage"
    dataset: str            # Dataset.code
    region: str             # the source's own region code: EU, DE, GB ...
    region_name: str
    aliases: tuple[str, ...] = field(default_factory=tuple)

    @property
    def spec(self) -> Dataset:
        return DATASETS[self.dataset]

    @property
    def fields(self) -> tuple[Field, ...]:
        return self.spec.fields


# --- GIE AGSI+ gas storage ----------------------------------------------------
# Stock fields are as at the end of the gas day (06:00 CET the next
# morning); flows are the gas day's average rate. Dated by gas-day start,
# as the portal shows them.
STORAGE_FIELDS = (
    # Not PCT: on SEAS that already means the percentile bands.
    Field("FULL", "full", "% full", "%", "pp", ("FILL", "FULLNESS", "%")),
    Field("TWH", "gas_in_storage", "Gas in storage", "TWh", "TWh",
          ("GIS", "LEVEL", "STOCK", "STOCKS", "INVENTORY", "VOLUME"), relative=True),
    Field("NET", "net_injection", "Net injection", "GWh/d", "GWh/d",
          ("NETINJ", "FLOW", "FLOWS"), flow=True),
    Field("INJ", "injection", "Injection", "GWh/d", "GWh/d", ("INJECTION",), flow=True),
    Field("WD", "withdrawal", "Withdrawal", "GWh/d", "GWh/d",
          ("WITHDRAWAL", "WDL"), flow=True),
    Field("CAP", "working_gas_volume", "Working gas capacity", "TWh", "TWh",
          ("CAPACITY", "WGV"), relative=True),
    Field("CONS", "consumption_full", "Storage as % of annual demand", "%", "pp",
          ("CONSUMPTION", "DEMAND")),
    Field("INJCAP", "injection_capacity", "Injection capacity", "GWh/d", "GWh/d",
          relative=True),
    Field("WDCAP", "withdrawal_capacity", "Withdrawal capacity", "GWh/d", "GWh/d",
          relative=True),
)

# --- WSV PEGELONLINE river gauges ------------------------------------------------
# 15-minute readings in cm above the gauge zero, kept as daily figures on
# the local (Berlin) calendar: the mean (the level the market quotes day
# to day), the low, the high and the last reading - and the first, which
# with the other three makes a daily candle. Not W for the level: on HIST
# that is the weekly interval.
LEVEL_FIELDS = (
    Field("LEVEL", "level_mean", "Water level (daily mean)", "cm", "cm",
          ("MEAN", "AVG", "WATER", "WL"), ratio=False),
    Field("LOW", "level_min", "Water level (daily low)", "cm", "cm", ("MIN",), ratio=False),
    Field("HIGH", "level_max", "Water level (daily high)", "cm", "cm", ("MAX",), ratio=False),
    Field("LAST", "level_close", "Water level (last reading)", "cm", "cm",
          ("CLOSE", "LATEST"), ratio=False),
    # Discharge only from the live feed: its history starts 31 days before
    # COMMODEX first asked (the export carries levels only).
    Field("FLOW", "discharge_mean", "Discharge (daily mean)", "m³/s", "m³/s",
          ("Q", "DISCHARGE"), relative=True),
)

DATASETS = {
    "gie_storage": Dataset(
        code="gie_storage", name="Gas storage", source="GIE AGSI+",
        url="https://agsi.gie.eu", fields=STORAGE_FIELDS, default_field="FULL"),
    "wsv_level": Dataset(
        code="wsv_level", name="River water level", source="WSV PEGELONLINE",
        url="https://www.pegelonline.wsv.de", fields=LEVEL_FIELDS, default_field="LEVEL",
        candles=("level_open", "level_max", "level_min", "level_close")),
}

# (code, name, extra aliases). The EU aggregate is AGSI's own EU total.
STORAGE_REGIONS = (
    ("EU", "EU", ("STORAGE", "GASSTORAGE", "AGSI", "EUGS")),
    ("DE", "Germany", ()),
    ("IT", "Italy", ()),
    ("FR", "France", ()),
    ("NL", "Netherlands", ()),
    ("AT", "Austria", ()),
    ("HU", "Hungary", ()),
    ("CZ", "Czech Republic", ("CZECHSTORAGE",)),
    ("SK", "Slovakia", ()),
    ("PL", "Poland", ()),
    ("ES", "Spain", ()),
    ("BE", "Belgium", ()),
    ("RO", "Romania", ()),
    ("BG", "Bulgaria", ()),
    ("HR", "Croatia", ()),
    ("DK", "Denmark", ()),
    ("LV", "Latvia", ()),
    ("PT", "Portugal", ()),
    ("SE", "Sweden", ()),
    ("IE", "Ireland", ()),
    ("GB", "United Kingdom", ("UKSTOR", "UKSTORAGE", "BRITAINSTORAGE")),
    ("UA", "Ukraine", ()),
)


def _storage(code: str, name: str, extra: tuple[str, ...]) -> Fundamental:
    compact = name.upper().replace(" ", "")
    aliases = dict.fromkeys((f"{code}STORAGE", f"{compact}STORAGE", *extra))
    return Fundamental(
        key=f"{code}STOR", name=f"{name} gas storage" if code != "EU" else "EU gas storage",
        dataset="gie_storage", region=code, region_name=name, aliases=tuple(aliases))


# (PEGELONLINE shortname, name, river, river km, aliases). Other gauges
# (Maxau, Duisburg-Ruhrort, Emmerich ...) are one line each - but the live
# feed only reaches 31 days back, so their history needs an export too.
GAUGES = (
    ("KAUB", "Kaub", "Rhine", 546.2, ("RHINE", "RHEIN", "KAUBLEVEL", "RHINELEVEL",
                                      "KAUBPEGEL", "PEGELKAUB")),
)


def _gauge(code: str, name: str, river: str, km: float, aliases: tuple[str, ...]) -> Fundamental:
    return Fundamental(key=code, name=f"{river} at {name}", dataset="wsv_level",
                       region=code, region_name=f"{name} ({river} km {km:g})",
                       aliases=aliases)


FUNDAMENTALS = ([_storage(*spec) for spec in STORAGE_REGIONS]
                + [_gauge(*spec) for spec in GAUGES])
FUNDAMENTALS_BY_KEY = {f.key: f for f in FUNDAMENTALS}

_ALIAS_INDEX = {
    alias.upper(): fund
    for fund in FUNDAMENTALS
    for alias in (fund.key, *fund.aliases)
}


def resolve_fundamental(ticker: str) -> Fundamental | None:
    if not ticker:
        return None
    return _ALIAS_INDEX.get(ticker.strip().upper())


def is_fundamental(key: str | None) -> bool:
    return bool(key) and key in FUNDAMENTALS_BY_KEY


def field_token(fund: Fundamental, token: str) -> Field | None:
    """The field an argument names, or None if it names none."""
    text = token.strip().upper()
    return next((f for f in fund.fields if text == f.code or text in f.aliases), None)


def field_from_args(fund: Fundamental, args) -> Field:
    """The field picked on the command line, else the dataset's default."""
    for token in args or ():
        found = field_token(fund, token)
        if found is not None:
            return found
    return fund.spec.field(fund.spec.default_field)
