#!/usr/bin/env bash
# ==============================================================================
# launch.sh — D.L Platform Unified Cross-Platform Launcher
# ==============================================================================
# Supports: Linux (Ubuntu, Debian, Fedora, Arch) & Android (Termux)
# Features:
#   1. System environment setup & package updates
#   2. Automatic virtualenv management
#   3. Python dependencies check & install
#   4. Cython engine build/cleanup
#   5. Directory checks & permission security
#   6. Integrity verification (smoke test)
#   7. Interactive console control center / CLI commands
# ==============================================================================

set -euo pipefail

# ── Aesthetics & Color System ──────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
MAGENTA='\033[0;35m'
CYAN='\033[0;36m'
BOLD='\033[1m'
DIM='\033[2m'
NC='\033[0m' # No Color

log_info()    { echo -e "${GREEN}[AUREON]${NC} $*"; }
log_warn()    { echo -e "${YELLOW}[ WARN ]${NC} $*"; }
log_error()   { echo -e "${RED}[ERROR]${NC} $*"; }
log_section() { echo -e "\n${CYAN}${BOLD}── $* ──${NC}"; }

# Get absolute path of this script directory
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

# Ensure directories exist
mkdir -p vault logs build/solidity DL_SYSTEM/data DL_SYSTEM/logs nexus_arb/data reports

# Load existing environment variables
if [ -f .env ]; then
    set -a; source .env 2>/dev/null || true; set +a
else
    log_warn ".env not found! Overwriting with template first."
    # Copy from env example if it exists
    if [ -f .env.example ]; then
        cp .env.example .env
    fi
fi

# ── Platform Detection ────────────────────────────────────────────────────────
IS_TERMUX=0
IS_DEBIAN_UBUNTU=0

if command -v pkg &>/dev/null && ([[ -d "/data/data/com.termux" ]] || [[ -n "${TERMUX_VERSION:-}" ]]); then
    IS_TERMUX=1
elif [[ -f "/etc/debian_version" ]]; then
    IS_DEBIAN_UBUNTU=1
fi

# ── Setup System Dependencies ─────────────────────────────────────────────────
install_system_deps() {
    log_section "Checking & Installing System Dependencies"
    if [[ $IS_TERMUX -eq 1 ]]; then
        log_info "Android/Termux detected. Verifying packages..."
        pkg update -y 2>/dev/null || log_warn "pkg update had warnings — continuing"
        pkg install -y python clang make libffi openssl rust git curl zlib sqlite pkg-config openssh tmux --skip-already-installed 2>/dev/null || \
        pkg install -y python clang make libffi openssl rust git curl zlib sqlite pkg-config openssh tmux
    elif [[ $IS_DEBIAN_UBUNTU -eq 1 ]]; then
        log_info "Debian/Ubuntu Linux detected. Checking tools..."
        # Check if venv, pip or dev libraries are missing
        if ! command -v python3 &>/dev/null || ! python3 -c "import venv" &>/dev/null || ! command -v pip3 &>/dev/null || ! command -v make &>/dev/null; then
            log_info "Installing missing dependencies (requires sudo/root permissions)..."
            if [ "${EUID:-$(id -u)}" -ne 0 ]; then
                (sudo apt-get update && sudo apt-get install -y python3 python3-pip python3-venv build-essential libffi-dev libssl-dev pkg-config sqlite3 git curl) || log_warn "apt-get install failed. Continuing on best-effort basis..."
            else
                (apt-get update && apt-get install -y python3 python3-pip python3-venv build-essential libffi-dev libssl-dev pkg-config sqlite3 git curl) || log_warn "apt-get install failed. Continuing on best-effort basis..."
            fi
        else
            log_info "All base system dependencies are present."
        fi
    else
        log_info "Generic Linux environment. Please ensure python3, venv, and build tools are installed."
    fi
}

