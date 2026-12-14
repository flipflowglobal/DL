#!/usr/bin/env bash
# Start the RPC health monitor daemon.
# All per-directory monitor.sh launchers (DL_SYSTEM/, vault/, revenue_system/)
# operate on the same repo-root revenue database, so this runs it ONCE
# instead of repeating the same work for every subdirectory.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$ROOT/scripts/monitor.sh" "$@"
