"""How an agent (OpenClaw, a notebook, any script) reads Final Terminal's data.

Needs `duckdb` and `pandas` (pip install duckdb pandas). Never opens the terminal's database,
so it works while Final Terminal or PTV3 is running.
"""
import duckdb

LAKE = r"C:\Users\scott\OneDrive\Documents\Research\Final Terminal\lake"

db = duckdb.connect()                                   # in memory
db.execute(open(LAKE + r"\catalog.sql", encoding="utf-8").read())

# Today's day-on-day change of the coal fronts
print(db.sql("""
    SELECT instrument, date, last, prev_last, change, round(change_pct, 2) AS pct
    FROM latest_curve_changes
    WHERE instrument IN ('API2', 'API4', 'NEWC') AND maturity_rank <= 3
    ORDER BY instrument, maturity_rank
""").df().to_string(index=False))

# The API2 Cal-27-ish part of the curve, last 5 days (Month+13..Month+24)
print(db.sql("""
    SELECT date, avg(last) AS m13_m24 FROM curves
    WHERE instrument = 'API2' AND maturity_rank BETWEEN 13 AND 24
    GROUP BY date ORDER BY date DESC LIMIT 5
""").df().to_string(index=False))

# Intraday: Brent front month through the latest day (UTC), every poll
print(db.sql("""
    WITH q AS (
      SELECT *, row_number() OVER (PARTITION BY scraped_at
                                   ORDER BY contract_month NULLS LAST, contract_key) AS r
      FROM intraday
      WHERE instrument = 'BRN' AND scraped_at::DATE = (SELECT max(scraped_at)::DATE FROM intraday))
    SELECT scraped_at, symbol, last, change FROM q WHERE r = 1 ORDER BY scraped_at DESC LIMIT 8
""").df().to_string(index=False))

# EU gas storage, % full
print(db.sql("""SELECT date, value AS pct_full FROM gas_storage
                WHERE region = 'EU' AND field = 'full' ORDER BY date DESC LIMIT 5""").df().to_string(index=False))
