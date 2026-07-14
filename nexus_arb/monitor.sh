#!/bin/bash
# Background daemon for nexus_arb
cd "/home/userland/D.L/nexus_arb"
mkdir -p logs
nohup python3 scripts/chain_monitor.py data/nexus_arb.db --daemon --interval 60 > logs/monitor.log 2>&1 &
PID=$!
echo "${BOLD}✓\033[0m Monitor daemon started (PID: $PID)"
echo "View logs: tail -f logs/monitor.log"
