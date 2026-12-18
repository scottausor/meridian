"""GIE AGSI+ - European gas storage, from the API or the portal's export.

Two routes to the same numbers:

  * **The API** (`https://agsi.gie.eu/api`). It wants an `x-key` header;
    keys are free from an AGSI+ account (agsi.gie.eu, "Account" / API).
    Without one it answers "Invalid or missing API key". The portal's
    own pages call the same endpoint, but a script is refused - so the
    key is the way in, not a workaround. With it: every region, back to
    2011, revisions included.
  * **The portal's Excel export** ("Storage Data - GIE" sheet, one row
    per gas day, newest first). It carries no region name, so the
    importer is told which region it is - and cross-checks against what
    is already stored, so a Germany file loaded as EU is refused.

Both come out as the same wide frame: `date`, `status`, `updated_at` and
the field columns named in core/fundamentals.py. `net_injection` is
derived (injection - withdrawal) on both routes, so the two agree.
"""
from __future__ import annotations

import os
import re
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

DATASET = "gie_storage"
API_URL = "https://agsi.gie.eu/api"
FIRST_DAY = date(2011, 1, 1)            # AGSI+ history starts here
PAGE_SIZE = 300                         # the API's documented maximum
SOURCE_API = "agsi_api"
SOURCE_WORKBOOK = "agsi_xlsx"

# API JSON key -> stored field
API_FIELDS = {
    "gasInStorage": "gas_in_storage",
    "full": "full",
    "trend": "trend",
    "injection": "injection",
    "withdrawal": "withdrawal",
    "workingGasVolume": "working_gas_volume",
    "injectionCapacity": "injection_capacity",
    "withdrawalCapacity": "withdrawal_capacity",
    "contractedCapacity": "contracted_capacity",
    "availableCapacity": "available_capacity",
    "consumption": "consumption",
    "consumptionFull": "consumption_full",
}

# Workbook header (lower-cased, spaces collapsed, prefix match) -> field
WORKBOOK_HEADERS = {
    "status": "status",
    "gas day start": "date",
    "gas in storage": "gas_in_storage",
    "full": "full",
    "trend": "trend",
    "injection (": "injection",
    "withdrawal (": "withdrawal",
    "technical capacity": "working_gas_volume",
    "injection capacity": "injection_capacity",
    "withdrawal capacity": "withdrawal_capacity",
    "contracted capacity": "contracted_capacity",
    "available capacity": "available_capacity",
}

KEY_ENV = "AGSI_API_KEY"
_HOME = Path(os.environ.get("USERPROFILE", Path.home()))
KEY_FILE = _HOME / ".finalterminal" / "agsi_key.txt"   # Final Terminal's own


class AgsiError(RuntimeError):
    """The API answered, but with an error."""


class AgsiKeyError(AgsiError):
    """The key itself was refused ("Invalid or missing API key") - every
    region would fail alike, so a sync stops at the first."""


def redact(text, key: str | None) -> str:
    """Never let the key reach a log, the database or the screen: AGSI's
    error messages can quote it back ("API key: <key>")."""
    text = str(text)
    return text.replace(key, "<key>") if key else text


class _Transient(RuntimeError):
    """A 5xx or 429: worth asking again."""


def _transient(exc: Exception) -> bool:
    """Timeouts, dropped connections, 5xx - not a bad key or a bad request."""
    if isinstance(exc, _Transient):
        return True
    name = type(exc).__name__
    return name in ("ReadTimeout", "ConnectTimeout", "Timeout", "ConnectionError",
                    "ChunkedEncodingError")


# --- the key -----------------------------------------------------------------
def load_api_key(path: Path | None = None) -> str | None:
    """The AGSI key: $AGSI_API_KEY, else ~/.finalterminal/agsi_key.txt.

    Kept outside the project, which is inside OneDrive.
    """
    key = os.environ.get(KEY_ENV, "").strip()
    if key:
        return key
    for candidate in ([path] if path else [KEY_FILE]):
        try:
            key = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if key:
            return key
    return None


def save_api_key(key: str, path: Path | None = None) -> Path:
    path = path or KEY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(key.strip() + "\n", encoding="utf-8")
    return path


# --- shaping -----------------------------------------------------------------
def _finish(frame: pd.DataFrame) -> pd.DataFrame:
    """Numbers as numbers, '-' as missing, net injection added, oldest first."""
    if frame.empty:
        return frame
    out = frame.copy()
    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.normalize()
    out = out.dropna(subset=["date"])
    for column in out.columns:
        if column not in ("date", "status", "updated_at"):
            out[column] = pd.to_numeric(out[column].replace({"-": np.nan, "": np.nan}),
                                        errors="coerce")
    if "status" in out.columns:
        out["status"] = out["status"].astype("string").str.strip().str.upper()
    if {"injection", "withdrawal"} <= set(out.columns):
        out["net_injection"] = out["injection"] - out["withdrawal"]
    return (out.drop_duplicates("date", keep="first")
            .sort_values("date").reset_index(drop=True))


