# Meridian data for agents

Your agents (OpenClaw, Claude, scripts, notebooks) read **`lake/`**: plain
Parquet files that the background collector republishes every 5 minutes from 08:00 to
20:00 and every 15 minutes overnight, whether the app is open or not. Nothing here locks anything, so agents can
read while the collector is writing.

`lake/markets/` also holds the WEI / CMDTY prices (`quotes.parquet`, 10 years
of daily bars in `history.parquet`), the ECO calendar (`eco.parquet`) and CFTC
COT (`cot.parquet`). `python -m finalterminal collector status` (or
`data/collector.json`) says when the data was last updated.

**Never open `data/*.duckdb` from an agent.** DuckDB lets only one process
hold a database file, and on Windows that process locks it against everyone,
read-only readers included. That is the "access denied" agents got on PTV3's
`commodex.duckdb` while COMMODEX was open (reproduced and checked on
2026-12-10).

## Three ways in

**1. Any DuckDB (OpenClaw, any script):** only `duckdb` and `pandas` are needed.

```python
import duckdb
db = duckdb.connect()
db.execute(open(r"C:\Users\scott\OneDrive\Documents\Research\Final Terminal\lake\catalog.sql").read())
db.sql("SELECT * FROM latest_curve_changes WHERE instrument = 'API2'").df()
```

There is a worked example in `examples/agent_example.py`.

**2. Python helpers** (run with Meridian's venv):

```python
from finalterminal import agents
agents.curve("API4")                  # latest curve + day-on-day change
agents.history("BRN", tenor=0, start="2020-01-01")
agents.changes()                      # every instrument's latest daily change
agents.intraday("TTF")                # every poll of the latest day, front month
agents.gas_storage("DE")
agents.news("richards bay", days=3)
```

**3. MCP, for Claude.** `.mcp.json` in this folder registers the
`final-terminal` server, so Claude Code opened in this folder sees it. The
server only reads the lake, in a DuckDB session sandboxed to that folder.

Tools:
- `data_status`, `list_instruments`
- `get_curve`, `get_history`, `daily_changes`
- `get_intraday`, `latest_quotes`
- `gas_storage`, `trade_flows`, `search_news`
- `query` (one read-only SQL statement)

## Views (catalog.sql)

| View | What |
|---|---|
| `curves` | every curve point: instrument, date, maturity, maturity_rank (0 = Spot = first listed contract), last, source. 53 instruments, 1959 to today |
| `spot` | maturity_rank 0 only |
| `daily_changes` | each point against the previous day: prev_date, prev_last, change, change_pct |
| `latest_curve_changes` | each instrument's latest day against the day before |
| `intraday` | every board poll (eSignal every 5 min, Yahoo front contracts). `scraped_at` is UTC |
| `latest_quotes` | the latest poll of every board |
| `daily_opens` | each contract's captured open per trade date |
| `ohlc` | daily OHLC bars (Yahoo front months) |
| `gas_storage`, `rhine_kaub`, `fundamentals`, `reference_levels` | GIE AGSI+ and PEGELONLINE |
| `trade_flows` | supply & demand customs flows: coal, LNG, met coke, petcoke |
| `news` | headlines with summary, topics and link |
| `equity_bars`, `instruments`, `yahoo_fronts` | as named |

Conventions are the same as PTV3. Every stored price is the day's **open**,
meaning the settlement published the evening before. Spot is the first
listed contract.

`lake/manifest.json` says when the lake was last published and what it covers.
