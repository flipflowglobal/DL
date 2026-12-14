#!/data/data/com.termux/files/usr/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# D.L Platform — Flashloans Redline Quick-Launch Menu
#
# Usage:
#   bash termux-run.sh           # interactive menu
#   bash termux-run.sh trade     # launch directly
#   bash termux-run.sh flash     # flash loan terminal
#   bash termux-run.sh api       # API server
#   bash termux-run.sh kernel    # watchdog kernel
#   bash termux-run.sh scan      # single arb scan
#   bash termux-run.sh status    # system status check
#   bash termux-run.sh test      # run test suite
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; CYAN='\033[0;36m'
BOLD='\033[1m'; NC='\033[0m'
info() { echo -e "${GREEN}[AUREON]${NC} $*"; }
warn() { echo -e "${YELLOW}[ WARN ]${NC} $*"; }
die()  { echo -e "${RED}[ERROR]${NC} $*"; exit 1; }

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

# ── Activate venv if present ──────────────────────────────────────────────────
VENV_PATH="${VENV_PATH:-venv}"
if [[ -f "$VENV_PATH/bin/activate" ]]; then
    # shellcheck source=/dev/null
    source "$VENV_PATH/bin/activate"
fi
PYTHON=$(command -v python3 2>/dev/null || command -v python 2>/dev/null || die "Python not found — run: bash termux-setup.sh")

# ── .env check ────────────────────────────────────────────────────────────────
if [[ ! -f .env ]]; then
    warn ".env not found. Copy and edit it first:"
    warn "  cp .env.termux .env && nano .env"
    exit 1
fi

# ── Read key .env values ──────────────────────────────────────────────────────
# shellcheck source=/dev/null
set -a; source .env 2>/dev/null || true; set +a

RPC_OK="✗ not set"
KEY_OK="✗ not set"
RECV_OK="✗ not set"
DRY="${DRY_RUN:-true}"
[[ -n "${RPC_URL:-}" ]]                 && RPC_OK="✓ configured"
[[ -n "${PRIVATE_KEY:-}" ]]             && KEY_OK="✓ loaded"
[[ -n "${FLASH_RECEIVER_ADDRESS:-}" ]]  && RECV_OK="✓ ${FLASH_RECEIVER_ADDRESS:0:10}…"

WALLET_DISP="${WALLET_ADDRESS:-not set}"
CHAIN_DISP="Chain ${CHAIN_ID:-1}"

# ── Banner ────────────────────────────────────────────────────────────────────
show_banner() {
    echo
    echo -e "${RED}${BOLD}  ╔══════════════════════════════════════════════════════════╗${NC}"
    echo -e "${RED}${BOLD}  ║     D.L  —  Flashloans Redline Quick-Launcher            ║${NC}"
    echo -e "${RED}${BOLD}  ╚══════════════════════════════════════════════════════════╝${NC}"
    echo
    echo -e "  Wallet   : ${WALLET_DISP}"
    echo -e "  Network  : ${CHAIN_DISP}"
    echo -e "  RPC      : ${RPC_OK}"
    echo -e "  Key      : ${KEY_OK}"
    echo -e "  Receiver : ${RECV_OK}"
    echo -e "  DRY_RUN  : ${DRY}"
    echo
    echo -e "  ${BOLD}┌─────────────────────────────────────────────────────┐${NC}"
    echo -e "  ${BOLD}│${NC}  1  Paper trading (trade.py)                         ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  2  Flash loan terminal (interactive UI)              ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  3  Flash loan auto-scan (continuous)                 ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  4  API server (FastAPI / uvicorn on :8000)            ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  5  WatchdogKernel (174-agent system)                 ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  6  Deploy Solidity contract (compiler.py)             ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  7  Compile Solidity only (no deploy)                 ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  8  Run test suite / smoke test                        ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  9  System status check                                ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} 10  Check balance (check_balance.py)                   ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} 11  Nexus arb engine (Bellman-Ford, GARCH, Kelly)      ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} 12  DL_SYSTEM multi-agent                              ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} 13  Liquidation scanner (Aave V3, zero capital)        ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC} 14  Flash arb engine (multi-DEX, pattern recognition)  ${BOLD}│${NC}"
    echo -e "  ${BOLD}│${NC}  q  Quit                                               ${BOLD}│${NC}"
    echo -e "  ${BOLD}└─────────────────────────────────────────────────────┘${NC}"
    echo
}

