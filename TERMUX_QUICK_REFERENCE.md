# D.L Platform — Flashloans Redline Termux Quick Reference

Everything here works directly on `main` — the Termux/Android lean build
was merged in and needs no separate branch checkout.

---

## 1. Clone & Bootstrap (new device)

```bash
# Install Termux from F-Droid (NOT Google Play — that version is outdated)
# https://f-droid.org/packages/com.termux/

# Grant storage access (run once)
termux-setup-storage

# Install git and clone
pkg install -y git
git clone https://github.com/flipflowglobal/D.L.git D.L
cd D.L
```

**If `git clone` fails:**
```bash
# "Permission denied" / no storage access → re-run and grant the prompt:
termux-setup-storage

# "Could not resolve host" → check mobile data / Wi-Fi, then retry:
ping -c1 github.com && git clone https://github.com/flipflowglobal/D.L.git D.L

# Clone hangs / times out on a slow connection → shallow clone instead:
git clone --depth 1 https://github.com/flipflowglobal/D.L.git D.L
```

---

## 2. Setup (run in order)

```bash
# Step 1: System packages (pkg installs, numpy, requirements)
bash termux-dependencies.sh

# Step 2: Full setup (venv, pip, engine cleanup, .env, wallet, verification)
bash termux-setup.sh

# Or non-interactive (skip all optional prompts):
bash termux-setup.sh -y

# Or with specific flags:
bash termux-setup.sh -y --skip-cython --skip-solidity --skip-tests
```

Each step is idempotent — safe to re-run after a failure without redoing
completed work (an existing `venv/`, `.env`, or `vault/wallet.json` is left
alone).

**If setup fails partway through:**

| Symptom | Cause | Fix |
|---|---|---|
| `pkg install` fails / times out | Termux mirror down or no network | `termux-change-repo` to pick a different mirror, then retry `bash termux-dependencies.sh` |
| `Python 3.10+ required` | Old Termux/`python` package | `pkg update -y && pkg install -y python` then re-run |
| `venv creation failed` | `python`/`ensurepip` not fully installed | `pkg reinstall -y python` then `python -m venv venv` |
| pip build fails on a package (e.g. `numpy`, `web3`) | Missing compiler/headers, or no prebuilt ARM64 wheel yet | `pkg install -y clang make libffi openssl rust cmake pkg-config` then retry; as a last resort skip it and note the gap in `python scripts/smoke_test.py` output |
| `No space left on device` | Android storage full (builds/venv are large) | `df -h $PREFIX`; clear space, or set `--venv /sdcard/venv` on external storage (slower, but works) |
| Import/signature error like `RiskManager __cinit__() got an unexpected keyword` | Stale compiled `.so` from an old checkout shadowing the maintained `.py` | `rm -f engine/*.so engine/strategies/*.so` (or just re-run `bash termux-setup.sh` — Step 6 cleans them) |
| Solidity smoke-test fails | `py-solc-x` blocked or solc download blocked | Harmless — `compiler.py` falls through Layer 2 → 3 → 4 automatically (see §10). Re-run with `--skip-solidity` |
| Script stops with `set -euo pipefail` on an unexpected command | A step hit a hard error | Fix the reported error, then just re-run `bash termux-setup.sh` — completed steps are skipped |

If a step keeps failing, run the manual setup (**§4** below) sequence
instead — it's the same steps as the scripts, one command at
a time, so you can see exactly where it breaks.

---

## 3. Configure

`termux-setup.sh` already creates `.env` from `.env.termux` automatically on
first run (Step 9) — you normally only need to edit it:

```bash
nano .env
```

**Minimum required `.env` fields:**

```bash
RPC_URL=https://eth-sepolia.g.alchemy.com/v2/YOUR_KEY   # Alchemy HTTPS URL
CHAIN_ID=11155111                                         # 11155111 = Sepolia testnet
PRIVATE_KEY=your_64_hex_char_key
WALLET_ADDRESS=0xYourAddress
DRY_RUN=true                                              # Keep true until verified
```

**If `.env` is missing or you need to reset it** (⚠️ this overwrites any
keys/config already in `.env` — back it up first if it has real secrets):

```bash
cp .env .env.bak 2>/dev/null   # optional backup
cp .env.termux .env
nano .env
```

---

## 4. Manual Setup — Step by Step

Use this if `termux-dependencies.sh` / `termux-setup.sh` fail and you want to
see exactly which command is breaking, or if you just prefer full control.
It's the same 12 steps the scripts run, in the same order — run each line,
confirm it worked, then move to the next. Every step lists what to try if it
fails before moving on.

