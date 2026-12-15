#!/bin/bash
# wait_for_yahoo.sh — probe Yahoo until the 429 lifts, then fetch all market data,
# recompute RRG + state. Resume-safe: marketdata fetches incrementally, so repeated
# runs complete the job across rate-limit windows.
cd /home/user/sector-radar/backend || exit 1
LOG=/home/user/sector-radar/data/yahoo_watcher.log

probe() {
  python3 - <<'EOF' 2>>"$LOG"
import sys
sys.path.insert(0, '/home/user/sector-radar/backend')
import marketdata as md
try:
    d = md._chart_get('SPY', {'range': '1d', 'interval': '1d'})
    print('OK' if d else 'NODATA')
except md.RateLimited:
    print('429')
except Exception as e:
    print(type(e).__name__)
EOF
}

count_prices() {
  python3 -c "from db import connect, load_config; print(connect(load_config()['db_path']).execute('SELECT COUNT(*) FROM prices').fetchone()[0])" 2>/dev/null || echo 0
}

for i in $(seq 1 60); do
  echo "=== attempt $i $(date -u '+%Y-%m-%d %H:%M:%S') ===" >> "$LOG"
  OUT=$(probe)
  echo "probe: $OUT" >> "$LOG"
  if [ "$OUT" = "OK" ]; then
    echo "unblocked — fetching market data" >> "$LOG"
    python3 marketdata.py --all >> "$LOG" 2>&1
    python3 rrg.py >> "$LOG" 2>&1
    python3 compute.py >> "$LOG" 2>&1
    N=$(count_prices)
    echo "prices rows: $N" >> "$LOG"
    if [ "$N" -gt 500 ]; then
      echo "DONE $(date -u '+%H:%M:%S')" >> "$LOG"
      exit 0
    fi
    echo "partial ($N rows) — will retry" >> "$LOG"
  fi
  sleep 240
done
echo "GAVE_UP after 15 attempts" >> "$LOG"
exit 1