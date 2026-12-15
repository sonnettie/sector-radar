#!/usr/bin/env python3
"""One-off: backfill hourly bars for all holdings, then rebuild state."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import connect, load_config
import marketdata, compute

cfg = load_config()
con = connect(cfg["db_path"])
marketdata.update_holdings_hourly(cfg, con)
st = compute.write_state(cfg, con)
for win in ("1h", "4H", "1D", "1W"):
    pies = st["windows"][win]["pies"]
    n = sum(1 for v in pies.values() if len(v) > 1)
    print(f"pies with {win} series: {n}/{len(pies)}")
print("hourly rows:", con.execute("SELECT COUNT(*) FROM prices_1h").fetchone()[0])