# EQUITIES

The Yahoo-sourced half of the terminal: stocks, indices, crypto and FX,
sitting alongside the ICE commodity complex in the same window.

```
python -m commodex gui              F9 opens the equity dashboard
python -m commodex eq refresh       seed or update the cache
python -m commodex eq dash          print the dashboard to stdout
python -m commodex eq quote NVDA    one symbol in detail
python -m commodex eq check         can this machine reach Yahoo at all
```

## Separate from commodities on purpose

Nothing in `commodex/equities/` imports the commodity store, and the
commodity panels do not import the equity ones. The two sections share
the window, the theme, the table models and the chart base class, and
nothing else.

| | Commodities | Equities |
|---|---|---|
| Source | eSignal boards, Excel curve archive | Yahoo Finance |
| Database | `data/commodex.duckdb` | `data/equities.duckdb` |
| Registry | [`core/symbols.py`](commodex/core/symbols.py) | [`equities/universe.py`](commodex/equities/universe.py) |
| Grammar | [`core/command.py`](commodex/core/command.py) | [`equities/command.py`](commodex/equities/command.py) |
| Screens | MON CRV HIST SEAS SPD NETBACK DES | EQ, EQD |

Two DuckDB files rather than two schemas in one, because DuckDB allows a
single read-write process per file: keeping them apart means
`commodex eq refresh` runs from a terminal while the desktop app holds
the commodity store open.

## Commands

```
EQ                    the dashboard
EQ NVDA               detail screen for one symbol
EQ NVDA 5Y            same, with a five-year chart
EQ NVDA REFRESH       re-pull that symbol, with bid/offer and fundamentals
EQ REFRESH            re-pull every tile
NVDA                  bare ticker, when it is not a commodity alias
5Y                    re-range whatever equity is on screen
```

Keys: `F9` dashboard, `F10` last symbol, `Ctrl+R` refresh the section
that has the floor, `Esc` back (detail → dashboard → commodity monitor).
Clicking a tile opens its detail screen; the search box takes any Yahoo
ticker, listed here or not.

**Commodity aliases win a bare token.** `CL` stays WTI crude and `NG`
stays Henry Hub even though Yahoo would answer both with a company
(Colgate-Palmolive and NovaGold respectively). Type `EQ CL` to reach the
equity. Nothing that worked before this section existed behaves
differently now.

## The two screens

**EQ** — every watchlist symbol as a tile: price, change, percentage
change and a 90-day sparkline, grouped into the nine sections. A tile
reads `stale` when its quote is over a day old and `no data` when Yahoo
returned nothing; hovering gives the reason.

**EQD** — chart with 50 and 200-day moving averages, volume underneath,
and five tabs:

| Tab | Holds |
|---|---|
| Quote | last, bid/offer with sizes and spread in bps, open, previous close, day and 52-week ranges, volume, market cap |
| Performance | returns over 1D → 5Y, realised vol, max drawdown, distance from the moving averages |
| Profile | sector, industry, country, employees, website, business summary |
| Fundamentals | valuation, margins, returns, balance sheet, dividend, analyst targets |
| History | the full OHLCV table, newest first |

## Data sources, and what each one can give you

The provider picks the best backend available at import time:

| | `yfinance` | `chart-api` (fallback) |
|---|---|---|
| Needs | `pip install yfinance` | nothing beyond `requests` |
| Prices and history | yes | yes |
| Bid / offer | yes | only if the cookie+crumb handshake succeeds |
| Fundamentals and profile | yes | no |

The fallback talks to `v8/finance/chart`, which needs no authentication.
Bid/offer and the fundamentals block live behind Yahoo's
crumb-protected `quoteSummary` endpoint, which is what `yfinance` knows
how to negotiate and why it is the recommended install. Where a field
cannot be had, the screen says which of the two reasons applies rather
than showing a zero.

`commodex eq check` reports which backend is live and probes one symbol
end to end.

## Refreshing is always explicit

Opening a screen renders whatever is cached. The wire is touched only by
the Refresh button, `Ctrl+R`, an `EQ ... REFRESH` command, or the CLI. So
the dashboard works with no connectivity, and an idle window never
hammers Yahoo.

Two depths of refresh, because they cost very differently:

- **Bulk** (`EQ REFRESH`, the dashboard button, `eq refresh`) — 5 years
  of daily bars and a light quote for all 38 symbols. No bid/offer: that
  needs a second round trip per symbol.
- **Single symbol** (the detail Refresh button, `eq refresh NVDA`) —
  adds bid/offer, the company profile and the fundamentals.

## Conventions that matter

**Returns use the adjusted close, levels use the raw close.** A 4-for-1
split is a 75% drop in the raw close and no return at all. Anything that
compounds — period returns, volatility, drawdown — runs on `adj_close`,
while every quoted price is the raw close, because that is the number
the exchange printed.

**Windows are calendar-based, not bar-based.** `3M` means the last close
on or before the date three months ago, not the close 63 bars back.
Crypto trades 365 days a year and equities about 252, so a fixed bar
count would quietly mean different things per asset. A window the cache
cannot cover returns `--`, never a number measured from the first bar
available.

**Decimals follow the quote, not a house style.** Bitcoin at six figures
gets 2dp, XRP under a dollar gets 6, FX always gets 4. `^TNX` is a yield
in percent and is labelled as one; `^VIX` is annualised volatility
points, not a price.

## Symbols worth knowing about

| Symbol | Note |
|---|---|
| `SPCX` | SpaceX is privately held and has never listed. SPCX was a since-redeemed SPAC ticker, so Yahoo returns nothing. The tile is expected to read `no data`. The nearest listed proxy is `DXYZ` (Destiny Tech100), which holds a SpaceX stake. |
| `^TNX` | A yield in percent. A rising line means Treasury prices fell. |
| `^VIX` | 30-day implied volatility on S&P 500 options, in annualised percentage points. Not buyable directly. |
| `ZAR=X` | Rand per US dollar, so a rising line is a *weaker* rand. `EURUSD=X` runs the other way. |
| `DX-Y.NYB` | An index level, not a rate, so it is formatted like an index. |

Indices, FX pairs and crypto have no exchange book and no company
filings, so the bid/offer and Profile panels say so instead of showing
dashes.

## Layout

```
commodex/equities/
  universe.py    the watchlist, its sections, and symbol resolution
  provider.py    Yahoo access - yfinance backend + chart-API fallback
  store.py       DuckDB cache (data/equities.duckdb)
  analytics.py   returns, volatility, drawdown, moving averages
  service.py     what the screens ask for, assembled from the three above
  command.py     the EQ grammar
  cli.py         python -m commodex eq ...
commodex/desktop/
  equity_charts.py   price, volume, sparkline, 52-week range bar
  equity_panels.py   the dashboard and detail screens
```

`analytics.py` takes frames and returns dicts — no UI, no network, no
DuckDB — so every statistic is testable against a synthetic series.
