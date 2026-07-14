#!/bin/bash
# Background daemon for scripts
cd "/home/userland/D.L/scripts"
mkdir -p logs
nohup python3 scripts/chain_monitor.py data/scripts.db --daemon --interval 60 > logs/monitor.log 2>&1 &
PID=$!
echo "${BOLD}✓\033[0m Monitor daemon started (PID: $PID)"
echo "View logs: tail -f logs/monitor.log"
