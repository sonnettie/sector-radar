#!/usr/bin/env python3
"""Compute the dashboard state JSON (served by server.py at /api/state).

Sources, honestly labelled:
- Pie/holding values, KPI deltas .... T212 snapshots (GBP, hourly buckets)
- Chart shape (tiles, basket) ....... Yahoo bars: hourly for 1h/4H/1D/1W,
                                      daily 1M..1Y, weekly 5Y (delayed feed)
- RRG sector signals ................. rrg.py output (weekly)
- Indicators ........................ Yahoo daily bars (ES=F, ^VIX, ...)
- News .............................. news.py (Google News RSS, labelled)

Window semantics (v0.1, documented in the UI footer):
  1h/4H/1D/1W -> last N hourly bars (N=12/16/24/40); KPI+tile change % prefer
  snapshot deltas when snapshots span the window (exact GBP), else market composite.
  1M/3M/6M/1Y -> last 22/66/130/252 daily bars. 5Y -> 260 weekly bars.
"""
import hashlib
import json
import os
import sys
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from db import connect, load_config, log_sync  # noqa: E402
import rrg as rrg_mod  # noqa: E402

# window -> (bar_source, n_bars)
WINDOW_BARS = {
    "1h": ("1h", 12), "4H": ("1h", 16), "1D": ("1h", 24), "1W": ("1h", 40),
    "1M": ("1d", 22), "3M": ("1d", 66), "6M": ("1d", 130), "1Y": ("1d", 252),
    "5Y": ("1w", 260),
}
# snapshot span per window (hours) — deltas need >=2 buckets inside this span
WINDOW_SPAN_H = {"1h": 2, "4H": 6, "1D": 26, "1W": 170}
# windows served from T212 snapshots (exact GBP valuations, hourly, incl. the
# after-hours moves Yahoo's regular-session feed drops) instead of Yahoo bars —
# instant, no feed lag, and fresh at weekends/early Monday when Yahoo is stale
SNAP_WIN_BARS = {"1h": 12, "4H": 16, "1D": 24}


def _norm(closes):
    """Index a close series to 100 at first point."""
    if not closes or closes[0] in (0, None):
        return []
    base = closes[0]
    return [round(c / base * 100, 3) for c in closes]


def _weekly_series(con, symbol, n):
    rows = rrg_mod._weekly(con, symbol)
    rows = rows[-n:]
    return [d for d, _ in rows], [c for _, c in rows]


def _bars(con, symbol, src, n):
    if src == "1h":
        rows = con.execute(
            "SELECT ts, close FROM prices_1h WHERE symbol=? ORDER BY ts DESC LIMIT ?",
            (symbol, n)).fetchall()
        rows = list(reversed(rows))
        return [r[0] for r in rows], [r[1] for r in rows]
    if src == "1w":
        return _weekly_series(con, symbol, n)
    rows = con.execute(
        "SELECT date, close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT ?",
        (symbol, n)).fetchall()
    rows = list(reversed(rows))
    return [r[0] for r in rows], [r[1] for r in rows]


def _x_labels(keys, src):
    out = []
    for k in keys:
        try:
            if src == "1h":
                dt = datetime.strptime(k.replace("Z", ""), "%Y-%m-%dT%H:%M")
                out.append(dt.strftime("%d %H:%M"))
            elif src == "1w":
                # 5Y window: year labels (2022, 2023, ...) not months
                dt = datetime.strptime(k[:10], "%Y-%m-%d")
                out.append(dt.strftime("%Y"))
            else:
                dt = datetime.strptime(k[:10], "%Y-%m-%d")
                out.append(dt.strftime("%d %b"))
        except ValueError:
            out.append(k)
    return out


def _snap_series(rows):
    """[(ts, value)] newest-first -> (labels, 100-based index) oldest-first, or (None, None)."""
    rows = list(rows)[::-1]
    if len(rows) < 2:
        return None, None
    base = rows[0][1] or 1
    return [r[0] for r in rows], [round((r[1] or 0) / base * 100, 3) for r in rows]


