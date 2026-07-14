#!/data/data/com.termux/files/usr/bin/bash
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$([ -f venv/bin/python ] && echo venv/bin/python || command -v python3)"
echo "[monitor] Starting RPC health monitor…"
"$PYTHON" revenue_system/chain_monitor_fixed.py --daemon