```bash
# ── Step 1: System packages ──────────────────────────────────────────────
pkg update -y
pkg install -y python clang make libffi openssl git curl wget rust cmake \
    pkg-config libjpeg-turbo zlib sqlite openssh tmux
#   Fails / times out → different mirror, then retry:
#     termux-change-repo

# ── Step 2: Confirm Python version (3.10+ required) ─────────────────────
python3 --version
#   Too old → pkg update -y && pkg install -y python

# ── Step 3: Virtual environment ──────────────────────────────────────────
python3 -m venv --system-site-packages venv
#   Fails → drop the flag: python3 -m venv venv
source venv/bin/activate

# ── Step 4: pip / build tools ─────────────────────────────────────────────
pip install --upgrade pip setuptools wheel
#   "upgrade pip" blocked by Termux → harmless, current version still works:
#     pip install setuptools wheel

# ── Step 5: Python dependencies ───────────────────────────────────────────
pip install -r requirements-termux.txt
pip install "numpy>=1.24.0" "aiohttp>=3.9.0" "rich>=13.0.0"
#   A package fails to build → install its headers, then retry that one line:
#     pkg install -y clang make libffi openssl rust cmake pkg-config
#   psutil specifically → install via pkg instead of pip (ARM64-safe):
#     pkg install -y python-psutil

# ── Step 6: Engine modules (pure Python) ──────────────────────────────────
python setup_cython.py
#   The engine runs as pure Python — nothing is compiled. This just removes
#   any stale compiled .so from an older checkout that would otherwise shadow
#   the maintained .py modules and cause import/signature errors. Safe to skip
#   on a fresh clone (there's nothing to clean).

# ── Step 7: Solidity compiler (optional smoke test) ───────────────────────
pip install "py-solc-x>=2.0.0"
python compiler.py --compile-only
#   py-solc-x install fails or compile fails → compiler.py already falls
#   through Layer 2 (direct ARM64 solc download) → Layer 3 (Remix API) →
#   Layer 4 (embedded verified bytecode, works fully offline). See §10 to
#   run Layer 2 by hand.

# ── Step 8: Directory structure ───────────────────────────────────────────
mkdir -p vault logs build/solidity DL_SYSTEM/data DL_SYSTEM/logs nexus_arb/data scripts

# ── Step 9: .env configuration ────────────────────────────────────────────
[[ -f .env ]] || cp .env.termux .env
nano .env
#   Minimum fields: RPC_URL, PRIVATE_KEY, WALLET_ADDRESS (see §3)

# ── Step 10: Secure sensitive files ───────────────────────────────────────
chmod 700 vault
chmod 600 .env
[[ -f vault/wallet.json ]] && chmod 600 vault/wallet.json

# ── Step 11: Wallet ────────────────────────────────────────────────────────
python setup_wallet.py
#   Fails → alternative generator:
#     python generate_wallet.py

# ── Step 12: Verify everything imports and runs ───────────────────────────
python scripts/smoke_test.py
#   Reports exactly which package/module is broken and the pip command to
#   fix it. Re-run after each fix until it prints PASS.
```

Once Step 12 passes, jump to **§5 Launch** below.

---

## 5. Launch (every session)

```bash
# Activate venv first
source venv/bin/activate

# Interactive menu (recommended)
bash termux-run.sh

# Or launch directly:
bash termux-run.sh trade       # paper trading
bash termux-run.sh flash       # flash loan terminal
bash termux-run.sh scan        # continuous arb scan
bash termux-run.sh api         # FastAPI server
bash termux-run.sh kernel      # 174-agent kernel
bash termux-run.sh status      # system status
bash termux-run.sh test        # run tests (or smoke test if no tests/ dir)
bash termux-run.sh balance     # check wallet balance
bash termux-run.sh deploy      # compile + deploy contract
bash termux-run.sh compile     # compile only
```

---

## 6. All Entry Points (direct Python)

### Trading
```bash
python trade.py                          # paper trading loop (DRY_RUN=true)
python trade.py --flash                  # flash loan integrated mode
```

### Flash Loan System
```bash
python flashloan_terminal.py             # interactive terminal
python flashloan_terminal.py --auto      # continuous scan loop
python flashloan_terminal.py --scan      # single scan then exit
python flashloan_terminal.py --status    # show config status

python flash_loan_bot.py                 # direct Aave V3 flashLoanSimple
python aave_flashloan.py                 # Aave V3 flashLoan (multi-asset)
```

### Solidity Compiler
```bash
python compiler.py                       # compile + deploy (uses CHAIN_ID from .env)
python compiler.py --compile-only        # compile only, no deploy

# 4-layer ARM64 fallback chain:
#   Layer 1: py-solc-x + ARM64 binary auto-inject
#   Layer 2: Direct ARM64 solc download (~/.solc-arm/)
#   Layer 3: Remix online API
#   Layer 4: Embedded verified bytecode (offline, always works)
```

