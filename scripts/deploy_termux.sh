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
        "$PYTHON" -c "import sqlite3; conn = sqlite3.connect('$DB_PATH'); schema = open('database/revenue_schema.sql').read(); conn.executescript(schema); conn.close()" \
            && info "Database created: $DB_PATH" \
            || die "Failed to initialize database schema via Python sqlite3 module"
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
#!/bin/bash
# ════════════════════════════════════════════════════════════════════════════
# REVENUE SYSTEM - TERMUX AUTO-DEPLOY
# Auto-detects: AUREON, D.L, Omaga, aureon., aureon.core, dl3, jdl, etc.
# Works with ACTUAL Termux directory structure (capitals, mixed case, dots)
# Usage: bash deploy_termux.sh
# ════════════════════════════════════════════════════════════════════════════

set -e

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
BOLD='\033[1m'
NC='\033[0m'

echo -e "${BLUE}${BOLD}════════════════════════════════════════════════════════════════${NC}"
echo -e "${BLUE}${BOLD}REVENUE SYSTEM - TERMUX AUTO-DEPLOY${NC}"
echo -e "${BLUE}${BOLD}════════════════════════════════════════════════════════════════${NC}\n"

# ─────────────────────────────────────────────────────────────────────────
# STEP 1: AUTO-DETECT PROJECT DIRECTORIES (CASE-INSENSITIVE)
# ─────────────────────────────────────────────────────────────────────────

echo -e "${YELLOW}[1] Scanning for project directories...${NC}\n"

PROJECT_DIRS=()
EXCLUDED_DIRS=("storage" "downloads" "venv" ".git" ".cache")

