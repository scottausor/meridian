# Tests

Plain scripts, no framework. Each prints a line per check and exits
non-zero if any fail, so `python tests/test_equities.py` is the whole
interface.

```
python tests/test_equities.py       data layer: universe, provider, store,
                                    analytics, service, command parser
python tests/test_cli.py            the `commodex eq ...` command group
python tests/test_store_modes.py    read-only / read-write
                                    open modes on the equities database
python tests/test_ui.py             the Qt screens, headless
python tests/test_navbar.py         the function strip, through the real
                                    MainWindow
python tests/test_curve_archive.py  historical workbooks: loader, store
                                    sync, and the migration guard
python tests/test_boards.py         board polling, daily opens, the open
                                    workbooks and the intraday view
python tests/test_yahoo_commodities.py
                                    Yahoo front months: registry, units,
                                    dating, sync, cross-unit spreads
python tests/test_news.py           news: feed formats, topics, store,
                                    refresh, the NEWS screen
python tests/test_analysis_tools.py SEAS year overlay, HIST candles,
                                    studies and drawing tools
python tests/test_strips.py         the contract summary, DAY's and CRV's
                                    tenor toggles, each index listed once
python tests/test_metals_ags.py      the eSignal metals and ags boards, one
                                    instrument per market (Yahoo + board)
python tests/test_bloomberg.py       the Bloomberg backfill and the curve
                                    files the eSignal capture extends
python tests/test_agent_data.py       the lake, WEI/CMDTY histories, the MCP
                                    tools, the curve files catching up,
                                    exchange holidays, the collector's light
python tests/test_worldbank.py       phosphate rock from the World Bank:
                                    the Pink Sheet, sync, monthly screens
python tests/test_sd.py              supply & demand: the trade workbooks,
                                    the folder scan, the SD screen
python tests/test_fundamentals.py   gas storage and the Rhine at Kaub:
                                    grammar, files, APIs, sync, overview,
                                    HIST / SEAS / FUND
python tests/check_commodities.py   the commodity side is unchanged
```

## No network, ever

Yahoo is replaced by `FakeBackend` in `test_equities.py`, which returns
the same frame shapes the real backends do - including their failure
modes, since `SPCX` is modelled as a symbol that answers with nothing.
Everything downstream of the backend is the real code. So the suite runs
identically on a machine that cannot reach Yahoo, which is the point:
these tests were written on one.

`test_ui.py` needs `QT_QPA_PLATFORM=offscreen` and imports it from the
other file, so run it from the project root:

```bash
QT_QPA_PLATFORM=offscreen python tests/test_ui.py
```

On Windows PowerShell: `$env:QT_QPA_PLATFORM = "offscreen"` first.

## What each one is guarding

| | Guards against |
|---|---|
| `test_equities.py` | Provider batching and partial failure, bar normalisation across every column shape Yahoo returns, idempotent writes, calendar-window returns refusing to measure past the archive, adjusted vs raw close, the whole-batch-failed write path |
| `test_store_modes.py` | `eq status` on a fresh checkout, where DuckDB will not open a missing database read-only |
| `test_ui.py` | Widget construction, a real paint pass on every tab, signal arity, grid reflow, tile width consistency across sections |
| `test_navbar.py` | Every strip key reaching the right screen and lighting only its own button, the picker re-running the current screen with its arguments, typed commands keeping the strip in sync, HOME clearing the back-stack, keys never stealing focus from the command bar. Runs against a *copy* of `commodex.duckdb` so the real one is never opened |

