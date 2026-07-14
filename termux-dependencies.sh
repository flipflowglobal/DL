#!/data/data/com.termux/files/usr/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# D.L Platform — Termux System Dependency Installer
#
# Run this FIRST, before termux-setup.sh:
#   bash termux-dependencies.sh
#
# What this does:
#   1. Updates Termux package database
#   2. Installs all required + optional system packages
#   3. Upgrades pip/setuptools/wheel
#   4. Pre-installs numpy + cython (heavy builds done once here)
#   5. Installs requirements-termux.txt
#   6. Verifies all critical imports
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info() { echo -e "${GREEN}[TERMUX-DEPS]${NC} $*"; }
warn() { echo -e "${YELLOW}[    WARN   ]${NC} $*"; }
fail() { echo -e "${RED}[   ERROR   ]${NC} $*"; exit 1; }

command -v pkg >/dev/null 2>&1 || fail "Must be run inside Termux (pkg command not found)."

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

echo
echo -e "  ${RED}\033[1m╔══════════════════════════════════════════════════════════════╗${NC}"
echo -e "  ${RED}\033[1m║   D.L Platform  —  Termux System Dependency Installer        ║${NC}"
echo -e "  ${RED}\033[1m╚══════════════════════════════════════════════════════════════╝${NC}"
echo

# ── 1. Update & upgrade ───────────────────────────────────────────────────────
info "Updating Termux package database …"
pkg update -y

info "Upgrading installed packages …"
pkg upgrade -y

# ── 2. Required system packages ───────────────────────────────────────────────
info "Installing required system packages …"
pkg install -y \
    git curl wget \
    python \
    clang make cmake \
    pkg-config \
    libffi openssl

info "Required packages installed"

# ── 3. Optional system packages (best-effort) ─────────────────────────────────
info "Installing optional packages (best-effort) …"
OPTIONAL=(
    rust            # tx-engine Rust sidecar (optional — Python path fully works)
    openssh         # SSH server for remote access
    tmux            # persistent sessions (strongly recommended)
    zip unzip       # archive utilities
    libjpeg-turbo   # image processing
    zlib            # compression
    sqlite          # local database
    ncurses         # terminal UI
)
for p in "${OPTIONAL[@]}"; do
    if pkg install -y "$p" 2>/dev/null; then
        info "  + $p"
    else
        warn "  - $p not available on this device (skipping)"
    fi
done

# ── 4. Python binary ──────────────────────────────────────────────────────────
PYTHON_BIN="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)"
[[ -n "$PYTHON_BIN" ]] || fail "Python not found after install. Try: pkg install python"

PY_VER=$("$PYTHON_BIN" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PY_MAJ=$(echo "$PY_VER" | cut -d. -f1)
PY_MIN=$(echo "$PY_VER" | cut -d. -f2)
[[ $PY_MAJ -ge 3 && $PY_MIN -ge 10 ]] || fail "Python 3.10+ required (found $PY_VER). Run: pkg install python"
info "Python $PY_VER — OK"

# ── 5. pip / build tools ──────────────────────────────────────────────────────
# Termux blocks 'pip install --upgrade pip' to protect the system python-pip package.
# We use a venv in termux-setup.sh where upgrade is unrestricted, so just skip here.
info "Checking pip / setuptools / wheel …"
"$PYTHON_BIN" -m pip install --upgrade pip setuptools wheel 2>/dev/null || {
    warn "pip upgrade blocked by Termux (system package protection) — using current version"
    "$PYTHON_BIN" -m pip install setuptools wheel --quiet 2>/dev/null || true
}
info "pip $("$PYTHON_BIN" -m pip --version | awk '{print \$2}') — ready"

# ── 6. Core scientific packages (heavy builds — done here once) ───────────────
info "Installing numpy and Cython (ARM64-compatible builds) …"
"$PYTHON_BIN" -m pip install "numpy>=1.24.0" "cython>=3.0.0"

# ── 7. Python requirements ────────────────────────────────────────────────────
if [[ -f requirements-termux.txt ]]; then
    info "Installing requirements-termux.txt …"
    "$PYTHON_BIN" -m pip install -r requirements-termux.txt
elif [[ -f requirements.txt ]]; then
    warn "requirements-termux.txt not found — falling back to requirements.txt"
    warn "(this may install uvloop which will fail on ARM64 — ignore that error)"
    "$PYTHON_BIN" -m pip install -r requirements.txt
else
    fail "No requirements file found in $REPO_ROOT"
fi

# Supplemental packages not in requirements-termux.txt
info "Installing supplemental packages (aiohttp, rich, aiofiles) …"
"$PYTHON_BIN" -m pip install \
    "aiohttp>=3.9.0" \
    "rich>=13.0.0" \
    "aiofiles>=23.0.0" \
    --quiet

# ── 8. Optional requirements ──────────────────────────────────────────────────
# psutil: needs C headers — install via pkg, not pip (avoids ARM64 build failure)
info "Installing psutil via pkg (ARM64-safe) …"
pkg install -y python-psutil 2>/dev/null && info "  + psutil (via pkg)" || warn "  - psutil unavailable via pkg (monitoring features degraded)"

if [[ -f requirements-optional.txt ]]; then
    info "Installing Termux-safe optional dependencies …"
    while IFS= read -r dep; do
        [[ -z "$dep" || "$dep" =~ ^# ]] && continue
        pkg_name=$(echo "$dep" | awk '{print $1}' | cut -d'>' -f1 | cut -d'=' -f1 | cut -d'<' -f1)
        # Skip packages that don't build on ARM64 or require system install
        case "${pkg_name,,}" in
            playwright*) warn "  Skipping playwright (not available on Android)"; continue ;;
            psutil*)     info "  Skipping psutil (already installed via pkg)"; continue ;;
        esac
        if "$PYTHON_BIN" -m pip install "$dep" --quiet 2>/dev/null; then
            info "  + $pkg_name"
        else
            warn "  - $pkg_name build failed (skipping)"
        fi
    done < requirements-optional.txt
fi

# ── 9. Critical import verification ───────────────────────────────────────────
info "Verifying critical imports …"
"$PYTHON_BIN" - <<'PY'
import sys
mods = [
    ("dotenv",      "python-dotenv"),
    ("requests",    "requests"),
    ("httpx",       "httpx"),
    ("numpy",       "numpy"),
    ("web3",        "web3"),
    ("eth_account", "eth-account"),
    ("fastapi",     "fastapi"),
    ("uvicorn",     "uvicorn"),
    ("pydantic",    "pydantic"),
    ("aiosqlite",   "aiosqlite"),
    ("aiohttp",     "aiohttp"),
]
failed = []
for mod, pkg in mods:
    try:
        __import__(mod)
    except Exception as e:
        failed.append((pkg, str(e)))

if failed:
    print("MISSING IMPORTS:", file=sys.stderr)
    for pkg, err in failed:
        print(f"  pip install {pkg}  # {err}", file=sys.stderr)
    sys.exit(1)
print(f"All {len(mods)} critical imports verified.")
PY

# ── Done ──────────────────────────────────────────────────────────────────────
echo
info "System dependencies ready."
echo
echo "  Next step — full setup:"
echo "    bash termux-setup.sh"
echo
echo "  Or if you want non-interactive setup:"
echo "    bash termux-setup.sh -y --skip-tests"
echo
