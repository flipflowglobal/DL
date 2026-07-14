#!/bin/bash
# Background daemon for vault
cd "/home/userland/D.L/vault"
mkdir -p logs
nohup python3 scripts/chain_monitor.py data/vault.db --daemon --interval 60 > logs/monitor.log 2>&1 &
PID=$!
echo "${BOLD}✓\033[0m Monitor daemon started (PID: $PID)"
echo "View logs: tail -f logs/monitor.log"
