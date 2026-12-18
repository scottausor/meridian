# COMMODEX function reference

Every command form below was executed against the live store on both the
desktop app and the terminal build. Where the two differ, it says so.

---

## Command syntax

```
<TICKER> <FUNCTION> [ARGS] GO
```

- **`GO` is optional.** `API4 CRV` and `API4 CRV GO` are identical.
- **Case is ignored.** `api4 crv go` works.
- **A bare ticker opens its curve.** `API4` means `API4 CRV`.
- **A bare function re-runs on whatever is loaded.** Type `SEAS` after
  looking at API2 and you get API2 seasonality.
- **A hyphen makes a spread.** `API2-API4` is a pair; typed alone it
  opens `SPD` for that pair.
- **Arguments are positional-free.** `API4 SEAS 20` and `API4 SEAS 20 GO`
  both work; the parser picks the number out wherever it appears.

Errors are reported in the status line and nothing changes on screen —
`ZZZZ CRV` gives `unknown instrument: ZZZZ`, `API4 NOPE` gives
`unknown function: NOPE`.

---

## Functions at a glance

| Function | Aliases | Argument | Shows |
|---|---|---|---|
| `MON` | `WATCH` `WATCHLIST` `BOARD` `Q` | — | Watchlist of all instruments |
| `CRV` | `CURVE` `TERM` `FWD` | fit method | Forward curve and term structure |
| `HIST` | `GP` `PX` `HISTORY` `CHART` | period or dates, tenor | Price history through time |
| `SEAS` | `SEASON` `SEASONAL` | lookback years | Seasonality and return distribution |
| `SPD` | `SPREAD` `SPREADS` | lookback years | Spread matrix, or one pair in detail |
| `NETBACK` | `NB` `ARB` `FREIGHT` | origin port | Lane economics and netbacks |
| `DES` | `PHYS` `SPEC` `SPECS` `HP` | — | Contract spec and physical description |
| `QUAD` | `4` `GRID` | — | Multi-pane layout |
| `HELP` | `H` `KEYS` `?` | — | Command and key reference |
| `REFRESH` | `RELOAD` `R` | — | Poll every eSignal board now |
| `DAY` | `INTRADAY` `INTRA` `ID` `MOVE` `MOVES` | — | Today's move since the open, per contract |
| `NEWS` | `N` `TOP` `HEADLINES` `HL` | topic or search | Headlines from wires, commodity press and coal searches |
| `FUND` | `FUNDAMENTALS` `FA` `FUNDS` | a fundamental ticker | The Rhine at Kaub and European gas storage; the tickers draw on `HIST` and `SEAS` |
| `SD` | `SND` `S&D` `TRADE` `FLOWS` `CUSTOMS` | dataset, flow, frequency, window, country | Supply & demand: customs trade flows by origin / destination, stacked bars |

---

## MON — watchlist

`MON` · `WATCH` · `WATCHLIST` · `BOARD` · `Q` · **F2**

One row per instrument — each coal index once: its quarterly and yearly
boards are on DAY's and CRV's toggles (`API4Q` etc. still work typed):

| Column | Meaning |
|---|---|
| Spot | The day's open of the first listed contract — the previous settlement, the historical workbooks' convention |
| Last | The front contract's price at the latest 15-minute poll |
| Today % | Last against the day's open — for Yahoo instruments, against that contract's own previous settlement, so a roll never reads as a move |
| USD/t | Spot converted to USD per tonne, where the conversion is exact |
| 1D | Change in the prompt future between the last two opens |
| Front | Nearest quoted contract, *not* the same thing as spot |
| Front spd | Nearest contract minus the next one |
| Gap m | Months between those two — 1 monthly, 3 quarterly, 12 yearly |
| Structure | Contango / backwardation, `(mixed)` when the sign of successive months is inconsistent |
| Roll % ann | Roll yield annualised by the real contract gap, so the three granularities are comparable |
| Seasonal %ile | Where spot sits against the same calendar month over 10 years — **green is cheap, red is dear** |
| Last from | Which contract Last is, and when it was polled — on a roll day it can differ from the contract Spot opened on |

On the desktop this is also available as a dock (`Ctrl+M`) that stays
visible over any other screen, and can be dragged to a second monitor.

---

## CRV — forward curve and term structure

`CRV` · `CURVE` · `TERM` · `FWD` · **F3**

**Argument — fit method** (default `pchip`):

| Value | Behaviour |
|---|---|
| `linear` | Straight lines between marks; never overshoots |
| `pchip` | Shape-preserving cubic — the sensible default for liquid marks |
| `cubic` | Natural cubic spline; smoothest, can overshoot across gaps |
| `ns` | Nelson-Siegel — a **fit**, not an interpolation |

```
API4 CRV GO          API4 CRV NS          API2 CRV CUBIC
API4 CRV Q           the quarterly board's curve      NEWC CRV CAL   the yearly
```

Shows the curve (spot drawn as a separate marker, the strip as a line,
the fit as a dashed overlay), a metrics block, a tenor ladder, a
curve-shift chart comparing today against 1D / 1W / 1M ago, and the
**contract summary** (below).

