# COMMODEX

A personal commodity terminal: forward curves, history, seasonality,
spreads, netbacks, intraday moves, news and fundamentals (European gas
storage) for coal, oil, gas, metals and ags, plus an equities section.
PySide6 desktop app, DuckDB stores.

- **[COMMODEX.md](COMMODEX.md)** - what it is, where the data comes from, how it is built
- **[FUNCTIONS.md](FUNCTIONS.md)** - every screen, command, alias and key
- **[EQUITIES.md](EQUITIES.md)** - the equities section
- **[tests/README.md](tests/README.md)** - the test suites

## On a new computer

The repository holds the code, the config, the coal forward-curve archive
(`historical data/*FutureCurves.xlsx`), the eSignal opens captured until
2026-10-16 (`historical data/0ld/esignal/`), the Rhine at Kaub's daily history
(`historical data/pegel/KAUB.csv`) and the legacy snapshot
(`data/terminal.db`).
The DuckDB stores under `data/` are per machine and are rebuilt, not
copied - see "What travels" below.

1. **Clone** - preferably outside OneDrive, e.g. `C:\dev\commodex`:

   ```
   git clone https://github.com/scottausor/commodex.git
   ```

2. **Python 3.12+** (3.14 here) and a venv outside the project, where
   `RunCommodex.bat` looks for it. Use the stdlib `venv`, not `uv venv`
   (the GUI would drag a console window behind it); not under
   `%LOCALAPPDATA%` (see requirements.txt for why):

   ```
   <python.exe> -m venv "%USERPROFILE%\.commodex\venv"
   "%USERPROFILE%\.commodex\venv\Scripts\python.exe" -m pip install -r requirements.txt
   ```

3. **Build the price store** from the archive (about a minute):

   ```
   RunCommodex.bat migrate
   ```

4. **Fundamentals**. The Rhine at Kaub from its copy in the repository
   (the live feed only reaches back 31 days); gas storage needs the
   AGSI+ API key (free, from agsi.gie.eu; kept in
   `%USERPROFILE%\.commodex\agsi_key.txt`, never in the repository):

   ```
   RunCommodex.bat fund import "historical data\pegel\KAUB.csv"
   RunCommodex.bat fund key
   RunCommodex.bat fund sync --full
   ```

5. **Run it**: `RunCommodex.bat`. On first start it downloads the Yahoo
   front-month histories, the headlines and the equity quotes by itself.

6. **Put it on the taskbar** (optional):

   ```
   RunCommodex.bat shortcut --desktop
   ```

   Writes `COMMODEX.lnk` to the Start menu (and, with `--desktop`, the
   Desktop): pythonw.exe with the COMMODEX icon, so no console window
   flashes. Then open Start, type COMMODEX, right-click and **Pin to
   taskbar** - Windows removed the scriptable pin verb in 10 1709, so
   that click is the one step a script cannot do.

   The shortcut carries the same AppUserModelID (`Commodex.Terminal`)
   that the app sets at startup. Without that the pinned icon and the
   running window would be two separate taskbar buttons.

## What travels

| | Where it lives | On a new computer |
|---|---|---|
| Code, config, docs, tests | git | cloned |
| Coal curve archive | git (`historical data/`) | cloned, loaded by `migrate` |
| What COMMODEX no longer uses - the original terminal, the eSignal workbooks of 29 Sep - 16 Oct 2026, old backups | `0ld/` folders (README.txt in each); git, except `data/0ld/` | reference only |
| Curve files - each board's whole history, Bloomberg's and every eSignal day (`historical data/curves/`) | OneDrive, not git (Bloomberg's data) | copy the folder over; `migrate` loads it first |
| Bloomberg's raw settlements (`data/bloomberg/raw.duckdb`) | OneDrive (`data/`), not git | only needed to rebuild the curve files: `bloomberg load` |
| Price store `commodex.duckdb` | this machine | rebuilt by `migrate` + the Yahoo sync; the 15-minute board snapshots start afresh |
| Rhine at Kaub, daily | git (`historical data/pegel/KAUB.csv`, rewritten by every sync) | `fund import` of that file, then the hourly feed |
| Fundamentals store `fundamentals.duckdb` | this machine | gas storage by `fund sync --full`; Kaub from the line above |
| Supply & demand workbooks (`supply-demand/`) | OneDrive, not git (large, replaced monthly) | copy the folder over; `fund sync` reads it |
| News, equities | this machine | re-fetched on first start |
| Chart drawings, window settings | this machine | start empty |
| API keys | `%USERPROFILE%\.commodex\` | set again |

The eSignal open workbooks change every trading day - commit them when
convenient. Run the live board capture on one computer at a time: two
machines writing the same day's workbooks will conflict on `git pull`
(either copy is fine to keep; they hold the same opens).
