#!/usr/bin/env bash
# Start the repo-wide chain monitor daemon (logs under <repo>/logs).
# The revenue/RPC tooling is repository-wide, so the per-package script
# delegates to revenue_system/monitor.sh at the repository root.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$ROOT/revenue_system/monitor.sh" "$@"
