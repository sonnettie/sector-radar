#!/usr/bin/env python3
"""Relative Rotation Graph (RRG) engine — JdK/State-Street style, stdlib only.

Per sector ETF vs benchmark, weekly bars:
  RS  = Price_sector / Price_benchmark
  RSR = 100 * RS / SMA(RS, n)          (x-axis, oscillates around 100)
  RSM = 100 * RSR / SMA(RSR, m)        (y-axis)
Quadrants about (100,100): Leading / Weakening / Lagging / Improving.
Rotation = quadrant transitions + |ΔRSM| ranking -> top-4 in / top-4 out.

Reads daily closes cached by marketdata.py, resamples to weekly, writes
rrg_history. Parameters (benchmark, n, m, lookback) come from config.rrg.
"""
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from db import connect, load_config, log_sync  # noqa: E402


def _weekly(con, symbol):
    """Resample daily closes to weekly: last close of each ISO week, sorted."""
    rows = con.execute(
        "SELECT date, close FROM prices WHERE symbol=? ORDER BY date", (symbol,)
    ).fetchall()
    weeks = {}
    for date, close in rows:
        if close is None:
            continue
        dt = datetime.strptime(date, "%Y-%m-%d")
        iso = dt.isocalendar()
        weeks[(iso[0], iso[1])] = (date, close)  # last write wins = latest close of week
    return [(d, c) for (d, c) in (weeks[k] for k in sorted(weeks))]


def _sma(vals, n):
    """Simple moving average; None until n samples available."""
    out = [None] * len(vals)
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def _quadrant(rsr, rsm):
    if rsr is None or rsm is None:
        return None
    if rsr >= 100 and rsm >= 100:
        return "Leading"
    if rsr >= 100 and rsm < 100:
        return "Weakening"
    if rsr < 100 and rsm < 100:
        return "Lagging"
    return "Improving"


def compute_sector(con, sym, bench_weeks, n, m):
    """Return dict with weekly rsr/rsm/quadrant series for one sector vs benchmark."""
    sec_weeks = _weekly(con, sym)
    if not sec_weeks or not bench_weeks:
        return None
    bench_map = {d: c for d, c in bench_weeks}
    # align on common dates
    dates, rs = [], []
    for d, c in sec_weeks:
        b = bench_map.get(d)
        if b:
            dates.append(d)
            rs.append(c / b)
    if len(rs) < n + m:  # need enough history for both SMAs
        return None
    rs_sma = _sma(rs, n)
    rsr = [100 * rs[i] / rs_sma[i] if rs_sma[i] else None for i in range(len(rs))]
    # RSM over the valid RSR tail
    valid = [r for r in rsr if r is not None]
    vdates = [d for d, r in zip(dates, rsr) if r is not None]
    rsm_sma = _sma(valid, m)
    rsm = [100 * valid[i] / rsm_sma[i] if rsm_sma[i] else None for i in range(len(valid))]
    # final aligned series (drop leading Nones from both)
    start = n - 1 + (m - 1)
    out = []
    for i in range(start, len(valid)):
        out.append({
            "date": vdates[i], "rsr": round(valid[i], 3),
            "rsm": round(rsm[i], 3), "quadrant": _quadrant(valid[i], rsm[i]),
        })
    return out


def compute_all(con, cfg):
    rcfg = cfg["rrg"]
    n, m, lookback = rcfg["sma_n"], rcfg["sma_m"], rcfg["transition_lookback"]
    bench = _weekly(con, rcfg["benchmark"])
    if not bench:
        log_sync(con, "rrg", "error", f"no benchmark data for {rcfg['benchmark']}")
        return {}
    result = {}
    for key, label in rcfg["sectors"].items():
        series = compute_sector(con, key, bench, n, m)
        if not series:
            continue
        # persist history
        for pt in series:
            con.execute(
                "INSERT OR REPLACE INTO rrg_history (ts, sector_key, rsr, rsm, quadrant) VALUES (?,?,?,?,?)",
                (pt["date"], key, pt["rsr"], pt["rsm"], pt["quadrant"]),
            )
        con.commit()
        latest = series[-1]
        prev = series[-1 - lookback] if len(series) > lookback else series[0]
        result[key] = {
            "label": label,
            "rsr": latest["rsr"], "rsm": latest["rsm"], "quadrant": latest["quadrant"],
            "delta_rsm": round(latest["rsm"] - prev["rsm"], 2),
            "transition": f'{prev["quadrant"]}->{latest["quadrant"]}' if prev["quadrant"] != latest["quadrant"] else None,
            "series": series,  # tail for the 2x2 chart
        }
    log_sync(con, "rrg", "ok", f"{len(result)} sectors computed vs {rcfg['benchmark']}")
    return result


def top_movers(rrg, k=4):
    """Rank sectors by ΔRSM -> (top_k gaining, top_k losing)."""
    rows = [(key, v) for key, v in rrg.items() if v.get("delta_rsm") is not None]
    rows.sort(key=lambda kv: kv[1]["delta_rsm"], reverse=True)
    gain = rows[:k]
    lose = sorted(rows, key=lambda kv: kv[1]["delta_rsm"])[:k]
    return gain, lose


def sector_score(sector_label, rrg):
    """Numeric alignment score for a GICS sector label: (RSM-100)/10, clipped [-2.5,2.5]."""
    for key, v in rrg.items():
        if v["label"] == sector_label and v.get("rsm") is not None:
            return max(-2.5, min(2.5, (v["rsm"] - 100) / 10.0))
    return 0.0  # Bonds / Unmapped / unknown -> neutral


def main():
    cfg = load_config()
    con = connect(cfg["db_path"])
    rrg = compute_all(con, cfg)
    if not rrg:
        print("RRG: no sectors computed (need market data first)")
        return
    gain, lose = top_movers(rrg)
    print("RRG computed:")
    for key, v in sorted(rrg.items(), key=lambda kv: -kv[1]["delta_rsm"]):
        print(f'  {key:5s} {v["label"]:24s} RSR={v["rsr"]:6.1f} RSM={v["rsm"]:6.1f} '
              f'{v["quadrant"]:11s} ΔRSM={v["delta_rsm"]:+.2f} {v["transition"] or ""}')
    print("gaining:", [k for k, _ in gain])
    print("losing :", [k for k, _ in lose])


if __name__ == "__main__":
    main()