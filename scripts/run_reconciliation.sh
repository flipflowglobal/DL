#!/data/data/com.termux/files/usr/bin/bash
# On-chain reconciliation of WALLET_ADDRESS (from .env) against the revenue DB.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON="$([ -f venv/bin/python ] && echo venv/bin/python || command -v python3)"
set -a; source .env 2>/dev/null || true; set +a
if [[ -z "${WALLET_ADDRESS:-}" ]]; then
    echo "[reconcile] WALLET_ADDRESS is not set in .env — run setup_wallet.py first" >&2
    exit 1
fi
echo "[reconcile] Running on-chain reconciliation…"
exec "$PYTHON" -m revenue_system.revenue_reconciliation \
    --base-dir "$ROOT" --report-dir "$ROOT/reports" --wallet "$WALLET_ADDRESS" "$@"
