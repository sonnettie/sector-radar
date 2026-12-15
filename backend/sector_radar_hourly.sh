#!/bin/bash
# Sector Radar hourly (cron, no_agent): fast pipeline, then the Telegram summary
# goes to stdout (delivered verbatim). Pipeline output goes to the log file.
cd /home/user/sector-radar/backend || exit 1
LOG=/home/user/sector-radar/data/pipeline.log
SUMMARY=/home/user/sector-radar/data/telegram_summary.txt

python3 pipeline.py >> "$LOG" 2>&1
RC=$?

if [ $RC -ne 0 ]; then
  echo "Sector Radar pipeline FAILED (exit $RC):"
  tail -2 "$LOG" 2>/dev/null
  exit 0
fi

if [ -f "$SUMMARY" ]; then
  cat "$SUMMARY"
else
  echo "Sector Radar: summary not built yet (no state)"
fi