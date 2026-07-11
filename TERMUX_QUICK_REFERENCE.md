# D.L — Flashloans Redline Termux Quick Reference
**Branch: `termux/android-build`**

---

## 1. Clone & Bootstrap (new device)

```bash
# Install Termux from F-Droid (NOT Google Play — that version is outdated)
# https://f-droid.org/packages/com.termux/

# Grant storage access (run once)
termux-setup-storage

# Install git and clone
pkg install -y git
git clone https://github.com/flipflowglobal/d.l.git D.L
cd D.L

# Use the termux branch (this branch)
git checkout termux/android-build
```

---

## 2. Setup (run in order)

```bash
# Step 1: System packages (pkg installs, numpy, cython, requirements)
bash termux-dependencies.sh

# Step 2: Full setup (venv, pip, Cython compile, .env, wallet, tests)
bash termux-setup.sh

# Or non-interactive (skip all optional prompts):
bash termux-setup.sh -y

# Or with specific flags:
bash termux-setup.sh -y --skip-cython --skip-tests
```

---

## 3. Configure

```bash
# .env.termux is the Termux-specific template (pre-filled defaults)
cp .env.termux .env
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

---

## 4. Launch (every session)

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
bash termux-run.sh test        # run tests
bash termux-run.sh balance     # check wallet balance
bash termux-run.sh deploy      # compile + deploy contract
bash termux-run.sh compile     # compile only
```

---

## 5. All Entry Points (direct Python)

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
python build.py --sol                    # Cython + Rust + Solidity full build
python setup_cython.py build_ext --inplace   # Cython only (ARM64-safe flags)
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
python send_test.py                      # test ETH send (testnet)
python send_testnet_tx.py               # send testnet transaction
```

### Linting & Tests
```bash
pytest --tb=short -q                     # all tests
pytest tests/ -v                         # verbose
pytest tests/test_nexus_arb.py -v       # algorithm tests
python scripts/lint_alignment.py --root . # security alignment scan
python scripts/merkle_lint.py            # lint integrity check
```

---

## 6. tmux — Session Persistence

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

## 7. SSH Remote Access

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

## 8. Cython Build (ARM64)

```bash
# ARM64-safe flags: -O2, -ffast-math, -funroll-loops (no -march=native)
python setup_cython.py build_ext --inplace

# Verify .so files were created
ls engine/*.so
ls engine/strategies/*.so

# Check which modules use compiled extensions
python -c "import engine.portfolio; print(engine.portfolio.__file__)"
```

---

## 9. Solidity ARM64 Manual Setup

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

## 10. Testnet → Mainnet Checklist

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

## 11. Platform Limits on Termux/ARM64

| Feature | Status | Notes |
|---|---|---|
| uvloop | Disabled | asyncio used instead — fully functional |
| uvicorn[standard] | Disabled | plain uvicorn (no uvloop dep) |
| playwright / browser | Unavailable | DL_SYSTEM quest automation skipped |
| Docker | Unavailable | Use Python entry points directly |
| Cython hot-paths | Available | ARM64-safe -O2 flags |
| Solidity compiler | Available | 4-layer fallback (works offline) |
| Web3 / flash loans | Full support | All 26 nexus_arb algorithms work |
| SSH server | Available | `bash termux-ssh.sh setup` |
| tmux | Available | `pkg install tmux` |

---

## 12. Troubleshooting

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
pkg install -y tmux  # use tmux — see section 6

# sshd port already in use
pkill sshd; sshd

# venv not found
python -m venv venv && source venv/bin/activate

# Reset everything (nuclear option)
rm -rf venv __pycache__ build/
bash termux-dependencies.sh
bash termux-setup.sh
```