def _snap_portfolio(con, n):
    rows = con.execute(
        "SELECT ts, total_value FROM account_snapshots ORDER BY ts DESC LIMIT ?", (n,)).fetchall()
    return _snap_series([(r[0], r[1]) for r in rows])


def _snap_pie(con, pie_id, n):
    rows = con.execute(
        """SELECT ts, SUM(value) v FROM snapshots WHERE pie_id=?
           GROUP BY ts ORDER BY ts DESC LIMIT ?""", (pie_id, n)).fetchall()
    return _snap_series([(r[0], r[1]) for r in rows])


def _snap_holding(con, ticker, n):
    rows = con.execute(
        """SELECT ts, current_price FROM snapshots WHERE ticker=? AND pie_id=0
           AND current_price IS NOT NULL ORDER BY ts DESC LIMIT ?""", (ticker, n)).fetchall()
    return _snap_series([(r[0], r[1]) for r in rows])


def _latest_snapshot_ts(con):
    # Prefer the newest bucket that actually carries pie-level rows (pie_id>0);
    # account-level buckets (pie_id=0) would leave _pie_holdings empty.
    row = con.execute("SELECT MAX(ts) FROM snapshots WHERE pie_id>0").fetchone()
    if row and row[0]:
        return row[0]
    row = con.execute("SELECT MAX(ts) FROM account_snapshots").fetchone()
    return row[0]


def _pie_holdings(con, ts):
    """Holdings per pie at snapshot ts: [{ticker,name,qty,avg_cost,value,invested,share,sector,theme}]"""
    smap = {r[0]: (r[1], r[2]) for r in con.execute("SELECT ticker, sector, theme FROM sector_map")}
    names = {r[0]: r[1] for r in con.execute("SELECT ticker, name FROM instruments")}
    pies = {}
    rows = con.execute(
        """SELECT pie_id, ticker, qty, avg_cost, value, invested, current_price
           FROM snapshots WHERE ts=? AND pie_id>0""", (ts,)).fetchall()
    by_pie = {}
    for r in rows:
        by_pie.setdefault(r["pie_id"], []).append(r)
    for pid, hrows in by_pie.items():
        tot = sum(h["value"] or 0 for h in hrows) or 1.0
        holdings = []
        for h in hrows:
            sec, theme = smap.get(h["ticker"], (None, None))
            holdings.append({
                "ticker": h["ticker"], "name": names.get(h["ticker"], h["ticker"]),
                "qty": h["qty"], "avg_cost": h["avg_cost"], "value": h["value"],
                "invested": h["invested"], "share": round((h["value"] or 0) / tot, 4),
                "sector": sec or "Unmapped", "theme": theme,
            })
        pies[pid] = holdings
    return pies


def _snapshot_delta(con, ts_now, span_h, pie_id=None):
    """change_pct from account or pie snapshot values. None if <2 buckets OR if
    the snapshot history doesn't reach back across the window — otherwise a short
    history silently yields a shorter-period delta mislabelled as the window's
    (e.g. a 41h-old baseline reported as the 1W change)."""
    fmt = "%Y-%m-%dT%H:%MZ"
    now_dt = datetime.strptime(ts_now, fmt)
    cutoff_dt = now_dt - timedelta(hours=span_h)
    cutoff = cutoff_dt.strftime(fmt)

    def covers(oldest_ts):
        # oldest snapshot must reach back to ~the window start; a big gap means
        # history is shorter than the window, so the delta would be wrong
        gap_h = (datetime.strptime(oldest_ts, fmt) - cutoff_dt).total_seconds() / 3600
        return gap_h <= max(2.0, 0.25 * span_h)

    if pie_id is None:
        rows = con.execute(
            "SELECT ts, total_value FROM account_snapshots WHERE ts>=? ORDER BY ts", (cutoff,)).fetchall()
        if len(rows) < 2 or not rows[0]["total_value"] or not covers(rows[0]["ts"]):
            return None
        return round((rows[-1]["total_value"] / rows[0]["total_value"] - 1) * 100, 2)
    rows = con.execute(
        """SELECT ts, SUM(value) v FROM snapshots WHERE ts>=? AND pie_id=? GROUP BY ts ORDER BY ts""",
        (cutoff, pie_id)).fetchall()
    if len(rows) < 2 or not rows[0]["v"] or not covers(rows[0]["ts"]):
        return None
    return round((rows[-1]["v"] / rows[0]["v"] - 1) * 100, 2)


