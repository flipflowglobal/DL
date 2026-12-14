#!/usr/bin/env bash
# Start the RPC health monitor as a background daemon (logs under <repo>/logs).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p logs
nohup "${PYTHON:-python3}" -m revenue_system.chain_monitor_fixed \
    --daemon --interval "${MONITOR_INTERVAL:-60}" --base-dir "$ROOT" "$@" \
    > logs/chain_monitor.log 2>&1 &
PID=$!
echo "$PID" > logs/chain_monitor.pid
echo "✓ Chain monitor daemon started (PID: $PID)"
echo "View logs: tail -f $ROOT/logs/chain_monitor.log"
