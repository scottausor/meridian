"""Supply & demand: customs trade flows from the McCloskey workbooks.

The `supply-demand/` folder beside the project holds the monthly
McCloskey Fundamental Data downloads. Four of them are customs trade
data (Global Trade Tracker) in one shared layout:

    Coal/coal_trade_data_*.xlsx              by coal type (a column)
    LNG/lng_trade_data_*.xlsx                one product
    Met Coke/metallurgical_coke_trade_data_*.xlsx
    Petcoke/petroleum_coke_trade_data_*.xlsx non-calcined / calcined (sheets)

Each sheet - "Imports (months)", "Exports (years)", "Calcined Imports
(months)" ... - has a reporting country, a partner country, for coal a
coal type, the reporter's data availability (First, Last) and one column
per month or year, in tonnes. Imports come from the importer's customs
(by origin), exports from the exporter's (by destination), so the two
are separate views, not mirror images.

Two things the importer relies on, checked against the 2026-10 download:

  * every reporter has a partner "Total" row per product, and its
    partner rows add up to it;
  * coal's types never overlap - for every reporter they add up to its
    "All coal" Total exactly - so all coal by partner is the sum of the
    types (McCloskey gives "All coal" only as a Total).

The folder is scanned on every fundamentals sync; a workbook whose size
or time changed is re-read whole (about two minutes for coal, from a
temporary copy, so it can stay open in Excel) and replaces that dataset.
"""
from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from ..core.config import PROJECT_ROOT
from .store import FundamentalsStore, utc_now

SD_DIR = PROJECT_ROOT / "supply-demand"
TOTAL = "Total"


@dataclass(frozen=True)
class TradeDataset:
    code: str
    name: str
    folder: str
    pattern: str
    all_label: str              # the product that means "every product"
    single: str | None = None   # the one product, where the workbook has no breakdown


TRADE_DATASETS = {
    "coal": TradeDataset("coal", "Coal", "Coal", "coal_trade_data*.xlsx", "All coal"),
    "lng": TradeDataset("lng", "LNG", "LNG", "lng_trade_data*.xlsx", "LNG", single="LNG"),
    "metcoke": TradeDataset("metcoke", "Met coke", "Met Coke",
                            "metallurgical_coke_trade_data*.xlsx", "Met coke", single="Met coke"),
    "petcoke": TradeDataset("petcoke", "Petcoke", "Petcoke", "petroleum_coke_trade_data*.xlsx",
                            "All petcoke"),
}

# Coal types in the order a coal desk reads them; anything new goes last.
PRODUCT_ORDER = ["All coal", "Thermal", "Thermal (bituminous)", "Thermal (other)", "Bituminous",
                 "Metallurgical", "High rank metallurgical", "Semi-soft metallurgical & PCI",
                 "PCI", "Other metallurgical", "Anthracite", "Lignite", "Other",
                 "All petcoke", "Non-calcined", "Calcined"]

_SHEET = re.compile(r"^(?:(?P<product>.+?)\s+)?(?P<flow>Imports|Exports)\s*\((?P<freq>months|years)\)\s*$",
                    re.IGNORECASE)


# --- reading a workbook -------------------------------------------------------------------
def _period(value, freq: str):
    if value is None or value == "":
        return None
    if freq == "M":
        stamp = pd.Timestamp(value)
        return stamp.to_period("M").to_timestamp().date()
    return datetime(int(float(value)), 1, 1).date()


def read_sheet(ws, dataset: TradeDataset, flow: str, freq: str, sheet_product: str | None):
    """One sheet as (flows, coverage) frames.

    flows:    reporter, partner, product, period, value - non-zero cells only
    coverage: reporter, first, last - the reporter's data availability
    """
    rows = ws.iter_rows(values_only=True)
    header = None
    for row in rows:
        # The header row, not the title above it ("... by source country").
        if row and len(row) > 1 and row[0] and str(row[1] or "").strip().lower() == "partner country":
            header = row
            break
    if header is None:
        raise ValueError(f"sheet '{ws.title}': no 'Partner country' header")
    has_type = str(header[2] or "").strip().lower() in ("coal type", "product", "type")
    first_col = 5 if has_type else 4
    periods = [_period(p, freq) for p in header[first_col:]]
    product_fixed = dataset.single or sheet_product

    records, coverage = [], {}
    for row in rows:
        if not row or row[0] is None or row[1] is None:
            continue
        reporter, partner = str(row[0]).strip(), str(row[1]).strip()
        product = str(row[2]).strip() if has_type and row[2] is not None else product_fixed
        if product is None:
            continue
        first, last = _period(row[first_col - 2], freq), _period(row[first_col - 1], freq)
        if first is not None and last is not None:
            low, high = coverage.get(reporter, (first, last))
            coverage[reporter] = (min(low, first), max(high, last))
        for period, value in zip(periods, row[first_col:]):
            if period is None or value is None or value == "" or value == 0:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number:
                records.append((reporter, partner, product, period, number))
    flows = pd.DataFrame(records, columns=["reporter", "partner", "product", "period", "value"])
    flows["flow"], flows["freq"] = flow, freq
    cover = pd.DataFrame([(r, f, l) for r, (f, l) in coverage.items()],
                         columns=["reporter", "first", "last"])
    cover["flow"], cover["freq"] = flow, freq
    return flows, cover


