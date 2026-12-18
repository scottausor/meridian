# COMMODEX

A keyboard-driven commodity terminal for the ICE coal complex, built on
top of the data assets already in this project.

```
RunCommodex.bat                 launch the desktop app
python -m commodex gui          same thing
python -m commodex tui          the in-terminal version instead
python -m commodex status       what the store holds
python -m commodex migrate      sync DuckDB to the Excel workbooks + SQLite
                                (re-run after updating a workbook)
python -m commodex refresh      poll the eSignal boards once (the app polls
                                at start-up and every 15 minutes)
python -m commodex render "API4 CRV GO"
                                print one TUI screen to stdout (no TTY needed)
python -m commodex eq ...       the equities section - see EQUITIES.md
```

> **Equities live alongside this.** `F9` in the desktop app opens a
> Yahoo-sourced dashboard of stocks, indices, crypto and FX, backed by
> its own DuckDB file and its own `EQ` command grammar. Nothing in this
> document changes because of it — commodity tickers, screens and
> aliases behave exactly as they did. See **[EQUITIES.md](EQUITIES.md)**.

## Two front-ends, one engine

`core/`, `data/` and `analytics/` contain no UI code at all, so both
front-ends are thin views over the same numbers:

| | `desktop/` (PySide6) | `ui/` (Textual) |
|---|---|---|
| Charts | pyqtgraph - antialiased vectors, scroll-zoom, drag-pan, crosshair that snaps to real observations | plotext braille, ~2x4 subpixels per character cell |
| Use it for | day-to-day work, reading curve shape properly | quick checks, remote sessions, anywhere without a display |

The desktop app is the default. Both parse the same command grammar and
answer to the same F-keys, so nothing has to be relearned between them.

Dock the watchlist with `Ctrl+M` and drag it onto a second monitor if
you want it always visible.

## What it is built on

Three things were carried over from the original terminal rather than
rewritten:

| Asset | Now lives at |
|---|---|
| eSignal board scraper | [`data/connectors/esignal.py`](commodex/data/connectors/esignal.py) - parsing logic unchanged |
| ICE symbol mappings (AFR / ATW / NCF) | [`core/symbols.py`](commodex/core/symbols.py) |
| Historical curve workbook loader | [`data/connectors/excel_curves.py`](commodex/data/connectors/excel_curves.py) |
| SQLite snapshot store | read-only source, migrated into DuckDB |

Neither your workbooks in `historical data/` nor `data/terminal.db` is
ever written to. COMMODEX writes its own curve files, one CSV per board
in `historical data/curves/` (below); until 2026-10-16 it wrote xlsx
workbooks in `historical data/esignal/`, kept as they were in
`historical data/0ld/esignal/`. The original PyQt terminal COMMODEX
replaced (`main.py`, `ui/`, `scrapers/` ...) is in `0ld/`.

**`0ld` folders** (2026-10-29): in each directory, what COMMODEX no
longer uses is kept in a `0ld` subfolder with a README.txt saying what it
was and what replaced it - the original terminal at the top, old
database backups and OneDrive conflict copies in `data/0ld/`, the frozen
eSignal workbooks in `historical data/0ld/`, an unwired `power.yaml` in
`commodex/config/0ld/`. Nothing in them is read by COMMODEX.

## What the archive actually contains

Worth knowing before trusting a number, because the shape is uneven:

| | Coverage (as of the 2026-09-29 sync) |
|---|---|
| Spot (daily) | **2015-01-01 → 2026-09-29**, 3,048 days, all three hubs |
| Full forward curves | **from 2025-05-16 only** (API4; API2 05-19, NEWC 05-28), ~350 days, out to Month+67 |

So seasonality, spread percentiles and return distributions rest on
11.7 years of real history. Anything that needs *curve shape* history -
roll-yield percentiles, calendar-spread valuation, curve-shift
comparisons beyond a year - has roughly one year to work with. The
analytics return `None` rather than a fabricated number when a curve is
too shallow, and `describe_curve` records why in `.notes`.

`python -m commodex status` prints the live version of this table.

## eSignal metals and ags

Twelve eSignal boards added 2026-10-02: gold, silver, platinum,
palladium (COMEX/NYMEX), aluminium (COMEX), cocoa (ICE US), arabica
coffee (B3 Brazil), corn, wheat, soybeans, meal and oil (CBOT). Nine
are the same contracts as Yahoo series and appear as **one instrument
per market**: `GOLD` is drawn from its GC board on CRV, DAY and MON, and
from Yahoo's history on HIST / SEAS unless the YAHOO | BOARD toggle
says otherwise. Each source keeps its own key and its own data. Details,
tickers and the boards' quirks (cents-and-eighths, stocks on the search
pages, exchange clocks): FUNCTIONS.md, "Instruments".