# ── Python Venv Management ────────────────────────────────────────────────────
setup_venv() {
    log_section "Python Virtual Environment Setup"
    VENV_PATH="${VENV_PATH:-venv}"
    
    if [ ! -d "$VENV_PATH" ]; then
        log_info "Creating virtual environment at '$VENV_PATH'..."
        if [[ $IS_TERMUX -eq 1 ]]; then
            # Reuses termux packages if available
            python3 -m venv --system-site-packages "$VENV_PATH" || python3 -m venv "$VENV_PATH"
        else
            python3 -m venv "$VENV_PATH"
        fi
    fi
    
    # Activate virtual environment
    # shellcheck disable=SC1091
    source "${VENV_PATH}/bin/activate"
    log_info "Activated virtual environment: $(which python)"
    
    # Upgrade pip and base package utils
    python -m pip install --upgrade pip setuptools wheel --quiet 2>/dev/null || \
    python -m pip install setuptools wheel --quiet 2>/dev/null || true
}

# ── Install python requirements ──────────────────────────────────────────────
install_python_deps() {
    log_section "Installing Python Dependencies"
    
    REQ_FILE="requirements.txt"
    if [[ $IS_TERMUX -eq 1 && -f "requirements-termux.txt" ]]; then
        REQ_FILE="requirements-termux.txt"
    fi
    
    log_info "Installing packages from $REQ_FILE..."
    pip install -r "$REQ_FILE"
    
    # Install additional helper packages for Termux CLI
    if [[ $IS_TERMUX -eq 1 ]]; then
        pip install "rich>=13.0.0" "aiohttp>=3.9.0" "aiofiles>=23.0.0" --quiet
    fi
    
    log_info "Python packages installation complete."
}

# ── Build/Clean System ────────────────────────────────────────────────────────
build_and_clean() {
    log_section "System Build & Cache Optimization"
    # Runs the cython helper which wipes stale .so extension cache to prevent python imports shadowing
    if [ -f setup_cython.py ]; then
        python setup_cython.py
    fi
}

# ── File Security ─────────────────────────────────────────────────────────────
secure_files() {
    log_section "Securing Sensitive Files & Wallets"
    chmod 700 vault logs build/solidity DL_SYSTEM/data DL_SYSTEM/logs nexus_arb/data reports 2>/dev/null || true
    [ -f .env ] && chmod 600 .env 2>/dev/null || true
    [ -f vault/wallet.json ] && chmod 600 vault/wallet.json 2>/dev/null || true
    log_info "Permissions secured."
}

# ── Run Verifications ─────────────────────────────────────────────────────────
run_integrity_check() {
    log_section "Running System Verification & Imports Check"
    if [ -f scripts/smoke_test.py ]; then
        if python scripts/smoke_test.py; then
            log_info "Verification Passed! Subsystems import cleanly."
        else
            log_warn "Smoke test detected issues. Check error trace above."
        fi
    else
        log_warn "Verification script scripts/smoke_test.py not found."
    fi
}

# ── Dispatch Actions ──────────────────────────────────────────────────────────
run_action() {
    local cmd="$1"
    # Ensure environment is loaded inside action dispatcher
    if [ -f .env ]; then
        set -a; source .env 2>/dev/null || true; set +a
    fi
    
    case "$cmd" in
        1|trade)
            log_info "Starting paper trading (DRY_RUN=${DRY_RUN:-true}) ..."
            python trade.py
            ;;
        2|flash)
            log_info "Starting flash loan terminal (Interactive Console) ..."
            python flashloan_terminal.py
            ;;
        3|scan|auto)
            log_info "Starting continuous flash loan arbitrage scanner ..."
            python flashloan_terminal.py --auto
            ;;
        4|api)
            log_info "Starting FastAPI Web Server on ${API_HOST:-127.0.0.1}:${API_PORT:-8000} ..."
            log_info "Interact: http://localhost:${API_PORT:-8000}/docs"
            uvicorn main:app --host "${API_HOST:-127.0.0.1}" --port "${API_PORT:-8000}"
            ;;
        5|kernel)
            log_info "Starting WatchdogKernel (autonomous 174-agent system) ..."
            python -m kernel.watchdog_kernel
            ;;
        6|deploy)
            log_info "Compiling and deploying Solidity smart contracts ..."
            python compiler.py
            ;;
        7|compile)
            log_info "Compiling Solidity contracts only (no broadcast) ..."
            python compiler.py --compile-only
            ;;
        8|test)
            if [ -d tests ]; then
                log_info "Running full unit test suite via pytest ..."
                python -m pytest --tb=short -q
            else
                log_info "No tests directory. Running verification smoke tests..."
                python scripts/smoke_test.py
            fi
            ;;
        9|status)
            log_section "System Configurations Status"
            python flashloan_terminal.py --status 2>/dev/null || \
            python -c "
