"""Headline topics: which markets a headline is about.

Keyword rules, not a model: every tag can be explained by the word that
triggered it, and a rule that misfires is fixed by editing one list.
Words match whole (`gold` does not fire on Goldman). Acronyms that are
also ordinary words match only in capitals - `Fed` the central bank,
not "fed up"; `ETS` the carbon market.

`instrument_topic` ties the screen to the rest of COMMODEX: `API4 NEWS`
shows coal, `BRN NEWS` oil.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Bump when a rule changes: stores tagged under an older version are
# re-tagged when next opened for writing.
TAG_VERSION = 1


@dataclass(frozen=True)
class Topic:
    code: str
    label: str
    words: tuple[str, ...]               # case-insensitive, whole words
    acronyms: tuple[str, ...] = ()       # case-sensitive, whole words


TOPICS: tuple[Topic, ...] = (
    Topic("COAL", "Coal", (
        "coal", "coking", "lignite", "richards bay", "globalcoal", "whitehaven",
        "thungela", "exxaro", "peabody", "adaro", "bumi resources", "coal india",
        "yancoal", "newcastle port"),
        ("API2", "API4", "RBCT", "NCIG")),
    Topic("OIL", "Oil", (
        "oil", "crude", "brent", "opec", "opec+", "refinery", "refineries",
        "refiner", "refiners", "refining", "gasoline", "diesel", "jet fuel",
        "fuel oil", "hormuz", "barrel", "barrels", "shale", "aramco",
        "petroleum", "oilfield", "upstream", "downstream"),
        ("WTI", "SPR", "IEA")),
    Topic("GAS", "Gas & LNG", (
        "lng", "natural gas", "gas price", "gas prices", "gas supply",
        "gas supplies", "gas storage", "gas field", "gas fields",
        "gas exports", "gas imports", "gas pipeline", "henry hub", "gazprom",
        "regasification", "gas demand", "gas market"),
        ("TTF", "JKM", "NBP")),
    Topic("POWER", "Power & carbon", (
        "electricity", "power price", "power prices", "power market",
        "power markets", "power plant", "power plants", "power station",
        "power stations", "power grid", "grid", "nuclear", "renewable",
        "renewables", "solar", "wind farm", "wind farms", "wind power",
        "offshore wind", "blackout", "blackouts", "hydropower",
        "carbon price", "carbon prices", "carbon market", "emissions trading",
        "energy transition", "utility", "utilities"),
        ("ETS", "EUA", "EUAs")),
    Topic("METALS", "Metals", (
        "copper", "aluminium", "aluminum", "nickel", "zinc", "iron ore",
        "steel", "steelmaker", "steelmakers", "lithium", "cobalt",
        "rare earth", "rare earths", "bauxite", "alumina", "manganese",
        "uranium", "base metal", "base metals", "smelter", "smelters",
        "smelting", "graphite", "battery metals", "critical minerals"),
        ("LME", "SHFE")),
    Topic("PRECIOUS", "Precious", (
        "gold", "silver", "platinum", "palladium", "bullion",
        "precious metal", "precious metals"),
        ()),
    Topic("AGS", "Agriculture", (
        "wheat", "corn", "maize", "soybean", "soybeans", "soy", "soymeal",
        "cocoa", "coffee", "sugar", "grain", "grains", "palm oil", "cotton",
        "fertiliser", "fertilizer", "fertilisers", "fertilizers", "rice",
        "cattle", "livestock", "crop", "crops", "harvest", "farmers"),
        ("USDA", "CBOT")),
    Topic("SHIPPING", "Shipping", (
        "shipping", "freight", "capesize", "panamax", "supramax", "handysize",
        "dry bulk", "drybulk", "bulk carrier", "bulk carriers", "baltic dry",
        "tanker", "tankers", "container ship", "container ships", "vessel",
        "vessels", "suez canal", "panama canal", "red sea", "shipowner",
        "shipowners", "charter rates", "freight rates", "port congestion",
        "shipyard", "shipyards"),
        ("VLCC", "VLCCs", "BDI")),
    Topic("MINING", "Mining", (
        "mine", "mines", "miner", "miners", "mining", "bhp", "rio tinto",
        "anglo american", "glencore", "vale", "freeport", "fortescue",
        "teck", "newmont", "barrick", "south32", "tailings", "ore",
        "orebody", "exploration", "mineral", "minerals"),
        ()),
    Topic("MACRO", "Macro", (
        "federal reserve", "inflation", "interest rate", "interest rates",
        "rate cut", "rate cuts", "rate hike", "rate hikes", "bond yields",
        "treasury yields", "treasuries", "recession", "tariff", "tariffs",
        "dollar", "jobs report", "payrolls", "unemployment", "central bank",
        "central banks", "stimulus", "trade war", "trade deal", "economy",
        "economic growth", "stagflation", "bond market", "yields"),
        ("Fed", "ECB", "BoE", "BOJ", "BoJ", "PBOC", "PBoC", "CPI", "GDP", "PMI",
         "PCE", "JOLTS", "FOMC", "IMF")),
    Topic("CHINA", "China", (
        "china", "chinese", "beijing", "shanghai", "shenzhen", "yuan",
        "renminbi", "xi jinping", "hong kong", "guangdong", "evergrande"),
        ("Xi", "PBOC", "PBoC", "CCP")),
    Topic("GEO", "Geopolitics", (
        "iran", "iranian", "israel", "israeli", "gaza", "russia", "russian",
        "ukraine", "ukrainian", "sanctions", "sanction", "hormuz", "red sea",
        "houthi", "houthis", "war", "missile", "missiles", "middle east",
        "venezuela", "north korea", "taiwan", "coup", "ceasefire",
        "drone attack", "drone strike", "military"),
        ("NATO",)),
)

TOPICS_BY_CODE = {t.code: t for t in TOPICS}
# The markets COMMODEX trades: what the COMMODITIES filter means.
COMMODITY_TOPICS = ("COAL", "OIL", "GAS", "POWER", "METALS", "PRECIOUS", "AGS",
                    "SHIPPING", "MINING")
ALL = "ALL"
COMMODITIES = "COMMODITIES"

# Typed filters: `NEWS GAS`, `NEWS LNG`, `NEWS GEO`, ...
_TOPIC_ALIASES = {
    "COMMODITY": COMMODITIES, "COMMODITIES": COMMODITIES, "COMMOD": COMMODITIES,
    "CMDTY": COMMODITIES, "ALL": ALL,
    "COAL": "COAL", "OIL": "OIL", "CRUDE": "OIL", "GAS": "GAS", "LNG": "GAS",
    "POWER": "POWER", "CARBON": "POWER", "ELECTRICITY": "POWER",
    "METALS": "METALS", "METAL": "METALS", "BASE": "METALS",
    "PRECIOUS": "PRECIOUS", "AGS": "AGS", "AG": "AGS", "AGRI": "AGS",
    "GRAINS": "AGS", "SOFTS": "AGS", "SHIPPING": "SHIPPING", "FREIGHT": "SHIPPING",
    "MINING": "MINING", "MINERS": "MINING", "MACRO": "MACRO", "RATES": "MACRO",
    "CHINA": "CHINA", "GEO": "GEO", "GEOPOLITICS": "GEO", "WAR": "GEO",
}



def topic_codes(name: str) -> tuple[str, ...]:
    """The codes a topic name stands for - its code, its label ("Gas & LNG")
    or a typed alias; () if it names none."""
    wanted = name.strip().upper()
    for t in TOPICS:
        if wanted in (t.code, t.label.upper()):
            return (t.code,)
    code = _TOPIC_ALIASES.get(wanted)
    if code == COMMODITIES:
        return COMMODITY_TOPICS
    return (code,) if code in TOPICS_BY_CODE else ()


# Instrument asset class -> the topic its news is filed under.
_ASSET_CLASS_TOPIC = {
    "coal": "COAL", "crude": "OIL", "oil_products": "OIL", "gas": "GAS",
    "lng": "GAS", "iron_ore": "METALS", "metals": "METALS",
    "precious": "PRECIOUS", "grains": "AGS", "oilseeds": "AGS", "softs": "AGS",
}


def _compile(topic: Topic) -> re.Pattern:
    words = "|".join(re.escape(w) for w in sorted(topic.words, key=len, reverse=True))
    parts = [rf"(?i:(?<![\w-])(?:{words})(?![\w-]))"] if words else []
    if topic.acronyms:
        acronyms = "|".join(re.escape(a) for a in topic.acronyms)
        parts.append(rf"(?<![\w-])(?:{acronyms})(?![\w-])")
    return re.compile("|".join(parts))


_PATTERNS = [(t.code, _compile(t)) for t in TOPICS]


def tag(*texts: str | None) -> list[str]:
    """Topic codes a headline (and its summary) touch, in TOPICS order."""
    text = " ".join(t for t in texts if t)
    return [code for code, pattern in _PATTERNS if pattern.search(text)]


def resolve_topic(token: str | None) -> str | None:
    """A typed filter word -> topic code (or ALL / COMMODITIES), else None."""
    if not token:
        return None
    return _TOPIC_ALIASES.get(token.strip().upper())


def instrument_topic(key: str | None) -> str | None:
    """The topic an instrument's news is filed under: API4 -> COAL."""
    if not key:
        return None
    from ..core.symbols import INSTRUMENTS_BY_KEY
    instrument = INSTRUMENTS_BY_KEY.get(key)
    return _ASSET_CLASS_TOPIC.get(instrument.asset_class) if instrument else None


def label(code: str) -> str:
    if code == ALL:
        return "All"
    if code == COMMODITIES:
        return "Commodities"
    topic = TOPICS_BY_CODE.get(code)
    return topic.label if topic else code
