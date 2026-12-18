# Meridian

*Commodity & markets terminal, by WSI Resources. Formerly "Final Terminal".
The project folder, the `finalterminal` Python package, `%USERPROFILE%\.finalterminal`
and the data paths keep the old name, so agents and scripts that point there
keep working.*

PTV3's commodity terminal (COMMODEX) with the amber terminal's pages added,
data that agents can read, and a background collector that updates
everything every 5 minutes (15 overnight), app open or not. It is self-contained:
it keeps its own data up to date and never needs PTV3 or the OpenBB Terminal
project. (PTV3's own README is kept as README_PTV3.md.)

```
Meridian.lnk / Meridian.bat     launch the desktop app
Meridian.bat shortcut [--desktop]     Start-menu (and Desktop) shortcut to pin
Meridian.bat status                   what the store holds
Meridian.bat collector status         is the collector running, last / next update
Meridian.bat collector install        start it at every logon (done on 2026-12-10)
Meridian.bat collector stop|start|uninstall
Meridian.bat collect --once           one update cycle in this console
Meridian.bat lake publish             republish the agent lake by hand
Meridian.bat mcp                      MCP server for Claude
```

## What it holds

The whole PTV3 history was copied on 2026-12-10 and checked table by table:
row counts plus a checksum of every value. It covers 25.7 million rows:

- **curves:** 53 instruments, 5.95 M points, 1959 to today;
- **board polls:** 5.4 M;
- **gas storage and Kaub:** 1.37 M;
- **S&D trade flows:** 1.14 M;
- **news:** 82 k headlines;
- **Bloomberg raw generics:** 6.2 M.

The curve CSVs, workbooks and S&D files were copied byte for byte.

## Independent of PTV3

From the import onward, Meridian's own collectors add every new data
point to its own stores in `data/` and its own curve files in
`historical data/curves/`:
- eSignal boards every **5 minutes** (PTV3: 15);
- Yahoo front months and contracts;
- World Bank;
- GIE AGSI+ gas storage, with its own key in `%USERPROFILE%\.finalterminal\agsi_key.txt`;
- PEGELONLINE Kaub;
- 49 news feeds;
- the S&D workbooks in `supply-demand/`.

## The collector: updates without the app

`python -m finalterminal collect` runs in the background (no window) and is
the only thing that writes Meridian's data. It starts at every Windows
logon (`Startup\Meridian Collector.lnk`), and the app starts it too if
it is not running. A second copy refuses to start.

Every 5 minutes from 08:00 to 20:00, and every 15 minutes from 20:00 to 08:00
(this computer's clock), it opens the DuckDB stores, updates them, publishes what
changed to `lake/` and closes them again:

| When | What |
|---|---|
| every cycle (5 min by day, 15 overnight) | eSignal boards, Yahoo front contracts, news feeds that are due, equity quotes, WEI / CMDTY prices |
| hourly | Yahoo histories, World Bank, fundamentals (AGSI gas, Kaub, S&D workbooks), equity daily bars, ECO calendar |
| every 6 h | CFTC COT, EIA via FRED |

A cycle takes about 30-90 s. Its state is in `data/collector.json`, its log in
`data/collector.log`, and the app shows it bottom right ("data 21:55 next
22:00"; hover for each source's result).

The app only reads. It loads the lake into memory, notices each publish
within 10 s and redraws the screen on show. It never waits on the network or
a database lock, so polls no longer freeze it. Ctrl+R / REFRESH asks the
collector for an immediate cycle.

Run both terminals side by side for as long as you like: each keeps its own
data, and neither reads the other.

`ptv3 sync` is an optional, manual one-off. It copies over days that PTV3
captured while Meridian was closed, and never runs on its own.
`ptv3 check` says whether PTV3's files are currently free.

## Screens

The top bar, left to right. F2 to F12 follow it in the same order (F1 is HELP):

| Key | Screen |
|---|---|
| `WEI` (F2) | world markets - Meridian opens here; Home and Alt+Home come back here |
| `CMDTY` (F3) | commodity futures by section, with chart and news |
| instrument picker | the commodity the next keys act on (from a non-commodity screen, picking one opens DES) |
| `DES` (F4) | physical and contract spec, energy equivalence, and the last 12 months of the front price |
| `HIST` (F5) | price history with studies and drawings |
| `DAY` (F6) | today's intraday board |
| `ANALYSIS` (F7) | CURVE / SPREADS / SEASONALITY / NETBACK, toggled on the bar above the chart; F7 reopens the last one used, and pressed again steps to the next |
| `FUND` (F8) | gas storage and Kaub |
| `EQ` (F9), symbol (F10) | equity dashboard, and the security on show |
| `ECO` (F11), `NEWS` (F12) | economic calendar; news with its reading pane on the right |

SPREADS and SEASONALITY are laid out like HIST: the chart on the left at full
height, the detail in a side panel. In SPREADS, clicking a spread in the list
draws it.

Off the bar but still typed: `MON` (the watchlist, also the Ctrl+M dock) and
`SD`. S&D is mothballed until there is a good way to update it regularly.
Full reference: COMMODEX.md, FUNCTIONS.md, EQUITIES.md (inherited from PTV3;
`python -m commodex` there is `python -m finalterminal` here).

New, from the amber terminal (MARKETS group in the function strip):

| Command | Page |
|---|---|
| `WEI` | world markets in sections (INDICES, FUTURES, FX, 10Y YIELDS, CRYPTO) |
| `CMDTY` | commodity futures in sections (ENERGY, METALS, GRAINS, LIVESTOCK, SOFTS), 1D / 1W / 1M / YTD; tabs for CFTC COT and EIA weekly (needs FRED key) |
| `ECO` | economic calendar, next 7 days |
| `CN NVDA` / `EQ NVDA CN` | company news with preview |
| `NVDA GP` / `DES` / `FA` | EQD chart / Profile / Fundamentals (when the symbol isn't a commodity alias) |

WEI, CMDTY and ECO share the amber layout: the list on the left, and on the
right the selected ticker's chart (candles, MA50, MA200, 3M-10Y) above its
news, with a preview pane. News comes from the terminal's own feeds, matched
on the ticker's words (crude, OPEC... for WTI) and topped up with its topic.
ECO draws the market of the selected event's country with macro news. The
prices are Yahoo's (futures delayed 10-30 min) with 10 years of history; the
collector refreshes them every 5 minutes.

PTV3's commodity grammar wins any clash: `API4 DES` is still the contract
spec, and `API4 GP` is still HIST. For gas, use PTV3's version: FUND,
`EUSTOR SEAS YOY`, `DESTOR HIST`.

## Agents

See **AGENTS_DATA.md**. Read `lake/` (Parquet), never `data/*.duckdb`.

## Keys

`keys.env` holds `FRED_API_KEY`, used by ECO, the EIA weekly stocks and the
world yields; the environment wins over the file. The AGSI key lives in
`%USERPROFILE%\.finalterminal\agsi_key.txt`.

## Layout

```
finalterminal/        the code (PTV3's commodex package, renamed)
  collector.py        the background collector (the only writer)
  markets.py          WEI / CMDTY / ECO data, published to lake/markets/
  amber/              the amber terminal's data layer and market clock
  desktop/markets_panels.py  WEI ECO CMDTY     desktop/amber_panels.py  CN
  desktop/lake_mode.py       the window reading the lake
  data/lake.py        Parquet publisher    data/ptv3.py   import / manual sync
  agents.py           Python helpers       mcp_server.py  MCP server
data/                 the DuckDB stores (only the collector opens these)
lake/                 what agents read
historical data/      curve CSVs and workbooks (own copy)
supply-demand/        McCloskey workbooks (own copy)
```

Python environment: `%USERPROFILE%\.finalterminal\venv` (Python 3.14, the same
package versions as PTV3, plus OpenBB, pyarrow and mcp).