import os
checks = {
    'RPC_URL':                 os.getenv('RPC_URL',''),
    'PRIVATE_KEY':             os.getenv('PRIVATE_KEY',''),
    'WALLET_ADDRESS':          os.getenv('WALLET_ADDRESS',''),
    'FLASH_RECEIVER_ADDRESS':  os.getenv('FLASH_RECEIVER_ADDRESS',''),
    'DRY_RUN':                 os.getenv('DRY_RUN','true'),
    'CHAIN_ID':                os.getenv('CHAIN_ID','1'),
}
for k,v in checks.items():
    status = '✓' if v else '✗'
    disp = v[:30] + '...' if len(v) > 30 else (v or '(not set)')
    print(f'  {status} {k:<25}: {disp}')
"
            ;;
        10|balance)
            log_info "Checking wallet balance..."
            python check_balance.py
            ;;
        11|nexus)
            log_info "Starting flash loan arbitrage (trade.py --flash, DRY_RUN=${DRY_RUN:-true}) ..."
            python trade.py --flash
            ;;
        12|dlsystem)
            log_info "Starting DL_SYSTEM multi-agent orchestrator..."
            python DL_SYSTEM/main.py
            ;;
        13|liquidation)
            log_info "Starting Aave V3 liquidation scanner (DRY_RUN=${DRY_RUN:-true}) ..."
            python -c "
import asyncio, os, sys
from web3 import Web3
from nexus_arb.revenue.liquidation_scanner import LiquidationScanner
rpc = os.getenv('RPC_URL') or sys.exit('RPC_URL not set in .env')
w3  = Web3(Web3.HTTPProvider(rpc))
from scripts.chain_helpers import require_live_eth_usd; eth_price = require_live_eth_usd(w3)
executor   = os.getenv('LIQUIDATION_EXECUTOR_ADDRESS', '')
dry_run    = os.getenv('DRY_RUN', 'true').lower() != 'false'
min_profit = float(os.getenv('LIQUIDATION_MIN_PROFIT_USD', '5.0'))
candidates = [a.strip() for a in os.getenv('LIQUIDATION_CANDIDATE_ACCOUNTS', '').split(',') if a.strip()]

if not candidates:
    print('[liquidation] WARNING: LIQUIDATION_CANDIDATE_ACCOUNTS is empty — nothing to scan.')
    
tx_manager = None
if not dry_run:
    from engine.mainnet.alchemy_client import AlchemyClient
    from engine.mainnet.transaction_manager import TransactionManager
    private_key = os.getenv('PRIVATE_KEY') or sys.exit('PRIVATE_KEY required for live liquidation')
    if not executor:
        sys.exit('LIQUIDATION_EXECUTOR_ADDRESS required')
    client = AlchemyClient(rpc)
    tx_manager = TransactionManager(client=client, private_key=private_key, chain_id=int(os.getenv('CHAIN_ID', '1')))

scanner = LiquidationScanner(w3, executor_addr=executor or None, eth_price_usd=eth_price)
print(f'[liquidation] Running... candidates={len(candidates)}')
asyncio.run(scanner.run_loop(candidate_accounts=candidates, tx_manager=tx_manager, scan_interval=int(os.getenv('LIQUIDATION_SCAN_INTERVAL', '12')), min_profit_usd=min_profit, dry_run=dry_run))
"
            ;;
        14|flash_arb)
            log_info "Starting Nexus multi-DEX flash arbitrage engine..."
            python -c "
