#!/data/data/com.termux/files/usr/bin/bash
# Foreground RPC health monitor (Ctrl+C to stop). For a background daemon use scripts/monitor.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON="$([ -f venv/bin/python ] && echo venv/bin/python || command -v python3)"
echo "[monitor] Starting RPC health monitor…"
exec "$PYTHON" -m revenue_system.chain_monitor_fixed --daemon \
    --interval "${MONITOR_INTERVAL:-60}" --base-dir "$ROOT" "$@"