## Monthly prices with no futures market (World Bank)

Phosphate rock (`PR`, added 2026-10-02) has no exchange contract, so no
board and no Yahoo ticker. It comes from the World Bank's monthly
"Pink Sheet" (Commodity Price Data): "Phosphate rock, f.o.b. North
Africa", USD/t, the month's average, from January 1960. Each value is
filed under the first day of the month it describes. The sheet is free
and needs no key; COMMODEX checks it with the hourly Yahoo sync, but
downloads it (about 0.6 MB) only while last month is missing - in
practice the first days of each month, until the World Bank publishes
(September 2026 appeared on 2 October). A sync replaces the stored
series with the sheet's, so revisions are picked up (March 2026:
phosphate rock corrected for 2023-24); it is refused if the sheet would
shorten the history or rewrite more than 10% of it.

`PR` opens `HIST`; `SEAS` works as for any price, with returns over one
month rather than 21 days, and volatility annualised by 12. `CRV` and
`DAY` say there is nothing to show; MON lists it as "monthly average",
with no 1D. The mirror is `historical data/worldbank/PRFutureCurves.xlsx`
(git-ignored, rebuilt on any computer).

The series Scott pulled through CommodityPriceAPI with OpenClaw
(`AdHoc/Historical Prices - Mixed/commodity_history/PR.xlsx`) is this
one - 440 of 440 months identical. So are that folder's `COAL-AU`,
`RB1COAL`, `NG-EU` and `NG-US` (Pink Sheet Australian and South African
coal, US and European gas); another Pink Sheet column is one entry in
core/symbols.py.

## Yahoo front-month commodities

21 instruments come from Yahoo Finance's continuous front-month futures
(`=F` tickers), with daily history back to 2000 for most - Platinum to
1997, Brent to 2007, TTF to 2017. One price per day, the front contract,
stored as "Spot", so they have no curve: a bare ticker opens HIST rather
than CRV, and SEAS has ~26 years to work with.

| Group | Keys (Yahoo ticker) | Native unit | $/t alongside |
|---|---|---|---|
| Crude | `BRN.Y` (BZ=F), `WTI.Y` (CL=F) | USD/bbl | - |
| Gas | `TTF.Y` (TTF=F), `HH.Y` (NG=F) | EUR/MWh, USD/MMBtu | - |
| Products | `HO` (HO=F), `RBOB` (RB=F) | USD/gal | - (needs a density) |
| Precious | `GOLD`, `SILVER`, `PLAT`, `PALL` | USD/troy oz | - |
| Base metal | `HG` (HG=F, COMEX copper) | USD/lb | x 2,204.62262 |
| Grains | `CORN` (ZC=F), `OATS` (ZO=F), `WHEAT` (KE=F), `RICE` (ZR=F) | US cents/bu; rice USD/cwt | by CBOT bushel weight |
| Oilseeds | `SOY` (ZS=F), `SOYMEAL` (ZM=F), `SOYOIL` (ZL=F) | USc/bu, USD/short ton, USc/lb | yes |
| Softs | `COCOA` (CC=F), `COFFEE` (KC=F), `SUGAR` (SB=F) | USD/t; USc/lb | cocoa already /t |

Any Yahoo ticker also works as typed: `GC=F HIST`, `ZC=F SEAS`.

**Units are stored and charted native, with USD/t alongside** where the
conversion is exact: MON has a USD/t column, HIST and DES show the
figure and the factor. Yahoo reports the grains, soybean oil, coffee and
sugar in **US cents** (its currency code is `USX`) - corn at 522.50 is
$5.225 a bushel. Bushels convert by the CBOT/USDA standard weight: corn
56 lb, wheat and soybeans 60 lb, oats 32 lb. SPD converts too: a pair in
different mass units that both convert exactly is spread in USD/t -
`HG-CU` is COMEX against LME copper - while pairs that cannot be
reconciled (TTF in EUR/MWh against JKM in USD/MMBtu) are still refused.

**`WHEAT` is KC HRW (Kansas City), as listed** - `KE=F`. The Chicago SRW
benchmark is `ZW=F`, with the same history, and is one line to add.

**Each close is filed as the next session's open**, like everything else
in the store, using Yahoo's own trading calendar for "next", and today's
still-live bar is never used as a price. Checked on 2026-09-29: `WTI.Y`
and `WTI` both 92.60, `BRN.Y` and `BRN` both 105.28. WTI's -37.63
settlement of 20 April 2020 is the open of the 21st.

