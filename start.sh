#!/usr/bin/env bash
# ============================================================
# JDL.X Cluster Server — Linux / macOS Launch Script
# Usage:  chmod +x start.sh && ./start.sh
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PORT="${PORT:-3004}"
CLUSTER_NAME="${CLUSTER_NAME:-JDL.X-Cluster}"
CPU_CORES="${CPU_CORES:-0}"

# ── Colors ────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'

info()  { echo -e "${CYAN}[INFO]${NC}  $*"; }
ok()    { echo -e "${GREEN}[ OK ]${NC}  $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
fail()  { echo -e "${RED}[FAIL]${NC}  $*"; exit 1; }

# ── 1. Check Node.js ─────────────────────────────────────────
info "Checking Node.js..."
if ! command -v node &>/dev/null; then
  fail "Node.js not found. Install from https://nodejs.org (v20+)"
fi
NODE_VER="$(node -v)"
NODE_MAJOR="${NODE_VER#v}"; NODE_MAJOR="${NODE_MAJOR%%.*}"
if [ "$NODE_MAJOR" -lt 20 ]; then
  fail "Node.js v20+ required, found $NODE_VER"
fi
ok "Node.js $NODE_VER"

# ── 2. Check npm ─────────────────────────────────────────────
info "Checking npm..."
if ! command -v npm &>/dev/null; then
  fail "npm not found"
fi
ok "npm $(npm -v)"

# ── 3. Install dependencies ──────────────────────────────────
if [ ! -d "node_modules" ] || [ ! -f "node_modules/.package-lock.json" ]; then
  info "Installing dependencies..."
  npm install --no-fund --no-audit || fail "npm install failed"
  ok "Dependencies installed"
else
  ok "Dependencies already installed"
fi

# ── 4. Type check ────────────────────────────────────────────
info "Running TypeScript type check..."
if npx tsc --noEmit 2>&1; then
  ok "Type check passed — 0 errors"
else
  fail "Type check failed — fix errors above"
fi

# ── 5. Build ─────────────────────────────────────────────────
info "Building production bundle..."
node -e "require('fs').rmSync('dist',{recursive:true,force:true})" 2>/dev/null || true
npm run build || fail "Build failed"
if [ ! -f "dist/server.mjs" ]; then
  fail "Build output not found at dist/server.mjs"
fi
ok "Build complete → dist/server.mjs"

# ── 6. Launch ────────────────────────────────────────────────
echo ""
echo -e "${GREEN}═══════════════════════════════════════════════════════${NC}"
echo -e "${GREEN}  JDL.X Cluster Server v1.1.0${NC}"
echo -e "${GREEN}═══════════════════════════════════════════════════════${NC}"
echo ""
info "Port:       $PORT"
info "Cluster:    $CLUSTER_NAME"
info "CPU Cores:  $CPU_CORES (0=all)"
info "Endpoints:"
echo "    API:    http://0.0.0.0:$PORT/api/cluster/health"
echo "    WS:     ws://0.0.0.0:$PORT/ws       (control)"
echo "    WS:     ws://0.0.0.0:$PORT/ws/worker (devices)"
echo "    WS:     ws://0.0.0.0:$PORT/ws/stream (events)"
echo ""
info "Starting server... (Ctrl+C to stop)"
echo ""

exec node dist/server.mjs