For the coal indices a **MONTHLY | QUARTERLY | YEARLY** toggle picks the
board the curve is drawn from; on the quarterly and yearly curves the
ladder names each tenor by its contract (Q1-27, Cal-27).

**The contract summary** — the strips a desk quotes, priced off the
boards, with today's move against the open:

| Tenor | 1 Oct 2026, coal | 1 Oct 2026, TTF | |
|---|---|---|---|
| Prompt Month | Oct'26 | Nov'26 | the board's front contract — ICE trades a coal month until its last Friday; TTF's October had expired |
| Month +1..+3 | Nov, Dec, Jan | Dec, Jan, Feb | the next three |
| Quarter +1..+3 | Q1-27, Q2-27, Q3-27 | same | the quarters after the current one (the current quarter is in the months) |
| Prompt Cal / Cal +1 | Cal-27 / Cal-28 | same | next year and the one after |

API4, API2, NEWC and globalCOAL publish quarterly and yearly boards of
their own, so their quarters and cals are those boards' prices (they
trade and settle separately — API4 Cal-27 122.25, not the average of its
months). TTF, JKM, Henry Hub, Brent, WTI and iron ore have monthly
boards only: their quarters and cals are the plain average of their
months, marked *avg of 3 / 12 months*, and left blank if any month is
missing rather than averaged short.

Metrics: spot, M1, spot vs M1, back month, structure, slope M1→back and
annualised, M1-M2 / M1-M6 / M1-M12, roll yield and annualised, contango
share, tenors quoted.

> **Nelson-Siegel caveat.** It is a four-parameter shape borrowed from
> rates and cannot represent a seasonal sawtooth. On a coal curve expect
> R² around 0.6. Prefer `pchip` unless you are deliberately smoothing
> illiquid physical marks.

---

## HIST — price history

`HIST` · `GP` · `PX` · `HISTORY` · `CHART` · **F8**

The price through time — line or candles, with studies and drawing
tools. Distinct from `SEAS`, which shows seasonal *shape* rather than
the series itself.

**Arguments** (any, any order):

| Argument | Meaning | Default |
|---|---|---|
| `1M` `3M` `6M` `YTD` `1Y` `2Y` `5Y` `ALL` | the window — the view opens on it, the statistics are its own; scroll out for the rest. Any `<n>M` / `<n>Y` works (`18M`, `10Y`); a bare number is years (`5` = `5Y`) | last used (`ALL` at first) |
| one or two dates, `YYYY-MM-DD` | a window from the first date to the second (or to the end) | |
| `M<n>` or `SPOT` | which constant-maturity series | `SPOT` |
| `LINE` / `CANDLES` | how the price is drawn | last used |
| `D` / `W` / `M` | candle interval | last used (`W`) |

```
API4 HIST 5Y            five years of API4 spot
API4 HIST YTD           since 1 January
API4 HIST ALL           everything back to 2006
API4 HIST 2021-06-01 2023-06-30
                        the 2022 spike, from June 2021 to June 2023
API4 HIST 5Y M12        five years of the Month+12 forward
API4 GP 3M              GP is the Bloomberg-style alias
API4 HIST 3Y CANDLES W  three years of weekly candles
GOLD HIST 1Y CANDLES D  a year of daily candles
```

**The window row** above the chart (desktop): `1M` `3M` `6M` `YTD` `1Y`
`2Y` `5Y` `ALL`, then **FROM** and **TO** dates (calendar on the arrow,
or type and press Enter). The dates always show the window in force;
changing one makes a window of your own and no button is lit. Every
window is counted back from the series' last date, not from today, and
the choice sticks from one instrument to the next.

**The toolbar** above the chart (desktop):

| Group | Buttons | |
|---|---|---|
| Drawn as | `LINE` `CANDLES`, then `D` `W` `M` | Daily candles need each session's high and low, and only the Yahoo front months have them (stored from Yahoo's daily bars). The futures boards' history - Bloomberg's and the eSignal days - is one settlement a day, so `D` is greyed there; weekly and monthly candles are built from the settlements (first, highest, lowest, last of the period). Daily candles for the boards were considered and declined (2026-10-16): eSignal's open/high/low differ from Bloomberg's on the less liquid boards and would leave gaps on days COMMODEX is not running. |
| Studies | `MA20` `MA50` `MA200` `BB` `RSI` `STATS` | Simple moving averages, Bollinger bands (20, 2σ), RSI (14) in a pane under the chart, and the mean / 5th / 95th percentile rails. Computed over the **whole history**, so a 200-week average is valid from the first candle on screen. |
| Draw | `CURSOR` `TREND` `RAY` `H-LINE` `V-LINE` `FIB` `MEASURE` `CLEAR` | Pick a tool, click once (levels) or twice (lines, Fibonacci, measure) on the chart. It hands back to the cursor afterwards; `Esc` cancels one half drawn. |

Drawings stay where you put them — drag a handle or the line to adjust,
**right-click to remove** — and are saved per instrument and tenor in
`data/chart_drawings.json`, so they come back with the chart and stay
put whether it shows a line or candles. A ray continues past its second
point off the chart; Fibonacci draws 0 / 23.6 / 38.2 / 50 / 61.8 / 78.6 /
100 % of the move from the first point to the second (0 % at the
second); measure shows the change, % change and calendar days between
two points and isn't saved. The chart's choices (line or candles,
interval, studies) stick between sessions. Hovering reads out the value
under the cursor — open / high / low / close on a candle.