def read_workbook(path: Path | str, dataset: TradeDataset):
    """Every Imports/Exports (months/years) sheet of a trade workbook."""
    import openpyxl

    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        flows, covers = [], []
        for ws in book.worksheets:
            match = _SHEET.match(ws.title.strip())
            if not match:
                continue
            flow = "imports" if match["flow"].lower() == "imports" else "exports"
            freq = "M" if match["freq"].lower() == "months" else "Y"
            sheet_product = match["product"].strip() if match["product"] else None
            f, c = read_sheet(ws, dataset, flow, freq, sheet_product)
            flows.append(f)
            covers.append(c)
    finally:
        book.close()
    if not flows:
        raise ValueError(f"{Path(path).name}: no 'Imports (months)'-style sheets - "
                         f"not a McCloskey trade workbook")
    flows = pd.concat(flows, ignore_index=True)
    # A row repeated in the sheet would double a flow; keep one.
    flows = flows.drop_duplicates(["flow", "freq", "reporter", "partner", "product", "period"],
                                  keep="last")
    cover = (pd.concat(covers, ignore_index=True)
             .groupby(["flow", "freq", "reporter"], as_index=False)
             .agg(first=("first", "min"), last=("last", "max")))
    return flows, cover


# --- the store ------------------------------------------------------------------------------
def import_workbook(store: FundamentalsStore, path: Path | str, dataset: str) -> dict:
    """Replace a dataset with a workbook's contents. Read from a temporary
    copy: Excel holds an open workbook against readers."""
    spec = TRADE_DATASETS[dataset]
    path = Path(path)
    with tempfile.TemporaryDirectory(prefix="commodex_sd_") as tmp:
        copy = Path(tmp) / path.name
        shutil.copy2(path, copy)
        flows, cover = read_workbook(copy, spec)
    flows["dataset"] = dataset
    cover["dataset"] = dataset
    flows = flows[["dataset", "flow", "freq", "reporter", "partner", "product", "period", "value"]]
    cover = cover[["dataset", "flow", "freq", "reporter", "first", "last"]]
    stat = path.stat()
    last_month = flows.loc[flows["freq"] == "M", "period"].max() if (flows["freq"] == "M").any() else None
    conn = store.conn
    conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute("DELETE FROM trade_flows WHERE dataset = ?", [dataset])
        conn.execute("DELETE FROM trade_coverage WHERE dataset = ?", [dataset])
        conn.register("_trade_in", flows)
        conn.execute("INSERT INTO trade_flows SELECT * FROM _trade_in")
        conn.unregister("_trade_in")
        conn.register("_cover_in", cover)
        conn.execute("INSERT INTO trade_coverage SELECT * FROM _cover_in")
        conn.unregister("_cover_in")
        conn.execute("DELETE FROM trade_files WHERE dataset = ?", [dataset])
        conn.execute("INSERT INTO trade_files VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     [dataset, str(path), int(stat.st_size),
                      datetime.fromtimestamp(stat.st_mtime), utc_now(), len(flows),
                      last_month, None])
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"dataset": dataset, "rows": len(flows), "reporters": cover["reporter"].nunique(),
            "last_month": last_month, "path": str(path)}


def find_workbook(dataset: str, folder: Path | None = None) -> Path | None:
    """The dataset's workbook in its folder - the newest, if a month's
    download sits beside last month's."""
    spec = TRADE_DATASETS[dataset]
    base = Path(folder or SD_DIR) / spec.folder
    candidates = [p for p in base.glob(spec.pattern) if not p.name.startswith("~$")]
    return max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None


@dataclass
class TradeScan:
    imported: dict[str, dict] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    unchanged: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    label: str = "S&D"
    no_key: bool = False
    skipped: list[str] = field(default_factory=list)

    @property
    def rows(self) -> dict[str, int]:
        return {k: v["rows"] for k, v in self.imported.items()}

    @property
    def ok(self) -> bool:
        return not self.failures

    def summary(self) -> str:
        parts = []
        if self.imported:
            parts.append("S&D: " + ", ".join(
                f"{TRADE_DATASETS[k].name} to {v['last_month']:%b %Y}" if v.get("last_month")
                else TRADE_DATASETS[k].name for k, v in self.imported.items()) + " imported")
        if self.failures:
            first = next(iter(self.failures.items()))
            parts.append(f"S&D: {len(self.failures)} failed ({first[0]}: {first[1]})")
        return "   ".join(parts) or "S&D: up to date"


