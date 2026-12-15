#!/usr/bin/env python3
"""Market data via Yahoo Finance chart API — stdlib only, SQLite-cached.

Resolves T212 tickers -> Yahoo symbols, fetches daily (+ hourly on demand) bars,
caches incrementally in `prices` / `prices_1h`. Unresolvable tickers (private /
pre-IPO names) degrade gracefully to "no series".

Rate-limit discipline: Yahoo's edge 429s curl-like User-Agents while browser
UAs pass (the exact mirror of T212, which 401s non-curl UAs) — we send a Chrome
UA. Plus: 1.2s pacing, dual hosts, 429 -> backoff+retry -> abort batch
(resume-safe: cached bars persist, next run continues), 120s cooldown so
on-demand calls fail fast. Hourly bars are fetched on demand per pie, not in
the hourly cron.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from db import connect, load_config, log_sync  # noqa: E402

# Yahoo's edge 429s the curl UA (MIRROR IMAGE of T212, which 401s non-curl UAs).
# A browser UA works. Verified 2026-12-13: curl/8.5.0 -> 429, Chrome UA -> 200.
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
HOSTS = ["https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
         "https://query2.finance.yahoo.com/v8/finance/chart/{sym}"]

# T212 code -> Yahoo symbol, for codes that are NOT the plain ticker.
# (Rule-based defaults handle clean `_US_EQ` and LSE `l_EQ`; these are the exceptions.)
OVERRIDES = {
    "BRK_B_US_EQ": "BRK-B",
    "AVAV__US_EQ": "AVAV",
    "HONAV_US_EQ": "HON",
    "XPER_US_EQ": "ADEA",      # Adeia (formerly Xperi)
    "DMYI_US_EQ": "IONQ",      # IonQ
    "DMYQ_US_EQ": "PL",        # Planet Labs
    "SNDK1_US_EQ": "SNDK",     # Sandisk
    "SNII_US_EQ": "RGTI",      # Rigetti
    "IPAX_US_EQ": "LUNR",      # Intuitive Machines
    "ABBNsEQ": "ABBN.S",       # ABB (SIX) — pie-composition variant, no underscore
    "VWRPl_EQ": "VWRP.L",      # Vanguard FTSE All-World (LSE)
    "NESNs_EQ": "NESN.S",      # Nestlé (SIX)
    "ABBNs_EQ": "ABBN.S",      # ABB (SIX)
    "DBKd_EQ": "DBK.DE",       # Deutsche Bank (Xetra)
    "SUp_EQ": "SU.PA",         # Schneider Electric (Euronext Paris)
    "IITU_EQ": "IITU.L",       # iShares S&P 500 IT (LSE)
    "GDGBl_EQ": "GDX",         # VanEck Gold Miners (use US GDX)
    "SMHl_EQ": "SMH",          # VanEck Semiconductor (use US SMH)
    # SGLNl_EQ/SSLNl_EQ (iShares physical gold/silver ETCs): left to the .L
    # fast path — earlier SGSL/SSRS guesses returned no data (2026-12-13).
}
# candidate suffixes probed for odd T212 exchange codes (s=Swiss, d=Deutsche, p=Paris)
PROBE_SUFFIXES = [".L", ".S", ".SW", ".DE", ".PA", ".UK", ""]


class RateLimited(Exception):
    pass


_RL_UNTIL = 0.0  # monotonic deadline: while set, fail fast without hitting Yahoo


def _ua_headers():
    return {"User-Agent": UA, "Accept": "application/json"}


def _chart_get(sym, params, _retries=3):
    """Fetch chart JSON. Retries 429 with backoff across both hosts; raises
    RateLimited if persistent. Returns None only when Yahoo says no data.
    After a persistent 429, sets a 120s cooldown so concurrent callers fail fast."""
    global _RL_UNTIL
    if time.monotonic() < _RL_UNTIL:
        raise RateLimited("yahoo rate-limit cooldown active")
    last_err = None
    for attempt in range(1, _retries + 1):
        saw429 = False
        for tmpl in HOSTS:
            url = tmpl.format(sym=urllib.parse.quote(sym))
            if params:
                url += "?" + urllib.parse.urlencode(params)
            req = urllib.request.Request(url, headers=_ua_headers())
            try:
                with urllib.request.urlopen(req, timeout=25) as r:
                    d = json.loads(r.read().decode())
                res = (d.get("chart", {}) or {}).get("result")
                if not res:
                    return None
                r0 = res[0]
                meta = r0.get("meta", {}) or {}
                ts = r0.get("timestamp", []) or []
                quote = ((r0.get("indicators", {}) or {}).get("quote", {}) or [{}])[0]
                closes = quote.get("close", []) or []
                if meta.get("regularMarketPrice") is None and not any(c is not None for c in closes):
                    return None
                return {"ts": ts, "closes": closes, "meta": meta,
                        "open": quote.get("open") or [], "high": quote.get("high") or [],
                        "low": quote.get("low") or [], "volume": quote.get("volume") or []}
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    last_err = RateLimited(f"429 on {sym}")
                    saw429 = True
                    continue
                if e.code in (400, 404):
                    return None
                last_err = e
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                last_err = e
        # both hosts 429'd this attempt — don't burn 15s*attempt backoff;
        # fail fast into the shared cooldown so the batch stops and the rest
        # of the pipeline (state write) still runs.
        if saw429:
            break
        if attempt < _retries:
            time.sleep(15 * attempt)
    if isinstance(last_err, RateLimited):
        _RL_UNTIL = time.monotonic() + 120
        raise last_err
    return None


def sector_flow(sym, n=126, rng="6mo"):
    """Microstructure view for one ETF from daily OHLCV.

    Volume Delta / Cumulative Volume Delta / Order Flow Imbalance use the
    bar-position (Chaikin) signed-volume proxy: where the close sits inside the
    bar's range times volume. Market Depth is proxied by average dollar volume
    and relative spread (true L2 depth needs a book feed). Price Impact is the
    Amihud ratio (|return| per dollar traded)."""
    d = _chart_get(sym, {"range": rng, "interval": "1d"}, _retries=2)
    if not d:
        return None
    ts = d["ts"]; c = d["closes"]
    o = d.get("open") or []; h = d.get("high") or []; l = d.get("low") or []; v = d.get("volume") or []
    rows = []
    for i in range(len(ts)):
        if c[i] is None:
            continue
        rows.append((ts[i], c[i], h[i] if i < len(h) else c[i], l[i] if i < len(l) else c[i],
                     v[i] if i < len(v) else 0))
    rows = rows[-n:]
    dates = [r[0] for r in rows]
    closes = [r[1] for r in rows]
    signed = []; cvd = []; ofi = []; acc = 0.0
    pre_s = [0.0]; pre_v = [0.0]
    dollar = []; spread = []; buy = 0.0; sell = 0.0; buyBars = 0; sellBars = 0
    for r in rows:
        _, cl, hi, lo, vol = r
        hi = hi or cl; lo = lo or cl; vol = vol or 0
        brng = (hi - lo) or 1e-9
        s = vol * ((2 * cl - hi - lo) / brng)
        if s > 0:
            buy += vol; buyBars += 1
        elif s < 0:
            sell += vol; sellBars += 1
        signed.append(round(s, 0))
        acc += s; cvd.append(round(acc, 0))
        pre_s.append(pre_s[-1] + s); pre_v.append(pre_v[-1] + vol)
        dollar.append(cl * vol); spread.append((hi - lo) / cl if cl else 0)
    K = 14
    for i in range(len(rows)):
        ds = pre_s[i + 1] - pre_s[max(0, i + 1 - K)]
        dv = pre_v[i + 1] - pre_v[max(0, i + 1 - K)]
        ofi.append(round(ds / dv, 3) if dv else 0)
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    amihud = (sum(abs(rets[i]) / dollar[i + 1] for i in range(len(rets))) / len(rets) * 1e6) if rets and dollar else 0
    net = sum(signed)
    tot = buy + sell
    share = abs(net) / tot if tot else 0
    ofi_last = ofi[-1] if ofi else 0
    dirn = "in" if net > 0 else "out"
    conv = "high" if share > 0.10 and (ofi_last > 0) == (dirn == "in") else ("mid" if share > 0.03 else "low")
    return {"sym": sym, "dates": dates, "closes": closes, "signed": signed, "cvd": cvd,
            "ofi": ofi, "avgDollar": round(sum(dollar) / len(dollar)) if dollar else 0,
            "spreadPct": round(sum(spread) / len(spread) * 100, 3) if spread else 0,
            "amihud": round(amihud * 1000, 4), "netDelta": round(net),
            "buy": round(buy), "sell": round(sell), "buyBars": buyBars, "sellBars": sellBars,
            "dir": dirn, "conv": conv}


def resolve_symbol(t212, con, probe=True, _probe_cache={}):
    """Return a Yahoo symbol for a T212 ticker, or None. Caches in symbol_map."""
    row = con.execute("SELECT yahoo, status FROM symbol_map WHERE t212_ticker=?", (t212,)).fetchone()
    if row and row["status"] == "ok":
        return row["yahoo"]
    if t212 in _probe_cache:
        return _probe_cache[t212]

    def save(sym):
        con.execute("INSERT OR REPLACE INTO symbol_map (t212_ticker, yahoo, status) VALUES (?,?,?)",
                    (t212, sym or "", "ok" if sym else "failed"))
        con.commit()
        _probe_cache[t212] = sym
        return sym

    if t212 in OVERRIDES:
        return save(OVERRIDES[t212])
    if t212.endswith("_US_EQ"):
        base = t212[:-6].rstrip("_").replace("_", "-")
        if base:
            return save(base)
    if re.match(r"^.*l_EQ$", t212):
        base = t212[:-4]
        if base:
            return save(base + ".L")
    # odd exchange code (s/d/p/none): strip _EQ + trailing code letter, probe suffixes
    m = re.match(r"^(.*?)([a-z]?)_EQ$", t212)
    base = (m.group(1) if m else t212)
    if probe:
        for sfx in PROBE_SUFFIXES:
            cand = base + sfx
            try:
                if _chart_get(cand, {"range": "5d", "interval": "1d"}):
                    return save(cand)
            except RateLimited:
                return save(None)
            time.sleep(0.3)
    return save(None)


def _search_yahoo(query, limit=6):
    url = ("https://query1.finance.yahoo.com/v1/finance/search?"
           f"q={urllib.parse.quote(query)}&quotesCount={limit}&newsCount=0")
    req = urllib.request.Request(url, headers=_ua_headers())
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode())
        return d.get("quotes", []) or []
    except Exception:  # noqa: BLE001
        return []


# Western listings a UK investor can reasonably use as price proxies.
# Blocks wrong-company fuzzy matches (e.g. "Nestlé" -> Nestlé Malaysia 4707.KL).
_US_EXCH = {"NMS", "NYQ", "NGM", "NCM", "NCS", "ASE", "PCX", "ARCA", "BATS"}
_WESTERN_SUFFIXES = (".L", ".DE", ".PA", ".SW", ".S", ".AS", ".MI", ".ST", ".CH", ".VI", ".Cph")


def _acceptable(sym, exch):
    if (exch or "").upper() in _US_EXCH:
        return True
    return sym.endswith(_WESTERN_SUFFIXES)


def search_resolve(name_or_base):
    """Find a Yahoo symbol with verified chart data for a company name/base ticker.
    T212 uses legacy/SPAC-era codes (UTX->RTX, AAXN->AXON, IPOE->SOFI, VACQ->RKLB...);
    search by company name finds the live listing."""
    cands = []
    q = name_or_base.strip()
    for item in _search_yahoo(q):
        sym = item.get("symbol")
        if not sym or sym.endswith(".TO"):
            continue
        exch = (item.get("exchange") or "").upper()
        if not _acceptable(sym, exch):
            continue
        # short-query guard: "ABB" must not match "ABBV" (different company)
        if len(q) <= 5 and len(sym) > len(q):
            continue
        rank = 0 if exch in _US_EXCH else 1
        cands.append((rank, sym))
    cands.sort()
    seen = set()
    for _, sym in cands:
        if sym in seen:
            continue
        seen.add(sym)
        try:
            if _chart_get(sym, {"range": "5d", "interval": "1d"}):
                return sym
        except RateLimited:
            return None
        time.sleep(0.3)
    return None


# Tickers whose live listing is known: preferred candidates probed before search.
REPAIR_PREFERRED = {
    "ABBNs_EQ": ["ABBN.SW", "ABB"],  # ABB on SIX (NYSE ADR not on Yahoo; ABT is Abbott — wrong company)
    "NESNs_EQ": ["NESN.SW", "NESN.S"],  # Nestlé on Swiss exchange — verified "NESTLE N"
}
# Delisted / no live listing — never fuzzy-match these to something else.
NO_REPAIR = {"ASOSl_EQ"}  # ASOS: administration, delisted from LSE


def repair_unresolved(cfg, con, log=print):
    """Re-resolve holdings whose mapped symbol has no daily data (stale T212 codes).
    Returns the number of symbols repaired. Cheap when nothing is broken.
    Commits per repair so partial progress survives a DB lock."""
    rows = con.execute("""
        SELECT s.ticker, COALESCE(i.name, s.ticker) AS name, m.yahoo
        FROM snapshots s
        LEFT JOIN instruments i ON i.ticker = s.ticker
        LEFT JOIN symbol_map m ON m.t212_ticker = s.ticker
        WHERE s.pie_id > 0 AND s.ts = (SELECT MAX(ts) FROM snapshots)
        GROUP BY s.ticker""").fetchall()
    repaired = 0
    for r in rows:
        cur = r["yahoo"] or ""
        has = con.execute("SELECT COUNT(*) FROM prices WHERE symbol=?", (cur,)).fetchone()[0]
        if has > 0:
            continue
        if r["ticker"] in NO_REPAIR:
            log(f"skip (delisted): {r['ticker']} ({r['name']}) — value only, no chart")
            continue
        new_sym = None
        for pref in REPAIR_PREFERRED.get(r["ticker"], []):
            try:
                if _chart_get(pref, {"range": "5d", "interval": "1d"}):
                    new_sym = pref
                    break
            except RateLimited:
                break
            time.sleep(0.3)
        if not new_sym:
            new_sym = search_resolve(r["name"]) or search_resolve(r["ticker"].split("_")[0])
        if new_sym and new_sym != cur:
            con.execute("INSERT OR REPLACE INTO symbol_map (t212_ticker, yahoo, status) VALUES (?,?,'ok')",
                        (r["ticker"], new_sym))
            con.commit()
            log(f"repaired {r['ticker']} ({r['name']}): {cur or '?'} -> {new_sym}")
            repaired += 1
        else:
            log(f"no live listing: {r['ticker']} ({r['name']}) — value only, no chart")
        time.sleep(0.4)
    return repaired


def _bars_to_rows(data, hourly):
    out = []
    if not data:
        return out
    for t, c in zip(data["ts"], data["closes"]):
        if c is None:
            continue
        dt = datetime.fromtimestamp(t, tz=timezone.utc)
        key = dt.strftime("%Y-%m-%dT%H:00") if hourly else dt.strftime("%Y-%m-%d")
        out.append((key, float(c)))
    return out


def _upsert(con, table, symbol, rows):
    n = 0
    keycol = "ts" if table == "prices_1h" else "date"
    for k, close in rows:
        cur = con.execute(f"SELECT 1 FROM {table} WHERE symbol=? AND {keycol}=?", (symbol, k)).fetchone()
        if not cur:
            n += 1
        con.execute(f"INSERT OR REPLACE INTO {table} (symbol, {keycol}, close) VALUES (?,?,?)",
                    (symbol, k, close))
    con.commit()
    return n


def _stooq_symbol(sym):
    """Map a Yahoo symbol to Stooq's (best-effort). US equities/ETFs -> lower.us;
    a few common indices; anything with an existing exchange suffix -> None."""
    s = sym.lower()
    if s.startswith("^"):
        return {"^gspc": "^spx", "^spx": "^spx", "^ndq": "^ndq", "^dji": "^dji",
                "^vix": "^vix", "^tnx": "^tnx"}.get(s, s)
    if "." in s:
        return None
    return s + ".us"


def _stooq_rows(sym):
    """Daily (date, close) rows from Stooq's keyless CSV — fallback when Yahoo
    returns nothing (rate-limit/stale). Daily only; Stooq has no clean hourly."""
    ss = _stooq_symbol(sym)
    if not ss:
        return []
    url = f"https://stooq.com/q/d/l/?s={ss}&i=d"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            text = r.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split(",")
        if len(parts) >= 5 and parts[4]:
            try:
                rows.append((parts[0], float(parts[4])))
            except ValueError:
                pass
    return rows


def fetch_batch(con, symbols, table, initial_range, incremental_range, pacing=1.2, log=None, retries=3):
    """Fetch bars for symbols into `prices` (table='prices') or `prices_1h`.
    Returns (ok, failed, stopped_by_ratelimit). Resume-safe.
    retries=1 for on-demand paths (fail fast); 3 for background bulk fetches."""
    now = datetime.now(timezone.utc)
    ok = failed = 0
    for sym in symbols:
        try:
            if table == "prices":
                last = con.execute("SELECT MAX(date) FROM prices WHERE symbol=?", (sym,)).fetchone()[0]
                if last:
                    p1 = int(datetime.strptime(last, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) - 86400
                    data = _chart_get(sym, {"period1": p1, "period2": int(now.timestamp()), "interval": "1d"}, _retries=retries)
                else:
                    data = _chart_get(sym, {"range": initial_range, "interval": "1d"}, _retries=retries)
                rows = _bars_to_rows(data, hourly=False)
                if not rows:
                    rows = _stooq_rows(sym)  # Stooq fallback when Yahoo has nothing
            else:
                last = con.execute("SELECT MAX(ts) FROM prices_1h WHERE symbol=?", (sym,)).fetchone()[0]
                if last:
                    p1 = int(datetime.strptime(last, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp()) - 3600
                    data = _chart_get(sym, {"period1": p1, "period2": int(now.timestamp()), "interval": "1h"}, _retries=retries)
                else:
                    data = _chart_get(sym, {"range": incremental_range, "interval": "1h"}, _retries=retries)
                rows = _bars_to_rows(data, hourly=True)
            _upsert(con, table, sym, rows)
            ok += 1
        except RateLimited:
            if log:
                log(f"RATE LIMITED at {sym} — stopping batch; resume next run")
            log_sync(con, "market", "rate_limited", f"table={table} stopped_at={sym} ok={ok} failed={failed}")
            return ok, failed, True
        except Exception as e:  # noqa: BLE001
            failed += 1
            if log:
                log(f"{table} {sym}: {type(e).__name__} {str(e)[:80]}")
        time.sleep(pacing)
    return ok, failed, False


def get_yahoo_symbols(cfg, con, held_only=False):
    """Resolve + return the set of Yahoo symbols to fetch."""
    held = [r[0] for r in con.execute("SELECT DISTINCT ticker FROM snapshots ORDER BY ticker")]
    resolved = {}
    for t in held:
        s = resolve_symbol(t, con)
        if s:
            resolved[t] = s
    ysubs = set(resolved.values())
    if not held_only:
        ysubs |= set(cfg["rrg"]["sectors"].keys())
        ysubs.add(cfg["rrg"]["benchmark"])
        for ov in cfg["overlays"].values():
            if ov.get("symbol"):
                ysubs.add(ov["symbol"])
        for ind in cfg["indicators"]:
            ysubs.add(ind["symbol"])
    return sorted(ysubs), resolved


def update_core(cfg, con, log=print):
    """Sector ETFs + benchmark + overlays + indicators (daily, 2y initial)."""
    syms, _ = get_yahoo_symbols(cfg, con, held_only=False)
    core = sorted(set(syms) - set(_holdings_yahoo(cfg, con)))
    log(f"core market data: {len(core)} symbols")
    ok, failed, stop = fetch_batch(con, core, "prices", "2y", "1mo", pacing=1.2, log=log)
    log(f"core done: ok={ok} failed={failed} ratelimited={stop}")
    return ok, failed, stop


def _holdings_yahoo(cfg, con):
    return {r[0] for r in con.execute(
        "SELECT yahoo FROM symbol_map WHERE status='ok' AND t212_ticker IN "
        "(SELECT DISTINCT ticker FROM snapshots)")}


def update_holdings(cfg, con, log=print, pacing=1.2):
    """All held tickers (daily). Incremental after first run."""
    syms, resolved = get_yahoo_symbols(cfg, con, held_only=True)
    unresolved = [t for t in syms if t not in set(resolved.values())]
    log(f"holdings market data: {len(syms)} symbols (unresolved: {len(unresolved)})")
    if unresolved:
        log("  unresolved: " + ", ".join(unresolved[:12]) + ("..." if len(unresolved) > 12 else ""))
    ok, failed, stop = fetch_batch(con, syms, "prices", "5y", "1mo", pacing=pacing, log=log)
    log(f"holdings done: ok={ok} failed={failed} ratelimited={stop}")
    return ok, failed, stop


def update_holdings_hourly(cfg, con, log=print, pacing=0.8):
    """Hourly bars for all resolved holdings + sector ETFs + overlays + benchmark
    (daily deep sync; on-demand covers freshness between runs)."""
    syms, _ = get_yahoo_symbols(cfg, con, held_only=True)
    extra = set(cfg["rrg"]["sectors"]) | {cfg["rrg"]["benchmark"]}
    extra |= {ov["symbol"] for ov in cfg["overlays"].values() if ov.get("symbol")}
    syms = sorted(set(syms) | extra)
    log(f"holdings hourly: {len(syms)} symbols")
    ok, failed, stop = fetch_batch(con, syms, "prices_1h", "1mo", "1mo", pacing=pacing, log=log)
    log(f"holdings hourly done: ok={ok} failed={failed} ratelimited={stop}")
    return ok, failed, stop


_HOURLY_ATTEMPTED: dict = {}  # symbol -> unix ts of last fetch attempt (per server process)
HOURLY_REBUILD_COOLDOWN = 900  # never retry the same symbol within 15 min, even if stale


def ensure_hourly(con, symbols, max_age_hours=2, log=None):
    """On-demand hourly bars (used by the basket chart for 1h/4H/1D/1W windows).
    Skips symbols whose latest hourly bar is fresher than max_age_hours, and
    symbols already attempted within the cooldown window — without the cooldown
    every click re-downloads unchanged data for 5-9s (weekends/market-closed)."""
    now = datetime.now(timezone.utc)
    now_ts = time.time()
    stale = []
    for sym in symbols:
        if now_ts - _HOURLY_ATTEMPTED.get(sym, 0) < HOURLY_REBUILD_COOLDOWN:
            continue
        last = con.execute("SELECT MAX(ts) FROM prices_1h WHERE symbol=?", (sym,)).fetchone()[0]
        if not last:
            stale.append(sym)
        else:
            dt = datetime.strptime(last, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
            if (now - dt).total_seconds() > max_age_hours * 3600:
                stale.append(sym)
    if not stale:
        return 0, 0, False
    for s in stale:
        _HOURLY_ATTEMPTED[s] = now_ts
    ok, failed, stop = fetch_batch(con, stale, "prices_1h", "1mo", "1mo", pacing=0.8, log=log, retries=1)
    return ok, failed, stop


def main():
    cfg = load_config()
    con = connect(cfg["db_path"])
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--core", action="store_true", help="sector ETFs/benchmark/overlays/indicators only")
    ap.add_argument("--holdings", action="store_true", help="held tickers only")
    ap.add_argument("--all", action="store_true", help="core + holdings (default)")
    args = ap.parse_args()
    do_all = args.all or not (args.core or args.holdings)

    if do_all or args.core:
        update_core(cfg, con)
    if do_all or args.holdings:
        update_holdings(cfg, con)
    n_daily = con.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
    n_hour = con.execute("SELECT COUNT(*) FROM prices_1h").fetchone()[0]
    log_sync(con, "market", "ok", f"daily_rows={n_daily} hourly_rows={n_hour}")
    print(f"prices: {n_daily} daily rows, {n_hour} hourly rows")


if __name__ == "__main__":
    main()