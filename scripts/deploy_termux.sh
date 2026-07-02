#!/data/data/com.termux/files/usr/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# deploy_termux.sh — AUREON Revenue System Deployment
# Universal script for all flipflowglobal DeFi projects on Android/Termux.
#
# Usage:
#   bash scripts/deploy_termux.sh                   # auto-detect project dir
#   bash scripts/deploy_termux.sh /path/to/project  # explicit project dir
#   bash scripts/deploy_termux.sh --check           # verify setup only
#   bash scripts/deploy_termux.sh --reset-db        # wipe + recreate database
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; CYAN='\033[0;36m'
BOLD='\033[1m'; NC='\033[0m'
info()  { echo -e "${GREEN}[DEPLOY]${NC} $*"; }
warn()  { echo -e "${YELLOW}[ WARN ]${NC} $*"; }
die()   { echo -e "${RED}[ERROR]${NC} $*"; exit 1; }
step()  { echo -e "\n${CYAN}${BOLD}── $* ──${NC}"; }

# ── Args ─────────────────────────────────────────────────────────────────────
CHECK_ONLY=0; RESET_DB=0; PROJECT_DIR=""
for arg in "$@"; do
    case "$arg" in
        --check)    CHECK_ONLY=1 ;;
        --reset-db) RESET_DB=1 ;;
        -*)         warn "Unknown flag: $arg" ;;
        *)          PROJECT_DIR="$arg" ;;
    esac
done

# ── Auto-detect project root ──────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -z "$PROJECT_DIR" ]]; then
    # Walk up from scripts/ to find project root (has requirements.txt or .env)
    CANDIDATE="${SCRIPT_DIR%/scripts}"
    for marker in requirements.txt pyproject.toml .env .git; do
        [[ -e "$CANDIDATE/$marker" ]] && { PROJECT_DIR="$CANDIDATE"; break; }
    done
    [[ -z "$PROJECT_DIR" ]] && PROJECT_DIR="$SCRIPT_DIR/.."
fi
PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"
info "Project root: $PROJECT_DIR"
cd "$PROJECT_DIR"

# ── Detect project name ───────────────────────────────────────────────────────
PROJECT_NAME="$(basename "$PROJECT_DIR" | tr '[:lower:]' '[:upper:]')"
info "Project: $PROJECT_NAME"

# ── Python detection ──────────────────────────────────────────────────────────
PYTHON=""
for p in "$PROJECT_DIR/venv/bin/python3" "$PROJECT_DIR/venv/bin/python" \
         "$(command -v python3 2>/dev/null)" "$(command -v python 2>/dev/null)"; do
    [[ -n "$p" && -x "$p" ]] && { PYTHON="$p"; break; }