def _composite(con, holdings, src, n, ysym_of):
    """Cost-weighted normalized composite for a set of holdings. Returns (keys, index).

    Holdings whose history covers <80% of the window are excluded so the
    composite's composition stays consistent over time — recent IPOs appearing
    mid-window with shifting weights otherwise distort the line. The result is a
    HYPOTHETICAL backtest of the current holdings, not account history."""
    series, weights = {}, {}
    for h in holdings:
        sym = ysym_of.get(h.get("ticker"))
        if not sym or not (h.get("invested") or 0):
            continue
        keys, closes = _bars(con, sym, src, n)
        if len(closes) < 2:
            continue
        series[h["ticker"]] = (keys, _norm(closes))
        weights[h["ticker"]] = h["invested"]
    if not series:
        return [], []
    all_keys = max((s[0] for s in series.values()), key=len)
    min_cov = 0.8 * len(all_keys)
    kept = {tk: s for tk, s in series.items() if len(s[0]) >= min_cov}
    if not kept:
        kept = series  # all short-history: use everything rather than nothing
    keys = max((s[0] for s in kept.values()), key=len)
    out = []
    for i, k in enumerate(keys):
        acc, wsum = 0.0, 0.0
        for tk, (ks, vals) in kept.items():
            if i < len(ks) and ks[i] == k and i < len(vals):
                acc += vals[i] * weights[tk]
                wsum += weights[tk]
        out.append(round(acc / wsum, 3) if wsum else None)
    return keys, out


