#!/data/data/com.termux/files/usr/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# D.L Platform — Termux / Android Full Setup
#
# Run bash termux-dependencies.sh FIRST (system packages + heavy pip builds),
# then this script (venv, engine cleanup, .env, wallet, smoke test).
#
# Usage:
#   bash termux-setup.sh              # interactive (prompts for optional steps)
#   bash termux-setup.sh -y           # non-interactive (accept all defaults)
#   bash termux-setup.sh --skip-tests
#   bash termux-setup.sh -y --skip-cython --skip-solidity
#
# Flags:
#   -y / --yes          non-interactive: skip all optional prompts
#   --skip-cython       skip the engine cleanup step (stale-.so removal)
#   --skip-solidity     skip Solidity compiler test
#   --skip-tests        skip the verification step at the end
#   --venv PATH         virtual-env path (default: venv)
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; CYAN='\033[0;36m'
BOLD='\033[1m'; NC='\033[0m'
info()  { echo -e "${GREEN}[AUREON]${NC} $*"; }
warn()  { echo -e "${YELLOW}[ WARN ]${NC} $*"; }
die()   { echo -e "${RED}[ERROR]${NC} $*"; exit 1; }
step()  { echo -e "\n${CYAN}${BOLD}── Step ${STEP_N}/${STEP_TOTAL}: $* ──${NC}"; STEP_N=$((STEP_N+1)); }

STEP_N=1; STEP_TOTAL=12

# ── Argument parsing ──────────────────────────────────────────────────────────
YES=0; SKIP_CYTHON=0; SKIP_SOLIDITY=0; SKIP_TESTS=0; VENV_PATH="venv"
while [[ $# -gt 0 ]]; do
    case $1 in
        -y|--yes)           YES=1 ;;
        --skip-cython)      SKIP_CYTHON=1 ;;
        --skip-solidity)    SKIP_SOLIDITY=1 ;;
        --skip-tests)       SKIP_TESTS=1 ;;
        --venv)             shift; VENV_PATH="$1" ;;
        *) warn "Unknown flag: $1" ;;
    esac
    shift
done

ask() {
    local prompt="$1"
    if [[ $YES -eq 1 ]]; then echo -e "  ${prompt} [auto: N]"; return 1; fi
    read -rp "  ${prompt} [y/N] " ans
    [[ "${ans,,}" == "y" ]]
}
ask_y() {
    local prompt="$1"
    if [[ $YES -eq 1 ]]; then echo -e "  ${prompt} [auto: Y]"; return 0; fi
    read -rp "  ${prompt} [Y/n] " ans
    [[ "${ans,,}" != "n" ]]
}

# ── Guard ─────────────────────────────────────────────────────────────────────
if [[ -z "${TERMUX_VERSION:-}" ]] && ! command -v pkg &>/dev/null; then
    warn "Designed for Android Termux. On Linux/macOS use: bash deploy.sh"
    ask "Continue on non-Termux platform?" || exit 0
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

echo
echo -e "  ${RED}${BOLD}╔══════════════════════════════════════════════════════════════╗${NC}"
echo -e "  ${RED}${BOLD}║   D.L Platform  —  Termux / Android Full Setup               ║${NC}"
echo -e "  ${RED}${BOLD}╚══════════════════════════════════════════════════════════════╝${NC}"
echo

# ── Step 1: System packages ───────────────────────────────────────────────────
step "System packages"
info "Updating Termux package index …"
pkg update -y 2>/dev/null || warn "pkg update had warnings — continuing"

info "Installing required packages …"
pkg install -y python clang make libffi openssl

info "Installing optional packages (best-effort) …"
for p in git curl wget rust cmake pkg-config libjpeg-turbo zlib sqlite openssh tmux; do
    pkg install -y "$p" 2>/dev/null && info "  + $p" || warn "  - $p unavailable, skipping"
done

