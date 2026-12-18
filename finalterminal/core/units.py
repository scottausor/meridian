"""Unit conversion and calorific-value engine.

Coal is quoted per tonne but burned per unit of energy, so almost every
cross-commodity comparison in this terminal routes through here: API4 at
$/t 6,000 kcal NAR against Newcastle at $/t 6,000, against TTF at
EUR/MWh, against a 5,500 kcal Indonesian cargo.

Conventions:
  * Calorific values are NAR (net as received) kcal/kg unless stated.
  * Energy uses the International Table calorie and BTU, matching how
    coal indices and MMBtu contracts are actually defined.
  * Emission factors are IPCC 2006 defaults, passed in as arguments. A
    `power.yaml` of marks for spread screens was drafted but never wired
    (`config/0ld/power.yaml`).
"""
from __future__ import annotations

# --- Energy -------------------------------------------------------------
KJ_PER_KCAL = 4.1868            # International Table calorie
KJ_PER_BTU = 1.05505585262      # International Table BTU
GJ_PER_MMBTU = KJ_PER_BTU       # 1e6 BTU = 1.055 GJ
GJ_PER_MWH = 3.6
MMBTU_PER_MWH = GJ_PER_MWH / GJ_PER_MMBTU          # 3.412141633
BTU_PER_KCAL = KJ_PER_KCAL / KJ_PER_BTU            # 3.968320717

# --- Mass (kg) ----------------------------------------------------------
KG_PER_TONNE = 1000.0
KG_PER_SHORT_TON = 907.18474
KG_PER_LONG_TON = 1016.0469088
KG_PER_LB = 0.45359237

MASS_KG = {
    "MT": KG_PER_TONNE, "TONNE": KG_PER_TONNE, "T": KG_PER_TONNE,
    "ST": KG_PER_SHORT_TON, "SHORT_TON": KG_PER_SHORT_TON,
    "LT": KG_PER_LONG_TON, "LONG_TON": KG_PER_LONG_TON,
    "LB": KG_PER_LB, "KG": 1.0,
}

# --- Per-tonne factors for exchange-quoted units --------------------------
# Multiply a price in the exchange's unit by one of these to get the price
# per metric tonne. All exact by definition: the pound is defined in
# kilograms, and CBOT defines a bushel of each grain by weight (the USDA
# standard weights), not by volume.
LB_PER_TONNE = KG_PER_TONNE / KG_PER_LB                 # 2204.62262
BUSHEL_LB = {"corn": 56.0, "wheat": 60.0, "soybeans": 60.0, "oats": 32.0}
LB_PER_CWT = 100.0                                      # US hundredweight
PER_TONNE_FACTOR = {
    "lb": LB_PER_TONNE,
    "cwt": LB_PER_TONNE / LB_PER_CWT,
    "short ton": KG_PER_TONNE / KG_PER_SHORT_TON,
    **{f"bu {grain}": LB_PER_TONNE / lb for grain, lb in BUSHEL_LB.items()},
    # B3's arabica coffee (ICF) is quoted per 60-kg bag.
    "bag 60kg": KG_PER_TONNE / 60.0,
}

# --- Combustion emission factors (tonnes CO2 per GJ of fuel input) ------
EMISSION_T_PER_GJ = {
    "coal": 0.0946,      # IPCC other bituminous
    "gas": 0.0561,       # IPCC natural gas
    "lignite": 0.1010,
}


def convert_mass(value: float, frm: str, to: str) -> float:
    """Convert a mass quantity between MT / ST / LT / LB / KG."""
    frm, to = frm.upper(), to.upper()
    if frm not in MASS_KG or to not in MASS_KG:
        raise ValueError(f"unknown mass unit: {frm!r} -> {to!r}")
    return value * MASS_KG[frm] / MASS_KG[to]


def price_per_mass(price: float, frm: str, to: str) -> float:
    """Convert a *price* per unit mass. Inverse of `convert_mass`.

    $100/MT is $90.72/ST - the price falls as the unit shrinks.
    """
    return price * MASS_KG[to.upper()] / MASS_KG[frm.upper()]


# --- Calorific value ----------------------------------------------------
def gj_per_tonne(cv_kcal_kg: float) -> float:
    """Energy content of one tonne of coal at the given NAR CV."""
    return cv_kcal_kg * KG_PER_TONNE * KJ_PER_KCAL / 1e6


def mmbtu_per_tonne(cv_kcal_kg: float) -> float:
    """MMBtu per tonne. 6,000 kcal/kg NAR ~ 23.81 MMBtu/t."""
    return gj_per_tonne(cv_kcal_kg) / GJ_PER_MMBTU


def mwh_per_tonne(cv_kcal_kg: float) -> float:
    """Thermal MWh per tonne. 6,000 kcal/kg NAR ~ 6.98 MWh_th/t."""
    return gj_per_tonne(cv_kcal_kg) / GJ_PER_MWH