def build_state(cfg, con):
    ts = _latest_snapshot_ts(con)
    if not ts:
        raise RuntimeError("no snapshots in db — run sync.py first")
    now = datetime.now(timezone.utc)

    # --- pies + holdings ---
    pie_meta = {r["pie_id"]: dict(r) for r in con.execute("SELECT * FROM pie_meta")}
    holdings_by_pie = _pie_holdings(con, ts)
    rrg_data = rrg_mod.compute_all(con, cfg)

    # yahoo symbol map (cached in symbol_map by marketdata.resolve_symbol)
    SYM = {r[0]: r[1] for r in con.execute("SELECT t212_ticker, yahoo FROM symbol_map WHERE status='ok'")}

    pies_out = []
    for pid, meta in sorted(pie_meta.items(), key=lambda kv: kv[0]):
        hs = holdings_by_pie.get(pid, [])
        value = round(sum(h["value"] or 0 for h in hs), 2)
        invested = round(sum(h["invested"] or 0 for h in hs), 2)
        # dominant sector by invested value
        sec_vals = {}
        for h in hs:
            sec_vals[h["sector"]] = sec_vals.get(h["sector"], 0) + (h["invested"] or 0)
        dominant = max(sec_vals, key=sec_vals.get) if sec_vals else None
        score = round(sum((h["share"] or 0) * rrg_mod.sector_score(h["sector"], rrg_data) for h in hs), 3)
        pies_out.append({
            "id": pid, "name": meta["name"], "icon": meta.get("icon"),
            "funded": bool(meta.get("funded")), "value": value, "invested": invested,
            "n_holdings": len(hs), "dominant_sector": dominant, "score": score,
            "holdings": sorted(hs, key=lambda h: -(h["value"] or 0)),
        })

    # --- summary (latest account snapshot) ---
    acct = con.execute("SELECT * FROM account_snapshots WHERE ts=?", (ts,)).fetchone()
    summary = {
        "ts": ts, "currency": acct["currency"], "total_value": acct["total_value"],
        "cash_available": acct["cash_available"], "cash_in_pies": acct["cash_in_pies"],
        "invest_value": acct["invest_value"], "invest_cost": acct["invest_cost"],
        "unrealized": acct["unrealized"], "realized": acct["realized"],
    }
    n_funded = sum(1 for p in pies_out if p["funded"])
    n_hold = sum(p["n_holdings"] for p in pies_out)

    # --- per-window series ---
    funded_pies = [p for p in pies_out if p["funded"]]
    all_holdings = [h for p in pies_out for h in p["holdings"]]
    windows_out, deltas_out = {}, {}
    for win, (src, n) in WINDOW_BARS.items():
        snap = win in SNAP_WIN_BARS
        w = {"source": "t212_snapshots" if snap else "yahoo_" + src, "bars": n}
        # portfolio composite — snapshots (exact T212 GBP) intraday, Yahoo for the rest
        if snap:
            pk, pv = _snap_portfolio(con, n)
        else:
            pk, pv = _composite(con, [{"ticker": h["ticker"], "invested": h["invested"]}
                                      for h in all_holdings], src, n, SYM)
        w["portfolio"] = pv or []
        # pie composites
        w["pies"] = {}
        for p in funded_pies:
            if snap:
                _k, series = _snap_pie(con, p["id"], n)
                w["pies"][str(p["id"])] = series or []
            else:
                _k, series = _composite(con, p["holdings"], src, n, SYM)
                w["pies"][str(p["id"])] = series
        # overlays
        w["overlays"] = {}
        for okey, ov in cfg["overlays"].items():
            if not ov.get("symbol"):
                continue
            _k, closes = _bars(con, ov["symbol"], src, n)
            w["overlays"][okey] = _norm(closes)
        # sector-ETF overlays (SEC_XLK etc.) so any pie can be compared vs its sector
        for skey in cfg["rrg"]["sectors"]:
            _k, closes = _bars(con, skey, src, n)
            w["overlays"]["SEC_" + skey] = _norm(closes)
        keys = pk or []
        w["x_labels"] = _x_labels(keys, src)
        windows_out[win] = w
        # snapshot deltas where the span is covered
        if win in WINDOW_SPAN_H:
            span = WINDOW_SPAN_H[win]
            deltas_out[win] = {
                "portfolio": _snapshot_delta(con, ts, span),
                "pies": {str(p["id"]): _snapshot_delta(con, ts, span, p["id"]) for p in funded_pies},
            }

    # --- indicators ---
    inds = []
    for ind in cfg["indicators"]:
        keys, closes = _bars(con, ind["symbol"], "1d", 5)
        if len(closes) < 2:
            continue
        last, prev = closes[-1], closes[-2]
        chg = (last / prev - 1) * 100
        inds.append({
            "label": ind["label"], "value": round(last, 2),
            "change_pct": round(chg, 2), "inverse": ind.get("inverse", False),
            "pct_points": ind.get("pct_points", False), "as_of": keys[-1],
        })

    # --- news ---
    news = {"market": [], "mine": [], "fetched_at": None}
    for r in con.execute("SELECT * FROM news WHERE kind='market' ORDER BY fetched_at DESC, published_at DESC LIMIT 6"):
        news["market"].append({"headline": r["headline"], "source": r["source"],
                               "url": r["url"], "published": r["published_at"]})
    seen_tk = set()
    for r in con.execute("SELECT * FROM news WHERE kind='holding' ORDER BY fetched_at DESC, published_at DESC LIMIT 12"):
        if r["ticker"] in seen_tk:
            continue
        seen_tk.add(r["ticker"])
        news["mine"].append({"ticker": r["ticker"], "headline": r["headline"],
                             "source": r["source"], "url": r["url"], "published": r["published_at"]})
        if len(news["mine"]) >= 6:
            break
    row = con.execute("SELECT MAX(fetched_at) m FROM news").fetchone()
    news["fetched_at"] = row["m"]

    # --- alerts ---
    alerts = []
    last_sync = con.execute("SELECT status, detail, ts FROM sync_log WHERE kind='t212' ORDER BY id DESC LIMIT 1").fetchone()
    if last_sync and last_sync["status"] == "auth_failed":
        alerts.append({"ic": "🔒", "cls": "neg",
                       "txt": "T212 sync failing (401) — regenerate the API key pair in the T212 app and update the credentials file"})
    for key, v in sorted(rrg_data.items(), key=lambda kv: -kv[1]["delta_rsm"]):
        if v.get("transition"):
            cls = "pos" if v["delta_rsm"] > 0 else "neg"
            alerts.append({"ic": "🔄", "cls": cls,
                           "txt": f"{v['label']}: {v['transition'].replace('->', ' → ')} (ΔRSM {v['delta_rsm']:+.1f})"})
    if news["mine"]:
        alerts.append({"ic": "📰", "cls": "neu", "txt": f"News hits on holdings: {news['mine'][0]['headline'][:90]}"})
    if not alerts:
        alerts.append({"ic": "ℹ️", "cls": "neu", "txt": "No rotation signals or alerts this cycle"})

    # --- banner ---
    gain, lose = rrg_mod.top_movers(rrg_data) if rrg_data else ([], [])
    gnames = ", ".join(v["label"] for _, v in gain[:3])
    lnames = ", ".join(v["label"] for _, v in lose[:3])
    aligned = sorted([p for p in funded_pies], key=lambda p: -p["score"])
    banner = (f"Market rotation shows increasing strength in {gnames or '—'}, while {lnames or '—'} "
              f"are losing momentum. Your best-aligned pie: {aligned[0]['name'] if aligned else '—'} "
              f"(score {aligned[0]['score']:+.2f}); most at risk: {aligned[-1]['name'] if aligned else '—'} "
              f"({aligned[-1]['score']:+.2f})." if aligned else
              "No rotation data yet — run market data sync.")

    # --- true exposure (look-through): aggregate ALL pie holdings by sector ---
    sec_total = {}
    for p in pies_out:
        for h in p["holdings"]:
            sec_total[h["sector"]] = sec_total.get(h["sector"], 0) + (h["value"] or 0)
    tot_inv = sum(sec_total.values()) or 1.0
    lookthrough = sorted(
        [{"sector": s, "value": round(v, 2), "pct": round(v / tot_inv * 100, 1)}
         for s, v in sec_total.items()],
        key=lambda x: -x["value"])

    # --- analytics: pie overlap (shared tickers) + per-pie unrealised P/L ---
    pie_tickers = {p["id"]: {h["ticker"] for h in p["holdings"]} for p in funded_pies}
    _ids = list(pie_tickers)
    overlaps = []
    for _i in range(len(_ids)):
        for _j in range(_i + 1, len(_ids)):
            shared = pie_tickers[_ids[_i]] & pie_tickers[_ids[_j]]
            if shared:
                overlaps.append({"a": _ids[_i], "b": _ids[_j], "n": len(shared),
                                 "tickers": sorted(shared)[:6]})
    overlaps.sort(key=lambda x: -x["n"])
    for p in pies_out:
        p["unrealised"] = round((p["value"] or 0) - (p["invested"] or 0), 2)

    # --- meta ---
    fresh = con.execute("SELECT MAX(date) FROM prices").fetchone()[0]
    state = {
        "meta": {
            "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "snapshot_ts": ts,
            "market_data_fresh": fresh,
            "t212_sync": dict(last_sync) if last_sync else None,
            "n_pies": len(pies_out), "n_funded": n_funded, "n_holdings": n_hold,
            "exposure_thresholds": cfg.get("exposure", {"aligned": 0.5, "atrisk": -0.5}),
            "caveats": [
                "1h/4H/1D windows use T212 snapshot valuations (exact GBP, hourly, including "
                "after-hours moves); 1W uses delayed Yahoo hourly bars; 1M+ use delayed Yahoo "
                "daily/weekly bars.",
                "Every held position charts from T212 snapshots at 1h/4H/1D — including names "
                "with no live Yahoo listing (ASOS delisted, Xanadu unlisted). T212 legacy/SPAC-era "
                "tickers are auto-repaired via Yahoo search at each deep sync (e.g. UTX->RTX).",
                "RRG = price momentum of sector ETFs vs benchmark; not money flows (flows layer deferred).",
                "1M+ portfolio/pie lines are hypothetical backtests of your CURRENT holdings "
                "(the account is younger than these windows) — they show what the holdings would "
                "have done, not your account's actual performance.",
            ],
        },
        "summary": summary,
        "kpis": {
            "total_value": summary["total_value"],
            "invested": summary["invest_cost"],
            "unrealized": summary["unrealized"],
            "pies_funded": f"{n_funded} / {len(pies_out)}",
            "holdings": n_hold,
        },
        "pies": pies_out,
        "lookthrough": lookthrough,
        "overlap": overlaps[:8],
        "windows": windows_out,
        "snapshot_deltas": deltas_out,
        "rrg": {k: {kk: vv for kk, vv in v.items() if kk != "series"} for k, v in rrg_data.items()},
        "rrg_series": {k: v["series"][-13:] for k, v in rrg_data.items()},  # tail for 2x2 chart
        "indicators": inds,
        "news": news,
        "alerts": alerts,
        "banner": banner,
    }
    return state


