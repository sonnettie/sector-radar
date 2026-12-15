#!/usr/bin/env python3
"""Hourly pipeline: T212 sync -> market data -> RRG -> news -> state -> telegram summary.

Every step is error-isolated: a failure in one (e.g. T212 401) is logged and the
pipeline continues with cached data, so the dashboard and the Telegram summary
always reflect the freshest available state. Exit code 0 unless everything failed.
"""
import os
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from db import connect, load_config, log_sync  # noqa: E402
import compute  # noqa: E402
import marketdata  # noqa: E402
import news as news_mod  # noqa: E402
import rrg as rrg_mod  # noqa: E402
import sync as sync_mod  # noqa: E402
from t212_client import T212AuthError, T212Error  # noqa: E402

HOLDINGS_REFRESH_H = 4  # kept for reference; holdings refresh now lives in the daily --extras job


def step_t212(con, cfg, include_orders=False):
    try:
        names = sync_mod.load_pie_names(cfg)
        ts = sync_mod.hour_bucket()
        from t212_client import T212Client
        client = T212Client(cfg["t212"]["base_url"], cfg["t212"]["creds_file"], cfg["rate_limits"])
        summary = client.summary()
        positions = client.positions()
        pies_map = {}
        for pl in client.pies_list():
            try:
                pies_map[str(pl["id"])] = client.pie_detail(pl["id"])
            except T212Error as e:
                log_sync(con, "t212", "partial", f"pie {pl['id']}: {e}")
                pies_map[str(pl["id"])] = {"instruments": [], "settings": {}}
        # hourly spec = summary+positions+pies; orders only in the daily deep sync
        orders = []
        if include_orders:
            try:
                orders = client.orders(max_items=200)
            except T212Error:
                orders = []
        sync_mod.write_snapshot(con, ts, summary, positions, pies_map, orders, names)
        log_sync(con, "t212", "ok", f"ts={ts} pos={len(positions)} pies={len(pies_map)} orders={len(orders)}")
        return "ok"
    except T212AuthError as e:
        log_sync(con, "t212", "auth_failed", str(e))
        return "auth_failed"
    except T212Error as e:
        log_sync(con, "t212", "error", str(e))
        return "error"
    except Exception as e:  # noqa: BLE001
        log_sync(con, "t212", "error", f"unexpected: {e}")
        return "error"


