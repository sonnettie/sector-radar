"""SQLite schema + helpers for sector-radar. Stdlib only."""
import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS account_snapshots (
  ts               TEXT PRIMARY KEY,      -- ISO8601 UTC, hour bucket e.g. 2026-12-13T04:00Z
  account_id       INTEGER,
  currency         TEXT,
  total_value      REAL,
  cash_available   REAL,
  cash_in_pies     REAL,
  cash_reserved    REAL,
  invest_value     REAL,
  invest_cost      REAL,
  unrealized       REAL,
  realized         REAL
);

CREATE TABLE IF NOT EXISTS snapshots (
  ts            TEXT NOT NULL,            -- hour bucket, matches account_snapshots.ts
  pie_id        INTEGER NOT NULL,         -- 0 = account-level position row
  ticker        TEXT NOT NULL,            -- T212 form e.g. AAPL_US_EQ
  qty           REAL,
  avg_cost      REAL,                     -- averagePricePaid (cost basis per share)
  current_price REAL,
  value         REAL,                     -- GBP current value (walletImpact.currentValue)
  invested      REAL,                     -- GBP cost basis (walletImpact.totalCost)
  currency      TEXT,
  PRIMARY KEY (ts, pie_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_snapshots_ts ON snapshots(ts);

CREATE TABLE IF NOT EXISTS orders (
  id         TEXT PRIMARY KEY,
  filled_at  TEXT,
  ticker     TEXT,
  side       TEXT,
  quantity   REAL,
  price      REAL,
  net_value  REAL,
  currency   TEXT,
  strategy   TEXT,
  status     TEXT,
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS pie_meta (
  pie_id     INTEGER PRIMARY KEY,
  name       TEXT,
  icon       TEXT,
  funded     INTEGER,
  n_holdings INTEGER
);

CREATE TABLE IF NOT EXISTS sector_map (
  ticker   TEXT PRIMARY KEY,              -- T212 ticker form
  sector   TEXT,                          -- GICS-11 name | 'Bonds' | 'Unmapped'
  theme    TEXT,                          -- optional thematic tag (AI, SPACE, PM, DEF, AGR...)
  source   TEXT                           -- 'seed' | 'auto' | 'manual'
);

CREATE TABLE IF NOT EXISTS instruments (
  ticker   TEXT PRIMARY KEY,              -- T212 ticker form
  name     TEXT,
  currency TEXT
);

CREATE TABLE IF NOT EXISTS symbol_map (
  t212_ticker TEXT PRIMARY KEY,
  yahoo       TEXT,                       -- resolved Yahoo symbol (e.g. XLK, NESN.L)
  status      TEXT                        -- 'ok' | 'failed'
);

CREATE TABLE IF NOT EXISTS prices (
  symbol TEXT NOT NULL,
  date   TEXT NOT NULL,                   -- YYYY-MM-DD
  close  REAL,
  PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS prices_1h (
  symbol TEXT NOT NULL,
  ts     TEXT NOT NULL,                   -- YYYY-MM-DDTHH:00
  close  REAL,
  PRIMARY KEY (symbol, ts)
);

CREATE TABLE IF NOT EXISTS rrg_history (
  ts         TEXT NOT NULL,               -- week end date YYYY-MM-DD
  sector_key TEXT NOT NULL,               -- e.g. XLK
  rs         REAL,
  rsr        REAL,
  rsm        REAL,
  quadrant   TEXT,
  PRIMARY KEY (ts, sector_key)
);

CREATE TABLE IF NOT EXISTS news (
  id           TEXT PRIMARY KEY,          -- hash of url+headline
  kind         TEXT,                      -- 'market' | 'holding'
  ticker       TEXT,                      -- T212 ticker for kind='holding'
  headline     TEXT,
  source       TEXT,
  url          TEXT,
  published_at TEXT,
  fetched_at   TEXT
);

CREATE TABLE IF NOT EXISTS sync_log (
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  ts     TEXT,
  kind   TEXT,                            -- t212 | market | rrg | news | pipeline
  status TEXT,                            -- ok | auth_failed | rate_limited | error | partial
  detail TEXT
);
"""


def connect(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    con = sqlite3.connect(db_path, timeout=30)  # tolerate cron-pipeline write locks
    con.row_factory = sqlite3.Row
    # WAL: readers never block on the hourly sync's write transaction (and vice versa)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    con.commit()
    return con


def hour_bucket(now_iso: str | None = None) -> str:
    """UTC hour bucket: 2026-12-13T04:37:12Z -> 2026-12-13T04:00Z"""
    import datetime as _dt
    if now_iso is None:
        now = _dt.datetime.now(_dt.timezone.utc)
    else:
        now = _dt.datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
    return now.strftime("%Y-%m-%dT%H:00Z")


def log_sync(con: sqlite3.Connection, kind: str, status: str, detail: str = "") -> None:
    import datetime as _dt
    con.execute(
        "INSERT INTO sync_log (ts, kind, status, detail) VALUES (?,?,?,?)",
        (_dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), kind, status, detail[:500]),
    )
    con.commit()


def load_config() -> dict:
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "config.json")) as f:
        return json.load(f)