def build_pie_series(cfg, con, pie_id, win):
    """Per-holding series for the basket chart (on demand). For hourly windows,
    refreshes that pie's holdings' hourly bars if stale (cheap: ~10-14 symbols)."""
    import marketdata as md
    src, n = WINDOW_BARS[win]
    ts = _latest_snapshot_ts(con)
    holdings = con.execute(
        """SELECT s.ticker, s.invested, s.value, COALESCE(i.name, s.ticker) name
           FROM snapshots s LEFT JOIN instruments i ON i.ticker=s.ticker
           WHERE s.ts=? AND s.pie_id=?""", (ts, pie_id)).fetchall()
    snap = win in SNAP_WIN_BARS
    if not snap and src == "1h":  # ensure hourly bars exist for this pie's holdings
        syms = []
        for h in holdings:
            yrow = con.execute("SELECT yahoo, status FROM symbol_map WHERE t212_ticker=?", (h["ticker"],)).fetchone()
            if yrow and yrow["status"] == "ok":
                syms.append(yrow["yahoo"])
        if syms:
            try:
                md.ensure_hourly(con, syms, max_age_hours=2)
            except Exception:  # noqa: BLE001 — never block the chart on a feed hiccup
                pass
    out = []
    for h in holdings:
        if snap:
            keys, series = _snap_holding(con, h["ticker"], n)
            if series and len(series) >= 2:
                out.append({"ticker": h["ticker"], "name": h["name"], "series": series, "x": keys or []})
                continue
            # no snapshot history for this ticker — fall through to Yahoo
        yrow = con.execute("SELECT yahoo, status FROM symbol_map WHERE t212_ticker=?", (h["ticker"],)).fetchone()
        sym = yrow["yahoo"] if yrow and yrow["status"] == "ok" else None
        if not sym:
            continue
        keys, closes = _bars(con, sym, src, n)
        if len(closes) < 2:
            continue
        out.append({"ticker": h["ticker"], "name": h["name"], "series": _norm(closes), "x": keys})
    return {"holdings": out, "window": win}


def write_state(cfg, con):
    state = build_state(cfg, con)
    path = cfg["state_cache"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, path)
    return state


if __name__ == "__main__":
    cfg = load_config()
    con = connect(cfg["db_path"])
    st = write_state(cfg, con)
    print(f"state written: {cfg['state_cache']}")
    print(f"  pies={st['meta']['n_pies']} funded={st['meta']['n_funded']} holdings={st['meta']['n_holdings']}")
    print(f"  windows={list(st['windows'].keys())}")
    print(f"  indicators={len(st['indicators'])} news_market={len(st['news']['market'])} news_mine={len(st['news']['mine'])}")
    print(f"  alerts={len(st['alerts'])}")
    print(f"  snapshot_ts={st['meta']['snapshot_ts']} market_fresh={st['meta']['market_data_fresh']}")