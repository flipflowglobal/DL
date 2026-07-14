#!/bin/bash
# Background daemon for watchdog
cd "/home/userland/D.L/watchdog"
mkdir -p logs
nohup python3 scripts/chain_monitor.py data/watchdog.db --daemon --interval 60 > logs/monitor.log 2>&1 &
PID=$!
echo "${BOLD}✓\033[0m Monitor daemon started (PID: $PID)"
echo "View logs: tail -f logs/monitor.log"