done
[[ -z "$PYTHON" ]] && die "Python not found. Run: bash termux-setup.sh"
PY_VER=$("$PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
info "Python $PY_VER — $PYTHON"

if [[ $CHECK_ONLY -eq 1 ]]; then
    step "Verification check"
    PASS=1
    _check() {
        local label="$1"; local path="$2"
        if [[ -e "$path" ]]; then
            info "  ✓ $label"
        else
            warn "  ✗ $label (missing: $path)"
            PASS=0
        fi
    }
    _check "revenue_system/__init__.py"        "revenue_system/__init__.py"
    _check "revenue_system/revenue_recording.py" "revenue_system/revenue_recording.py"
    _check "revenue_system/chain_monitor_fixed.py" "revenue_system/chain_monitor_fixed.py"
    _check "revenue_system/revenue_reconciliation.py" "revenue_system/revenue_reconciliation.py"
    _check "database/revenue_schema.sql"       "database/revenue_schema.sql"
    _check "data/ directory"                   "data"
    _check "revenue.db"                        "data/revenue.db"
    _check "docs/README_REVENUE_SYSTEM.md"     "docs/README_REVENUE_SYSTEM.md"

    "$PYTHON" -c "
import sys
for mod in ['sqlite3', 'httpx', 'web3']:
    try: __import__(mod); print(f'  ✓ {mod}')
    except ImportError: print(f'  ✗ {mod} (pip install {mod})', file=sys.stderr)
"
    [[ $PASS -eq 1 ]] && info "All checks passed." || warn "Some checks failed — run without --check to fix."
    exit 0
fi

# ── 1. Directory structure ────────────────────────────────────────────────────
step "Creating directory structure"
mkdir -p revenue_system database data docs logs reports scripts
info "Directories: revenue_system/ database/ data/ docs/ logs/ reports/"

# ── 2. revenue_system/__init__.py ─────────────────────────────────────────────
step "revenue_system package"
if [[ ! -f revenue_system/__init__.py ]]; then
    cat > revenue_system/__init__.py << 'PYEOF'
"""
revenue_system — AUREON Revenue Tracking & RPC Monitoring
"""
from .revenue_recording import (
    record_flash_arbitrage,
    record_withdrawal,
    record_chain_health,
    get_daily_summary,
    get_total_net_profit,
    find_database,
)
from .chain_monitor_fixed import ChainMonitor
from .revenue_reconciliation import reconcile

__all__ = [
    "record_flash_arbitrage",
    "record_withdrawal",
    "record_chain_health",
    "get_daily_summary",
    "get_total_net_profit",
    "find_database",
    "ChainMonitor",
    "reconcile",
]
PYEOF
    info "Created revenue_system/__init__.py"
else
    info "revenue_system/__init__.py already exists"
fi

# ── 3. SQLite database ────────────────────────────────────────────────────────
step "Database initialisation"
DB_PATH="data/revenue.db"

if [[ $RESET_DB -eq 1 && -f "$DB_PATH" ]]; then
    warn "Resetting database: $DB_PATH"
    mv "$DB_PATH" "${DB_PATH}.bak.$(date +%s)"
    info "Backup saved."
fi

if [[ ! -f "$DB_PATH" ]]; then
    if [[ -f database/revenue_schema.sql ]]; then
        sqlite3 "$DB_PATH" < database/revenue_schema.sql \
            && info "Database created: $DB_PATH" \
            || die "sqlite3 failed — run: pkg install sqlite"
    else
        warn "database/revenue_schema.sql not found — creating minimal schema via Python"
        "$PYTHON" -c "
from revenue_system.revenue_recording import find_database
db = find_database('.')
print(f'Database ready: {db}')
"
    fi
else
    info "Database already exists: $DB_PATH"
fi

# ── 4. Python dependencies ────────────────────────────────────────────────────
step "Python dependencies"
MISSING=()
for pkg in httpx web3 dotenv aiosqlite; do
    mod="$pkg"
    [[ "$pkg" == "dotenv" ]] && mod="dotenv"
    "$PYTHON" -c "import $mod" 2>/dev/null || MISSING+=("$pkg")
done

if [[ ${#MISSING[@]} -gt 0 ]]; then
    warn "Missing packages: ${MISSING[*]}"
    PIP=$("$PYTHON" -m pip --version &>/dev/null && echo "$PYTHON -m pip" || echo "pip3")
    for pkg in "${MISSING[@]}"; do
        case "$pkg" in
            dotenv) dep="python-dotenv" ;;
            web3)   dep="web3>=6.0.0" ;;
            httpx)  dep="httpx>=0.24.0" ;;
            *)      dep="$pkg" ;;
        esac
        info "Installing $dep …"
        $PIP install "$dep" --quiet 2>/dev/null \
            || warn "Could not install $dep (skipping)"
    done
else
    info "All required packages present"
fi

# ── 5. Quick-launch scripts ───────────────────────────────────────────────────
step "Quick-launch scripts"

cat > scripts/run_monitor.sh << 'EOF'
#!/data/data/com.termux/files/usr/bin/bash
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$([ -f venv/bin/python ] && echo venv/bin/python || command -v python3)"
echo "[monitor] Starting RPC health monitor…"
"$PYTHON" revenue_system/chain_monitor_fixed.py --daemon
EOF
chmod +x scripts/run_monitor.sh
info "  + scripts/run_monitor.sh"