import asyncio, os, sys
from web3 import Web3
from nexus_arb.revenue.flash_arb_engine import FlashArbEngine
from nexus_arb.flash_loan_executor import FlashLoanExecutor

rpc = os.getenv('RPC_URL') or sys.exit('RPC_URL not set in .env')
w3  = Web3(Web3.HTTPProvider(rpc))
dry_run    = os.getenv('DRY_RUN', 'true').lower() != 'false'
from scripts.chain_helpers import require_live_eth_usd; eth_price = require_live_eth_usd(w3)
loan_eth   = float(os.getenv('FLASH_LOAN_AMOUNT_ETH', '0.01'))
min_profit = float(os.getenv('ARB_MIN_PROFIT_USD', '2.0'))
scan_interval = int(os.getenv('ARB_SCAN_INTERVAL', '3'))

tx_manager = None
flash_executor = None
receiver = os.getenv('FLASH_RECEIVER_ADDRESS', '')
if not dry_run:
    from engine.mainnet.alchemy_client import AlchemyClient
    from engine.mainnet.transaction_manager import TransactionManager
    private_key = os.getenv('PRIVATE_KEY') or sys.exit('PRIVATE_KEY required for live')
    if not receiver:
        sys.exit('FLASH_RECEIVER_ADDRESS required')
    client = AlchemyClient(rpc)
    tx_manager = TransactionManager(client=client, private_key=private_key, chain_id=int(os.getenv('CHAIN_ID', '1')))
    flash_executor = FlashLoanExecutor(w3, receiver, tx_manager)
elif receiver:
    flash_executor = FlashLoanExecutor(w3, receiver, None)

engine = FlashArbEngine(w3, tx_manager, flash_executor, eth_price_usd=eth_price, loan_amount_eth=loan_eth, min_profit_usd=min_profit, scan_interval=scan_interval)
asyncio.run(engine.run(dry_run=dry_run))
"
            ;;
        q|quit|exit)
            log_info "Session ended. Goodbye."
            exit 0
            ;;
        *)
            log_error "Unknown option: $cmd"
            ;;
    esac
}

# ── Banner UI ─────────────────────────────────────────────────────────────────
show_menu_banner() {
    # Read environment info dynamically
    local dry="${DRY_RUN:-true}"
    local wallet_addr="${WALLET_ADDRESS:-not set}"
    local chain_id="${CHAIN_ID:-1}"
    local rpc_status="✗ unset"
    [ -n "${RPC_URL:-}" ] && rpc_status="✓ configured"
    
    echo -e "${RED}${BOLD}  ╔══════════════════════════════════════════════════════════╗${NC}"
    echo -e "${RED}${BOLD}  ║               AUREON CONTROL CENTER & RUNTIME            ║${NC}"
    echo -e "${RED}${BOLD}  ╚══════════════════════════════════════════════════════════╝${NC}"
    echo
    echo -e "  ${BOLD}Environment details:${NC}"
    echo -e "  Wallet  : ${BLUE}${wallet_addr}${NC}"
    echo -e "  Network : ${CYAN}Chain ${chain_id}${NC}"
    echo -e "  RPC Node: ${GREEN}${rpc_status}${NC}"
    echo -e "  Dry Run : ${MAGENTA}${dry}${NC}"
    echo
    echo -e "  ${BOLD}Select Subsystem to Run:${NC}"
    echo -e "  ${BOLD}┌─────────────────────────────────────────────────────┐${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}1${NC}  Paper trading (trade.py)                         ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}2${NC}  Flash loan terminal (interactive UI)              ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}3${NC}  Flash loan auto-scan (continuous)                 ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}4${NC}  FastAPI Web server (uvicorn :8000)                ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}5${NC}  WatchdogKernel (174-agent orchestrator)           ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}6${NC}  Deploy Solidity smart contract (compiler.py)      ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}7${NC}  Compile Solidity only (no deploy)                 ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}8${NC}  Run tests / Verification suite                    ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}9${NC}  Check System configurations                       ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} ${BOLD}10${NC}  Check Wallet balance (check_balance.py)            ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} ${BOLD}11${NC}  Nexus Arbitrage Engine (trade.py --flash)          ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} ${BOLD}12${NC}  DL_SYSTEM multi-agent system                      ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} ${BOLD}13${NC}  Liquidation scanner (Aave V3, zero capital)        ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} ${BOLD}14${NC}  Flash Arbitrage Engine (multi-DEX scan)            ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  ${BOLD}q${NC}  Quit Launcher                                     ${BOLD}│${NC}"
    echo -e "  ${BOLD}└─────────────────────────────────────────────────────┘${NC}"
    echo
}