### API Server
```bash
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
python aureon_server.py
python aureon_onthedl.py
# Swagger UI: http://localhost:8000/docs
```

### WatchdogKernel (174 agents)
```bash
python -m kernel.watchdog_kernel         # foreground
bash start_system.sh                     # foreground via start script
bash start_system.sh --daemon            # background (logs → logs/kernel.log)
bash start_system.sh --check            # integrity check only
tail -f logs/kernel.log                  # follow daemon logs
kill $(cat kernel.pid)                   # stop daemon
```

### nexus_arb (26-algorithm math suite)
```bash
python -m nexus_arb.main                 # full arbitrage scanner

# Individual algorithms:
python -c "from nexus_arb.algorithms.lstm import LSTMArb; print(LSTMArb.__doc__)"
python -c "from nexus_arb.algorithms.market_making import AvellanedaStoikovMM; ..."
python -c "from nexus_arb.algorithms.particle_filter import ParticleFilterArb; ..."
python -c "from nexus_arb.algorithms.dqn import DQNArb; ..."
python -c "from nexus_arb.algorithms.genetic import GeneticArb; ..."
python -c "from nexus_arb.algorithms.mcts import MCTSArb; ..."
python -c "from nexus_arb.algorithms.sac import SACArb; ..."
python -c "from nexus_arb.algorithms.pairs_trading import PairsTradingArb; ..."
python -c "from nexus_arb.algorithms.pca_arb import PCАArb; ..."
python -c "from nexus_arb.algorithms.gpr import GPRArb; ..."
```

### Math Library
```bash
python -c "from nexus_arb.math.black_scholes import BlackScholes; ..."
python -c "from nexus_arb.math.garch import GARCH; ..."
python -c "from nexus_arb.math.bonding_curve import BondingCurve; ..."
python -c "from nexus_arb.math.markov_chain import MarkovChain; ..."
python -c "from nexus_arb.math.position_sizing import KellyCriterion; ..."
python -c "from nexus_arb.math.cost_model import CostModel; ..."
python -c "from nexus_arb.math.queueing import QueueingModel; ..."
```

### DL_SYSTEM
```bash
python DL_SYSTEM/main.py
python -m DL_SYSTEM.core.state_manager
```

### Build System
```bash
python setup_cython.py                       # engine is pure Python — cleans stale .so if any
python compiler.py --compile-only            # Solidity only, no deploy
```

### Wallet & Balance
```bash
python setup_wallet.py                   # generate or load wallet
python check_balance.py                  # check ETH balance
python generate_wallet.py                # generate wallet (alternative)
```

### Utilities
```bash
python database.py                       # initialize database
python -c "import database; database.init_db()"
```

### Linting & Verification
```bash
python scripts/smoke_test.py             # dependency + module import check (no tests/ dir on this branch)
python scripts/smoke_test.py --quick     # dependencies only (fast)
python scripts/lint_alignment.py --root . # security alignment scan
python scripts/merkle_lint.py            # lint integrity check
```

---

## 7. tmux — Session Persistence

**Always use tmux** so sessions survive screen lock or SSH disconnect.

```bash
pkg install -y tmux          # (done by termux-dependencies.sh)

# Create a named session
tmux new -s aureon

# Start AUREON inside tmux
source venv/bin/activate
bash termux-run.sh

# Detach (leaves running in background)
Ctrl+B, D

# Reattach later
tmux attach -t aureon

# List sessions
tmux ls

# Kill session
tmux kill-session -t aureon
```

---

## 8. SSH Remote Access

Access your Android device from your laptop:

```bash
# On the Android device (in Termux)
bash termux-ssh.sh setup     # one-time: install openssh, set password, start sshd
bash termux-ssh.sh start     # start sshd (subsequent sessions)
bash termux-ssh.sh status    # show IP address and connection command
bash termux-ssh.sh stop      # stop sshd

# From your laptop
ssh -p 8022 u0_a123@<device-ip>
```

---

## 9. Engine Modules (pure Python)

The engine (`engine/portfolio.py`, `engine/risk_manager.py`,
`engine/strategies/mean_reversion.py`) runs as **pure Python** — there is no
Cython build step. The old hand-written `.pyx` ports drifted out of sync with
the maintained `.py` files and, once compiled, the resulting `.so` shadowed the
good `.py` and crashed callers (`RiskManager __cinit__() got an unexpected
keyword argument 'max_drawdown_pct'`). They were removed.

```bash
# Confirm the pure-Python modules are what's imported (path ends in .py):
python -c "import engine.risk_manager, engine.portfolio; \
print(engine.risk_manager.__file__); print(engine.portfolio.__file__)"

# If you ever see a signature/import error, a stale .so from an old checkout is
# shadowing the .py. Remove it (setup_cython.py also does this for you):
rm -f engine/*.so engine/strategies/*.so
python setup_cython.py            # no-op compile; cleans stale .so
```

