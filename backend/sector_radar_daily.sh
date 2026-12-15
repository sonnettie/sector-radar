#!/bin/bash
# Sector Radar daily deep sync (cron, no_agent): overlays + all holdings daily
# bars. Runs DETACHED — a synchronous run would exceed the cron 3-minute cap.
cd /home/user/sector-radar/backend || exit 1
LOG=/home/user/sector-radar/data/pipeline.log

setsid nohup python3 pipeline.py --extras >> "$LOG" 2>&1 &
echo "sector-radar: daily deep sync started (holdings + overlays + indicators) -> $LOG"