**The four eSignal also covers are separate instruments** - `BRN.Y`,
`WTI.Y`, `TTF.Y`, `HH.Y` beside `BRN`, `WTI`, `TTF`, `HH` - because
Yahoo's are the NYMEX listings and roll on different days. A roll shows
as a step: BZ=F rolled Nov'26 to Dec'26 on 2026-09-29, a -7.8% step that
was not a price move. Compare the two with SPD (`BRN-BRN.Y`). Month end
is roll season: on that same day 12 of the 21 rolled (Brent, TTF, Henry
Hub, heating oil, RBOB, silver, platinum, palladium, COMEX copper, meal,
bean oil, sugar) - SB=F closed 28 Sep as Oct'26 at 17.46 and traded 29
Sep as Mar'27 at 18.84.

**Kept current hourly** by the desktop app and on every `refresh`; a
series already ending on the latest weekday is skipped without a
request, and a download that would shrink the history is refused by the
same guard as `migrate`. Each also has an Excel history in
`historical data/yahoo/<KEY>FutureCurves.xlsx` - archive layout, Spot
row only. Unlike the eSignal workbooks it is a *mirror*: Yahoo can
always be asked again, so when a sync corrects a value, the workbook
cell is corrected too (the eSignal opens can never be re-fetched, so
there a cell, once written, is never changed).