# ── Step 2: Python version ────────────────────────────────────────────────────
step "Python version check"
PYTHON=$(command -v python3 2>/dev/null || command -v python 2>/dev/null || die "Python not found after pkg install")
PY_VER=$("$PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PY_MAJ=$(echo "$PY_VER" | cut -d. -f1)
PY_MIN=$(echo "$PY_VER" | cut -d. -f2)
[[ $PY_MAJ -ge 3 && $PY_MIN -ge 10 ]] || die "Python 3.10+ required (found $PY_VER). Try: pkg install python"
info "Python $PY_VER — OK"

# ── Step 3: Virtual environment ───────────────────────────────────────────────
step "Virtual environment ($VENV_PATH)"
if [[ ! -d "$VENV_PATH" ]]; then
    info "Creating venv at $VENV_PATH …"
    # --system-site-packages: reuse the heavy numpy build already installed by
    # termux-dependencies.sh, and pkg-installed psutil, instead of rebuilding
    # them from source inside an isolated venv (slow on-device).
    "$PYTHON" -m venv --system-site-packages "$VENV_PATH" \
        || "$PYTHON" -m venv "$VENV_PATH" \
        || die "venv creation failed. Try: pkg install python"
fi
# shellcheck source=/dev/null
source "$VENV_PATH/bin/activate"
PYTHON="$(pwd)/$VENV_PATH/bin/python"
PIP="$(pwd)/$VENV_PATH/bin/pip"
info "venv active: $(which python)"

# ── Step 4: pip / build tools ─────────────────────────────────────────────────
step "pip + build tools"
# Termux blocks 'pip install --upgrade pip' on the system pip (python-pip package).
# Inside a venv the pip is independent and upgrade is always allowed.
# The || guard here is a safety net in case the venv pip is also restricted.
"$PIP" install --upgrade pip setuptools wheel --quiet || {
    warn "pip upgrade blocked — using current version (this is fine on Termux)"
    "$PIP" install setuptools wheel --quiet 2>/dev/null || true
}
info "pip $("$PIP" --version | awk '{print $2}') — ready"

# ── Step 5: Python dependencies ───────────────────────────────────────────────
step "Python dependencies"
info "Installing requirements-termux.txt …"
"$PIP" install -r requirements-termux.txt

info "Installing supplemental packages (numpy, aiohttp, rich) …"
"$PIP" install "numpy>=1.24.0" "aiohttp>=3.9.0" "rich>=13.0.0" --quiet
info "All Python dependencies installed"

# ── Step 6: Engine modules (pure Python) ─────────────────────────────────────
step "Engine modules"
if [[ $SKIP_CYTHON -eq 1 ]]; then
    info "Skipped via --skip-cython flag"
else
    # The engine runs as pure Python. setup_cython.py compiles nothing now; it
    # only removes any stale compiled .so left by an older checkout — those
    # shadow the maintained .py modules and cause signature/import errors
    # (e.g. RiskManager __cinit__() got an unexpected keyword 'max_drawdown_pct').
    # Fast and safe.
    "$PYTHON" setup_cython.py \
        && info "Engine ready (pure Python; cleaned stale compiled modules if any)" \
        || warn "Engine cleanup hit an issue — pure-Python modules still work"
fi

# ── Step 7: Solidity compiler ─────────────────────────────────────────────────
step "Solidity compiler (4-layer ARM64 chain)"
if [[ $SKIP_SOLIDITY -eq 1 ]]; then
    info "Skipped via --skip-solidity flag"
else
    # solc-bin publishes no Android/aarch64 builds, so on Termux compiler.py
    # uses the packaged native compiler (pkg install solidity).
    if command -v solc >/dev/null 2>&1 || pkg install -y solidity >/dev/null 2>&1; then
        info "solc available: $(solc --version 2>/dev/null | tail -1)"
    else
        warn "Could not install the 'solidity' package — compiler.py needs a solc binary"
        warn "Install manually: pkg install solidity   (or set SOLC_BINARY=/path/to/solc)"
    fi
    "$PIP" install "py-solc-x>=2.0.0" --quiet 2>/dev/null || true

    if ask "Run a Solidity compile smoke-test now? (optional)"; then
        "$PYTHON" compiler.py --compile-only \
            && info "Solidity compile OK" \
            || warn "Compile test failed — see the error above (is solc installed?)"
    else
        info "Skipped — run anytime: python compiler.py --compile-only"
    fi
fi

# ── Step 8: Directory structure ───────────────────────────────────────────────
step "Directory structure"
mkdir -p vault logs build/solidity DL_SYSTEM/data DL_SYSTEM/logs nexus_arb/data scripts
info "Directories created"

# ── Step 9: .env configuration ────────────────────────────────────────────────
step ".env configuration"
if [[ ! -f .env ]]; then
    SRC=".env.example"
    [[ -f .env.termux ]] && SRC=".env.termux"
    cp "$SRC" .env
    info ".env created from $SRC"
    warn "Edit before going live:  nano .env"
    warn "Minimum required fields: RPC_URL, PRIVATE_KEY, WALLET_ADDRESS"
else
    info ".env already exists"
fi

# ── Step 10: File permissions ──────────────────────────────────────────────────
step "Securing sensitive files"
chmod 700 vault
[[ -f .env ]]              && chmod 600 .env
[[ -f vault/wallet.json ]] && chmod 600 vault/wallet.json
info "vault/ → 700, .env → 600"

# ── Step 11: Wallet setup ─────────────────────────────────────────────────────
step "Wallet"
if [[ ! -f vault/wallet.json ]]; then
    if ask_y "Generate new wallet? (saves to vault/wallet.json)"; then
        "$PYTHON" setup_wallet.py
        [[ -f vault/wallet.json ]] && chmod 600 vault/wallet.json
    else
        info "Skipped — run anytime: python setup_wallet.py"
    fi
else
    ADDR=$("$PYTHON" -c "import json; d=json.load(open('vault/wallet.json')); print(d.get('address','?'))" 2>/dev/null || echo "?")
    info "Existing wallet: $ADDR"
fi

# ── Step 12: Verification ─────────────────────────────────────────────────────
step "Verification"
if [[ $SKIP_TESTS -eq 1 ]]; then
    info "Skipped via --skip-tests flag"
elif [[ -d tests ]]; then
    info "tests/ found — running pytest …"
    "$PYTHON" -m pytest --tb=short -q \
        && info "All tests passed" \
        || warn "Some tests failed — review output above. Most features still work."
else
    info "No tests/ directory in this checkout (removed to keep the Termux build"
    info "lean) — running the dependency + module smoke test instead …"
    "$PYTHON" scripts/smoke_test.py \
        && info "Smoke test passed — all dependencies and modules import cleanly" \
        || warn "Smoke test found issues — review output above, then re-run: python scripts/smoke_test.py"
fi

# ── Done ──────────────────────────────────────────────────────────────────────
echo
echo -e "  ${RED}${BOLD}╔══════════════════════════════════════════════════════════════╗${NC}"
echo -e "  ${RED}${BOLD}║   Setup complete — D.L Platform ready on Android / Termux    ║${NC}"
echo -e "  ${RED}${BOLD}╚══════════════════════════════════════════════════════════════╝${NC}"
echo
echo "  Activate venv each new Termux session:"
echo "    source $REPO_ROOT/$VENV_PATH/bin/activate"
echo
echo "  Quick-launch:"
echo "    bash termux-run.sh                      # interactive menu"
echo "    python trade.py                         # paper trading"
echo "    python flashloan_terminal.py            # flash loan terminal"
echo "    python flashloan_terminal.py --auto     # continuous arb scan"
echo "    python check_balance.py                 # check wallet balance"
echo "    uvicorn main:app --host 127.0.0.1 --port 8000   # API_HOST=0.0.0.0 only behind auth"
echo "    python -m kernel.watchdog_kernel        # full 174-agent kernel"
echo
echo "  Re-verify anytime:"
echo "    python scripts/smoke_test.py"
echo
echo "  Config: nano .env"
echo "  Guide:  cat TERMUX_FLASHLOAN_GUIDE.md"
echo "  Quick reference: cat TERMUX_QUICK_REFERENCE.md"
echo
echo "  Platform limits:"
echo "    uvloop:     disabled → asyncio (fully functional)"
echo "    Engine:     pure Python (no Cython build needed)"
echo "    Solidity:   4-layer fallback (works offline)"
echo "    Docker:     unavailable — use Python directly"
echo "    playwright: unavailable — DL_SYSTEM quest automation skipped"
echo