# ── Action dispatcher ─────────────────────────────────────────────────────────
run_action() {
    case "$1" in
        1|trade)
            info "Starting paper trading (DRY_RUN=${DRY}) …"
            "$PYTHON" trade.py
            ;;
        2|flash)
            info "Starting flash loan terminal …"
            "$PYTHON" flashloan_terminal.py
            ;;
        3|scan)
            info "Starting continuous flash loan auto-scan …"
            "$PYTHON" flashloan_terminal.py --auto
            ;;
        4|api)
            info "Starting FastAPI server on ${API_HOST:-127.0.0.1}:${API_PORT:-8000} …"
            info "Access: http://localhost:${API_PORT:-8000}/docs"
            uvicorn main:app \
                --host "${API_HOST:-127.0.0.1}" \
                --port "${API_PORT:-8000}" \
                --reload
            ;;
        5|kernel)
            info "Starting WatchdogKernel (174 agents) …"
            "$PYTHON" -m kernel.watchdog_kernel
            ;;
        6|deploy)
            info "Compiling and deploying Solidity contract …"
            "$PYTHON" compiler.py
            ;;
        7|compile)
            info "Compiling Solidity contract (no deploy) …"
            "$PYTHON" compiler.py --compile-only
            ;;
        8|test)
            if [[ -d tests ]]; then
                info "Running test suite …"
                "$PYTHON" -m pytest --tb=short -q
            else
                info "No tests/ directory in this checkout — running smoke test …"
                "$PYTHON" scripts/smoke_test.py
            fi
            ;;
        9|status)
            info "System status:"
            "$PYTHON" flashloan_terminal.py --status 2>/dev/null || \
            "$PYTHON" -c "
from dotenv import load_dotenv; load_dotenv()
import os, sys
checks = {
    'RPC_URL':                 os.getenv('RPC_URL',''),
    'PRIVATE_KEY':             os.getenv('PRIVATE_KEY',''),
    'WALLET_ADDRESS':          os.getenv('WALLET_ADDRESS',''),
    'FLASH_RECEIVER_ADDRESS':  os.getenv('FLASH_RECEIVER_ADDRESS',''),
    'DRY_RUN':                 os.getenv('DRY_RUN','true'),
}
for k,v in checks.items():
    status = '✓' if v else '✗'
    print(f'  {status} {k}: {v[:20]+\"…\" if len(v)>20 else v or \"(not set)\"}')
"
            ;;
        10|balance)
            info "Checking wallet balance …"
            "$PYTHON" check_balance.py
            ;;
        11|nexus|flash-arb)
            info "Starting flash loan arbitrage (trade.py --flash, DRY_RUN=${DRY}) …"
            "$PYTHON" trade.py --flash
            ;;
        12|dlsystem)
            info "Starting DL_SYSTEM multi-agent …"
            "$PYTHON" DL_SYSTEM/main.py
            ;;
        13|liquidation|liq)
            info "Starting Aave V3 liquidation scanner (DRY_RUN=${DRY}) …"
            "$PYTHON" - <<'PY'
import asyncio, os, sys
from dotenv import load_dotenv
load_dotenv()
from web3 import Web3
from nexus_arb.revenue.liquidation_scanner import LiquidationScanner

rpc = os.getenv("RPC_URL") or sys.exit("RPC_URL not set in .env")
w3  = Web3(Web3.HTTPProvider(rpc))
from scripts.chain_helpers import require_live_eth_usd
eth_price = require_live_eth_usd(w3)  # Chainlink on-chain, then CoinGecko; no constant fallback
executor   = os.getenv("LIQUIDATION_EXECUTOR_ADDRESS", "")
dry_run    = os.getenv("DRY_RUN", "true").lower() != "false"
min_profit = float(os.getenv("LIQUIDATION_MIN_PROFIT_USD", os.getenv("MIN_PROFIT_USD", "5")))

# Candidate borrower addresses: this scanner reads REAL on-chain health
# factors and positions for whatever addresses you supply — it does not
# discover them itself. Populate via a comma-separated env var sourced
# from an Aave subgraph query or event index.
raw_candidates = os.getenv("LIQUIDATION_CANDIDATE_ACCOUNTS", "")
candidates = [a.strip() for a in raw_candidates.split(",") if a.strip()]
if not candidates:
    print("[liquidation] WARNING: LIQUIDATION_CANDIDATE_ACCOUNTS is empty — "
          "nothing to scan. Set it to a comma-separated list of borrower "
          "addresses (e.g. from an Aave subgraph query).", file=sys.stderr)