# ── Main Run Sequence ─────────────────────────────────────────────────────────

# Parse parameters
DAEMON=0
SETUP_ONLY=0
CHECK_ONLY=0
PASSED_ARG=""

for arg in "$@"; do
    case "$arg" in
        --daemon)      DAEMON=1 ;;
        --setup-only)  SETUP_ONLY=1 ;;
        --check)       CHECK_ONLY=1 ;;
        --help|-h)
            echo "Usage: ./launch.sh [OPTION|COMMAND]"
            echo "Options:"
            echo "  --setup-only      Install system & python dependencies, build environment, and exit."
            echo "  --check           Run setup and verification checks, then exit."
            echo "  --daemon          Run the system kernel in daemon (background) mode."
            echo "Commands:"
            echo "  trade | flash | scan | api | kernel | deploy | compile | test | status | balance | nexus | dlsystem | liquidation | flash_arb"
            exit 0
            ;;
        *)
            PASSED_ARG="$arg"
            ;;
    esac
done

# Initialize Environment & Libraries
install_system_deps
setup_venv
install_python_deps
build_and_clean
secure_files

# Exit early if setup only requested
if [[ $SETUP_ONLY -eq 1 ]]; then
    log_info "Setup complete! Environment is ready."
    exit 0
fi

# Run verification checks
run_integrity_check

# Exit early if verification only requested
if [[ $CHECK_ONLY -eq 1 ]]; then
    log_info "System check complete."
    exit 0
fi

# Run in Daemon (Background) Mode if specified
if [[ $DAEMON -eq 1 ]]; then
    log_section "Launching WatchdogKernel Daemon Mode"
    LOG_DIR="${REPO_ROOT}/logs"
    KERNEL_LOG="${LOG_DIR}/kernel_daemon.log"
    PID_FILE="${REPO_ROOT}/kernel_daemon.pid"
    
    # Terminate existing daemon if running
    if [ -f "$PID_FILE" ]; then
        OLD_PID=$(cat "$PID_FILE")
        if kill -0 "$OLD_PID" 2>/dev/null; then
            log_warn "Stopping existing kernel daemon (PID=$OLD_PID)..."
            kill "$OLD_PID" 2>/dev/null || true
            sleep 2
        fi
        rm -f "$PID_FILE"
    fi
    
    log_info "Starting WatchdogKernel in background..."
    nohup python -m kernel.watchdog_kernel > "$KERNEL_LOG" 2>&1 &
    KERNEL_PID=$!
    echo "$KERNEL_PID" > "$PID_FILE"
    log_info "Kernel Daemon running at PID=$KERNEL_PID"
    log_info "Logs redirecting to: $KERNEL_LOG"
    exit 0
fi

# Dispatch command line argument if passed
if [[ -n "$PASSED_ARG" ]]; then
    run_action "$PASSED_ARG"
    exit 0
fi

# Standard interactive control center loop
while true; do
    show_menu_banner
    read -rp "  Select Option [1-14 / q]: " CHOICE
    echo
    run_action "${CHOICE:-q}"
    echo
    read -rp "  Press Enter to return to menu (or q to quit) ..." BACK
    [[ "${BACK,,}" == "q" ]] && break
done

log_info "Aureon system launcher shut down cleanly."
