"""What the desktop app does after every board poll, off the UI thread.

Final Terminal is independent of PTV3: its own collectors (eSignal boards,
Yahoo, World Bank, AGSI, PEGELONLINE, news) add every new data point to its
own stores. After each poll the only automatic step is:

  **The lake.** Whatever changed is published to `lake/` as Parquet, so
   agents see each poll within seconds.

`merge_ptv3` is kept for the manual `python -m finalterminal ptv3 sync`
only (never run automatically) - e.g. to fill days Final Terminal was not
running while PTV3 was. Steps of that manual merge:

1. **PTV3 catch-up.** If that added curve points, the board's
   `historical data/curves/<KEY>FutureCurves.csv` is brought level.
3. **The lake.** Whatever changed is published to `lake/` as Parquet, so
   agents see each poll within seconds.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..core.config import CURVES_DIR, DATA_DIR
from . import curve_files, lake, ptv3

STATE = DATA_DIR / "ptv3_sync.json"


@dataclass
class AfterPollResult:
    merged: dict[str, int] = field(default_factory=dict)   # PTV3 db -> rows added
    ptv3_note: str = ""
    lake: lake.PublishReport | None = None

    def summary(self) -> str:
        parts = []
        added = sum(self.merged.values())
        if added:
            parts.append(f"PTV3 +{added:,} rows")
        if self.ptv3_note:
            parts.append(self.ptv3_note)
        if self.lake is not None:
            n = len(self.lake.written)
            parts.append(f"lake {n} file{'s' if n != 1 else ''} updated"
                         + (f", {len(self.lake.failures)} failed" if self.lake.failures else ""))
        return " | ".join(parts)


def _load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def merge_ptv3(cons: dict) -> tuple[dict[str, int], str]:
    """`cons` maps a PTV3 database name ("commodex.duckdb" ...) to Final
    Terminal's open connection for the matching store."""
    state = _load_state()
    merged, locked = {}, []
    for name, con in cons.items():
        src = ptv3.PTV3_DATA / name
        if con is None or not src.exists():
            continue
        stamp = f"{src.stat().st_mtime_ns}:{src.stat().st_size}"
        if state.get(name) == stamp:
            continue                       # PTV3 has not written since the last merge
        report = ptv3.delta_sync(name, con=con)
        if report.error and "locked" in report.error:
            locked.append(name)            # PTV3 running: try again after a later poll
            continue
        if report.error:
            merged[name] = 0
            continue
        merged[name] = sum(report.added.values())
        if name == "commodex.duckdb" and report.added.get("curve_history"):
            from .store import Store
            store = Store(con)
            for path in CURVES_DIR.glob("*FutureCurves.csv"):
                curve_files.sync(store, path.name[: -len("FutureCurves.csv")])
        state[name] = stamp
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")
    note = "PTV3 open - catch-up waits" if locked else ""
    return merged, note


def after_poll(main=None, fundamentals=None, news=None, equities=None,
               merge: bool = False) -> AfterPollResult:
    result = AfterPollResult()
    if merge:
        try:
            result.merged, result.ptv3_note = merge_ptv3({
                "commodex.duckdb": main, "fundamentals.duckdb": fundamentals,
                "news.duckdb": news, "equities.duckdb": equities})
        except Exception as exc:
            result.ptv3_note = f"PTV3 catch-up failed: {type(exc).__name__}"
    result.lake = lake.publish(main=main, fundamentals=fundamentals, news=news,
                               equities=equities)
    return result