tx_manager = None
if not dry_run:
    from engine.mainnet.alchemy_client import AlchemyClient
    from engine.mainnet.transaction_manager import TransactionManager
    private_key = os.getenv("PRIVATE_KEY") or sys.exit("PRIVATE_KEY required for live liquidation")
    if not executor:
        sys.exit("LIQUIDATION_EXECUTOR_ADDRESS required for live liquidation — deploy contracts/LiquidationExecutor.sol first")
    client = AlchemyClient(rpc)
    tx_manager = TransactionManager(client=client, private_key=private_key,
                                     chain_id=int(os.getenv("CHAIN_ID", "1")))

scanner = LiquidationScanner(w3, executor_addr=executor or None, eth_price_usd=eth_price)
print(f"[liquidation] dry_run={dry_run} chain={scanner.chain_id} "
      f"candidates={len(candidates)} min_profit=${min_profit}")
asyncio.run(scanner.run_loop(
    candidate_accounts=candidates,
    tx_manager=tx_manager,
    scan_interval=int(os.getenv("LIQUIDATION_SCAN_INTERVAL", "12")),
    min_profit_usd=min_profit,
    dry_run=dry_run,
))
PY
            ;;
        14|nexus-arb|flash-arb)
            info "Starting Nexus flash arb engine (DRY_RUN=${DRY}) …"
            "$PYTHON" - <<'PY'
import asyncio, os, sys
from dotenv import load_dotenv
load_dotenv()
from web3 import Web3
from nexus_arb.revenue.flash_arb_engine import FlashArbEngine
from nexus_arb.flash_loan_executor import FlashLoanExecutor

rpc = os.getenv("RPC_URL") or sys.exit("RPC_URL not set in .env")
w3  = Web3(Web3.HTTPProvider(rpc))
dry_run    = os.getenv("DRY_RUN", "true").lower() != "false"
from scripts.chain_helpers import require_live_eth_usd
eth_price = require_live_eth_usd(w3)  # Chainlink on-chain, then CoinGecko; no constant fallback
loan_eth   = float(os.getenv("FLASH_LOAN_AMOUNT_ETH", "0.01"))
min_profit = float(os.getenv("ARB_MIN_PROFIT_USD", "2.0"))
scan_interval = int(os.getenv("ARB_SCAN_INTERVAL", "3"))

tx_manager = None
flash_executor = None
receiver = os.getenv("FLASH_RECEIVER_ADDRESS", "")
if not dry_run:
    from engine.mainnet.alchemy_client import AlchemyClient
    from engine.mainnet.transaction_manager import TransactionManager
    private_key = os.getenv("PRIVATE_KEY") or sys.exit("PRIVATE_KEY required for live arb")
    if not receiver:
        sys.exit("FLASH_RECEIVER_ADDRESS required for live arb — deploy contracts/NexusFlashReceiver.sol first")
    client = AlchemyClient(rpc)
    tx_manager = TransactionManager(client=client, private_key=private_key,
                                     chain_id=int(os.getenv("CHAIN_ID", "1")))
    flash_executor = FlashLoanExecutor(w3, receiver, tx_manager)
elif receiver:
    # dry-run can still build an executor for calldata preview, no tx_manager needed
    flash_executor = FlashLoanExecutor(w3, receiver, None)

engine = FlashArbEngine(
    w3, tx_manager, flash_executor,
    eth_price_usd=eth_price, loan_amount_eth=loan_eth,
    min_profit_usd=min_profit, scan_interval=scan_interval,
)
print(f"[flash-arb] dry_run={dry_run} chain={engine.chain_id} loan={loan_eth} ETH min_profit=${min_profit}")
asyncio.run(engine.run(dry_run=dry_run))
PY
            ;;
        q|quit|exit)
            info "Goodbye"
            exit 0
            ;;
        *)
            warn "Unknown option: $1"
            ;;
    esac
}

# ── Main: CLI shortcut or interactive menu ────────────────────────────────────
if [[ $# -gt 0 ]]; then
    run_action "$1"
    exit 0
fi

while true; do
    show_banner
    read -rp "  Select [1-14 / q]: " CHOICE
    echo
    run_action "${CHOICE:-q}"
    echo
    read -rp "  Press Enter to return to menu (or q to quit) …" BACK
    [[ "${BACK,,}" == "q" ]] && break
done

info "Session ended"