cat > scripts/run_reconciliation.sh << 'EOF'
#!/data/data/com.termux/files/usr/bin/bash
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$([ -f venv/bin/python ] && echo venv/bin/python || command -v python3)"
source .env 2>/dev/null || true
echo "[reconcile] Running on-chain reconciliation…"
"$PYTHON" revenue_system/revenue_reconciliation.py --wallet "${WALLET_ADDRESS:-}" "$@"
EOF
chmod +x scripts/run_reconciliation.sh
info "  + scripts/run_reconciliation.sh"

cat > scripts/revenue_stats.sh << 'EOF'
#!/data/data/com.termux/files/usr/bin/bash
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB="data/revenue.db"
[[ -f "$DB" ]] || { echo "No database at $DB"; exit 1; }
echo "=== Revenue Summary (all time) ==="
sqlite3 "$DB" "SELECT chain, project, SUM(trade_count), ROUND(SUM(total_net),4) FROM revenue_summary GROUP BY chain, project;"
echo ""
echo "=== Today's Trades ==="
sqlite3 "$DB" "SELECT chain, COUNT(*), ROUND(SUM(gross_profit-fee_paid-gas_cost),4) net FROM flash_trades WHERE date(created_at)=date('now') AND status='success' GROUP BY chain;"
echo ""
echo "=== Latest Chain Health ==="
sqlite3 "$DB" "SELECT chain, status, latency_ms, block_number, checked_at FROM chain_health ORDER BY checked_at DESC LIMIT 12;"
EOF
chmod +x scripts/revenue_stats.sh
info "  + scripts/revenue_stats.sh"

# ── 6. .gitignore additions ───────────────────────────────────────────────────
step ".gitignore"
if [[ -f .gitignore ]]; then
    ADDITIONS=("data/" "*.db" "*.db.bak.*" "logs/" "*.log" "reports/")
    for entry in "${ADDITIONS[@]}"; do
        grep -qxF "$entry" .gitignore || echo "$entry" >> .gitignore
    done
    info "Updated .gitignore"
else
    printf 'data/\n*.db\n*.db.bak.*\nlogs/\n*.log\nreports/\n' > .gitignore
    info "Created .gitignore"
fi

# ── 7. Smoke test ─────────────────────────────────────────────────────────────
step "Smoke test"
"$PYTHON" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
try:
    from revenue_system.revenue_recording import find_database, record_flash_arbitrage
    db = find_database('.')
    rid = record_flash_arbitrage('.', {
        'project': 'TEST', 'chain': 'arbitrum', 'asset_borrowed': 'USDC',
        'amount_borrowed': 100.0, 'fee_paid': 0.05, 'gross_profit': 0.50,
        'gas_cost': 0.10, 'status': 'success', 'tx_hash': None,
    })
    print(f"  ✓ revenue_recording OK (row_id={rid})")
except Exception as e:
    print(f"  ✗ revenue_recording: {e}", file=sys.stderr)

try:
    from revenue_system.chain_monitor_fixed import ChainMonitor
    m = ChainMonitor(base_dir='.')
    print("  ✓ chain_monitor_fixed OK")
except Exception as e:
    print(f"  ✗ chain_monitor_fixed: {e}", file=sys.stderr)

try:
    from revenue_system.revenue_reconciliation import reconcile
    print("  ✓ revenue_reconciliation OK")
except Exception as e:
    print(f"  ✗ revenue_reconciliation: {e}", file=sys.stderr)
PY

# ── Done ─────────────────────────────────────────────────────────────────────
echo
echo -e "${CYAN}${BOLD}  ╔═══════════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}${BOLD}  ║  Revenue System deployed for: ${PROJECT_NAME}   ${NC}"
echo -e "${CYAN}${BOLD}  ╚═══════════════════════════════════════════════════╝${NC}"
echo
info "Quick commands:"
echo "  bash scripts/revenue_stats.sh          # show revenue + health summary"
echo "  bash scripts/run_monitor.sh            # start RPC health daemon"
echo "  bash scripts/run_reconciliation.sh     # on-chain balance check"
echo "  sqlite3 data/revenue.db                # inspect raw database"
echo