---

## 10. Solidity ARM64 Manual Setup

```bash
# Pre-download ARM64 solc binary (optional — compiler.py does this automatically)
mkdir -p ~/.solc-arm
curl -L -o ~/.solc-arm/solc-0.8.20 \
  "https://github.com/ethereum/solc-bin/raw/gh-pages/linux-aarch64/solc-linux-aarch64-v0.8.20+commit.a1b79de6"
chmod +x ~/.solc-arm/solc-0.8.20

# Verify
~/.solc-arm/solc-0.8.20 --version

# Compile directly with ARM64 binary
~/.solc-arm/solc-0.8.20 \
  --abi --bin --optimize --optimize-runs=200 \
  --base-path . \
  contracts/NexusFlashReceiver.sol \
  -o build/
```

---

## 11. Testnet → Mainnet Checklist

```
[ ] Run on Sepolia testnet first (CHAIN_ID=11155111)
[ ] Get Sepolia ETH: https://sepoliafaucet.com
[ ] python compiler.py           → deploy contract on Sepolia
[ ] python flashloan_terminal.py → test scan and dry-run execute
[ ] Verify FLASH_RECEIVER_ADDRESS in .env
[ ] chmod 600 .env vault/wallet.json
[ ] git check-ignore -v .env     → confirm not tracked
[ ] Set DRY_RUN=false ONLY after successful Sepolia testing
[ ] Switch CHAIN_ID=1 and RPC_URL to mainnet Alchemy endpoint
[ ] python compiler.py           → deploy contract on mainnet
[ ] Set MIN_PROFIT_USD and GAS_BUDGET_USD to reasonable limits
[ ] Set MAX_DAILY_TRADES to limit exposure
```

---

## 12. Platform Limits on Termux/ARM64

| Feature | Status | Notes |
|---|---|---|
| uvloop | Disabled | asyncio used instead — fully functional |
| uvicorn[standard] | Disabled | plain uvicorn (no uvloop dep) |
| playwright / browser | Unavailable | DL_SYSTEM quest automation skipped |
| Docker | Unavailable | Use Python entry points directly |
| Engine modules | Pure Python | no Cython build (portfolio / risk_manager / mean_reversion) |
| Solidity compiler | Available | 4-layer fallback (works offline) |
| Web3 / flash loans | Full support | All 26 nexus_arb algorithms work |
| SSH server | Available | `bash termux-ssh.sh setup` |
| tmux | Available | `pkg install tmux` |

---

## 13. Troubleshooting

```bash
# Python version too old
pkg update -y && pkg install -y python && python --version

# pip install fails (missing compiler)
pkg install -y clang make libffi openssl
pip install --upgrade pip setuptools wheel

# web3 import fails
pip install web3>=6.11.0 --force-reinstall

# Solidity compile fails (all layers)
python -c "
from compiler import compile_contract, CONTRACTS
r = compile_contract('FlashLoanArbitrage', CONTRACTS['FlashLoanArbitrage'])
print('ABI entries:', len(r['abi']), '  Bytecode bytes:', len(r['bytecode'])//2)
"

# Session lost on screen lock
pkg install -y tmux  # use tmux — see section 7

# sshd port already in use
pkill sshd; sshd

# venv not found
python -m venv venv && source venv/bin/activate

# Out of disk space
df -h $PREFIX                       # check remaining space
rm -rf build/ __pycache__ .pytest_cache
rm -f engine/*.so engine/strategies/*.so             # drop stale compiled engine modules

# "Could not resolve host" / RPC calls fail (mobile data, DNS, or Alchemy down)
ping -c1 8.8.8.8                    # confirm you have any connectivity
ping -c1 eth-sepolia.g.alchemy.com  # confirm DNS + Alchemy reachable
# Fall back to a public RPC in .env while you sort out your own key:
#   RPC_URL=https://rpc.sepolia.org        (Sepolia)
#   RPC_URL=https://ethereum-rpc.publicnode.com  (Mainnet)

# CoinGecko price feed unreachable → nexus_arb/flashloan_terminal fall back to
# FALLBACK_ETH_PRICE from .env automatically — raise it if it's stale:
#   FALLBACK_ETH_PRICE=3000.0

# Dependency import errors after any of the above
python scripts/smoke_test.py        # tells you exactly what's missing and how to fix it

# Reset everything (nuclear option — keeps .env and vault/wallet.json)
rm -rf venv __pycache__ build/ .pytest_cache
bash termux-dependencies.sh
bash termux-setup.sh
```
