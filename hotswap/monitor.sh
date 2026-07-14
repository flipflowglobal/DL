#!/bin/bash
# Background daemon for hotswap
cd "/home/userland/D.L/hotswap"
mkdir -p logs
nohup python3 scripts/chain_monitor.py data/hotswap.db --daemon --interval 60 > logs/monitor.log 2>&1 &
PID=$!
echo "${BOLD}✓\033[0m Monitor daemon started (PID: $PID)"
echo "View logs: tail -f logs/monitor.log"