Screenshots from the Qt tests go to the system temp dir, never into
`tests/` - the project is inside OneDrive.
| `test_curve_archive.py` | Zeros read as unquoted while negatives survive, revised values replacing stale ones, withdrawn points removed, workbook beating board points only within its own span, a failed sync rolling back completely, and the guard refusing a stale or mislabelled workbook - the exact accident of 2026-09-29, when June copies were dropped over the real files. Builds its own workbooks in a temp dir |
| `test_boards.py` | Nothing fetched or stored from Saturday 00:00 to Monday 00:00 Zurich (Friday 23:59 and Monday 00:00 still polled, winter time too) and MON / DAY showing Friday's session meanwhile; the capture window in Zurich time across both DST regimes, open = last - change with a blank change as zero, position ranks, first capture standing while later polls cross-check, a board recorded whole or not at all (the 2026-10-02 partial board that made a 2028 Brent contract "Spot"), a dead contract re-listed with no time or ahead of the day's front not recorded, a contract priced later re-positioning the day's curve and rewriting its workbook column, the repair replaying a day's polls and blanking a surplus cell, evening polls snapshotting without recording, workbooks round-tripping through the archive's own loader, never overwriting a filled cell, and a workbook held open in Excel reported rather than raised. Fake eSignal, fixed clock |
| `test_yahoo_commodities.py` | No alias naming two instruments (the index would silently keep one) and none claimed by the equity router, every per-tonne factor against a hand calculation, closes filed under Yahoo's next session with today's live bar never used, contract codes parsed, the gold 28 Sep gap repaired from the front contract while a roll inside the window and a mid-roll day are left alone, current series skipped (weekends included) but re-asked while the front contract is unknown, a truncated download refused, the Excel mirror taking corrections where the eSignal record refuses them, the 15-minute price measured against the contract's own settlement (Brent -0.91 on its roll day, not -8.36; zero before a session opens; Friday's move at weekends) through to DAY and MON, and COMEX-LME copper spread in USD/t. Fake Yahoo |
| `test_news.py` | Every feed shape in use (RSS 2.0, Nikkei's undated RSS 1.0, Atom, Google News with the publisher's name and " - Reuters" taken off the headline), broken XML repaired, old search results and future dates handled, tracking parameters stripped, conditional GETs (ETag, 304) and refused oversize responses; topic rules (the Fed but not "fed up", gold but not Goldman); NEWS / `API4 NEWS` / `NEWS COAL` / searches; one row per story across feeds; feeds due by their own interval, failures kept with their last good ETag; the package importing nothing from the price side; and the screen itself - filters, search, the source list, opening a story in the (faked) browser. No network |
| `test_analysis_tools.py` | HIST's windows: 1M..5Y, YTD and ALL typed or clicked, any `<n>M`/`<n>Y`, a bare number as years, tenors and intervals never taken for periods, a date range in either order or open-ended, windows counted back from the series' last date and clipped to its first, the setting saved and read back; the eight buttons, FROM/TO showing the window in force, statistics over the window only, the choice sticking, dates making a window of their own with no button lit, a period with candles typed together. Then: | Candles from one-price-a-day data and from session bars, SMA / Bollinger (population sigma) / RSI edge cases / Fibonacci / measure against hand values; the year overlay on a synthetic series whose every value names its year and day (current year stops at its last print, past years run to 31 Dec, 1 Jan carries the prior close, 29 Feb dropped, 2021-25 envelope); session bars stored without the live one; the HIST chart driven like a user (tool, click, click), drawings saved, reloaded, removed and kept per instrument, Esc; the SEAS toggle, its table and its stickiness. Offscreen, no network |
| `test_fundamentals.py` | Storage tickers and field tokens colliding with nothing (instruments, functions, the equity router, chart / view / tenor words - `PCT` was one); `EUSTOR CRV` refused, a bare `CRV` over storage falling back to the commodity; the portal's export read by header (injection is not injection capacity, `-` is missing, newest-first reversed); revisions replacing a day while an older workbook can't undo the API; a Germany export loaded as EU refused; API paging, the `x-key` header, EU's two spellings, an error payload, read timeouts retried (not for ever, and never a 403); sync from 2011 on a region's first API call even after a workbook, 60 days after, skipped within 3 hours, one failure not stopping the rest, a bad key stopping at once, the real key never reached; the overview on a series whose every value is known (+0.1 / +0.7 pp, +1 pp on last year, +3 pp on the 2021-25 average); HIST and SEAS comparing in pp; a country that stopped reporting (the UK after 2020) moved to a footnote; the FUND table, its selection and Enter. **Kaub:** 15-minute readings to Berlin days (API offsets, a UTC stamp landing on the next day, the day in progress `P`), open / high / low / last / mean; the export read with its gauge taken from the file name, a file naming none or another gauge refused; the daily copy in `historical data/pegel/` round-tripping on "another computer" and not rewritten when unchanged; the feed asked for level and discharge with no key, its clipped first day never replacing a full one, an older export unable to undo it; the gauge's marks, and the fairway depth (109 cm at -4 cm); `W` not a field (it is HIST's weekly); daily candles for the level but not the discharge; cm, never %, and no seasonal index; the Rhine row flagged below the record low; `FUND RHINE` picking the row. No network |
| `test_strips.py` | The nine strips on a coal index from its own boards - prompt past a dead row on the board, quarters after the current one, the quarterly board's Q1-27 rather than the months' average, cals from the yearly board - and on TTF from its months, October expired so November is prompt, a missing month leaving the strip blank rather than averaged short; DAY's SUMMARY / MONTHLY / QUARTERLY / YEARLY toggle driven like a user, quarters and years labelled Q1-27 / Cal-27, the choice sticking and falling back where a view does not exist, typed `DAY Q` / `DAY CAL` / `API4Q DAY`; CRV's quarterly and yearly tenors named by contract; 36 listed of 53 instruments. No network |
| `test_metals_ags.py` | The eSignal page built here: cents-and-eighths (500'2 = 500.25), the search page's stock row dropped while LME copper's month-less rows stay; twelve boards, no alias naming two instruments (GC moved from Yahoo to the board), nine twins listed once, B3 coffee per 60-kg bag to USD/t; each exchange's clock and Globex evening roll; one market from two sources - MON on the board with the seasonal on Yahoo, a board not yet polled leaving MON on Yahoo, HIST and SEAS toggling YAHOO / ESIGNAL and the choice sticking, GC typed meaning the board, DAY and CRV naming GOLD (GC). No network |
| `test_sd.py` | McCloskey's trade layout built here - the title row that itself ends in "country", partner Total rows, coal's All coal Total, trailing blank rows; blanks and zeros not stored, petcoke's product from the sheet name; the folder scan importing what changed, skipping what did not, the newest of two downloads replacing (not adding to) the dataset; all coal by partner as the sum of the types with the total never doubled, Others = total less the partners shown; reporters ranked on their own last 12 months, Russia's stopped exports listed with their last month but not among the top six; the screen driven like a user - top-6 buttons, six origins + Others, unticking a partner, Top 6, a coal type, a view with no data clearing the table, yearly not called a part year, the choices sticking. No network |
| `test_bloomberg.py` | Generics as positions (XO1 = Spot, the grains' space kept); a settlement filed under the market's next trading day - Friday's under Monday, a deep generic's missing day a gap not a shift, the last settlement left to eSignal; globalCOAL from the quarterly's two generics only; a pull resumable after Bloomberg's limit, never asking twice, recording what Bloomberg lacks; Bloomberg replacing the archive where they differ but not the eSignal days, every overlap reported, a re-load adding nothing; the curve file as the workbook on its side, an eSignal day appended as one line, a changed day rewritten in place, a file locked by Excel caught up on the next poll with a widened header; migrate rebuilding a store from the files; the archive re-synced unable to write over Bloomberg yet still writing days Bloomberg lacks. No Terminal, no network |
| `test_worldbank.py` | The Pink Sheet's layout built here: the title block, a column found by name without its footnote stars, "…" months left out, each month filed under its first day; the workbook's address read from the World Bank page with the last one seen as fallback; the first sync, no download while last month is stored, one quiet download before the next month is published, a block revision accepted, a shorter or largely rewritten sheet refused, offline reported; monthly volatility annualised by 12 and SEAS returns over one month while daily series are unchanged; MON's "monthly average" with no 1D, HIST, SEAS, and CRV / DAY / DES saying what PR is. No network |
| `check_commodities.py` | The commodity store, grammar and aliases behaving exactly as before, and no equities module importing the commodity data, analytics or UI layers |

## Two interpreters

The suite was run against both `pandas 2.2` and `pandas 3.0`, which is
how the `object`-dtype regression in `add_quotes` was found - a batch
where every symbol failed produced an all-`None` timestamp column that
`fillna` demoted out of datetime, and only pandas 3 rejected it. Worth
keeping up if a second interpreter is available.
