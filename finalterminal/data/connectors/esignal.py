"""eSignal futures quote board connector.

Ported from `scrapers/esignal.py` (now `0ld/scrapers/`) with the parsing logic unchanged - it
is the one piece of this project that encodes real knowledge of a live
page, and it works. Only the class name and base class changed.

The page renders one big <div class="datagrid"> containing a single
<table> whose header row is Contract (Symbol) / Month / Last / Change /
Chg % / Open / High / Low / Time. Each contract is a <tr> with 9 direct
<td> children; the "Last" cell has a nested <table class="last_settle">
holding the price. This walks that structure directly instead of
regexing the whole page.
"""
import re

import pandas as pd
import requests
from bs4 import BeautifulSoup

from .base import STANDARD_COLUMNS, QuoteConnector

_SYMBOL_LINK_RE = re.compile(r"quote\.action")
_NON_NUMERIC_RE = re.compile(r"[^0-9.\-]")


_EIGHTHS_RE = re.compile(r"^(-?)(\d+)'(\d)$")


def _clean_num(text: str):
    text = (text or "").strip()
    if text in ("", "--"):
        return None
    # CBOT grains quote cents and eighths: "500'2" is 500.25 c/bu, "-2'2"
    # -2.25. Stripping the apostrophe would make it 5002 - ten times too big.
    eighths = _EIGHTHS_RE.match(text.replace(",", ""))
    if eighths:
        sign, whole, eighth = eighths.groups()
        value = int(whole) + int(eighth) / 8.0
        return -value if sign else value
    text = _NON_NUMERIC_RE.sub("", text)
    if text in ("", "-", "."):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _is_contract(month, symbol) -> bool:
    """A futures row has a month, or a symbol that encodes one (LME copper
    leaves the month "--" on every row: "OCD 26U-LME"). The `?s=` search
    pages also return a stock of the same ticker - "PL" Planet Labs, "ZS"
    Zscaler, "CC" Chemours - which has neither, and would otherwise be
    taken for the front contract."""
    from ...core.tenor import parse_esignal_symbol, parse_month

    if month and month not in ("--", "-") and parse_month(month) is not None:
        return True
    return parse_esignal_symbol(symbol)[0] is not None


class ESignalConnector(QuoteConnector):
    source_name = "esignal"
    description = "eSignal delayed futures quote boards (ICE coal complex)"

    def __init__(self, timeout: int = 15):
        self.timeout = timeout
        self.headers = {"User-Agent": "Mozilla/5.0"}

    def fetch(self, url: str) -> pd.DataFrame:
        resp = requests.get(url, headers=self.headers, timeout=self.timeout)
        resp.raise_for_status()
        return self.parse(resp.text)

    def parse(self, html: str) -> pd.DataFrame:
        soup = BeautifulSoup(html, "html.parser")
        grid = soup.find("div", class_="datagrid")
        if grid is None:
            return pd.DataFrame(columns=STANDARD_COLUMNS)

        table = grid.find("table")
        rows = table.find_all("tr", recursive=False)

        records = []
        for row in rows[1:]:  # skip header row
            cells = row.find_all("td", recursive=False)
            if len(cells) < 9:
                continue

            desc_cell = cells[0]
            full_text = desc_cell.get_text(" ", strip=True)
            link = desc_cell.find("a", href=_SYMBOL_LINK_RE)
            symbol = link.get_text(strip=True) if link else None
            match = re.match(r"^(.*?)\s*\(", full_text)
            description = match.group(1).strip() if match else full_text

            last_table = cells[2].find("table", class_="last_settle")
            last_cell_text = last_table.find_all("td")[0].get_text() if last_table else cells[2].get_text()

            records.append({
                "description": description,
                "symbol": symbol,
                "month": cells[1].get_text(strip=True),
                "last": _clean_num(last_cell_text),
                "change": _clean_num(cells[3].get_text()),
                "chg_pct": _clean_num(cells[4].get_text()),
                "open": _clean_num(cells[5].get_text()),
                "high": _clean_num(cells[6].get_text()),
                "low": _clean_num(cells[7].get_text()),
                "time": cells[8].get_text(" ", strip=True),
            })

        frame = pd.DataFrame(records, columns=STANDARD_COLUMNS)
        return frame[[_is_contract(m, s) for m, s in zip(frame["month"], frame["symbol"])]] \
            .reset_index(drop=True)