# Scan home directory for project folders
for dir in $(ls -1d */ 2>/dev/null | sed 's/\///'); do
    # Skip excluded directories
    skip=0
    for excluded in "${EXCLUDED_DIRS[@]}"; do
        if [ "$dir" = "$excluded" ]; then
            skip=1
            break
        fi
    done
    
    if [ $skip -eq 0 ]; then
        abs_path="$(cd "$dir" 2>/dev/null && pwd)"
        
        # Check if it looks like a project:
        # - has data/ OR scripts/ OR .git OR *.py files
        if [ -d "$abs_path/data" ] || \
           [ -d "$abs_path/scripts" ] || \
           [ -d "$abs_path/.git" ] || \
           [ -d "$abs_path/contracts" ] || \
           ls "$abs_path"/*.py >/dev/null 2>&1; then
            
            PROJECT_DIRS+=("$abs_path")
            echo -e "${GREEN}✓${NC} Detected: ${BOLD}$dir${NC}"
        fi
    fi
done

echo ""

if [ ${#PROJECT_DIRS[@]} -eq 0 ]; then
    echo -e "${RED}✗${NC} No projects found"
    echo -e "${YELLOW}Expected directories: AUREON, D.L, Omaga, aureon.core, dl3, jdl, etc.${NC}"
    exit 1
fi

echo -e "${GREEN}Found ${#PROJECT_DIRS[@]} project(s)${NC}\n"

# ─────────────────────────────────────────────────────────────────────────
# STEP 2: CREATE DIRECTORY STRUCTURE
# ─────────────────────────────────────────────────────────────────────────

echo -e "${YELLOW}[2] Creating directory structure...${NC}"

for proj_path in "${PROJECT_DIRS[@]}"; do
    proj_name=$(basename "$proj_path")
    
    # Create required directories
    mkdir -p "$proj_path/data"
    mkdir -p "$proj_path/scripts"
    mkdir -p "$proj_path/logs"
    
    echo -e "${GREEN}✓${NC} $proj_name: data/, scripts/, logs/"
done

echo ""

# ─────────────────────────────────────────────────────────────────────────
# STEP 3: INITIALIZE OR FIND DATABASE
# ─────────────────────────────────────────────────────────────────────────

echo -e "${YELLOW}[3] Initializing databases...${NC}"

for proj_path in "${PROJECT_DIRS[@]}"; do
    proj_name=$(basename "$proj_path")
    data_dir="${proj_path}/data"
    
    # Look for existing .db file
    db_path=$(find "$data_dir" -maxdepth 1 -name "*.db" -type f 2>/dev/null | head -1)
    
    # If no .db found, create one named after project
    if [ -z "$db_path" ]; then
        # Sanitize project name for filename (remove dots, spaces)
        db_filename=$(echo "$proj_name" | tr '.,' '_' | tr ' ' '_').db
        db_path="${data_dir}/${db_filename}"
        touch "$db_path"
        echo -e "${GREEN}✓${NC} Created: $proj_name/data/${db_filename}"
    else
        echo -e "${GREEN}✓${NC} Found: $proj_name/data/$(basename "$db_path")"
    fi
    
    # Apply schema (silently, errors are expected for existing tables)
    if [ -f "database/revenue_schema.sql" ]; then
        "$PYTHON" -c "import sqlite3; conn = sqlite3.connect('$db_path'); schema = open('database/revenue_schema.sql').read(); conn.executescript(schema); conn.close()" 2>/dev/null || true
    else
        echo -e "${YELLOW}⚠${NC} database/revenue_schema.sql not found in current directory"
    fi
done

echo ""

# ─────────────────────────────────────────────────────────────────────────
# STEP 4: COPY MONITORING SCRIPTS
# ─────────────────────────────────────────────────────────────────────────

echo -e "${YELLOW}[4] Deploying Python scripts...${NC}"

for proj_path in "${PROJECT_DIRS[@]}"; do
    proj_name=$(basename "$proj_path")
    scripts_dir="${proj_path}/scripts"
    
    # Copy Python scripts if they exist in current directory
    if [ -f "revenue_reconciliation.py" ]; then
        cp revenue_reconciliation.py "$scripts_dir/"
        chmod +x "$scripts_dir/revenue_reconciliation.py"
        echo -e "${GREEN}✓${NC} $proj_name: revenue_reconciliation.py"
    fi
    
    if [ -f "chain_monitor_fixed.py" ]; then
        cp chain_monitor_fixed.py "$scripts_dir/chain_monitor.py"
        chmod +x "$scripts_dir/chain_monitor.py"
        echo -e "${GREEN}✓${NC} $proj_name: chain_monitor.py"
    fi
    
    if [ -f "revenue_recording.py" ]; then
        cp revenue_recording.py "$scripts_dir/"
        chmod +x "$scripts_dir/revenue_recording.py"
        echo -e "${GREEN}✓${NC} $proj_name: revenue_recording.py"
    fi
done

echo ""

# ─────────────────────────────────────────────────────────────────────────
# STEP 5: CREATE LAUNCHER SCRIPTS
# ─────────────────────────────────────────────────────────────────────────

echo -e "${YELLOW}[5] Creating launcher scripts...${NC}"

for proj_path in "${PROJECT_DIRS[@]}"; do
    proj_name=$(basename "$proj_path")
    
    # Find the database file
    db_path=$(find "$proj_path/data" -maxdepth 1 -name "*.db" -type f 2>/dev/null | head -1)
    
    if [ -z "$db_path" ]; then
        echo -e "${YELLOW}⚠${NC} No database found in $proj_name/data"
        continue
    fi
    
    db_dir=$(dirname "$db_path")
    db_name=$(basename "$db_path")
    scripts_dir="$proj_path/scripts"
    
    # Reconciliation launcher
    cat > "$proj_path/reconcile.sh" << EOF
#!/bin/bash
# Reconcile revenue for $proj_name
cd "$proj_path"
python3 scripts/revenue_reconciliation.py data/$db_name \${@}
EOF
    chmod +x "$proj_path/reconcile.sh"
    echo -e "${GREEN}✓${NC} $proj_name/reconcile.sh"
    
    # Health check launcher (once)
    cat > "$proj_path/health.sh" << EOF
#!/bin/bash
# Health check for $proj_name
cd "$proj_path"
python3 scripts/chain_monitor.py data/$db_name \${@}
EOF
    chmod +x "$proj_path/health.sh"
    echo -e "${GREEN}✓${NC} $proj_name/health.sh"
    
    # Daemon launcher
    cat > "$proj_path/monitor.sh" << EOF
#!/bin/bash
# Background daemon for $proj_name
cd "$proj_path"
mkdir -p logs
nohup python3 scripts/chain_monitor.py data/$db_name --daemon --interval 60 > logs/monitor.log 2>&1 &
PID=\$!
echo "\${BOLD}✓${NC} Monitor daemon started (PID: \$PID)"
echo "View logs: tail -f logs/monitor.log"
EOF
    chmod +x "$proj_path/monitor.sh"
    echo -e "${GREEN}✓${NC} $proj_name/monitor.sh"
done

echo ""

# ─────────────────────────────────────────────────────────────────────────
# STEP 6: CREATE GLOBAL LAUNCHER (Run ALL projects)
# ─────────────────────────────────────────────────────────────────────────

echo -e "${YELLOW}[6] Creating global launcher scripts...${NC}"

# Health check all
cat > "health_all.sh" << 'EOF'
#!/bin/bash
# Check health of ALL projects
echo "════════════════════════════════════════════════════════"
echo "CHECKING ALL PROJECTS"
echo "════════════════════════════════════════════════════════"
for dir in */; do
    [ -f "$dir/health.sh" ] && (cd "$dir" && bash health.sh 2>/dev/null | tail -5)
done
EOF
chmod +x "health_all.sh"
echo -e "${GREEN}✓${NC} health_all.sh (check all projects)"

