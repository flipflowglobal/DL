#!/data/data/com.termux/files/usr/bin/bash
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$([ -f venv/bin/python ] && echo venv/bin/python || command -v python3)"
source .env 2>/dev/null || true
echo "[reconcile] Running on-chain reconciliation…"
"$PYTHON" revenue_system/revenue_reconciliation.py --wallet "${WALLET_ADDRESS:-}" "$@"
