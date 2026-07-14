#!/bin/bash
# Background daemon for engine
cd "/home/userland/D.L/engine"
mkdir -p logs
nohup python3 scripts/chain_monitor.py data/engine.db --daemon --interval 60 > logs/monitor.log 2>&1 &
PID=$!
echo "${BOLD}✓\033[0m Monitor daemon started (PID: $PID)"
echo "View logs: tail -f logs/monitor.log"
