"""Terminal configuration: watchlists, colours."""

import os
from pathlib import Path

from dotenv import load_dotenv

# API keys: environment variables win; otherwise read keys.env in the project
# folder, so the desktop shortcut works without setting anything.
load_dotenv(Path(__file__).resolve().parents[2] / "keys.env", override=False)

# ── Look ────────────────────────────────────────────────────────────────
AMBER = "#FFB000"
AMBER_DIM = "#8A5F00"
AMBER_HOT = "#FFD35C"  # highlights / up moves
DOWN = "#FF5F1F"  # down moves (orange-red so it stays in the amber family)

# ── WORLD panel (yfinance symbols) ──────────────────────────────────────
WORLD = {
    "INDICES": [
        ("^GSPC", "S&P 500"),
        ("^IXIC", "Nasdaq"),
        ("^DJI", "Dow Jones"),
        ("^RUT", "Russell 2000"),
        ("^STOXX50E", "Euro Stoxx 50"),
        ("^FTSE", "FTSE 100"),
        ("^GDAXI", "DAX"),
        ("^N225", "Nikkei 225"),
        ("^HSI", "Hang Seng"),
    ],
    "FUTURES": [
        ("ES=F", "S&P 500 fut"),
        ("NQ=F", "Nasdaq fut"),
        ("CL=F", "WTI Crude"),
        ("BZ=F", "Brent Crude"),
        ("NG=F", "Nat Gas"),
        ("GC=F", "Gold"),
        ("SI=F", "Silver"),
        ("HG=F", "Copper"),
        ("ZC=F", "Corn"),
        ("ZW=F", "Wheat"),
    ],
    "FX": [
        ("DX-Y.NYB", "Dollar Index"),
        ("EURUSD=X", "EUR/USD"),
        ("GBPUSD=X", "GBP/USD"),
        ("USDJPY=X", "USD/JPY"),
        ("USDCNY=X", "USD/CNY"),
    ],
    "10Y YIELDS": [
        ("^TNX", "US 10Y"),
    ],
}

# Non-US 10y yields come from FRED (OECD series, monthly) when a key is set.
FRED_YIELDS = [
    ("IRLTLT01DEM156N", "DE 10Y (m)"),
    ("IRLTLT01GBM156N", "UK 10Y (m)"),
    ("IRLTLT01JPM156N", "JP 10Y (m)"),
]

# ── CMDTY panel: front-month continuous futures via yfinance ────────────
# (symbol, name, exchange). No roll adjustment; LME has no free feed.
COMMODITIES = {
    "ENERGY": [
        ("CL=F", "WTI Crude", "NYMEX"),
        ("BZ=F", "Brent Crude", "NYMEX*"),
        ("HO=F", "Heating Oil", "NYMEX"),
        ("RB=F", "RBOB Gasoline", "NYMEX"),
        ("NG=F", "Henry Hub Gas", "NYMEX"),
        ("TTF=F", "Dutch TTF Gas", "ICE Endex"),
    ],
    "METALS": [
        ("GC=F", "Gold", "COMEX"),
        ("SI=F", "Silver", "COMEX"),
        ("HG=F", "Copper", "COMEX"),
        ("ALI=F", "Aluminium", "COMEX"),
        ("PL=F", "Platinum", "NYMEX"),
        ("PA=F", "Palladium", "NYMEX"),
    ],
    "GRAINS": [
        ("ZC=F", "Corn", "CBOT"),
        ("ZW=F", "Wheat (SRW)", "CBOT"),
        ("KE=F", "Wheat (HRW)", "CBOT"),
        ("ZS=F", "Soybeans", "CBOT"),
    ],
    "LIVESTOCK": [
        ("LE=F", "Live Cattle", "CME"),
        ("GF=F", "Feeder Cattle", "CME"),
        ("HE=F", "Lean Hogs", "CME"),
    ],
    "SOFTS": [
        ("KC=F", "Coffee", "ICE US"),
        ("CC=F", "Cocoa", "ICE US"),
        ("SB=F", "Sugar #11", "ICE US"),
        ("CT=F", "Cotton", "ICE US"),
        ("OJ=F", "Orange Juice", "ICE US"),
    ],
}

# EIA weekly petroleum data, republished on FRED (needs FRED_API_KEY).
# EIA's own site blocks automated downloads (HTTP 403).
EIA_VIA_FRED = [
    ("WCESTUS1", "Crude ex-SPR", "kbbl"),
    ("WCSSTUS1", "SPR", "kbbl"),
    ("WGTSTUS1", "Gasoline", "kbbl"),
    ("WDISTUS1", "Distillates", "kbbl"),
    ("WCRFPUS2", "Crude production", "kb/d"),
]
SPOT_VIA_FRED = [
    ("DCOILWTICO", "WTI Cushing spot", "$/bbl"),
    ("DCOILBRENTEU", "Brent Europe spot", "$/bbl"),
    ("DHHNGSP", "Henry Hub spot", "$/MMBtu"),
]
COT_LOOKBACK_WEEKS = 156  # 3-year COT index, the usual convention

CRYPTO = [("BTC/USDT", "Bitcoin"), ("ETH/USDT", "Ethereum")]
CRYPTO_EXCHANGES = ["binance", "binanceus"]  # binance.com geo-blocks some regions

WORLD_REFRESH_SECONDS = 60

# ── Keys ────────────────────────────────────────────────────────────────
FRED_API_KEY = os.environ.get("FRED_API_KEY", "").strip()