def _hours_since_last_market(con):
    row = con.execute("SELECT MAX(ts) FROM sync_log WHERE kind='market' AND status='ok'").fetchone()
    if not row or not row[0]:
        return 999
    dt = datetime.strptime(row[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds() / 3600


def step_market(con, cfg, mode="fast", log=print):
    """mode='fast': sector ETFs + benchmark + indicators (hourly cron path, ~40s).
    mode='extras': everything incl. overlays + all holdings (daily deep sync)."""
    if mode == "fast":
        core = sorted(set(cfg["rrg"]["sectors"]) | {cfg["rrg"]["benchmark"]})
        ind = [i["symbol"] for i in cfg["indicators"] if i["symbol"] not in core]
        syms = core + ind
        # retries=1: if Yahoo is 429ing, fail fast + set cooldown, don't burn the cron budget
        ok, failed, stop = marketdata.fetch_batch(con, syms, "prices", "2y", "1mo", pacing=1.2, log=log, retries=1)
        log_sync(con, "market", "rate_limited" if stop else "ok",
                 f"fast core={len(syms)} ok={ok} failed={failed} stopped={stop}")
    else:
        marketdata.update_core(cfg, con, log=log)
        marketdata.repair_unresolved(cfg, con, log=log)  # stale/SPAC-era T212 codes
        marketdata.update_holdings(cfg, con, log=log)
        marketdata.update_holdings_hourly(cfg, con, log=log)


def step_movers(con, cfg):
    """Top 2 up / 2 down holdings by last daily close change (for the summary)."""
    rows = con.execute(
        """SELECT s.ticker, m.yahoo FROM snapshots s
           JOIN symbol_map m ON m.t212_ticker = s.ticker AND m.status='ok'
           WHERE s.pie_id=0 GROUP BY s.ticker"""
    ).fetchall()
    movers = []
    for r in rows:
        bars = con.execute("SELECT date, close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 2",
                           (r["yahoo"],)).fetchall()
        if len(bars) == 2 and bars[1]["close"]:
            chg = (bars[0]["close"] / bars[1]["close"] - 1) * 100
            name_row = con.execute("SELECT name FROM instruments WHERE ticker=?", (r["ticker"],)).fetchone()
            label = (name_row["name"] if name_row and name_row["name"] else r["ticker"]).split()[0][:10]
            movers.append((label, round(chg, 2)))
    movers.sort(key=lambda m: -m[1])
    return movers[:2], sorted(movers, key=lambda m: m[1])[:2]


def telegram_summary(con, cfg):
    state_path = cfg["state_cache"]
    if not os.path.exists(state_path):
        return None
    import json
    try:
        with open(state_path) as f:
            st = json.load(f)
    except (OSError, ValueError) as e:
        print(f"telegram_summary: unreadable state.json ({e})")
        return None
    now = datetime.now(timezone.utc).strftime("%H:%M UTC")
    s = st["summary"]
    # hour change: prefer snapshot delta for 1h, else 1D market composite
    delta = st.get("snapshot_deltas", {}).get("1h", {}).get("portfolio")
    if delta is None:
        pv = st["windows"].get("1D", {}).get("portfolio")
        if pv and len(pv) >= 2:
            delta = round(pv[-1] - 100, 2)
    arrow = "▲" if (delta or 0) >= 0 else "▼"
    delta_s = f"{arrow} {delta:+.2f}% vs last hr" if delta is not None else "— vs last hr"
    up, dn = step_movers(con, cfg)
    mv = " · ".join(f"{t} {c:+.1f}%" for t, c in up + dn) or "awaiting market data"
    rot = []
    for k, v in sorted(st.get("rrg", {}).items(), key=lambda kv: -kv[1]["delta_rsm"]):
        if v.get("transition"):
            rot.append(f'{v["label"]} {v["transition"].replace("->", "→")}')
    rot_s = "; ".join(rot[:2]) or "no quadrant changes"
    sync_status = st["meta"].get("t212_sync") or {}
    sync_s = "OK" if sync_status.get("status") == "ok" else f'{sync_status.get("status", "?")} — check API key'
    lines = [
        f"Sector Radar · {now}",
        f"£{s['total_value']:,.2f} · {delta_s}",
        f"Movers: {mv}",
        f"Rotation: {rot_s}",
        f"Alerts: {len(st['alerts'])} (dashboard)",
        f"T212 sync: {sync_s}",
    ]
    text = "\n".join(lines)
    out = os.path.join(os.path.dirname(cfg["state_cache"]), "telegram_summary.txt")
    with open(out, "w") as f:
        f.write(text)
    return text


def step_overlay_prewarm(con, cfg):
    """Hourly cron: keep overlay/sector-ETF hourly bars fresh during US market hours
    so the basket chart's comparison line doesn't go stale mid-session. Skipped at
    weekends/nights — Yahoo has nothing new then (holdings themselves now come from
    T212 snapshots, not Yahoo)."""
    import marketdata as md
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    if now.weekday() >= 5 or not (12 <= now.hour <= 23):
        return 0
    syms = [ov["symbol"] for ov in cfg["overlays"].values() if ov.get("symbol")]
    syms += list(cfg["rrg"]["sectors"].keys())
    ok, failed, stop = md.ensure_hourly(con, list(dict.fromkeys(syms)))
    print(f"[2b] overlay prewarm: ok={ok} failed={failed} ratelimited={stop}")
    return ok


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--extras", action="store_true",
                    help="deep sync: overlays + all holdings (daily job; detached to avoid the cron time cap)")
    args = ap.parse_args()

    cfg = load_config()
    con = connect(cfg["db_path"])

    # lock guard: auto-refresh + cron + manual can all fire pipeline.main();
    # never let two runs overlap (each takes ~1-2 min and hammers both APIs).
    # O_CREAT|O_EXCL makes acquisition atomic (no check-then-create race); a
    # stale lock (>900s, i.e. a crashed run) is reclaimed.
    import time as _time
    lock_path = os.path.join(os.path.dirname(cfg["state_cache"]), "pipeline.lock")
    acquired = False
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        acquired = True
    except FileExistsError:
        try:
            if _time.time() - os.path.getmtime(lock_path) >= 900:
                os.remove(lock_path)
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                acquired = True
        except OSError:
            pass
        if not acquired:
            print("pipeline already running — skipping this trigger")
            return 0

    try:
        return _run(cfg, con, args.extras)
    finally:
        if acquired:
            try:
                os.remove(lock_path)
            except OSError:
                pass


def _run(cfg, con, extras):
    try:
        sync_mod.upsert_sector_map(con, cfg)
    except Exception as e:  # noqa: BLE001
        print(f"[0/5] sector map: {e} (continuing — cached map in DB)")

    t212_status = step_t212(con, cfg, include_orders=extras)
    print(f"[1/5] t212 sync: {t212_status}")

    try:
        step_market(con, cfg, mode="extras" if extras else "fast")
        print(f"[2/5] market data ({'extras' if extras else 'fast'}): done")
        if not extras:
            try:
                step_overlay_prewarm(con, cfg)
            except Exception as e:  # noqa: BLE001
                print(f"[2b] overlay prewarm: {e}")
    except Exception as e:  # noqa: BLE001
        print(f"[2/5] market data FAILED: {e}")

    try:
        rrg_mod.compute_all(con, cfg)
        print("[3/5] rrg: done")
    except Exception as e:  # noqa: BLE001
        print(f"[3/5] rrg FAILED: {e}")

    try:
        news_mod.update_news(con, cfg)
        print("[4/5] news: done")
    except Exception as e:  # noqa: BLE001
        print(f"[4/5] news FAILED: {e}")

    try:
        st = compute.write_state(cfg, con)
        print(f"[5/5] state: {st['meta']['n_pies']} pies, {len(st['indicators'])} indicators, "
              f"{len(st['alerts'])} alerts")
    except Exception as e:  # noqa: BLE001
        print(f"[5/5] state FAILED: {e}")
        return 1

    summary = telegram_summary(con, cfg)
    if summary:
        print("--- telegram summary ---")
        print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())