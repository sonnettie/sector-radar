#!/usr/bin/env python3
"""One-off: recompute pie_meta.funded from snapshot quantities, clear stale
symbol guesses, rebuild state. (Long term / Industrial Metals are definition-only.)"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import connect, load_config
import compute

cfg = load_config()
con = connect(cfg["db_path"])

con.execute("DELETE FROM symbol_map WHERE t212_ticker IN ('SGLNl_EQ','SSLNl_EQ')")
con.commit()

latest = con.execute("SELECT MAX(ts) FROM snapshots").fetchone()[0]
rows = con.execute(
    """SELECT pie_id, SUM(qty) q, SUM(value) v, SUM(invested) inv
       FROM snapshots WHERE ts=? AND pie_id>0 GROUP BY pie_id""", (latest,)).fetchall()
fixed = 0
for r in rows:
    funded = 1 if (r["q"] or 0) > 0 or (r["v"] or 0) > 0 or (r["inv"] or 0) > 0 else 0
    cur = con.execute("SELECT funded FROM pie_meta WHERE pie_id=?", (r["pie_id"],)).fetchone()[0]
    if cur != funded:
        con.execute("UPDATE pie_meta SET funded=? WHERE pie_id=?", (funded, r["pie_id"]))
        name = con.execute("SELECT name FROM pie_meta WHERE pie_id=?", (r["pie_id"],)).fetchone()[0]
        print(f"pie_meta fixed: {name} (id {r['pie_id']}): funded {cur} -> {funded}")
        fixed += 1
con.commit()
print(f"{fixed} pies updated")

st = compute.write_state(cfg, con)
print("kpis:", st["kpis"])
print("unfunded:", [(p["name"], p["n_holdings"]) for p in st["pies"] if not p["funded"]])
for win in ("1h", "1D", "1W"):
    pies = st["windows"][win]["pies"]
    n = sum(1 for v in pies.values() if len(v) > 1)
    print(f"pies with {win} series: {n}/{len(pies)}")