#!/usr/bin/env bash
# Reconcile on-chain wallet balances against the revenue database.
# Usage: reconcile.sh [--wallet 0x...] [--chain arbitrum] [--format json|txt|both|none]
# (wallet defaults to WALLET_ADDRESS from .env)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
exec "${PYTHON:-python3}" -m revenue_system.revenue_reconciliation \
    --base-dir "$ROOT" --report-dir "$ROOT/reports" "$@"