def scan(store: FundamentalsStore, folder: Path | None = None, force: bool = False,
         datasets=None) -> TradeScan:
    """Import every trade workbook that is new or changed since its last import."""
    result = TradeScan()
    known = {row[0]: (row[1], row[2], row[3]) for row in store.conn.execute(
        "SELECT dataset, path, size, mtime FROM trade_files").fetchall()}
    for code in datasets or TRADE_DATASETS:
        path = find_workbook(code, folder)
        if path is None:
            result.missing.append(code)
            continue
        stat = path.stat()
        mtime = datetime.fromtimestamp(stat.st_mtime)
        previous = known.get(code)
        if (not force and previous and previous[0] == str(path) and previous[1] == stat.st_size
                and abs((pd.Timestamp(previous[2]) - pd.Timestamp(mtime)).total_seconds()) < 1):
            result.unchanged.append(code)
            continue
        try:
            result.imported[code] = import_workbook(store, path, code)
        except Exception as exc:
            result.failures[code] = f"{type(exc).__name__}: {exc}"[:300]
    return result


# --- reading it back ------------------------------------------------------------------------
def datasets_loaded(store) -> pd.DataFrame:
    return store.conn.execute(
        "SELECT dataset, path, imported_at, rows, last_period FROM trade_files "
        "ORDER BY dataset").df()


def products(store, dataset: str) -> list[str]:
    """The dataset's products, the all-products one first."""
    spec = TRADE_DATASETS[dataset]
    found = [r[0] for r in store.conn.execute(
        "SELECT DISTINCT product FROM trade_flows WHERE dataset = ?", [dataset]).fetchall()]
    if not found:
        return []
    names = set(found) | {spec.all_label}
    order = {name: i for i, name in enumerate(PRODUCT_ORDER)}
    return sorted(names, key=lambda n: (n != spec.all_label, order.get(n, 999), n))


def _product_clause(dataset: str, product: str) -> tuple[str, list]:
    """All products is the sum of the individual ones - never the provider's
    own all-coal rows, which exist only as Totals and would double it."""
    spec = TRADE_DATASETS[dataset]
    if product == spec.all_label and not spec.single:
        return "product <> ?", [spec.all_label]
    return "product = ?", [product]


def coverage(store, dataset: str, flow: str, freq: str, reporter: str):
    row = store.conn.execute(
        'SELECT "first", "last" FROM trade_coverage WHERE dataset = ? AND flow = ? AND freq = ? '
        "AND reporter = ?", [dataset, flow, freq, reporter]).fetchone()
    return (row[0], row[1]) if row else (None, None)


def reporters(store, dataset: str, flow: str, product: str, months: int = 12) -> pd.DataFrame:
    """Reporting countries ranked by volume over their own latest `months`
    months of data (reporters lag differently; a fixed calendar window
    would penalise the slow ones)."""
    clause, params = _product_clause(dataset, product)
    return store.conn.execute(
        f"""
        WITH f AS (
            SELECT reporter, period, value FROM trade_flows
            WHERE dataset = ? AND flow = ? AND freq = 'M' AND partner = '{TOTAL}' AND {clause}),
        latest AS (SELECT reporter, max(period) AS last FROM f GROUP BY reporter)
        SELECT f.reporter, sum(f.value) AS volume, l.last
        FROM f JOIN latest l USING (reporter)
        WHERE f.period > l.last - INTERVAL {int(months)} MONTH
        GROUP BY f.reporter, l.last ORDER BY volume DESC
        """, [dataset, flow, *params]).df()


def flows(store, dataset: str, flow: str, freq: str, reporter: str, product: str,
          start=None) -> tuple[pd.DataFrame, pd.Series]:
    """(partners, total): partners is period x partner tonnes, total the
    reporter's Total per period (which the partners add up to)."""
    clause, params = _product_clause(dataset, product)
    sql = (f"SELECT period, partner, sum(value) AS value FROM trade_flows "
           f"WHERE dataset = ? AND flow = ? AND freq = ? AND reporter = ? AND {clause}")
    args = [dataset, flow, freq, reporter, *params]
    if start is not None:
        sql += " AND period >= ?"
        args.append(pd.Timestamp(start).date())
    long = store.conn.execute(sql + " GROUP BY period, partner", args).df()
    if long.empty:
        return pd.DataFrame(), pd.Series(dtype=float)
    long["period"] = pd.to_datetime(long["period"])
    wide = long.pivot_table(index="period", columns="partner", values="value",
                            aggfunc="sum").sort_index()
    total = wide.pop(TOTAL) if TOTAL in wide.columns else wide.sum(axis=1)
    return wide.fillna(0.0), total.fillna(0.0)


def stack(partners: pd.DataFrame, total: pd.Series, chosen: list[str]) -> pd.DataFrame:
    """The chosen partners as columns, then Others = total - those."""
    out = pd.DataFrame(index=partners.index)
    for name in chosen:
        out[name] = partners[name] if name in partners.columns else 0.0
    others = total.reindex(out.index).fillna(0.0) - out.sum(axis=1)
    out["Others"] = others.clip(lower=0.0)
    return out


def ranked_partners(partners: pd.DataFrame) -> list[str]:
    return list(partners.sum().sort_values(ascending=False).index) if not partners.empty else []