def cv_adjust(price: float, from_cv: float, to_cv: float) -> float:
    """Rescale a $/t price from one CV basis to another, pro rata.

    The standard index convention: an API4 6,000 kcal price of $100/t is
    worth $91.67/t on a 5,500 kcal basis. Pro-rata ignores the quality
    premium/discount the physical market applies, which is why traders
    treat it as a reference, not a bid.
    """
    if from_cv <= 0:
        raise ValueError("from_cv must be positive")
    return price * (to_cv / from_cv)


def usd_per_mmbtu(price_per_tonne: float, cv_kcal_kg: float) -> float:
    """$/t -> $/MMBtu at a given CV. The coal-vs-gas comparison unit."""
    return price_per_tonne / mmbtu_per_tonne(cv_kcal_kg)


def usd_per_mwh_thermal(price_per_tonne: float, cv_kcal_kg: float) -> float:
    """$/t -> $/MWh of thermal energy. Compare directly against TTF."""
    return price_per_tonne / mwh_per_tonne(cv_kcal_kg)


# --- Generation economics ----------------------------------------------
def carbon_cost_per_mwh_e(
    carbon_price: float, efficiency: float, fuel: str = "coal"
) -> float:
    """Carbon cost per MWh of *electricity* produced.

    A 38%-efficient coal unit emits ~0.90 tCO2/MWh_e, so at EUR 80/t the
    carbon leg alone is ~EUR 72/MWh_e - usually the dominant term in a
    clean dark spread today.
    """
    if not 0 < efficiency <= 1:
        raise ValueError("efficiency must be a fraction in (0, 1]")
    factor = EMISSION_T_PER_GJ[fuel]
    return carbon_price * factor * GJ_PER_MWH / efficiency


def dark_spread(
    power_price: float,
    coal_price_per_tonne: float,
    cv_kcal_kg: float = 6000.0,
    efficiency: float = 0.38,
    carbon_price: float = 0.0,
    fx: float = 1.0,
) -> dict[str, float]:
    """Coal-fired generation margin per MWh of electricity.

    `fx` converts the coal price into the power currency (API2 trades in
    USD/t, German power in EUR/MWh), so pass USD->EUR to compare them.
    Set `carbon_price` to 0 for the dirty spread, or an EUA price for the
    clean dark spread.
    """
    fuel_cost = (coal_price_per_tonne * fx) / (mwh_per_tonne(cv_kcal_kg) * efficiency)
    carbon_cost = carbon_cost_per_mwh_e(carbon_price, efficiency, "coal")
    return {
        "power_price": power_price,
        "fuel_cost": fuel_cost,
        "carbon_cost": carbon_cost,
        "dirty_spread": power_price - fuel_cost,
        "clean_spread": power_price - fuel_cost - carbon_cost,
        "efficiency": efficiency,
        "implied_heat_rate_mwh_t": mwh_per_tonne(cv_kcal_kg) * efficiency,
    }


def spark_spread(
    power_price: float,
    gas_price_per_mwh_th: float,
    efficiency: float = 0.4913,
    carbon_price: float = 0.0,
) -> dict[str, float]:
    """Gas-fired generation margin per MWh of electricity.

    Gas hubs (TTF, NBP) already quote in currency per MWh thermal, so no
    CV step is needed. The 49.13% default is the EEX benchmark CCGT
    efficiency used for published spark spreads.
    """
    fuel_cost = gas_price_per_mwh_th / efficiency
    carbon_cost = carbon_cost_per_mwh_e(carbon_price, efficiency, "gas")
    return {
        "power_price": power_price,
        "fuel_cost": fuel_cost,
        "carbon_cost": carbon_cost,
        "dirty_spread": power_price - fuel_cost,
        "clean_spread": power_price - fuel_cost - carbon_cost,
        "efficiency": efficiency,
    }


def climate_spread(
    power_price: float,
    coal_price_per_tonne: float,
    gas_price_per_mwh_th: float,
    carbon_price: float,
    cv_kcal_kg: float = 6000.0,
    coal_efficiency: float = 0.38,
    gas_efficiency: float = 0.4913,
    fx: float = 1.0,
) -> dict[str, float]:
    """Clean dark minus clean spark - the coal-vs-gas switching signal.

    Positive means coal generation is in the money relative to gas, so
    the marginal European unit burns coal and API2 demand firms.
    """
    dark = dark_spread(power_price, coal_price_per_tonne, cv_kcal_kg,
                       coal_efficiency, carbon_price, fx)
    spark = spark_spread(power_price, gas_price_per_mwh_th,
                         gas_efficiency, carbon_price)
    return {
        "clean_dark": dark["clean_spread"],
        "clean_spark": spark["clean_spread"],
        "climate_spread": dark["clean_spread"] - spark["clean_spread"],
        "coal_in_merit": dark["clean_spread"] > spark["clean_spread"],
    }
