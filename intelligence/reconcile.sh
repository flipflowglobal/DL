#!/usr/bin/env bash
# Reconcile on-chain wallet balances against the repo revenue database.
# The revenue/RPC tooling is repository-wide, so the per-package script
# delegates to revenue_system/reconcile.sh at the repository root.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$ROOT/revenue_system/reconcile.sh" "$@"