**The last price, every 15 minutes, comes from the front contract**,
not the continuous ticker. Each sync asks Yahoo which contract a series
follows (GC=F -> `GCZ26.CMX`, kept in the store's `yahoo_fronts`); each
poll prices that contract and reads its own previous settlement from its
own daily bars, so *move = last - that contract's settlement*. Measured
on the continuous ticker instead, every roll would read as a move -
sugar +7.9% on 29 Sep when the real move was +1.5%, Brent -8.4% against
-0.9%. Yahoo's own "previous close" field is not used: it did not match
the exchange settlement (WTI 94.12 against the 92.60 settle). A contract
whose session has not started yet (cocoa at 08:00 Zurich) shows a move
of zero, not yesterday's; at weekends Friday's move stays, as on the
boards. Yahoo delays futures prices by 10-30 minutes. On a roll day MON
can show Spot on the old contract and Last on the new one - "Last from"
says which contract Last is.

**Gaps in Yahoo's continuous series are real.** GC=F had no bar for
Monday 28 Sep 2026, although GCZ26 settled at 4,168.40 that day, so the
29th was stored opening at Friday's 4,321.20. The sync now repairs the
last month from the front contract's own (complete) record - but only
back to where the two series' closes agree exactly, so a roll inside the
window is never overwritten; the repair is counted in the sync summary
("repaired from contract: GOLD 2"). Older gaps can't be repaired this way.
Measured against the exchange's other series, most have 0-6 missing
sessions (holidays), but platinum misses 688 (10.5%), palladium 449
(6.8%), oats 161 (2.4%), soybean oil 71, soybean meal 70, and BZ=F 53 in
2013-14. A missing session doesn't change later opens, just leaves a hole
(and a stale open on the day after it) - worth knowing before reading
SEAS on platinum or palladium.

## Curve files and the Bloomberg backfill

**One file per board, the whole history, a row a day.**
`historical data/curves/<KEY>FutureCurves.csv` is the historical
workbooks' layout turned on its side (Scott, 2026-10-16): columns
`date, Spot, Month+1, Month+2 ...`, one row per day, each price the
day's open by position. It holds everything COMMODEX has for the board -
Bloomberg's history, Scott's coal archive, every eSignal day - so
analysis needs one file and no joins:
`pd.read_csv(path, index_col="date", parse_dates=True)`. Excel opens it
too. CSV rather than xlsx because a new day is one appended line (a
workbook is rewritten whole, and 31 of them every morning is minutes of
work and the mass rewrite Acronis has rolled back before); rows rather
than columns because Excel stops at 16,384 columns and corn has had
16,900 trading days since 1959. The eSignal capture appends each day;
a day changed later (a contract priced late re-positions it,
`repair_opens`) is rewritten in place, and a file left open in Excel
catches up on the next poll. The files are git-ignored - Bloomberg's
data stays off GitHub - and travel by OneDrive; `migrate` rebuilds the
store from them on a new computer.

**The history came from Bloomberg, once.** Scott had a Terminal from
2026-10-16; eSignal remains the pipeline that carries the curves
forward. `python -m commodex bloomberg pull [KEYS]` fetches each
board's Bloomberg generic series - Spot is `<root>1`, Month+1
`<root>2`, ... (`XO1`, `XO2` for API4) - into `data/bloomberg/raw.duckdb`,
never asking twice for a series it has and stopping cleanly at the
Terminal's download limit; `bloomberg load [KEYS]` puts them into the
store and writes the curve files; `bloomberg status` shows what is
fetched. `blpapi` is needed only for `pull`. Generics only, never
single contracts by month (Scott's rule): so globalCOAL Richards Bay,
for which Bloomberg keeps just the quarterly's QRB1 (Spot) and QRB2
(the next quarter), gets those two from 2017, and its monthly and
yearly boards no Bloomberg history at all.

**Bloomberg replaces the coal archive where the two differ** (Scott,
2026-10-16: "replace with bloomberg values for ICE data, I trust it").
They differ a lot before May 2025: the archive's Spot came from another
price source - API4 and API2 exactly equal to the ICE settlement on
about a third of days (typically 0.15% apart), Newcastle rarely (1.6%
apart) - and follows the board's convention on the day after an expiry.
From May 2025 (Scott's scraper) the archive equals Bloomberg except on
those day-after-expiry days. The archive keeps the positions Bloomberg
does not reach (Month+63..67 in 2025-26), its workbooks are never
touched, and nothing - not `migrate`, not a re-load of the archive - may
write over Bloomberg's points again (`PROTECTED_SOURCES` in
data/store.py). The eSignal days keep their own points: on every one
captured, Bloomberg agreed exactly. On a new computer `migrate` loads
the curve files first, as the record, then the archive.

A settlement on day S is filed under the market's next trading day,
the open convention: checked against every captured board day of
October 2026, a generic's settlement was exactly COMMODEX's next open
for coal (monthly, quarterly, yearly), Brent, WTI, Henry Hub, TTF,
JKM, aluminium, cocoa and the grains. Caveats, in the module
(data/bloomberg.py): Bloomberg's gold, silver, platinum and palladium
generics follow the active months (GC2 was Dec'26 when the board's
Month+1 was Nov'26; Bloomberg has GC to GC21, SI to SI16, PL and PA
to 12), so those positions name different contracts
before and after the eSignal days; LME copper and SGX iron ore are on a
basis 0.1-0.3% from eSignal's; and the day after a contract's last
trade the generic still shows its final settlement as Spot, where the
board has moved on - kept, as Scott asked ("the history will always be
XO1, XO2, XO3"). The 8 Yahoo-only markets were left on Yahoo, by
choice.

**WTI is NYMEX** (since 2026-10-16; it was ICE's WBS): the eSignal
board is `?symbol=CL=1` (124 contracts, New York Globex clock) and the
history Bloomberg's CL1..CL124, Spot from 1985. ICE and NYMEX settle
identically except the day before NYMEX's expiry, when ICE's contract
has stopped; the ICE board days captured 29 Sep - 16 Oct 2026 equalled
CL on every point.

## Daily opens and intraday

The desktop app polls every eSignal board **at start-up and every 15
minutes** (`Ctrl+R` or `python -m commodex refresh` polls on demand).
Each poll:

1. stores the full board as a snapshot - the raw record, never altered;
2. records each contract's **open** for the day, if the capture window
   is open;
3. derives the day's curve points, so CRV, HIST and SEAS grow a history
   for instruments that have no workbook of their own;
4. adds the day to the board's curve file,
   `historical data/curves/<KEY>FutureCurves.csv` - see "Curve files and
   the Bloomberg backfill".

**The open is `last - change`.** `change` is measured from the previous
settlement, so `last - change` *is* the previous settlement - the price
the day opens against, the same value whenever in the session you read
it. A contract that has not traded yet carries no `change`, and its
`last` is still the previous settlement, so a blank change counts as 0.
On the coal boards almost no row ever carries a change: the open there
is simply `last`.

**A board is recorded whole, or not yet.** Just after midnight the
boards show the new settlement as `last` but keep yesterday's `change`
on the contracts that traded, for up to two hours; such a contract has
no trustworthy open yet, and until every traded contract on the board
has one, nothing of that board is recorded. The curve's positions come
from the board's contracts, so recording part of a board positioned it
wrongly: on 2026-10-02 at 00:13 Brent's untraded 2028 contracts were
recorded before its front months, and a Jan'28 price became "Spot" -
the same for WTI and the coal boards that night, in the database and the
open workbooks. Every board is whole within two hours of midnight on
every day stored. Two more guards: a priced contract with no trade time,
or one that appears later in the day ahead of the day's front, is a
dead contract the board briefly re-listed (Brent Nov'26, expired 30 Sep,
at its last settlement) and is not recorded; and whenever a later poll
adds a contract to the day, the day's curve points and its workbook
column are rebuilt from the whole record.

`repair_opens(store, day)` replays a day's stored polls through exactly
this capture, corrects the record, the curve and that day's workbook
column, and reports what changed (`dry_run=True` only reports). 1 and 2
October 2026 were repaired this way.

**Only polls between 00:00 and 18:00 Zurich time, on weekdays, record
it.** In the evening the boards replace `last` with that day's new
settlement - which is *tomorrow's* open. That was established from the
boards, not assumed: every evening snapshot on record matched the next
trading day's workbook column exactly (65/65, 64/64, 64/64) and every
afternoon snapshot matched the same day's; the flip came between 18:41
and 21:14. Evening and weekend polls still store snapshots and feed
the intraday screen; they just don't write an open. If COMMODEX isn't
opened before 18:00 on some day, that day's column stays empty - a
visible gap rather than a value filed under the wrong date.

**Nothing at all at the weekend.** From Saturday 00:00 to Monday 00:00
Zurich time the markets do not quote, so no board and no Yahoo price is
fetched and nothing is stored - no snapshot, no open, no curve point,
no workbook write (Scott, 2026-10-03; a launch at 00:14 that Saturday
had stored 1,253 snapshots of Friday's close, since removed - backup
`data/commodex.duckdb.pre-weekend-cleanup-2026-10-03.bak`). The status
line says so. Meanwhile MON's Last / Today % and DAY show Friday's
session, the last one there is. Monday 00:00 Zurich is also when the CME
week opens (Sunday 18:00 New York). History syncs still run - Yahoo's
and the World Bank's only ever file weekday or month dates - and so do
the fundamentals, which have a value for every day (a gas day, a river
level). Weekday holidays are not detected.

**Just after midnight, only a change from today counts.** For roughly
the first hour of the new day the boards show the new settlement as
`last` but still carry the *previous* day's `change` on contracts that
traded - so `last - change` is wrong. On 2026-09-30 a launch at 00:37
recorded API2 Oct'26 at 137.90 (137.30 - -0.60) instead of 137.30, and
46 other contracts likewise (API2, NEWC strips, Brent, WTI). Now each
contract's printed trade time is checked against the trading day - UK
time on the ICE boards, New York time on Henry Hub, whose CME day starts
at 18:00 the evening before. A contract with no change is the settlement
itself and is recorded; one whose change is older waits for a later poll
(the status line says "N opens wait for today's board"). A day recorded
wrongly can be re-read from the stored polls with
`boards.repair_opens(store, date)`, which corrects the record, the
day's curve points and that day's workbook column; it was run for 30 Sep.

**The first capture of a day stands.** Later polls in the window only
cross-check it; if a board's open has moved, the status line says so
and the workbook keeps the first value. Nor does COMMODEX ever change a
cell already in a workbook - so you can correct one by hand and it
stays corrected. A workbook open in Excel can't be replaced; the poll
says "close in Excel", and the next poll writes it.

Validated end to end on 2026-09-29: the opens COMMODEX captured for
API4, API2 and NEWC, written to Excel and read back with the archive's
own loader, matched your workbooks' 29 Sep column 63/63 on all three -
including API2 and NEWC fronts where `last` had already moved.

**`F11` / `DAY`** shows today on one screen: each contract's move since
the open as bars along the curve, one contract's path through the day's
polls (select a row to switch), and the table - open, last, move, move
%, high, low, and whether the open was *captured* in the window or read
off the *board* after it. Coal boards publish settlements only, so coal
moves sit at zero most of the day; the traded boards (Brent, WTI, gas,
metals) are where intraday moves show. The 21 Yahoo instruments are on
it too, one contract each, their open marked *quote* - the contract's own
previous settlement (see "Yahoo front-month commodities" above). MON
carries every instrument's **Last** and **Today %** from the latest
poll, and **Last from** (contract and poll time).

## News

**`F12` / `NEWS`** is a headline screen across the wires, the commodity
and mining press, shipping, the coal hubs' home markets and coal-market
searches - 50 feeds, refreshed by the desktop app every 5 minutes
(Google News searches every 15). Newest first, one row per story even
when several feeds carry it. Enter or double-click opens the article in
your browser, so paywalled pieces (Bloomberg, FT, WSJ) open with your
own subscriptions; opened headlines dim, and ones from the last half
hour are lit.

| Group | Publishers |
|---|---|
| Wires & majors | Bloomberg (markets, economics, industries, politics), Reuters, Financial Times (commodities, energy, mining, markets, economy, world), WSJ, CNBC, Nikkei Asia, SCMP |
| Commodities & energy | Argus, S&P Global / Platts, Montel, Kpler, Fastmarkets, OilPrice.com, Rigzone, Energy Voice, EIA, Economic Times |
| Mining & metals | MINING.COM (and its coal feed), Mining Weekly, Northern Miner, Mining Technology, Australian Mining, Kitco |
| Shipping | Hellenic Shipping News, Splash247, Lloyd's List, TradeWinds |
| Regional | Moneyweb, Business Day, Engineering News (SA); AFR (Australia); Caixin (China) |
| Coal searches | thermal coal prices, Richards Bay, Newcastle / Australian coal, Indonesia & India coal - across every publisher |

**Reuters has no public feed** (closed 2020), and Argus, Montel, S&P
Global, Caixin and others refuse direct fetches. Those come through
Google News searches restricted to the publisher's site; each headline
still shows the publisher as its source, and opens via a Google link
that forwards to the article. WSJ's own feeds froze in January 2025, so
WSJ comes that way too. `mining.mx` was asked for but is a parked domain.

**Topics** are keyword rules (`commodex/news/topics.py`): Coal, Oil, Gas
& LNG, Power & carbon, Metals, Precious, Agriculture, Shipping, Mining,
Macro, China, Geopolitics - a headline can carry several. `COMMODITIES`
is any market topic. `API4 NEWS` shows coal, `BRN NEWS` oil;
`NEWS RICHARDS BAY` searches. A feed without dates (Nikkei Asia) shows
`~` before the time: when COMMODEX first saw it.

Headlines are kept 120 days in `data/news.duckdb` - its own file, like
the equities cache. `python -m commodex news` prints them in a terminal
(`news coal`, `news --feeds` for feed health); it can't run while the
desktop app holds the file.

## Contract summary and one instrument per index

The coal indices' quarterly and yearly boards (API4Q, API4Y, ...) are
no longer listed as instruments of their own: the picker and MON show
each index once, and DAY and CRV switch between its boards with a
toggle. DAY's SUMMARY view - and a table under CRV - gives the strips a
desk quotes: prompt month, months +1 to +3, quarters +1 to +3, prompt
cal and cal +1, from the index's own quarterly and yearly boards (or, for
TTF, JKM, Henry Hub, Brent, WTI and iron ore, averaged from the months).
Details in FUNCTIONS.md (CRV, DAY); the logic in `data/strips.py`.

## Supply & demand

**`Ctrl+D` / `SD`** reads the McCloskey Fundamental Data workbooks in
`supply-demand/` - for now the four customs trade datasets (coal by
type, LNG, met coke, petcoke), which share one layout - and shows any
country's imports by origin or exports by destination as stacked bars:
its six biggest partners, the rest as Others, monthly or yearly, with a
table of the latest period against last year. Full reference:
FUNCTIONS.md, "SD"; the reader is `fundamentals/trade.py`.

Drop next month's download into its folder (beside or over the old one -
the newest file wins): the next fundamentals sync notices the change and
re-reads it, from a temporary copy so Excel can keep it open. The other
workbooks there (ABS Australia, China coal, production, port and plant
stocks, Russia) have layouts of their own and are not read yet. The
folder is kept out of git (large, replaced monthly) and travels by
OneDrive.

## Fundamentals

**`Ctrl+F` / `FUND`** is the fundamentals section: the **Rhine water
level at Kaub** and **European gas storage**. Both are drawn like
prices on `HIST` and `SEAS`.

### The Rhine at Kaub

`KAUB` (or `RHINE`) is the gauge at Rhine km 546, the one barge freight
on the Rhine is priced off. The numbers are the waterways
administration's (WSV) PEGELONLINE readings - the same ones the ELWIS
gauge page shows, which fetches them from PEGELONLINE:

- **History** from the portal's export - 15-minute readings from 2000
  (`Kaub Historical levels.xlsx`, 938k readings): `python -m commodex
  fund import FILE.xlsx`. The gauge is read from the file or sheet
  name (`pegelonline-kaub-W-...`).
- **The live feed**: PEGELONLINE's public REST API, no key, current to
  the quarter-hour - but only 31 days deep, which is why the history
  has to come from an export. The app asks every hour; the day in
  progress is marked `P` and replaced as it fills in. The feed's first
  day is cut off mid-day, so it never replaces a stored full day, and
  an older export can't overwrite days the feed delivered.
- **Kept as daily figures** on the Berlin calendar: mean, low, high,
  first and last reading (so HIST can draw daily candles), and the
  discharge where the feed gives it. The gauge's reference marks
  (record low, GlW, mean, high-water marks, the fairway depth at GlW)
  come from the feed too and are drawn across the charts.
- **A copy travels in git**: after every import and sync the daily
  history is written to `historical data/pegel/KAUB.csv` (about 500 KB)
  - `fund import` on it rebuilds Kaub on another computer, which the
  31-day feed alone could not.

Validated against the gauge's published records: the 2018 low comes out
at 25.3 cm on 22 Oct (the official record: 25 cm, same day). On 30 Sep
2026 Kaub read **−4 cm**, 29 cm under that record.

### European gas storage

**European gas storage** from GIE AGSI+ (agsi.gie.eu): the EU total and 21
countries (with the UK and Ukraine), each a ticker — `EUSTOR`, `DESTOR`,
`ITSTOR` ... — that `HIST` and `SEAS` draw exactly like a price:
`EUSTOR SEAS YOY` is the storage chart the market watches (this year
against the last two and the 5-year range), `DESTOR HIST NET` German net
injection. `FUND` is the table of every country: % full, day and week
change, against last year and the 5-year average, stock, capacity and
the week's net injection. Comparisons are in pp, not percent. Full
reference: FUNCTIONS.md, "FUND".

**Two ways in**, both the same numbers:

- **The API, with a free key.** AGSI+'s API refuses scripts without an
  `x-key` ("Invalid or missing API key") - the portal's own pages call
  the same endpoint as a browser, but a key is the proper way in and
  costs nothing: register at agsi.gie.eu, copy the key from your
  account, and run `python -m commodex fund key` (it is saved outside
  OneDrive, in `%USERPROFILE%\.commodex\agsi_key.txt`; `AGSI_API_KEY`
  works too). The desktop app then syncs every few hours: each region's
  first sync pulls its whole history back to 2011, later ones the last
  60 days, because GIE revises recent days (`E` estimated becoming `C`
  confirmed) for a week or two. `python -m commodex fund sync --full`
  does the backfill at once (about five minutes, politely paced).
- **The portal's Excel export** ("All" in the range dropdown, any
  country in the selection): `python -m commodex fund import FILE.xlsx
  --region DE`. The export doesn't say which country it is, so the
  import is told (`EU` by default) and checks the numbers against what
  is stored - a Germany file loaded as EU is refused. Once the API has
  delivered a day, a workbook can't overwrite it.

Stocks are as at the end of the gas day and dated by gas-day start, as
the portal shows them; flows are the day's rate. GIE publishes each gas
day the next evening. Everything lives in `data/fundamentals.duckdb` -
its own file, long format (dataset, region, date, field), so the next
dataset needs no new table: add it to `core/fundamentals.py` and give it
a reader beside `fundamentals/gie.py` and `fundamentals/pegel.py`.
Another Rhine gauge (Maxau, Duisburg-Ruhrort, Emmerich) is one line in
`GAUGES` there, plus an export for its history.

## Updating the historical workbooks

COMMODEX reads `historical data/<KEY>FutureCurves.xlsx`, one workbook
per instrument, where `KEY` is the instrument's key in
[`core/symbols.py`](commodex/core/symbols.py). The screens never read
Excel directly - they read DuckDB - so after replacing a workbook, run:

```
python -m commodex migrate
```

(with the desktop app closed; DuckDB allows one writer). Each workbook
is treated as the record for its instrument, and the store is synced to
match it value for value:

- **New days are added; revised values replace old ones;** a point the
  workbook no longer has is removed.
- **The workbook beats the live boards** on every date up to its own
  last day - board-derived points are intraday snapshots, the workbook
  holds the settlement. Board points *after* that day are kept; they are
  what keeps the curve current between workbook updates.
- **An exact 0 is read as "not quoted", not as a price.** The exports
  write unlisted back-month tenors as 0 (all three coal workbooks carry
  57, including Month+63..67 on 2026-09-29). Negative prices are kept.

Because a sync can delete data, **migrate refuses a workbook that looks
wrong**: one that starts later or ends earlier than what is stored,
covers fewer days, drops more than 1% of stored points, or changes more
than 1% of values that were already agreed. That is what a stale copy
or another instrument's file looks like. The store is left untouched
and the reason is printed; `python -m commodex migrate --force` loads it
anyway. It then re-checks every stored value against the workbook, not
just the row counts.

**Adding a commodity:** the instrument must exist in `core/symbols.py`
first. A `*FutureCurves.xlsx` whose key matches no instrument is not
read - migrate lists it with a `?` rather than skipping it silently.

## Command syntax

```
<TICKER> <FUNCTION> [ARGS] GO
```

`GO` is optional. Case is ignored. A bare ticker opens its curve; a bare
function re-runs on whatever is loaded. Tickers resolve through aliases,
so `API4`, `AFR` and `RICHARDSBAY` are the same instrument.

| Example | Does |
|---|---|
| `API4 CRV GO` | Forward curve, term structure, roll yield, curve shift |
| `API4 CRV NS` | Same with a Nelson-Siegel fit overlay |
| `API4 HIST 5` | Five years of spot price history |
| `API4 SEAS 10` | Seasonality on a 10-year lookback |
| `API2-API4 SPD` | Spread detail for a pair |
| `SPD` | Full hub spread matrix |
| `NETBACK` | Lane economics out of the loaded instrument's port |
| `API4 DES` | Contract spec and physical description |

**Full reference: [FUNCTIONS.md](FUNCTIONS.md)** — every function, alias,
argument and key, plus what each screen shows.

Keys: `F1` help, `F2` monitor, `F3` curve, `F4` spreads, `F5`
seasonality, `F6` netback, `F7` specs, `F8` history, `F11` intraday,
`F12` news, `Ctrl+F` fundamentals, `ESC` back, `Ctrl+L` focus the
command bar, `Ctrl+R` refresh the section on screen (boards, equities,
news or storage), `Ctrl+M` toggle the watchlist dock (desktop only),
`Ctrl+Q` quit.

**Function strip (desktop).** A row of keys under the banner does the
same without typing:

```
HOME  BACK | CMDTY [API4 ▾] F2 MON  F3 CRV  F4 SPD  F5 SEAS  F6 NETBACK  F7 DES  F8 HIST
             F11 DAY  F12 NEWS  ^F FUND | EQUITY  F9 EQ  F10 NVDA   ^M DOCK  ^R REFRESH  F1 HELP
```

The screen on show is lit amber. `HOME` (`Alt+Home`) returns to the
watchlist and clears the back-stack, so `Esc` stays home afterwards.
The instrument picker re-runs the current screen for the new instrument,
keeping its arguments so `HIST 5` stays five years; from the watchlist
it opens the curve instead. `F10` is labelled with the loaded equity symbol.
On a narrow window the keys drop their F-key hints before their labels.
The strip lives in [`desktop/navbar.py`](commodex/desktop/navbar.py) and
only emits action names; what each one does is decided in `app.py`.

On desktop charts: scroll to zoom, drag to pan, right-drag for a zoom
box, right-click for autoscale and PNG export.

## Configuration you are expected to edit

Two YAML files under [`commodex/config/`](commodex/config/) hold marks
that no free feed publishes, and a third the news feeds. They are yours
to maintain:

- **`freight.yaml`** - route rates by vessel class, port/index mappings,
  insurance and discharge. Every netback shows the matrix's `as_of` date
  and flags itself `STALE` after 14 days.
- **`specs.yaml`** - lot sizes and tick values. Every entry is
  `verified: false` until you confirm it against the ICE contract page;
  the DES screen displays that flag prominently.
- **`news.yaml`** - the NEWS feeds: an RSS `url`, or a `google:` search
  for publishers without a usable feed. Add, drop or `enabled: false` a
  line; `minutes` sets how often each is fetched.

## Layout

```
commodex/
  core/        config, symbols, fundamentals (tickers, fields), tenor handling,
               units/CV, specs, command parser
  data/        DuckDB store, migration, connectors/
  analytics/   curve, seasonality, spreads, netback, summary, technicals
  equities/    the equities section (own store: data/equities.duckdb)
  news/        headline feeds, topics, store (own store: data/news.duckdb)
  fundamentals/ gas storage (gie), the Rhine (pegel), supply & demand trade
               flows (trade), sync, overview, the view HIST/SEAS draw
               (own store: data/fundamentals.duckdb)
  desktop/     PySide6 app: charts, models, panels, theme, branding
    assets/    the logo: SVG sources, PNGs and commodex.ico (make_icons.py)
  ui/          Textual app: views, plotext charts
  config/      freight.yaml, specs.yaml, news.yaml (0ld/power.yaml: never wired)
```

## Conventions that matter

**"Spot" is the first listed contract, not a cash index.** The
workbooks count tenors by *position*: Spot is the first contract on the
board, Month+1 the second, and so on. Checked against the live boards
on 2026-09-29 - API4 matched 63/63 by position and 5/62 by calendar
month. Early in a month the first contract is the current month, which
settles against that month's index average and so trades close to it
(API4 Aug'26 at 110.50 against Sep'26 at 115.90 on 2026-08-24); late in
the month it has dropped off and Spot is next month's contract.
Board-derived points use the same position ranks, so both sources share
one series. Term-structure measures - slope, roll yield, `m1_m2` and
friends - are taken from Month+1 out, with Spot reported separately as
`spot` and `spot_vs_m1`, and curve fits exclude it by default.

**Every stored price is the day's open.** A workbook column for day D
holds the settlement published the evening before - what D opened at.
Every evening board snapshot on record matched the *next* day's column
exactly. See "Daily opens and intraday" below.

**Nelson-Siegel is a fit, not an interpolation.** It is a four-parameter
shape borrowed from rates and cannot represent a seasonal sawtooth; on a
coal curve expect R² around 0.6. Check `fit_nelson_siegel(...)["r2"]`
before relying on it and prefer `pchip` when the marks are liquid.

**Seasonal charts plot quartiles, not extremes.** One crisis year (coal
printed 452 in March 2022 against a ~95 median) stretches the axis until
the quartile band is unreadable. Min and max stay in the table.

**Detrended index vs envelope.** The envelope shows where price actually
traded and therefore mixes in trend. The detrended index divides each
year by its own mean first, so only within-year shape survives.