def parse_api_rows(rows: list[dict]) -> pd.DataFrame:
    records = []
    for row in rows or []:
        record = {"date": row.get("gasDayStart"), "status": row.get("status"),
                  "updated_at": row.get("updatedAt")}
        for key, column in API_FIELDS.items():
            record[column] = row.get(key)
        records.append(record)
    if not records:
        return pd.DataFrame()
    frame = pd.DataFrame(records)
    frame["updated_at"] = pd.to_datetime(frame["updated_at"], errors="coerce")
    return _finish(frame)


def _normal(text) -> str:
    return re.sub(r"\s+", " ", str(text)).strip().lower()


def read_workbook(path: Path | str) -> pd.DataFrame:
    """The portal's export as a wide frame, oldest day first."""
    raw = pd.read_excel(path, sheet_name=0, header=None)
    header_row = next((i for i in range(min(len(raw), 20))
                       if any(_normal(v).startswith("gas day start") for v in raw.iloc[i])),
                      None)
    if header_row is None:
        raise ValueError(f"{Path(path).name}: no 'Gas Day Start' column - "
                         "not an AGSI+ storage export")
    columns = {}
    for index, header in enumerate(raw.iloc[header_row]):
        text = _normal(header)
        # Longest prefix wins: "injection capacity" before "injection (".
        match = max((p for p in WORKBOOK_HEADERS if text.startswith(p)),
                    key=len, default=None)
        if match and WORKBOOK_HEADERS[match] not in columns.values():
            columns[index] = WORKBOOK_HEADERS[match]
    if "gas_in_storage" not in columns.values() or "full" not in columns.values():
        raise ValueError(f"{Path(path).name}: no gas-in-storage / full columns")
    body = raw.iloc[header_row + 1:, list(columns)].copy()
    body.columns = [columns[i] for i in columns]
    return _finish(body)


# --- the API ---------------------------------------------------------------------
class AgsiClient:
    """A thin, polite client: one region at a time, paged, with a pause.

    The server is slow at times - the first full backfill (2026-09-30)
    lost five countries to 30-second read timeouts while the rest came
    through - so a call waits longer and is retried with a back-off.
    """

    RETRIES = 3
    BACKOFF = (3.0, 10.0)

    def __init__(self, api_key: str, session=None, pause: float = 0.6,
                 timeout: float = 90.0):
        if not api_key:
            raise AgsiError("no AGSI API key")
        if session is None:
            import requests
            session = requests.Session()
        self.session = session
        self.api_key = api_key
        self.pause = pause
        self.timeout = timeout
        self._calls = 0

    def _get(self, params: dict) -> dict:
        if self._calls and self.pause:
            time.sleep(self.pause)
        for attempt in range(self.RETRIES):
            self._calls += 1
            try:
                response = self.session.get(
                    API_URL, params=params, timeout=self.timeout,
                    headers={"x-key": self.api_key,
                             "User-Agent": "COMMODEX (personal research terminal)"})
                status = getattr(response, "status_code", 200)
                if status >= 500 or status == 429:
                    raise _Transient(f"HTTP {status}")
                response.raise_for_status()
                payload = response.json()
                if isinstance(payload, dict) and payload.get("error"):
                    message = redact(" - ".join(str(payload[k]) for k in ("error", "message")
                                                if payload.get(k)), self.api_key)
                    if "invalid or missing" in message.lower():
                        raise AgsiKeyError(message)
                    # Anything else it says (a throttle, a hiccup - one came
                    # back on 2026-09-30 and France answered fine a minute
                    # later) is asked again.
                    raise _Transient(message)
                return payload
            except Exception as exc:
                if not _transient(exc) or attempt == self.RETRIES - 1:
                    if isinstance(exc, _Transient):
                        raise AgsiError(str(exc)) from None
                    raise
                time.sleep(self.BACKOFF[min(attempt, len(self.BACKOFF) - 1)] if self.pause else 0)

    def _pages(self, scope: dict, start: date, end: date) -> list[dict]:
        rows, page = [], 1
        while True:
            payload = self._get({**scope, "from": f"{start:%Y-%m-%d}",
                                 "to": f"{end:%Y-%m-%d}", "page": page,
                                 "size": PAGE_SIZE})
            rows += payload.get("data") or []
            last = int(payload.get("last_page") or 0)
            if page >= last:
                return rows
            page += 1

    def storage(self, region: str, start: date, end: date) -> pd.DataFrame:
        """One region's gas days from `start` to `end`, as a wide frame."""
        if region == "EU":
            rows = self._pages({"continent": "EU"}, start, end)
            if not rows:                      # the documented spelling
                rows = self._pages({"type": "eu"}, start, end)
        else:
            rows = self._pages({"country": region}, start, end)
        return parse_api_rows(rows)
