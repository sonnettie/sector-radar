#!/usr/bin/env python3
"""One-off: hourly bars for sector ETFs + overlays + benchmark, then rebuild state."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import connect, load_config
import marketdata, compute

cfg = load_config()
con = connect(cfg["db_path"])
syms = sorted(set(cfg["rrg"]["sectors"]) | {cfg["rrg"]["benchmark"]}
              | {ov["symbol"] for ov in cfg["overlays"].values() if ov.get("symbol")})
print(f"hourly fetch: {len(syms)} symbols")
marketdata.fetch_batch(con, syms, "prices_1h", "1mo", "1mo", pacing=0.8, log=print)
st = compute.write_state(cfg, con)
for win in ("1h", "1D", "1W"):
    ovs = st["windows"][win]["overlays"]
    n = sum(1 for v in ovs.values() if len(v) > 1)
    print(f"{win}: overlays with series {n}/{len(ovs)} | pies {sum(1 for v in st['windows'][win]['pies'].values() if len(v) > 1)}/{len(st['windows'][win]['pies'])}")
print("thresholds:", st["meta"].get("exposure_thresholds"))