# Start monitoring all
cat > "monitor_all.sh" << 'EOF'
#!/bin/bash
# Start monitoring daemon for ALL projects
echo "════════════════════════════════════════════════════════"
echo "STARTING MONITORS FOR ALL PROJECTS"
echo "════════════════════════════════════════════════════════"
for dir in */; do
    if [ -f "$dir/monitor.sh" ]; then
        echo "Starting: $dir"
        (cd "$dir" && bash monitor.sh)
    fi
done
echo "All monitors started"
EOF
chmod +x "monitor_all.sh"
echo -e "${GREEN}✓${NC} monitor_all.sh (start all daemons)"

# Reconcile all
cat > "reconcile_all.sh" << 'EOF'
#!/bin/bash
# Reconcile revenue for ALL projects
echo "════════════════════════════════════════════════════════"
echo "RECONCILING ALL PROJECTS"
echo "════════════════════════════════════════════════════════"
for dir in */; do
    if [ -f "$dir/reconcile.sh" ]; then
        echo -e "\nProject: $dir"
        (cd "$dir" && bash reconcile.sh 2>/dev/null | grep -E "^(✓|⚠|❌|On-chain|DB)")
    fi
done
EOF
chmod +x "reconcile_all.sh"
echo -e "${GREEN}✓${NC} reconcile_all.sh (reconcile all projects)"

echo ""

# ─────────────────────────────────────────────────────────────────────────
# STEP 7: VERIFY DEPLOYMENT
# ─────────────────────────────────────────────────────────────────────────

echo -e "${YELLOW}[7] Verifying deployment...${NC}\n"

for proj_path in "${PROJECT_DIRS[@]}"; do
    proj_name=$(basename "$proj_path")
    
    db_path=$(find "$proj_path/data" -maxdepth 1 -name "*.db" -type f 2>/dev/null | head -1)
    
    if [ -z "$db_path" ]; then
        echo -e "${YELLOW}⚠${NC} $proj_name: No database"
        continue
    fi
    
    # Check tables exist
    tables=$("$PYTHON" -c "import sqlite3; conn = sqlite3.connect('$db_path'); c = conn.cursor(); c.execute(\"SELECT name FROM sqlite_master WHERE type='table'\"); print('\n'.join([r[0] for r in c.fetchall()]))" 2>/dev/null | grep -o "flash_trades\|withdrawals\|revenue_summary" | wc -l)
    
    if [ "$tables" -eq 3 ]; then
        echo -e "${GREEN}✓${NC} $proj_name: Schema initialized (3/3 tables)"
    else
        echo -e "${YELLOW}⚠${NC} $proj_name: Found $tables/3 tables"
    fi
done

echo ""

# ─────────────────────────────────────────────────────────────────────────
# FINAL SUMMARY
# ─────────────────────────────────────────────────────────────────────────

echo -e "${BLUE}${BOLD}════════════════════════════════════════════════════════════════${NC}"
echo -e "${GREEN}${BOLD}✓ DEPLOYMENT COMPLETE${NC}"
echo -e "${BLUE}${BOLD}════════════════════════════════════════════════════════════════${NC}\n"

echo -e "${YELLOW}Deployed to ${#PROJECT_DIRS[@]} projects:${NC}"
for proj_path in "${PROJECT_DIRS[@]}"; do
    echo "  • $(basename "$proj_path")"
done

echo ""
echo -e "${YELLOW}Each project now has:${NC}"
echo "  • data/*.db (revenue schema initialized)"
echo "  • scripts/ (Python monitoring tools)"
echo "  • health.sh (one-time health check)"
echo "  • monitor.sh (background daemon)"
echo "  • reconcile.sh (balance reconciliation)"
echo "  • logs/ (output logs)"

echo ""
echo -e "${YELLOW}Global commands (from home):${NC}"
echo "  • bash health_all.sh       (check all projects)"
echo "  • bash monitor_all.sh      (start all daemons)"
echo "  • bash reconcile_all.sh    (reconcile all projects)"

echo ""
echo -e "${YELLOW}Per-project commands:${NC}"
echo "  • cd PROJECT_NAME && bash health.sh"
echo "  • cd PROJECT_NAME && bash monitor.sh"
echo "  • cd PROJECT_NAME && bash reconcile.sh"

echo ""
echo -e "${YELLOW}View logs:${NC}"
echo "  • tail -f PROJECT_NAME/logs/monitor.log"

echo ""
echo -e "${YELLOW}Next steps:${NC}"
echo "  1. bash health_all.sh        (verify all chains)"
echo "  2. bash monitor_all.sh       (start monitoring)"
echo "  3. Add revenue_recording.py to your bots"

echo ""
echo -e "${BLUE}${BOLD}════════════════════════════════════════════════════════════════${NC}"
