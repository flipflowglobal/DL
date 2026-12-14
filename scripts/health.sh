#!/usr/bin/env bash
# One-shot RPC health check across all monitored chains.
# Results are recorded to the revenue database under the repo root.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
exec "${PYTHON:-python3}" -m revenue_system.chain_monitor_fixed --once --base-dir "$ROOT" "$@"