A tenor must be written `M12` — `12M` is twelve months of history, a
bare number a lookback in years, so the three can never be confused.

Alongside the chart: last, change and change %, the window and its
observation count, high and low **with the dates they occurred**,
position in range, mean/median/p05/p95, and annualised volatility from
daily log returns. On the desktop the chart also carries dashed rails at
the mean and the 5th/95th percentiles.

> **How far back.** Since the Bloomberg backfill (2026-10-16) every
> board carries its whole curve from Bloomberg's first generic - coal
> from 2006, Brent 1988, corn 1959 (COMMODEX.md, "Curve files and the
> Bloomberg backfill"). Deep tenors start later than Spot, as contracts
> that far out were listed later: WTI's Month+60 from 1997.

---

## SEAS — seasonality

`SEAS` · `SEASON` · `SEASONAL` · **F5**

Two views, switched by the **PERCENTILE BANDS | YEAR OVERLAY** toggle
at the top of the screen (or from the command line); the last one used
sticks.

**Arguments:** a number of years, and `YOY` or `BANDS` to pick the view.

```
API4 SEAS GO         API4 SEAS 5          NEWC SEAS 20       the bands
API4 SEAS YOY        this year against the last two and the 5-year range
API4 SEAS YOY 3      ... against a 3-year range instead
API4 SEAS BANDS      back to the bands
```

**Percentile bands** (the number is the lookback, default 10 years): two
charts — the seasonal quartile band with this year overlaid, and the
detrended index as bars around 100. Then a month-by-month table
(min / p25 / median / p75 / max / years / index) and a summary block
including the 21-day return distribution.

**Year overlay** — the traditional seasonal chart (the number is the
range's depth, default 5 years): every year laid on the same 1 Jan–31 Dec
calendar, weekends and holidays carrying the last price, the current
year to date in amber, the two before it, and the **range (min to max)
and average of the five years before this one** shaded behind. Hover to
read every year's value on that calendar day. Below: the same by month,
and today against the same day last year, the range's average (%), and
its position in the range. The 2022 spike stretches any range that
includes it — `SEAS YOY 3` leaves it out.

> **Envelope vs index.** The envelope shows where price actually traded,
> so it mixes in trend — a decade of coal inflation widens the band. The
> detrended index divides each year by its own mean first, leaving only
> within-year shape. **Trade off the index, not the envelope.**

Charts plot quartiles, not extremes: March 2022 printed 452 against a
~95 median, and including it flattens everything else into one line. Min
and max stay in the table.

---

## SPD — spreads

`SPD` · `SPREAD` · `SPREADS` · **F4**

**Argument — lookback years** (default `10`).

Without a pair, the full matrix of pairwise hub spreads with percentile,
z-score, mean and range. With a pair, that spread's history charted
against its mean and 5th/95th percentile rails, plus full statistics.

```
SPD GO               all pairs
API4-API2 SPD        South Africa vs Europe
API4-NEWC SPD        Atlantic vs Pacific
API2-NEWC SPD 5      five-year lookback
NEWC-API4            bare pair opens SPD
```

Both directions appear in the matrix (`API4-API2` *and* `API2-API4`) —
a desk thinks in whichever way it is positioned.

---

## NETBACK — freight, netbacks and arbitrage

`NETBACK` · `NB` · `ARB` · `FREIGHT` · **F6**

**Argument — origin port.** Defaults to the loaded instrument's own port
(API4 → Richards Bay, NEWC → Newcastle). Multi-word ports work:

```
NETBACK GO                   lanes out of the current instrument's port
NETBACK MUNDRA
NETBACK SOUTH CHINA
NEWC NETBACK                 lanes out of Newcastle
```

Three tabs:

- **Lanes out** — destination, vessel, freight, FOB, laid-in cost, the
  destination's own index and price, and the arb.
- **Netbacks in** — what every origin nets back from ARA, against its
  own market price.
- **Freight matrix** — the whole route book.

Known ports: origins **Richards Bay**, **Newcastle**, **Bolivar**;
destinations **ARA**, **Mundra**, **South China**.

> Freight rates are **yours to maintain** in
> [`commodex/config/freight.yaml`](commodex/config/freight.yaml) — no
> free feed publishes Baltic routes. The screen shows the matrix's
> `as_of` date and flags itself **STALE** after 14 days.

---

## DES — contract and physical description

`DES` · `PHYS` · `SPEC` · `SPECS` · `HP` · **F7**

Physical metadata (region, port, incoterm, currency/unit, calorific
basis, aliases), the contract specification (exchange, code, lot size,
tick size and value, settlement, listing), and energy equivalence
(MMBtu and MWh thermal per tonne, plus USD/MMBtu at the current spot).

> Every spec is flagged **`verified: false`** until you confirm it
> against the ICE contract page and flip the flag in
> [`commodex/config/specs.yaml`](commodex/config/specs.yaml). The screen
> displays that flag in red so a remembered number is never mistaken for
> an exchange-confirmed one.

---

## QUAD, HELP, REFRESH

**`QUAD`** · `4` · `GRID` — in the terminal build, tiles four panes
(monitor, curve, seasonality, spreads). On the desktop it opens the
watchlist dock over the curve and says so in the status line; dockable
panes are the native equivalent and can span monitors.

**`HELP`** · `H` · `KEYS` · `?` · **F1** — syntax, functions and keys.

**`REFRESH`** · `RELOAD` · `R` · **Ctrl+R** — polls all 19 eSignal
boards now, on a background thread. The desktop app also polls at
start-up and every 15 minutes. Each poll stores the boards, records the
day's opens if it is a weekday before 18:00 Zurich time, derives curve
points, and adds the day to `historical data/curves/<KEY>FutureCurves.csv`. At the
weekend (Saturday 00:00 to Monday 00:00 Zurich) nothing is polled or
stored, and MON and DAY show Friday's session. Each board
reports independently, so one dead page cannot abort the poll. See
"Daily opens and intraday" in COMMODEX.md for why the window exists.

---

## DAY — intraday

`DAY` · `INTRADAY` · `INTRA` · `ID` · `MOVE` · **F11**

```
BRN DAY                 Brent, today
DAY                     the instrument already loaded
API4 DAY SUMMARY        the nine strips, prompt month to Cal +1
API4 DAY Q              the quarterly board (also QUARTERLY; Y / CAL / YEARLY; M)
```

**One instrument, four views.** API4, API2, NEWC and globalCOAL have a
**SUMMARY | MONTHLY | QUARTERLY | YEARLY** toggle; TTF, JKM, Henry Hub,
Brent, WTI and iron ore **SUMMARY | MONTHLY**. SUMMARY is the contract
summary (see CRV) with each strip's move since the open — select a row
to follow that contract through the day (a strip averaged from months
has no single contract to follow). On the quarterly and yearly boards a
contract is named for what it is — Q1-27, Cal-27 — not by its first
month. The choice sticks between screens and sessions; `API4Q DAY`
still opens the quarterly board directly.

Every contract's move since the day's open, from the 15-minute polls:

- **Move by contract** — signed bars along the curve, so a sell-off in
  the front and a quiet back end read at a glance.
- **Path through the day** — one contract's last at every poll, against
  its open. The front contract to start; select a table row for another.
- **Table** — open, last, move, move %, high, low, the board's own time
  stamp, and *Open from*: `captured` (recorded in today's window) or
  `board` (COMMODEX was first opened after 18:00, so the open is read off
  the current board - after the evening flip that is the new
  settlement, and the move reads as zero).

Open is `last - change`, a blank change counting as zero: an untraded
contract's last is still the previous settlement. The coal boards carry
settlements only, so coal sits at zero most of the day.

**Yahoo instruments** show one contract — the front month Yahoo's
continuous ticker currently follows (`GOLD DAY` shows Dec'26, GCZ26) —
priced every 15 minutes from the contract itself. *Open from* reads
`quote`: the open is that contract's own previous settlement, so the day
a ticker rolls, the move is still the new contract's real move. Zero
means the contract's session hasn't started yet. Yahoo prices are
delayed 10–30 minutes.

---

## NEWS — headlines

`NEWS` · `N` · `TOP` · `HEADLINES` · `HL` · **F12**

```
NEWS                    every headline, newest first
API4 NEWS               the instrument's topic - coal
NEWS COAL               a topic: COAL OIL GAS (or LNG) POWER METALS PRECIOUS
                        AGS SHIPPING MINING MACRO CHINA GEO, or COMMODITIES
NEWS RICHARDS BAY       anything else is a search, title and summary
BRN NEWS OPEC           a topic and a search together
```

A bare `NEWS` is not tied to the loaded instrument; typing one narrows
to its topic. The screen has the same controls as buttons — topics
across the top, a source filter, a search box — and a preview of the
selected story's summary. **Enter or double-click opens the article in
your browser**; opened headlines dim, the last half hour's are lit. A
`~` before the time means the feed gives no time (Nikkei Asia): it is
when COMMODEX first saw the headline. `Ctrl+R` fetches every feed now;
otherwise every 5 minutes (Google News searches every 15). Feeds and
sources: COMMODEX.md, "News"; the list itself is `config/news.yaml`.

---

## FUND — fundamentals (Rhine water level, European gas storage)

`FUND` · `FUNDAMENTALS` · `FA` · **Ctrl+F**

Fundamental series are drawn like prices: each has a ticker that `HIST`
and `SEAS` accept, and `FUND` is the overview. Two datasets so far: the
**Rhine at Kaub** from the WSV's **PEGELONLINE** (the same readings the
ELWIS gauge page shows) and gas storage from **GIE AGSI+** (agsi.gie.eu)
— the EU total and each country.

### The Rhine at Kaub — `KAUB`

Aliases `RHINE` `RHEIN` `KAUBLEVEL` `RHINELEVEL`. Daily figures in cm
above the gauge zero, built from the 15-minute readings on the Berlin
calendar; the field is an argument (default `LEVEL`):

| Field | Aliases | |
|---|---|---|
| `LEVEL` | `MEAN` `AVG` `WATER` `WL` | the day's mean — the level quoted day to day |
| `LOW` / `HIGH` | `MIN` / `MAX` | the day's lowest / highest reading |
| `LAST` | `CLOSE` `LATEST` | the day's last reading |
| `FLOW` | `Q` `DISCHARGE` | discharge, m³/s (daily mean) — from the live feed only, so its history starts in September 2026 |

```
KAUB                    the level on HIST
KAUB SEAS YOY           this year against the last two and the 2021-25 range
KAUB HIST 2 CANDLES D   two years of daily candles: first, high, low, last reading
FUND KAUB               the overview, with Kaub's year overlay underneath
```

Drawn across the charts: the **record low** (25 cm, 22 Oct 2018),
**GlW** — the equivalent low water the fairway depth is guaranteed at
(77 cm) — the **mean** (208 cm, 2011-20), and **high-water marks I**
(460 cm, restrictions) and **II** (640 cm, navigation stops). HIST adds
the latest 15-minute reading and its time, the gap to GlW, an
approximate **fairway depth** (1.90 m at GlW, moved by the level's
distance from it) and a flag when the level is below the record low.
Everything compares in cm — a gauge zero is arbitrary (Kaub reads below
it), so no percentages and no seasonal index. The day in progress is
marked `P` and fills in hourly.

### Gas storage — `EUSTOR`, `DESTOR`, ...

| Ticker | Aliases | |
|---|---|---|
| `EUSTOR` | `STORAGE` `GASSTORAGE` `AGSI` `EUGS` `EUSTORAGE` | EU total |
| `DESTOR` `ITSTOR` `FRSTOR` `NLSTOR` `ATSTOR` `HUSTOR` `CZSTOR` `SKSTOR` `PLSTOR` `ESSTOR` `BESTOR` `ROSTOR` `BGSTOR` `HRSTOR` `DKSTOR` `LVSTOR` `PTSTOR` `SESTOR` `IESTOR` | `<CC>STORAGE`, `<COUNTRY>STORAGE` (`GERMANYSTORAGE`) | one country |
| `GBSTOR` | `UKSTOR` `UKSTORAGE` | United Kingdom |
| `UASTOR` | `UKRAINESTORAGE` | Ukraine |

**The field** is an argument, the way `M12` picks a tenor (default `FULL`):

| Field | Aliases | Unit | |
|---|---|---|---|
| `FULL` | `FILL` `FULLNESS` `%` | % | how full storage is |
| `TWH` | `GIS` `LEVEL` `STOCK` `INVENTORY` `VOLUME` | TWh | gas in storage |
| `NET` | `NETINJ` `FLOW` `FLOWS` | GWh/d | net injection (injection − withdrawal; negative = withdrawing) |
| `INJ` / `WD` | `INJECTION` / `WITHDRAWAL` `WDL` | GWh/d | the day's injection / withdrawal |
| `CAP` | `CAPACITY` `WGV` | TWh | working gas capacity |
| `CONS` | `CONSUMPTION` `DEMAND` | % | storage as % of annual demand (API only) |
| `INJCAP` / `WDCAP` | | GWh/d | injection / withdrawal capacity |

```
FUND                    the storage table: every country with data
EUSTOR                  EU storage, % full, on HIST
EUSTOR SEAS YOY         this year against the last two and the 2021-25 range
DESTOR HIST NET 2       two years of German net injection
DESTOR NET              the same - arguments straight after a storage ticker go to HIST
ITSTOR SEAS TWH         Italian gas in storage, seasonal
```

`CRV`, `SPD`, `DAY` and the other price screens refuse a storage ticker.
A bare `SEAS` or `F5`/`F8` stays on the storage series on screen (keeping
the field); a bare `CRV` goes back to the commodity last loaded.

**Comparisons are differences**, in the series' own unit: storage at
71.3 % against a 5-year average of 86.9 % is **−15.6 pp**, not "−18 %".
Only a TWh stock also shows a % change. SEAS's 21-day distribution is of
21-day changes; the detrended index is not drawn for a flow (its yearly
mean is near zero).

**HIST** on a storage series: the line (candles, studies and drawings
work too, saved per ticker *and field*), and beside it the last value,
the gas day and its status (`E` estimated, `C` confirmed), the **same
day last year and the 5-year average with the gaps in pp, the 5-year
low–high and where today sits in it** — below 0 % is under the range's
low, above 100 % over its high — then the window's range and
distribution.

**The FUND table**: region, gas day, % full, 1-day and 7-day change
(pp), last year same day and the gap, the 5-year average and the gap,
the 5-year low / high and position in range, TWh in store, capacity,
the week's average net injection, and status. EU first, then by
capacity. Countries that have stopped reporting drop to a footnote -
the UK (to Dec 2020, after Brexit) and Ireland (to Apr 2016, when its
only site closed); their history still draws on `HIST` and `SEAS`.
Below it, the highlighted country's year overlay. Enter or
double-click opens that country's `SEAS`; `F5` / `F8` open its SEAS /
HIST; `Ctrl+R` (or **Sync**) asks the API now.

**The Rhine table** above the storage one: the latest reading and its
time, the day's mean so far, the 1-day and 7-day change, last year and
the 5-year average (cm), the gap to GlW, the fairway depth, and
`BELOW RECORD LOW` when it is.

**Where the data comes from**: COMMODEX.md, "Fundamentals" — for Kaub,
your export plus PEGELONLINE's public feed (no key, synced hourly); for
storage, the AGSI+ API with a free key (every country back to 2011,
kept current), or the portal's Excel export (`python -m commodex fund
import`).

---

## SD — supply & demand (customs trade flows)

`SD` · `SND` · `S&D` · `TRADE` · `FLOWS` · **Ctrl+D**

McCloskey's customs trade data (Global Trade Tracker) from the
`supply-demand/` folder: **coal** (by coal type), **LNG**, **met coke**
and **petcoke** (non-calcined / calcined), monthly and yearly, in
tonnes. Imports are the importer's own customs by origin; exports the
exporter's own by destination — two views, not mirror images.

```
SD                              the last view
SD COAL IMPORTS CHINA           China's coal imports by origin
SD EXPORTS AUSTRALIA MONTHLY 2  two years of Australian exports, monthly
SD COAL IMPORTS INDIA YEARLY 10 ten years of India, yearly
SD LNG IMPORTS JAPAN            any dataset: COAL LNG COKE PETCOKE
```

Arguments in any order: dataset, `IMPORTS`/`EXPORTS` (`IMP`, `EXP`),
`MONTHLY`/`YEARLY` (`M`, `Y`), a window in years (`2`, `5`, `10` — the
nearest on the toggle at least that long) or `ALL`, and a country
(`CHINA`, `SOUTH KOREA`, or the start of a name).

The screen:

- **Dataset and product** — for coal, any coal type or *All coal* (the
  sum of the types: McCloskey gives all coal only as a total, and the
  types never overlap).
- **IMPORTS | EXPORTS**, **MONTHLY | YEARLY**, **2Y | 5Y | 10Y | ALL**.
- **The six biggest importers (or exporters)** as buttons, ranked on each
  country's own latest twelve months; every other country in the list.
  A country whose data has stopped (Russia's exports, to Dec 2022) is
  listed with its last month but not counted among the six.
- **Stacked bars** — the country's six biggest origins (destinations)
  over the window on screen, each its own colour, the rest as *Others*
  (the country's total less those shown). The **checklist on the right**
  picks which partners get a segment; *Top 6* resets it, *None* shows
  the total alone. Hover reads out every segment of a bar.
- **The table** — monthly: the latest month, the month before, the same
  month a year earlier and the change, the year to date against last
  year's same months; yearly: the latest year against the one before.
  Each partner's share of the window.
- Bars stop at the country's last reported month, so a slow reporter
  never shows a false collapse to zero.

The workbooks are read on every fundamentals sync when one has changed
(a new month's download beside the old one: the newest wins) — about two
minutes for coal, in the background, and they can stay open in Excel.
**Re-import** reads them all again. `python -m commodex fund sync` does
the same from the command line, `fund status` lists what is loaded.

---

## Instruments

**Coal** — each index publishes a monthly, quarterly and yearly strip.
Each board keeps its own ticker underneath (see the box below), but the
picker and MON list the index once, and DAY and CRV switch between its
boards with a toggle:

| Ticker | Aliases | Index | Basis |
|---|---|---|---|
| `API4` `API4Q` `API4Y` | `AFR` `AFRQ` `AFRY` `RB` `RICHARDSBAY` | API4 Richards Bay | FOB South Africa, 6,000 kcal NAR |
| `API2` `API2Q` `API2Y` | `ATW` `ATWQ` `ATWY` `ARA` `ROTTERDAM` | API2 ARA | CIF Northwest Europe, 6,000 kcal NAR |
| `GCRB` `GCRBQ` `GCRBY` | `GCF` `GCFQ` `GCFY` | globalCOAL Richards Bay | FOB South Africa, 6,000 kcal NAR |
| `NEWC` `NEWCQ` `NEWCY` | `NCF` `NCFQ` `NCFY` `NEWCASTLE` | Newcastle | FOB Australia, 6,000 kcal NAR |

**Everything else:**

| Ticker | Aliases | Instrument | Quoted in |
|---|---|---|---|
| `TIO` | `IRONORE` `IO` `FE62` | Iron Ore 62% Fe CFR China | USD/MT |
| `CU` | `COPPER` `OCD` | Copper LME 3-month | USD/MT |
| `BRN` | `BRENT` | Brent Crude | USD/bbl |
| `WTI` | `CL` `NYMEXWTI` | WTI Crude (NYMEX; ICE's WBS until 2026-10-16) | USD/bbl |
| `HH` | `HENRYHUB` `NATGAS` `NG` | Henry Hub Natural Gas | USD/MMBtu |
| `TTF` | `DUTCHTTF` | Dutch TTF Natural Gas | EUR/MWh |
| `JKM` | `LNG` | LNG Japan/Korea Marker | USD/MMBtu |

**Yahoo front months** — daily history from 2000, one price per day, so
a bare ticker opens `HIST`; `DAY` and MON's Last add a 15-minute price
from the front contract. The Yahoo ticker itself is always an alias.
Native units; `USD/t` shown alongside where exact (see COMMODEX.md):

| Ticker | Aliases | Instrument | Quoted in |
|---|---|---|---|
| `BRN.Y` `WTI.Y` | `BZ=F` `BZ` · `CL=F` | Brent, WTI (NYMEX) | USD/bbl |
| `TTF.Y` `HH.Y` | `TTF=F` · `NG=F` | Dutch TTF, Henry Hub (NYMEX) | EUR/MWh · USD/MMBtu |
| `HO` `RBOB` | `HO=F` `HEATINGOIL` `ULSD` · `RB=F` `GASOLINE` | Heating oil, RBOB gasoline | USD/gal |
| `GOLD` `SILVER` | `GC=F` `XAU` · `SI=F` `XAG` | Gold, silver (COMEX) | USD/troy oz |
| `PLAT` `PALL` | `PL=F` `PLATINUM` `XPT` · `PA=F` `PALLADIUM` `XPD` | Platinum, palladium | USD/troy oz |
| `HG` | `HG=F` `COMEXCOPPER` | Copper (COMEX) — `COPPER` stays LME | USD/lb |
| `CORN` `OATS` `WHEAT` | `ZC=F` · `ZO=F` `OAT` · `KE=F` `KE` `HRW` | Corn, oats, KC HRW wheat | US cents/bu |
| `RICE` | `ZR=F` `ROUGHRICE` | Rough rice | USD/cwt |
| `SOY` `SOYMEAL` `SOYOIL` | `ZS=F` `BEANS` · `ZM=F` `MEAL` · `ZL=F` `BEANOIL` | Soybeans, meal, oil | USc/bu · USD/short ton · USc/lb |
| `COCOA` `COFFEE` `SUGAR` | `CC=F` · `KC=F` `ARABICA` · `SB=F` `SUGAR11` | Cocoa, coffee, sugar No. 11 | USD/t · USc/lb |

Existing aliases keep their meaning: `CL` is still WTI, `NG` Henry Hub,
`RB` API4 and `COPPER` LME copper — type `CL=F`, `NG=F`, `RBOB`, `HG`
for the Yahoo ones. Since 2026-10-02 `GC` `SI` `PL` `PA` `CC` `ZC` `ZS`
`ZM` `ZL` are the eSignal boards (below), not Yahoo aliases; `GOLD` and
the others now open `CRV`, as they have a curve.

**eSignal metals and ags boards** (added 2026-10-02) — the whole listed
curve and intraday moves, polled every 15 minutes with the coal boards.
Nine of them are the same exchange contracts as a Yahoo series above
and are **one instrument with it**: you type the Yahoo name, `CRV`, `DAY`
and MON draw the eSignal board, and `HIST` / `SEAS` show Yahoo's long
history with a **YAHOO | BOARD** toggle for the board's own record
(Bloomberg's curve history to 2026-10-15, the eSignal capture since)
(`GOLD HIST ESIGNAL`; the choice sticks). The two sources' data is never
mixed - each keeps its own key, and the board key typed (`GC`) opens on
the board.

| Market (you type) | Board | Page | Board quotes in |
|---|---|---|---|
| `GOLD` `SILVER` | `GC` `SI` | COMEX | USD/troy oz |
| `PLAT` `PALL` | `PL` `PA` | NYMEX | USD/troy oz |
| `COCOA` | `CC` | ICE US | USD/t |
| `CORN` `SOY` | `ZC` `ZS` | CBOT | US cents/bu (USD/t alongside) |
| `SOYMEAL` `SOYOIL` | `ZM` `ZL` | CBOT | USD/short ton · USc/lb (USD/t alongside) |

Three boards stand alone - no Yahoo series of the same contract:

| Ticker | Aliases | Instrument | Quoted in |
|---|---|---|---|
| `ZW` | `SRW` `CBOTWHEAT` `CHICAGOWHEAT` | Wheat, CBOT soft red winter (Yahoo `WHEAT` is Kansas City HRW) | USc/bu |
| `ICF` | `B3COFFEE` `BRCOFFEE` `COFFEEB3` | Arabica coffee, B3 Brazil (Yahoo `COFFEE` is ICE Coffee "C") | USD per 60-kg bag (USD/t alongside) |
| `ALI` | `ALUMINIUM` `ALUMINUM` `ALU` | Aluminium, COMEX | USD/t |

The CBOT grain pages print cents and eighths (`500'2` = 500.25 c/bu);
the `?s=` pages also list a stock of the same ticker (Planet Labs on PL,
Zscaler on ZS, Zoom on ZM, Chemours on CC, Shoulder Innovations on SI),
which the reader drops: a row with neither a contract month nor one in
its symbol is not a future. Each board's times are read on its
exchange's clock - New York for COMEX/NYMEX and cocoa, Chicago for the
grains, São Paulo for B3 - with the Globex evening session starting the
next trading day.

**Monthly prices, no futures market** (added 2026-10-02) — the World
Bank's monthly Pink Sheet, back to 1960. A bare ticker opens `HIST`;
`SEAS` measures returns over one month; `CRV` and `DAY` have nothing to
show and say so; MON shows the latest month as "monthly average". See
COMMODEX.md, "Monthly prices with no futures market".

| Ticker | Aliases | Instrument | Quoted in |
|---|---|---|---|
| `PR` | `PHOSPHATE` `PHOSROCK` `PHOSPHATEROCK` | Phosphate rock, f.o.b. North Africa (World Bank) | USD/t, monthly average |


Aliases are single tokens — `RICHARDSBAY`, not `RICHARDS BAY`. (Port
*names* in `NETBACK` arguments do take spaces.)

> **Why granularity gets its own ticker.** The quarterly and yearly
> strips label a period by its first month, so `AFR`, `AFRQ` and `AFRY`
> all publish a row called "Jan'27" — at 118.20, 120.93 and 119.23 on
> 2026-08-31. Sharing a ticker would silently collapse three different
> contracts into one.

> **Henry Hub uses `?symbol=NG=1`, not `?s=NG`.** The search endpoint
> returns NOVAGOLD RESOURCES INC (NYSE ticker NG) as its first row,
> which would otherwise be stored as a gas price.

### Spreads across instruments

`SPD` refuses pairs whose units differ: `TTF-JKM` mixes EUR/MWh with
USD/MMBtu, so it reports the mismatch instead of a plausible-looking
number. The spread matrix additionally groups by family — coal, crude,
gas — so `JKM-HH` (the LNG arb) appears but coal against copper does
not, even though both are USD/MT.

When two legs do not share a front month, the lowest tenor they both
quote is used and shown in the `Tenor` field. `BRN-WTI` resolves to M3,
because Brent trades further forward than WTI.

---

## Keys

| Key | Action |
|---|---|
| `F1`…`F8` | Help, Monitor, Curve, Spreads, Seasonality, Netback, Specs, History |
| `F11` | Intraday (`DAY`) |
| `F12` | News (`NEWS`) |
| `Ctrl+F` | Fundamentals (`FUND`) — gas storage, the Rhine |
| `Ctrl+D` | Supply & demand (`SD`) — customs trade flows |
| `F9` / `F10` | Equity dashboard / last equity symbol |
| `Esc` | Back through screen history |
| `Alt+Home` | Home - the watchlist, with the back-stack cleared |
| `Ctrl+L` | Focus the command bar |
| `Ctrl+R` | Poll the boards now (also automatic every 15 minutes) |
| `Ctrl+M` | Toggle the watchlist dock *(desktop only)* |
| `Ctrl+Q` | Quit |

**Desktop charts:** scroll to zoom, drag to pan, right-drag for a zoom
box, right-click for autoscale and PNG export. The crosshair snaps to
the nearest real observation rather than the pixel under the cursor.

---

## Command line

```
RunCommodex.bat                          desktop app
python -m commodex gui                   same
python -m commodex tui                   terminal version
python -m commodex status                what the store holds
python -m commodex migrate               sync DuckDB to the Excel workbooks
python -m commodex refresh               poll the boards once
python -m commodex render "API4 CRV GO"  print one screen to stdout
python -m commodex fund                  the gas-storage table
python -m commodex fund import FILE.xlsx [--region DE]   the portal's export
python -m commodex fund key              save the AGSI+ API key (prompted)
python -m commodex fund sync [--full]    pull from the API now
python -m commodex fund status           what is stored, last sync
```

`render` needs no TTY, which makes it the quickest way to check a screen
or pipe output somewhere else.

> **One process at a time.** DuckDB permits a single read-write
> connection, so command-line calls fail while the desktop app is open.
> They report this in plain language rather than a traceback — close the
> window, or just use the running app.

`refresh` polls all 19 boards once - exactly what the desktop app does
every 15 minutes - and prints, per board, whether the day's opens were
captured, confirmed or skipped (and why), and whether its workbook was
written. Curve points are derived from the captured opens, which is
what makes CRV, SEAS and HIST work for instruments with no Excel archive
of their own; history accumulates from the first captured day, 29 Sep
2026. Days are Zurich trading days, never UTC calendar days.

---

## In the engine but not yet on a command

These are implemented, tested and importable, but no screen calls them
yet. Available from Python against the same store:

| Capability | Where |
|---|---|
| Dark / spark / climate spreads (coal-vs-gas switching) | `core.units.dark_spread`, `spark_spread`, `climate_spread` |
| Unit and calorific conversion (MT/ST/LT/lb, MMBtu, MWh, CV rebasing) | `core.units` |
| Butterflies and calendar spreads on any tenors | `analytics.spreads.butterfly`, `calendar_spread` |
| Rolling inter-hub correlation | `analytics.spreads.rolling_correlation` |
| Monthly return heatmap matrix | `analytics.seasonality.monthly_return_matrix` |

```python
from commodex.data import open_store
from commodex.analytics import butterfly
from commodex.core.units import dark_spread

store = open_store()
print(dark_spread(85.0, 110.50, cv_kcal_kg=6000, efficiency=0.38,
                  carbon_price=72.0, fx=0.92))
print(butterfly(store.curve_history("API4"), 1, 2, 3).tail())
```

The dark/spark spread functions take their power, gas and carbon
prices as arguments; a `power.yaml` of marks was drafted but never wired
(`commodex/config/0ld/power.yaml`).

---

## Not built

No news/RSS feed or sentiment tagging, no `ASK` natural-language
copilot, no port stock / vessel queue tracking, and no crude or refined
products (crack spreads, Brent/WTI/Dubai) — the registry lists only
instruments that have a working data connector rather than inventing
sources.
