#!/usr/bin/env bash
# Reconcile on-chain wallet balances against the revenue database.
# All per-directory reconcile.sh launchers (DL_SYSTEM/, vault/, revenue_system/)
# operate on the same repo-root revenue database, so this runs it ONCE
# instead of repeating the same work for every subdirectory.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$ROOT/scripts/reconcile.sh" "$@"
