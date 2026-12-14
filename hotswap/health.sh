#!/usr/bin/env bash
# One-shot RPC health check (repo-wide revenue_system chain monitor).
# The revenue/RPC tooling is repository-wide, so the per-package script
# delegates to revenue_system/health.sh at the repository root.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$ROOT/revenue_system/health.sh" "$@"
