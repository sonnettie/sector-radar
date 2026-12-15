#!/usr/bin/env python3
"""T212 -> SQLite sync for sector-radar.

Idempotent (hour-bucketed snapshots, INSERT OR REPLACE), rate-limit-aware
(pacing + 429 backoff live in t212_client), hourly-cron-ready.

Usage:
  python sync.py            # live sync against the T212 API
  python sync.py --seed     # import the 2026-12-12 snapshot dump as a baseline
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from db import connect, hour_bucket, log_sync, load_config  # noqa: E402
from t212_client import T212AuthError, T212Client, T212Error  # noqa: E402


def upsert_sector_map(con, cfg):
    path = os.path.join(HERE, "seed", "sector_map.json")
    with open(path) as f:
        seed = json.load(f)
    n = 0
    for ticker, info in seed.items():
        if ticker.startswith("_"):
            continue
        con.execute(
            "INSERT OR REPLACE INTO sector_map (ticker, sector, theme, source) VALUES (?,?,?,'seed')",
            (ticker, info["sector"], info.get("theme")),
        )
        n += 1
    con.commit()
    return n


def load_pie_names(cfg):
    try:
        with open(cfg["t212"]["pie_names_file"]) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def write_snapshot(con, ts, summary, positions, pies_map, orders, names):
    """Write one hour-bucket snapshot. All writes are INSERT OR REPLACE (idempotent)."""
    cur = summary["currency"]
    con.execute(
        """INSERT OR REPLACE INTO account_snapshots
           (ts, account_id, currency, total_value, cash_available, cash_in_pies,
            cash_reserved, invest_value, invest_cost, unrealized, realized)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            ts, summary.get("id"), cur, summary.get("totalValue"),
            summary.get("cash", {}).get("availableToTrade"),
            summary.get("cash", {}).get("inPies"),
            summary.get("cash", {}).get("reservedForOrders"),
            summary.get("investments", {}).get("currentValue"),
            summary.get("investments", {}).get("totalCost"),
            summary.get("investments", {}).get("unrealizedProfitLoss"),
            summary.get("investments", {}).get("realizedProfitLoss"),
        ),
    )

    # Account-level positions (pie_id = 0)
    for p in positions:
        ins = p.get("instrument", {})
        wi = p.get("walletImpact", {})
        if ins.get("ticker"):
            con.execute(
                "INSERT OR REPLACE INTO instruments (ticker, name, currency) VALUES (?,?,?)",
                (ins["ticker"], ins.get("name"), ins.get("currency")),
            )
        con.execute(
            """INSERT OR REPLACE INTO snapshots
               (ts, pie_id, ticker, qty, avg_cost, current_price, value, invested, currency)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                ts, 0, ins.get("ticker"),
                p.get("quantity"), p.get("averagePricePaid"), p.get("currentPrice"),
                wi.get("currentValue"), wi.get("totalCost"), wi.get("currency", cur),
            ),
        )

    # Pie composition (pie_id = real id)
    for pid_str, pie in pies_map.items():
        pid = int(pid_str)
        settings = pie.get("settings", {}) or {}
        api_name = (settings.get("name") or "").strip()
        name = names.get(str(pid)) or api_name or f"Pie {pid}"
        insts = pie.get("instruments", []) or []
        # funded = has positions with real quantity/value (definition-only pies
        # list instruments with zero qty — e.g. Long term, Industrial Metals)
        has_positions = any(
            (it.get("ownedQuantity") or 0) > 0
            or ((it.get("result") or {}).get("priceAvgValue") or 0) > 0
            for it in insts
        )
        con.execute(
            "INSERT OR REPLACE INTO pie_meta (pie_id, name, icon, funded, n_holdings) VALUES (?,?,?,?,?)",
            (pid, name, settings.get("icon"), 1 if has_positions else 0, len(insts)),
        )
        for it in insts:
            r = it.get("result", {}) or {}
            qty = it.get("ownedQuantity") or 0.0
            invested = r.get("priceAvgInvestedValue") or 0.0
            value = r.get("priceAvgValue") or 0.0
            avg_cost = invested / qty if qty else 0.0
            cur_price = value / qty if qty else 0.0
            con.execute(
                """INSERT OR REPLACE INTO snapshots
                   (ts, pie_id, ticker, qty, avg_cost, current_price, value, invested, currency)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (ts, pid, it.get("ticker"), qty, avg_cost, cur_price, value, invested, cur),
            )

    # Orders (fills)
    for o in orders:
        od = o.get("order", {}) or {}
        fl = o.get("fill", {}) or {}
        if not od.get("id"):
            continue
        con.execute(
            """INSERT OR REPLACE INTO orders
               (id, filled_at, ticker, side, quantity, price, net_value, currency, strategy, status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                str(od["id"]), fl.get("filledAt"), od.get("ticker"), od.get("side"),
                fl.get("quantity"), fl.get("price"),
                (fl.get("walletImpact", {}) or {}).get("netValue"),
                od.get("currency"), od.get("strategy"), od.get("status"), od.get("createdAt"),
            ),
        )
    con.commit()


def sync_live(con, cfg):
    client = T212Client(cfg["t212"]["base_url"], cfg["t212"]["creds_file"], cfg["rate_limits"])
    names = load_pie_names(cfg)
    ts = hour_bucket()

    summary = client.summary()
    positions = client.positions()

    pies_list = client.pies_list()
    pies_map = {}
    for pl in pies_list:
        pid = pl["id"]
        try:
            det = client.pie_detail(pid)
        except T212Error as e:
            log_sync(con, "t212", "partial", f"pie {pid} detail failed: {e}")
            det = {"instruments": [], "settings": {}}
        pies_map[str(pid)] = det

    try:
        orders = client.orders(max_items=200)
    except T212Error as e:
        log_sync(con, "t212", "partial", f"orders failed: {e}")
        orders = []

    write_snapshot(con, ts, summary, positions, pies_map, orders, names)
    log_sync(con, "t212", "ok", f"ts={ts} pos={len(positions)} pies={len(pies_map)} orders={len(orders)}")
    return ts, len(positions), len(pies_map)


def seed_from_snapshot(con, cfg):
    with open(cfg["t212"]["seed_snapshot"]) as f:
        snap = json.load(f)
    names = load_pie_names(cfg)
    ts = cfg["t212"]["seed_ts"]
    positions = snap.get("positions", [])
    pies_map = snap.get("pies", {})
    orders = (snap.get("orders", {}) or {}).get("items", [])
    write_snapshot(con, ts, snap["summary"], positions, pies_map, orders, names)
    log_sync(con, "t212", "ok", f"seed ts={ts} pos={len(positions)} pies={len(pies_map)} orders={len(orders)}")
    return ts, len(positions), len(pies_map)


def main():
    cfg = load_config()
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", action="store_true", help="import the 2026-12-12 snapshot dump as a baseline")
    ap.add_argument("--no-seed-map", action="store_true", help="skip sector_map upsert")
    args = ap.parse_args()

    con = connect(cfg["db_path"])
    if not args.no_seed_map:
        n = upsert_sector_map(con, cfg)
        print(f"sector_map: {n} tickers")

    try:
        if args.seed:
            ts, npos, npies = seed_from_snapshot(con, cfg)
        else:
            ts, npos, npies = sync_live(con, cfg)
        print(f"snapshot {ts}: {npos} positions, {npies} pies")
    except T212AuthError as e:
        log_sync(con, "t212", "auth_failed", str(e))
        print(f"AUTH_FAILED: {e}")
        sys.exit(2)
    except T212Error as e:
        log_sync(con, "t212", "error", str(e))
        print(f"ERROR: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()