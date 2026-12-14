#!/bin/bash
set -euo pipefail

# ── Resolve script directory (portable, not hardcoded) ────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "======================================"
echo " Starting AUREON Cognitive System"
echo "======================================"

cd "$SCRIPT_DIR"

echo "[1] Activating Python environment..."
if [ ! -d "venv" ]; then
    echo "  ERROR: venv/ not found — run: python -m venv venv && pip install -r requirements.txt"
    exit 1
fi
source venv/bin/activate

echo "[2] Starting FastAPI server in background..."

nohup uvicorn main:app --host "${API_HOST:-127.0.0.1}" --port 8010 > aureon.log 2>&1 &
SERVER_PID=$!

# ── Cleanup trap: kill server on script exit ──────────────────────────────────
cleanup() {
    echo "  Stopping server (PID $SERVER_PID)…"
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
}
trap cleanup EXIT

echo "[3] Server PID: $SERVER_PID"

sleep 3

# ── Verify server is actually up ──────────────────────────────────────────────
if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "  ERROR: Server failed to start. Check aureon.log"
    tail -5 aureon.log
    exit 1
fi

echo "[4] Starting cognitive agent..."

if ! curl -sf -X POST "http://localhost:8010/aureon/start?agent_id=AUREON"; then
    echo "  WARNING: Could not start agent loop (non-fatal — start manually)"
fi

echo ""
echo "AUREON SYSTEM RUNNING"
echo "Logs: tail -f $SCRIPT_DIR/aureon.log"
echo "Stop system: kill $SERVER_PID"
