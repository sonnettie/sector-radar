# Sector Radar — v0.1

Personal, local, **read-only** rotation dashboard for one Trading 212 (UK) account.
It never places orders. Ever.

Built 2026-12-13 from `AI/WorkingDirectory/documents/sector-radar-handoff.md` +
`sector-radar-app-plan.md` + approved mockup `sector-radar-mockup-v2.html`.

## What it does

- **Hourly T212 snapshots** → SQLite (`summary` + 202 positions + 24 pies + orders).
  Snapshots are the only time-series source the T212 API has — they enable rewind
  and all window deltas.
- **Dashboard** (mockup v2 layout, TypeScript/Vite, hand-rolled SVG charts):
  KPI strip · pie tiles (thick avg/pie line + thick overlay ETF line, click-to-load)
  · basket-vs-comparison chart (thin per-holding lines) · sector rotation bars
  (JdK RRG: RSR vs RSM, weekly, 13-week SMAs, quadrants) · exposure donut ·
  market indicators · alerts · market + my-stocks news · banner.
- **Hourly Telegram summary** (cron, script-only job) + **daily deep sync** (22:30 UTC).

## Layout

```
sector-radar/
  backend/
    config.json          # sector ETFs, benchmark, overlays, indicators, windows, pacing
    db.py                # SQLite schema + helpers
    t212_client.py       # T212 API client (curl UA!, pacing, 429 backoff, pagination)
    sync.py              # T212 -> SQLite (live or --seed from the Dec 12 dump)
    marketdata.py        # Yahoo chart API -> SQLite (resolver, incremental, 429-aware)
    rrg.py               # RRG engine (RS/RSR/RSM, quadrants, transitions, top-4)
    news.py              # Google News RSS: market feed + per-ticker holdings feed
    compute.py           # assembles state.json (windows, deltas, exposure, alerts)
    pipeline.py          # orchestrator: t212 -> market -> rrg -> news -> state -> summary
    server.py            # stdlib http.server on 127.0.0.1:8730 (frontend + /api/*)
    seed/sector_map.json # curated ticker -> GICS sector map (219 tickers)
    sector_radar_hourly.sh / sector_radar_daily.sh  # cron entrypoints (copied to ~/.hermes/scripts/)
    wait_for_yahoo.sh    # one-off: waits out a Yahoo 429, then backfills
  frontend/              # Vite + vanilla TS (npm run build -> dist/)
  data/
    sector-radar.db      # SQLite (the app's memory)
    state.json           # last computed dashboard state (served at /api/state)
    telegram_summary.txt # last hourly summary (delivered by cron)
    pipeline.log         # pipeline runs
```

## Running

```bash
# one-off pipeline (fast path):
python3 backend/pipeline.py

# deep sync (holdings + overlays + indicators):
python3 backend/pipeline.py --extras

# serve the dashboard:
python3 backend/server.py          # http://127.0.0.1:8730

# frontend dev (proxies /api to :8730):
cd frontend && npm run dev
```

Cron (already registered, profile `default`):
- `sector-radar-hourly` — `0 * * * *`, script-only, delivers `telegram_summary.txt`
  to Telegram (chat 9249039028). Observed run duration ~6.4 min completes fine —
  the documented 3-min cron interrupt does not apply to `no_agent` script jobs.
- `sector-radar-daily-deep` — `30 22 * * *`, detached `pipeline.py --extras`, local.

## Data sources & honesty notes

| Panel | Source | Cadence |
|---|---|---|
| Values, pies, holdings, orders | T212 API (read-only) | hourly snapshots |
| Window deltas (1h/4H/1D) | T212 snapshots (exact GBP) when they span the window, else market composite | — |
| Chart shape (tiles/basket) | Yahoo bars: hourly 1h/4H/1D/1W, daily 1M–1Y, weekly 5Y (delayed feed) | hourly core / daily holdings |
| Sector rotation | RRG on 11 US sector ETFs vs SPY, weekly, 13-week SMAs | daily recompute |
| Indicators | Yahoo: ES=F, NQ=F, ^VIX, ^TNX, DX-Y.NYB, GC=F, CL=F | hourly |
| News | Google News RSS (market + per-ticker), labelled with source + fetch time | hourly |

- **No sample data ships.** Everything rendered is computed from the above; empty
  states say "pending" instead of inventing numbers.
- Private/pre-IPO holdings (SpaceX, Anthropic, Xanadu…) have no public price
  series — they show value but no chart line.
- RRG = price momentum, **not money flows** (flows layer is v0.3 per plan).
- CFTC COT: deferred (v0.3).
- 1h/4H windows are hourly-resolution (Yahoo hourly bars + hourly snapshots);
  sub-hour data does not exist anywhere in this stack.

## Known pitfalls (hard-won, keep these)

1. **T212 Cloudflare 401s non-curl User-Agents** (returns 401, not 403, for
   `Python-urllib`/`Mozilla`). The client sends `curl/8.5.0`. If every endpoint
   401s with a key the app shows as valid — check the UA before blaming keys.
2. **Terminal/file secret masking**: secret-looking literals in tool payloads get
   replaced with `***`. Never inline API keys/secrets in commands or file writes;
   assemble them at runtime from the credentials file (see `t212_client.py`).
3. **Yahoo's edge 429s curl-like User-Agents** — the exact mirror of T212 (which
   401s non-curl UAs). `curl/8.5.0` UA → 429 "Edge: Too Many Requests" forever;
   Chrome UA → 200. This cost 6 hours of "rate-limit cooldown" misdiagnosis
   (2026-12-13): the IP was never blocked. Fetchers keep 1.2 s pacing, dual
   hosts, 429 backoff, resume-safe batches, and a 120 s cooldown for on-demand
   paths — discipline still matters, the UA just has to be a browser's.
4. T212 pie names exist in `settings.name` but the user's curated map
   (`t212-pie-names.json`) is preferred; pie-composition tickers can differ from
   position tickers (`ABBNsEQ` vs `ABBNs_EQ`) — both are mapped.

## Credentials

`~/.hermes/credentials/t212-api.md` (regenerated 2026-12-13, no IP restriction).
If T212 starts 401ing again: regenerate the key pair in the T212 app
(Settings → API), update that file — the hourly pipeline picks it up automatically
and the dashboard/Telegram summary will flag `auth_failed` until then.

## Roadmap (from the plan)

- v0.2: RRG 2×2 chart with tails on a Sector Rotation page; pie tinting by
  alignment; sector override UI in Settings.
- v0.3: ETF flows layer, macro regime badges, CFTC COT weekly deltas.
- v1.0: PDF/CoH audit import, exports, alert rules UI.