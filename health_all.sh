#!/usr/bin/env bash
# One-shot RPC health check across all monitored chains.
# All per-directory health.sh launchers (DL_SYSTEM/, vault/, revenue_system/)
# operate on the same repo-root revenue database, so this runs it ONCE
# instead of repeating the same work for every subdirectory.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$ROOT/scripts/health.sh" "$@"
