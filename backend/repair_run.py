#!/usr/bin/env python3
"""One-off: repair stale T212 tickers via Yahoo search, fetch their data, rebuild state."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import connect, load_config
import marketdata, compute

cfg = load_config()
con = connect(cfg["db_path"])

n = marketdata.repair_unresolved(cfg, con, log=print)
print(f"\nrepaired: {n} symbols")

# fetch daily + hourly for anything still missing data
rows = con.execute("""
    SELECT s.ticker, m.yahoo FROM snapshots s
    JOIN symbol_map m ON m.t212_ticker = s.ticker AND m.status='ok'
    WHERE s.pie_id > 0 AND s.ts = (SELECT MAX(ts) FROM snapshots)
    GROUP BY s.ticker""").fetchall()
missing = [r["yahoo"] for r in rows
           if con.execute("SELECT COUNT(*) FROM prices WHERE symbol=?", (r["yahoo"],)).fetchone()[0] == 0]
print(f"still missing daily: {len(missing)} -> {missing}")
if missing:
    marketdata.fetch_batch(con, missing, "prices", "5y", "1mo", pacing=1.0, log=print)

# hourly for the repaired symbols (so intraday windows have them too)
repaired_syms = [r[0] for r in con.execute(
    "SELECT yahoo FROM symbol_map WHERE status='ok' AND t212_ticker IN "
    "(SELECT ticker FROM snapshots WHERE pie_id>0)").fetchall()]
# only fetch hourly where missing/stale
stale_hourly = []
for sym in sorted(set(repaired_syms)):
    last = con.execute("SELECT MAX(ts) FROM prices_1h WHERE symbol=?", (sym,)).fetchone()[0]
    if not last:
        stale_hourly.append(sym)
print(f"hourly missing: {len(stale_hourly)}")
if stale_hourly:
    marketdata.fetch_batch(con, stale_hourly, "prices_1h", "1mo", "1mo", pacing=0.8, log=print)

st = compute.write_state(cfg, con)
print("\nstate rebuilt:", st["meta"]["n_funded"], "funded pies")
for win in ("1D", "1W"):
    n_ser = sum(1 for v in st["windows"][win]["pies"].values() if len(v) > 1)
    print(f"  {win}: pies with series {n_ser}/{len(st['windows'][win]['pies'])}")