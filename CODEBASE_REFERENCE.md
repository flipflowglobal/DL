# D.L — Codebase Reference

> **Generated:** 2026-07-13  
> **Repository:** `flipflowglobal/D.L`  
> **Description:** AUREON — an autonomous, self-healing DeFi trading system built on Ethereum. It combines flash-loan arbitrage, cross-DEX scanning, on-chain liquidation capture, and an AI-driven agent layer. The system is written in Python (FastAPI/asyncio core), Rust (EVM decompiler sidecar), Go (gateway proxy), and Solidity (on-chain contracts).

---

## Table of Contents

1. [Repository File Tree](#repository-file-tree)
2. [Top-Level Files](#top-level-files)
3. [Module Reference](#module-reference)
   - [agents/](#agents)
   - [aureon-gateway/](#aureon-gateway)
   - [contracts/](#contracts)
   - [core/](#core)
   - [database/](#database-directory)
   - [DL_SYSTEM/](#dl_system)
   - [docs/](#docs)
   - [engine/](#engine)
   - [hinsdale/](#hinsdale)
   - [hotswap/](#hotswap)
   - [intelligence/](#intelligence)
   - [kernel/](#kernel)
   - [nexus_arb/](#nexus_arb)
   - [revenue_system/](#revenue_system)
   - [scripts/](#scripts)
   - [tests/](#tests)
   - [vault/](#vault)
   - [watchdog/](#watchdog)
4. [Configuration & Environment](#configuration--environment)
5. [Key Data Flows](#key-data-flows)

---

## Repository File Tree

```
D.L/
├── .env.example                        # Template for environment variables
├── .env.termux                         # Termux-specific env overrides
├── .github/
│   └── workflows/
│       └── python-package.yml          # CI: lint, test, build
├── .opencode/
│   ├── agent/aureon.md                 # Opencode agent persona config
│   └── skills/aureon/SKILL.md          # Aureon skill definition
├── .solhint.json                       # Solidity linter configuration
├── aave_flashloan.py                   # Standalone Aave V3 flash-loan script
├── agents/
│   ├── __init__.py
│   └── watchdog_agent.py               # AgentWatchdog: per-process liveness monitor
├── aureon-gateway/
│   ├── aureon-gateway.exe              # Pre-built Windows binary
│   ├── go.mod                         # Go module dependencies
│   ├── go.sum                         # Go module dependencies
│   └── main.go                         # HTTP gateway proxy (Go)
├── aureon.sh                           # Shell launcher (quick start)
├── aureon_daemon.sh                    # Daemonize aureon_server in background
├── aureon_onthedl.py                   # Lightweight multi-agent FastAPI server
├── aureon_server.py                    # Full multi-agent FastAPI server
├── blockchain_aureon.py                # Blockchain-focused FastAPI server variant
├── check_balance.py                    # CLI: print ETH + token balances
├── compiler.py                         # CLI: compile & deploy Solidity contracts
├── config.py                           # Centralised env-var config (cfg singleton)
├── contracts/
│   ├── FlashLoanArbitrage.sol          # Aave V3 flash-loan + multi-hop arb contract
│   ├── LiquidationExecutor.sol         # On-chain liquidation executor contract
│   ├── NexusFlashReceiver.sol          # Nexus flash-loan receiver contract
│   └── interfaces/
│       ├── IAaveV3Pool.sol             # Aave V3 Pool interface
│       ├── IBalancerVault.sol          # Balancer Vault interface
│       ├── ICurvePool.sol              # Curve Pool interface
│       ├── IFlashLoanSimpleReceiver.sol# Aave flash receiver callback interface
│       └── IUniswapV3Router.sol        # Uniswap V3 Router interface
├── core/
│   ├── __init__.py
│   ├── integrity.py                    # SHA-256 file integrity checker
│   └── state_manager.py               # Atomic, checksummed JSON state store
├── database/
│   └── revenue_schema.sql             # SQLite schema for revenue tracking tables
├── database.py                         # Async SQLite persistence (agents + tasks)
├── DL_SYSTEM/
│   ├── __init__.py
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── task_agent.py              # TaskAgent: executes queued tasks
│   │   ├── web_agent.py               # WebAgent v1: basic HTTP fetch agent
│   │   └── web_agent_v2.py            # WebAgent v2: enhanced HTTP + parsing
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config_loader.py           # Config dataclass for DL_SYSTEM
│   │   ├── logger.py                  # Structured JSON event logger
│   │   ├── orchestrator.py            # DL_SYSTEM Orchestrator (task routing)
│   │   └── state_manager.py           # DL_SYSTEM in-memory state tracker
│   ├── integrations/
│   │   ├── __init__.py
│   │   ├── galxe.py                   # Galxe quest automation integration
│   │   └── layer3.py                  # Layer3 quest automation integration
│   └── main.py                        # DL_SYSTEM entry-point: runs agent loop
├── Dockerfile                          # Container image definition
├── docs/
│   ├── INTEGRATION_GUIDE.txt          # Step-by-step integration instructions
│   └── README_REVENUE_SYSTEM.md       # Revenue system architecture overview
├── engine/
│   ├── __init__.py
│   ├── arbitrage/
│   │   ├── __init__.py
│   │   └── arbitrage_scanner.py       # ArbitrageScanner: cross-DEX price diff scan
│   ├── compiler/
│   │   ├── __init__.py
│   │   ├── calldata_builder.py        # ABI calldata encoding for flash-loan routes
│   │   ├── contract_registry.py       # ContractSpec registry + address book
│   │   └── solidity_engine.py         # NexusSolidityEngine: compile + deploy
│   ├── dex/
│   │   ├── __init__.py
│   │   ├── liquidity_monitor.py       # LiquidityMonitor: pool depth tracking
│   │   ├── sushiswap.py               # SushiSwap V2 price + swap interface
│   │   └── uniswap_v3.py              # UniswapV3 price + slot0 interface
│   ├── execution/
│   │   ├── __init__.py
│   │   ├── executor.py                # Executor: paper/live trade dispatch
│   │   ├── swap_executor.py           # SwapExecutor: on-chain token swap
│   │   └── web3_executor.py           # Web3Executor: raw tx builder/sender
│   ├── mainnet/
│   │   ├── __init__.py
│   │   ├── alchemy_client.py          # AlchemyClient: multi-URL Web3 with failover
│   │   ├── rpc_retry.py               # rpc_retry decorator: exponential back-off
│   │   └── transaction_manager.py     # TransactionManager: nonce, gas, confirmation
│   ├── market_data.py                 # MarketData: CoinGecko price fetcher
│   ├── performance_metrics.py         # Sharpe, Sortino, Calmar, VaR, CVaR, etc.
│   ├── portfolio.py                   # Portfolio: NAV, equity curve, PnL tracking
│   ├── price_cache.py                 # _PriceCache: TTL price cache singleton
│   ├── resilient_price_engine.py      # ResilientPriceEngine: multi-source + Kalman
│   ├── risk_manager.py                # RiskManager: position limits + daily caps
│   └── strategies/
│       ├── __init__.py
│       └── mean_reversion.py          # MeanReversionStrategy: OU process signals
├── flash_loan_bot.py                   # Standalone flash-loan execution script
├── flashloan_terminal.py               # Interactive flash-loan terminal (TUI)
├── generate_wallet.py                  # Quick wallet generation utility
├── hinsdale/
│   ├── Cargo.lock                      # Rust package manifest
│   ├── Cargo.toml                      # Rust package manifest
│   ├── hinsdale.py                     # Python FFI wrapper for Rust library
│   └── src/
│       ├── cfg.rs                      # Control-flow graph builder
│       ├── decompiler.rs               # Top-level decompilation orchestrator
│       ├── defi.rs                     # DeFi-specific pattern recognition
│       ├── disasm.rs                   # EVM bytecode disassembler
│       ├── ffi.rs                      # PyO3 Python bindings
│       ├── lib.rs                      # Public API + HinsdaleReport struct
│       ├── main.rs                     # CLI entry-point (hinsdale-cli)
│       ├── mev.rs                      # MEV pattern detector
│       ├── opcodes.rs                  # EVM opcode table
│       ├── security.rs                 # Security vulnerability scanner
│       ├── signatures.rs               # Function selector database
│       ├── symbolic.rs                 # Symbolic execution engine
│       └── types.rs                    # Shared type definitions
├── hotswap/
│   ├── __init__.py
│   ├── controller.py                  # HotSwapController: watch + rebuild modules
│   └── loader.py                      # Cython/Python extension dynamic loader
├── intelligence/
│   ├── __init__.py
│   ├── autonomy.py                    # AgentLoop: autonomous trade decision loop
│   ├── memory.py                      # Memory: persistent KV store for agent state
│   ├── swarm_orchestrator.py          # SwarmOrchestrator: multi-agent coordination
│   └── trading_agent.py               # TradingAgent: full trading agent lifecycle
├── kernel/
│   ├── __init__.py
│   └── watchdog_kernel.py             # WatchdogKernel: process/service supervisor
├── LICENSE
├── LICENSES/
│   └── LicenseRef-Proprietary.txt
├── main.py                             # Primary FastAPI app (uvicorn entry-point)
├── Makefile                            # Dev task runner (lint, test, deploy, etc.)
├── nexus_arb/
│   ├── __init__.py
│   ├── algorithms/                    # Advanced trading algorithms (16 modules)
│   │   ├── bellman_ford.py            # Graph-based negative-cycle arb detection
│   │   ├── cma_es.py                  # CMA-ES evolutionary strategy optimiser
│   │   ├── dqn.py                     # Deep Q-Network RL agent
│   │   ├── genetic.py                 # Differential evolution optimiser
│   │   ├── gpr.py                     # Gaussian Process Regression
│   │   ├── lstm.py                    # LSTM sequence predictor
│   │   ├── market_making.py           # Avellaneda-Stoikov market-making model
│   │   ├── mcts.py                    # Monte Carlo Tree Search planner
│   │   ├── optimal_execution.py       # Almgren-Chriss optimal execution model
│   │   ├── pairs_trading.py           # Statistical pairs trading (cointegration)
│   │   ├── particle_filter.py         # Sequential Monte Carlo state estimator
│   │   ├── pca_arb.py                 # PCA-based statistical arbitrage
│   │   ├── ppo.py                     # Proximal Policy Optimization RL agent
│   │   ├── sac.py                     # Soft Actor-Critic RL agent
│   │   ├── thompson_sampling.py       # Thompson sampling multi-armed bandit
│   │   └── ukf.py                     # Unscented Kalman Filter
│   ├── bellman_ford.py                # Top-level Bellman-Ford scanner wrapper
│   ├── cma_es.py                      # Top-level BIPOP-CMA-ES with surrogate MLP
│   ├── flash_loan_executor.py         # FlashLoanExecutor: route + submit flash arb
│   ├── kalman_filter.py               # IMM-UKF Kalman filter (price smoothing)
│   ├── math/                          # Mathematical primitives (7 modules)
│   │   ├── black_scholes.py           # Black-Scholes options pricing + Greeks
│   │   ├── bonding_curve.py           # AMM bonding curve models
│   │   ├── cost_model.py              # Gas cost + slippage estimation models
│   │   ├── garch.py                   # GARCH(1,1) volatility model
│   │   ├── markov_chain.py            # Discrete Markov chain utilities
│   │   ├── position_sizing.py         # Kelly Criterion + Risk Parity sizers
│   │   └── queueing.py                # M/M/1 and M/D/1 queue theory models
│   ├── per_replay.py                  # Prioritised Experience Replay buffer
│   ├── ppo_agent.py                   # Recurrent PPO agent (GRU + ICM)
│   ├── regime_classifier.py           # RegimeClassifier: hidden Markov market states
│   ├── revenue/
│   │   ├── __init__.py
│   │   ├── flash_arb_engine.py        # FlashArbEngine: live arb + GARCH + Thompson
│   │   └── liquidation_scanner.py     # LiquidationScanner: Aave V3 health factors
│   ├── shapley_scorer.py              # ShapleyScorer: strategy attribution via Shapley
│   └── thompson_sampling.py           # HierarchicalThompsonSampler (top-level)
├── PRODUCTION_DEPLOYMENT_GUIDE.md
├── pytest.ini
├── requirements.txt
├── requirements-optional.txt
├── requirements-termux.txt
├── revenue_system/
│   ├── __init__.py
│   ├── chain_monitor_fixed.py         # ChainMonitor: multi-chain RPC health checks
│   ├── revenue_reconciliation.py      # RevenueReconciler: on-chain vs DB reconcile
│   └── revenue_recording.py           # SQLite revenue recording + daily summaries
├── scripts/
│   ├── __init__.py
│   ├── deploy_termux.sh               # Termux deployment helper script
│   ├── lint_alignment.py              # Lint: check module alignment conventions
│   ├── merkle_lint.py                 # Lint: Merkle proof integrity checker
│   └── smoke_test.py                  # Quick HTTP smoke test against running server
├── setup_cython.py                    # Cython extension build script
├── setup_wallet.py                    # Interactive wallet setup / import wizard
├── start_aureon.sh                    # Start aureon server (foreground)
├── start_aureon_full.sh               # Start full system (server + watchdog)
├── start_system.sh                    # System-wide service start script
├── stop_aureon.sh                     # Stop all aureon processes
├── TERMUX_FLASHLOAN_GUIDE.md
├── TERMUX_QUICK_REFERENCE.md
├── termux-dependencies.sh             # Install Termux system packages
├── termux-run.sh                      # Primary Termux interactive launcher
├── termux-setup.sh                    # Bootstrap Termux environment
├── termux-ssh.sh                      # Termux SSH tunnel setup
├── test_harness.py                    # Smoke/soak/stress HTTP test harness
├── tests/
│   ├── __init__.py
│   ├── conftest.py                    # pytest fixtures
│   ├── test_config.py                 # Tests for config.py
│   ├── test_database.py               # Tests for database.py
│   ├── test_integrity.py              # Tests for core/integrity.py
│   ├── test_memory.py                 # Tests for intelligence/memory.py
│   ├── test_price_cache.py            # Tests for engine/price_cache.py
│   ├── test_risk_manager.py           # Tests for engine/risk_manager.py
│   └── test_state_manager.py          # Tests for core/state_manager.py
├── tools.py                           # ToolRegistry: registered async tool functions
├── trade.py                           # CLI trade runner (paper or live)
├── vault/
│   ├── __init__.py
│   ├── wallet_config.py               # WalletConfig: wallet settings dataclass
│   └── wallet_manager.py              # load_wallet(), send_transaction() helpers
└── watchdog/
    ├── __init__.py                    # start_watchdog(), stop_watchdog(), health_snapshot()
    ├── agents/
    │   ├── __init__.py
    │   ├── base.py                    # WatchdogAgent abstract base class
    │   ├── db_agent.py                # DatabaseAgent: SQLite health monitor
    │   ├── file_agent.py              # FileAgent: Python syntax + hash integrity
    │   ├── process_agent.py           # ProcessAgent: OS process liveness checker
    │   ├── resource_agent.py          # ResourceAgent: CPU/RAM/disk monitor
    │   ├── service_agent.py           # ServiceAgent: HTTP endpoint health checker
    │   └── trade_agent.py             # TradeLoopAgent: trading loop heartbeat
    ├── config.py                      # Watchdog env-var config helpers
    ├── dashboard.py                   # FastAPI dashboard: health, events, healing
    ├── event_bus.py                   # EventBus: async pub/sub for watchdog events
    ├── healing/
    │   ├── __init__.py
    │   └── actions.py                 # HealingStrategy: escalating recovery actions
    ├── kernel.py                      # WatchdogKernel: scheduler + agent runner
    ├── mind/
    │   ├── __init__.py
    │   ├── consensus.py               # ConsensusEngine: multi-agent heal voting
    │   ├── core.py                    # MindCore: shared cognitive state hub
    │   ├── shard.py                   # AgentShard: per-agent observation buffer
    │   └── sync.py                    # SyncBridge / SharedMind: cross-agent sync
    └── registry.py                    # AgentRegistry: discover + register agents
```

---

## Top-Level Files

### `main.py`
**FastAPI application — primary HTTP entry-point.**

Exposes the full REST API for the AUREON autonomous agent. Bootstraps the database, memory, state manager, trading agent, and watchdog on startup. Run with: `uvicorn main:app --host 0.0.0.0 --port 8000`.

Key endpoints:
- `GET /` — Health check + system status
- `GET /agents` — List all registered agents
- `POST /agents` — Register a new agent
- `POST /tasks` — Dispatch a task to an agent
- `GET /tasks/{agent_id}` — List tasks for an agent
- `GET /memory` — Query persisted agent memories
- `POST /trade/start` — Start autonomous trading loop
- `POST /trade/stop` — Stop trading loop
- `GET /health` — Liveness + readiness probe

---

### `config.py`
**Centralised environment-variable configuration.**

Loads all runtime settings from `.env` via `python-dotenv`. Provides the module-level singleton `cfg` (instance of `_Config`).

**Class `_Config`**

| Field | Type | Default | Description |
|---|---|---|---|
| `RPC_URL` | `Optional[str]` | env | Ethereum JSON-RPC endpoint |
| `PRIVATE_KEY` | `Optional[str]` | env | Wallet private key (hex) |
| `WALLET_ADDRESS` | `Optional[str]` | env | Operator wallet address |
| `PROFIT_WALLET` | `Optional[str]` | env | Address to receive profits |
| `NETWORK` | `str` | `"sepolia"` | Active network name |
| `ALCHEMY_API_KEY` | `Optional[str]` | env | Alchemy API key (alternative to RPC_URL) |
| `CHAIN_ID` | `int` | `1` | EVM chain ID |
| `TRADE_SIZE_ETH` | `float` | `0.05` | Default trade size in ETH |
| `SCAN_INTERVAL` | `int` | `30` | Seconds between arb scans |
| `MIN_PROFIT_USD` | `float` | `0.01` | Minimum profit threshold |
| `FLASH_LOAN_AMOUNT_ETH` | `float` | `1.0` | Flash loan principal |
| `FLASH_LOAN_MIN_USD` | `float` | `50000` | Minimum flash loan in USD |
| `FLASH_LOAN_MAX_USD` | `float` | `500000000` | Maximum flash loan in USD |

| Method | Returns | Description |
|---|---|---|
| `is_live_ready()` | `bool` | True if RPC, private key, and wallet address are all set |
| `get_rpc_url()` | `str\|None` | Returns effective RPC URL (RPC_URL → ALCHEMY_API_KEY → None) |
| `validate_live()` | `None` | Raises `ValueError` if any live-trading variables are missing or placeholder |
| `validate_deploy()` | `None` | Raises `ValueError` if deployment variables are missing |
| `validate_flash_loan_amount(amount_usd)` | `None` | Raises `ValueError` if amount is outside [$50k, $500M] bounds |
| `flash_loan_amount_eth(eth_price)` | `float` | Converts FLASH_LOAN_AMOUNT_ETH to USD at given ETH price |

**Function `is_placeholder_key(key)`** — Returns `True` if a private key is a known test/placeholder key (Hardhat defaults, all-zeros, all-f).

---

### `database.py`
**Async SQLite persistence layer.**

Manages `agents` and `tasks` tables. Provides the module-level singleton `db`.

**Class `Database`**

| Method | Returns | Description |
|---|---|---|
| `initialize()` | `None` | Creates tables if they don't exist |
| `add_agent(agent_id, name, agent_type)` | `None` | Insert agent record; ignores duplicates |
| `get_agents()` | `list[dict]` | Return all agents ordered by creation time |
| `get_agent(agent_id)` | `dict\|None` | Return single agent or None |
| `add_task(agent_id, task_type, payload, task_id)` | `str` | Insert task, return its UUID |
| `update_task(task_id, status, result)` | `None` | Update task status and result payload |
| `get_tasks(agent_id, limit=100)` | `list[dict]` | Return most-recent tasks for agent (newest first) |
| `get_task(task_id)` | `dict\|None` | Return single task or None |

---

### `aave_flashloan.py`
**Standalone Aave V3 flash-loan execution script.**

Calls `Pool.flashLoan()` on Aave V3 (Sepolia by default). Requires a deployed receiver contract at `FLASH_RECEIVER_ADDRESS`. Uses `config.cfg` for all credentials and parameters.

Key functions:
- `execute_flash_loan(amount_wei, token_address, profit_wallet)` — Build and submit the flash-loan transaction; waits for receipt.

---

### `aureon_server.py`
**Full multi-agent FastAPI server (production variant).**

Includes a background scheduler, device info fingerprinting, and all agent/task endpoints. Designed to run as the primary AUREON server process.

**Classes:**
- `Config` — Inline config (RPC, keys, addresses)
- `AgentType(Enum)` — `TRADER | MONITOR | ANALYZER | EXECUTOR`
- `AgentStatus(Enum)` — `ACTIVE | IDLE | ERROR | STOPPED`
- `AgentConfig(BaseModel)` — Pydantic model for agent registration
- `TaskRequest(BaseModel)` — Pydantic model for task dispatch
- `Agent` — Mutable agent record with task queue
- `Orchestrator` — Routes tasks to registered agents; tracks agent registry

**Functions:**
- `device_info()` → `dict` — Returns OS, hostname, Python version, CPU count
- `monitor_system()` → `dict` — Snapshot of CPU, RAM, disk usage
- `file_manager(task)` → `dict|list` — List directory or write file based on task action
- `fetch_url(url)` → `dict` — Async HTTP GET with status and body
- `analyze_text(text)` → `dict` — Word count, sentence count, unique words, character count
- `scheduler()` → `None` — Background coroutine that sweeps idle agents every 30 s
- `lifespan(app)` — Startup: registers AUREON agent; populates initial task queue

**API Endpoints:**
- `GET /` — Status + agent count
- `GET /agents` — List all agents
- `POST /agents` — Register agent
- `POST /tasks` — Add task to agent queue

---

### `aureon_onthedl.py`
**Lightweight multi-agent FastAPI server.**

Minimal variant without scheduler or device fingerprinting. Suitable for Termux / resource-constrained environments.

**Functions:** same logical set as `aureon_server.py` minus `scheduler()` and `device_info()`.

---

### `blockchain_aureon.py`
**Blockchain-focused FastAPI server variant.**

Adds on-chain interaction capabilities (ETH balance check, contract calls, transaction submission) to the base server.

**Function `blockchain_task(payload)`** → `dict` — Dispatches blockchain sub-tasks: `get_balance`, `call_contract`, `send_transaction`, `deploy_contract`, `scan_arbitrage`.

---

### `check_balance.py`
**CLI: print ETH and ERC-20 token balances.**

- `_c(text, colour)` → `str` — ANSI colour wrapper for terminal output.
- Connects to configured RPC, reads ETH balance and token balances for USDC/USDT/WETH/DAI/WBTC.

---

### `compiler.py`
**CLI: Solidity contract compiler and deployer.**

Multi-strategy compilation (py-solc-x → native ARM solc → Remix API → embedded bytecode). Deploys to any EVM chain.

| Function | Description |
|---|---|
| `_require_profit_wallet()` → `list` | Returns constructor args list requiring PROFIT_WALLET env var |
| `_current_chain_id()` → `int` | Reads CHAIN_ID from cfg |
| `_require_aave_pool()` → `list` | Returns args with Aave pool address for current chain |
| `_require_aave_pool_and_router()` → `list` | Returns args with Aave pool + Uniswap router addresses |
| `_load_contract_source(filename)` → `str` | Reads Solidity source from `contracts/` directory |
| `compile_contract(name, cfg, chain_id)` → `dict` | Orchestrates compilation with fallback strategies; returns ABI + bytecode |
| `_try_solcx(name, source, version, runs)` → `dict\|None` | Attempt compilation via py-solc-x |
| `_try_arm_solc(name, source, version)` → `dict\|None` | Attempt compilation via native ARM solc binary |
| `_try_remix_api(name, source, version, runs)` → `dict\|None` | Attempt compilation via Remix CompilerService API |
| `_embedded_bytecode(name, chain_id)` → `dict` | Return pre-compiled bytecode fallback for known contracts |
| `deploy_contract(name, compiled, constructor_args, w3, account)` → `str` | Deploy contract; returns deployed address |
| `save_artifacts(name, compiled, address)` | Write ABI + address JSON to `artifacts/` |
| `_banner(w3, account)` | Print connection + balance header |
| `main()` | CLI entry: select contract, compile, deploy, patch `.env` |

---

### `flash_loan_bot.py`
**Standalone flash-loan execution bot.**

Simpler alternative to `aave_flashloan.py`. Reads config from environment, builds and signs the transaction.

- `execute_flash_loan(amount_wei, token_address, profit_wallet)` — Submit flash-loan transaction and print receipt.

---

### `flashloan_terminal.py`
**Interactive TUI for flash-loan operations.**

Terminal-based menu system for exploring, configuring, and executing flash loans without writing code.

| Class/Function | Description |
|---|---|
| `_c(text, colour)` | ANSI colour wrapper |
| `_load_wallet_address()` | Load wallet address from env/file |
| `_rpc_url()` | Return active RPC URL |
| `_chain_name()` | Human-readable chain name |
| `_flash_receiver()` | Return flash receiver contract address |
| `_has_private_key()` | True if PRIVATE_KEY is set and non-placeholder |
| `_banner()` | Print decorated terminal header |
| `_menu()` | Print menu options |
| `FlashLoanTerminal` | Main TUI class: connect, scan, estimate, simulate, execute flash loans |
| `_mask(url)` | Mask API key in URL for display |
| `interactive(terminal)` | REPL loop around FlashLoanTerminal |
| `main()` | Entry-point: build terminal, start REPL |

**`FlashLoanTerminal` key methods:**
- `connect()` — Establish Web3 connection
- `scan_opportunities()` — Scan Uniswap/Sushi for arb gaps
- `estimate_profit(amount, token)` — Estimate net profit after gas + premium
- `simulate(amount, token)` — Dry-run via `eth_call`
- `execute(amount, token)` — Sign and submit flash-loan transaction
- `show_status()` — Print wallet balance + connection info

---

### `generate_wallet.py`
**Quick wallet generation utility.**

Generates a new Ethereum wallet (private key + address) and prints it to stdout.

---

### `setup_wallet.py`
**Interactive wallet setup / import wizard.**

| Function | Description |
|---|---|
| `_save_wallet(address, private_key)` | Write `wallet.json` to disk |
| `_patch_env(address, private_key)` | Update `.env` file with new wallet values |
| `_validate_key(raw)` | Validate and normalise a hex private key |
| `generate_wallet()` | Generate fresh wallet and save |
| `import_wallet()` | Import wallet from user-supplied private key |
| `main()` | CLI menu: generate or import |

---

### `setup_cython.py`
**Cython extension build script.**

| Function | Description |
|---|---|
| `_remove_stale_artifacts()` → `int` | Delete `.so`/`.pyd` files from previous builds; returns count removed |
| `main()` | Invoke `cython` + `gcc` to compile extension modules |

---

### `trade.py`
**CLI trade runner.**

| Function | Description |
|---|---|
| `_c(text, colour)` → `str` | ANSI colour wrapper |
| `_load_wallet_address()` → `str` | Load wallet from env |
| `_banner(live, flash)` | Print mode-specific header |
| `run(live, flash)` | Run paper or live trading loop; optionally with flash loans |

---

### `tools.py`
**ToolRegistry: registered async tool functions.**

**Class `ToolRegistry`** — Dictionary-backed registry mapping tool names to async callables.

| Method | Description |
|---|---|
| `register(name, fn)` | Register a tool by name |
| `get(name)` | Return tool function or None |
| `list()` | Return list of all tool names |
| `call(name, **kwargs)` | Invoke a tool by name with keyword args |

**Built-in tools:**
- `tool_ping()` → `dict` — Returns `{"status": "ok", "timestamp": ...}`
- `tool_list_tools()` → `dict` — Returns `{"tools": [...]}`

---

### `test_harness.py`
**HTTP smoke/soak/stress test harness.**

| Class/Function | Description |
|---|---|
| `Metrics` | Dataclass tracking request count, errors, latency stats |
| `hit(client, method, url, m, **kwargs)` → `dict\|None` | Execute single HTTP request and update metrics |
| `smoke_test()` → `dict` | Run one pass through all critical endpoints |
| `soak_test(duration_s)` → `dict` | Send requests continuously for `duration_s` seconds |
| `stress_test(duration_s)` → `dict` | Concurrent load test with multiple async workers |
| `print_report(name, result)` | Print formatted test result to console |
| `main()` | CLI: run smoke → soak → stress in sequence |

---

## Module Reference

### `agents/`

#### `agents/watchdog_agent.py`

**Class `AgentWatchdog`**  
Per-process liveness monitor. Tracks a set of process PIDs and service URLs. Emits alerts when processes die or HTTP endpoints become unreachable.

| Method | Description |
|---|---|
| `register_process(pid, name)` | Add a PID to the monitored set |
| `register_service(url, name)` | Add an HTTP service URL to monitor |
| `check_all()` → `list[dict]` | Check all registered processes and services; return health snapshots |
| `start()` | Begin background monitoring loop |
| `stop()` | Gracefully stop monitoring loop |

---

### `aureon-gateway/`

#### `aureon-gateway/main.go`
**HTTP gateway proxy written in Go.**

Provides a lightweight HTTP reverse proxy / JSON API gateway that sits in front of the Python FastAPI server. Features:
- Request routing and forwarding to upstream services
- UUID-based request tracing
- Runtime info endpoint (`GET /info`)
- Signal-based graceful shutdown (SIGINT, SIGTERM)
- Thread-safe request registry with `sync.Mutex`

---

### `contracts/`

#### `contracts/FlashLoanArbitrage.sol`
Flash-loan arbitrage contract implementing Aave V3's `IFlashLoanSimpleReceiver`. On `executeOperation()` callback, executes a multi-hop swap route (Uniswap V3 → SushiSwap or vice-versa), repays the loan + 0.09% premium, and forwards net profit to the configured profit wallet.

#### `contracts/NexusFlashReceiver.sol`
General-purpose Nexus flash-loan receiver. Accepts arbitrary encoded swap steps (built by `engine/compiler/calldata_builder.py`), decodes and executes them atomically, then repays the Aave loan. Owned by deployer; profit forwarding to `PROFIT_WALLET`.

#### `contracts/LiquidationExecutor.sol`
On-chain liquidation executor. Receives a flash loan, calls Aave V3 `liquidationCall()` to seize collateral from an undercollateralized position, swaps the collateral for the borrowed asset on Uniswap V3, repays the flash loan, and sends remaining profit to the owner.

#### `contracts/interfaces/`
Minimal Solidity interfaces consumed by the contracts above:
- `IAaveV3Pool.sol` — `flashLoan()`, `flashLoanSimple()`, `liquidationCall()`
- `IBalancerVault.sol` — `flashLoan()` for Balancer protocol
- `ICurvePool.sol` — `exchange()` for Curve pools
- `IFlashLoanSimpleReceiver.sol` — `executeOperation()` callback interface
- `IUniswapV3Router.sol` — `exactInputSingle()`, `exactInput()` swap selectors

---

### `core/`

#### `core/integrity.py`
**SHA-256 binary integrity enforcement.**

**Function `_sha256(filepath)`** → `str` — Compute SHA-256 hex digest of a file.

**Class `IntegrityChecker`**

| Method | Description |
|---|---|
| `generate_manifest(paths)` → `dict` | Compute and return SHA-256 hashes for listed paths |
| `save_manifest(manifest, path)` | Persist manifest JSON to disk |
| `load_manifest(path)` → `dict\|None` | Load manifest from disk; return None if not found |
| `verify(manifest, paths)` → `list[str]` | Compare current hashes against manifest; return list of tampered files |
| `check_or_generate(critical_paths, manifest_path)` → `bool` | On first run: generate + save manifest. On subsequent runs: verify; return True if all pass |

---

#### `core/state_manager.py`
**Atomic, checksummed JSON state store.**

**Function `_checksum(data)`** → `str` — Return truncated SHA-256 of a string.

**Class `StateManager`**

| Method | Description |
|---|---|
| `__init__(path, auto_save_interval)` | Initialize; load existing state from `path` |
| `get(key, default)` | Thread-safe key lookup |
| `set(key, value)` | Thread-safe key write + checksummed save |
| `update(mapping)` | Bulk key update |
| `delete(key)` | Remove a key |
| `keys()` | Return all state keys |
| `snapshot()` → `dict` | Return full state copy |
| `clear()` | Wipe all state |
| `_save()` | Write state + checksum to JSON file atomically |
| `_load()` | Read and verify state from JSON file |

---

### `database/` (directory)

#### `database/revenue_schema.sql`
SQLite DDL for the revenue tracking system. Defines tables:
- `flash_arbitrage_trades` — Every executed flash-arb trade with profit, gas, timestamps
- `withdrawals` — Profit withdrawal records
- `chain_health` — Per-chain RPC health snapshots
- `rpc_diagnostics` — RPC latency + error logs

---

### `DL_SYSTEM/`

Autonomous quest / web automation sub-system. Separate package from the main trading engine.

#### `DL_SYSTEM/core/config_loader.py`
**Class `Config`** — Loads Galxe/Layer3 credentials, headless browser flags, and retry settings from environment.

#### `DL_SYSTEM/core/logger.py`
**Function `log_event(event)`** — Appends a JSON-serialised event record to the event log file with timestamp.

#### `DL_SYSTEM/core/orchestrator.py`
**Class `Orchestrator`**

| Method | Description |
|---|---|
| `register_agent(agent)` | Add agent to registry |
| `dispatch(task)` | Route task to the appropriate registered agent |
| `run_all(tasks)` | Execute a list of tasks sequentially |

#### `DL_SYSTEM/core/state_manager.py`
**Class `StateManager`** — In-memory key-value store for DL_SYSTEM runtime state.

#### `DL_SYSTEM/agents/task_agent.py`
**Class `TaskAgent`** — Pops tasks from a queue and executes them; records results back into state.

#### `DL_SYSTEM/agents/web_agent.py`
**Class `WebAgent` (v1)** — Synchronous HTTP fetch agent using `requests`. Parses JSON or HTML content.

#### `DL_SYSTEM/agents/web_agent_v2.py`
**Class `WebAgent` (v2)** — Enhanced agent with retry logic, session persistence, cookie handling, and optional Playwright browser automation.

#### `DL_SYSTEM/integrations/galxe.py`
**Function `run_galxe_task(task)`** — Authenticates to Galxe, completes the specified quest action (follow, tweet, verify on-chain), and records the result.

#### `DL_SYSTEM/integrations/layer3.py`
**Function `run_layer3_task(task)`** — Authenticates to Layer3, completes the specified quest, and records the result.

#### `DL_SYSTEM/main.py`
**Function `_run_loop(orchestrator)`** — Starts the DL_SYSTEM agent loop: reads task configuration, dispatches tasks via `orchestrator.run_all()`, sleeps for configured interval, repeats.

---

### `docs/`

#### `docs/INTEGRATION_GUIDE.txt`
Step-by-step guide for integrating the AUREON system with external services (Alchemy, Aave, Uniswap, custom wallets).

#### `docs/README_REVENUE_SYSTEM.md`
Architecture overview of the revenue tracking system: database schema, reconciliation flow, chain monitoring, and reporting.

---

### `engine/`

#### `engine/arbitrage/arbitrage_scanner.py`
**Class `ArbitrageScanner`**  
Scans Uniswap V3 (all three fee tiers: 500/3000/10000) and SushiSwap concurrently via `asyncio.gather()` for price divergences.

| Method | Description |
|---|---|
| `scan_async(token_in, token_out, amount)` → `list[ArbResult]` | Fetch prices from all 4 pools in parallel; return sorted opportunity list |
| `scan(token_in, token_out, amount)` → `list[ArbResult]` | Synchronous wrapper around `scan_async` |
| `best_opportunity(token_in, token_out, amount)` → `ArbResult\|None` | Return highest-profit opportunity or None if below threshold |

---

#### `engine/compiler/calldata_builder.py`
**ABI calldata encoder for multi-hop flash-loan routes.**

| Class | Description |
|---|---|
| `DEX(IntEnum)` | Enum: `UNISWAP_V3=0`, `SUSHISWAP=1`, `CURVE=2`, `BALANCER=3` |
| `SwapStep` | Dataclass: `dex`, `token_in`, `token_out`, `fee`, `pool_address` |
| `FlashLoanArbitrageCalldata` | Builds calldata for `FlashLoanArbitrage.sol` |
| `NexusFlashCalldataBuilder` | Builds calldata for `NexusFlashReceiver.sol` |

**Function `encode_steps(steps)`** → `bytes` — ABI-encode a list of `SwapStep` objects for the flash-loan receiver contract.

---

#### `engine/compiler/contract_registry.py`
**Contract specification registry with per-network address book.**

| Class/Function | Description |
|---|---|
| `ContractSpec` | Dataclass: name, source file, ABI, bytecode, constructor arg builder, per-chain addresses |
| `_load_source(filename)` → `str` | Read Solidity source from `contracts/` |
| `_network_addrs_or_raise(chain_id)` → `dict` | Return address map for chain_id; raise if unsupported |
| `get(name)` → `ContractSpec` | Look up a contract spec by name |
| `list_contracts()` → `list[str]` | All registered contract names |
| `network_name(chain_id)` → `str` | Human-readable network name for chain ID |

---

#### `engine/compiler/solidity_engine.py`
**NexusSolidityEngine — full compile + deploy pipeline.**

| Class | Description |
|---|---|
| `CompileResult` | Dataclass: ABI, bytecode, source hash, compiler version, optimisation runs |
| `NexusSolidityEngine` | High-level compile + deploy + verify orchestrator |

**`NexusSolidityEngine` key methods:**
- `compile(name)` → `CompileResult` — Try py-solc-x, ARM binary, Remix API, then embedded bytecode fallback
- `deploy(name, constructor_args, w3, account)` → `str` — Compile then deploy; return address
- `verify_on_etherscan(name, address, chain_id)` — Submit source to Etherscan for verification
- `save_artifacts(name, result, address)` — Write ABI + address to `artifacts/` directory

**Function `_keccak256(data)`** → `str` — Compute keccak256 hex digest.

---

#### `engine/dex/sushiswap.py`
**Class `SushiSwap`** — Interfaces with SushiSwap V2 factory + pair contracts.

| Method | Description |
|---|---|
| `get_pair(token_a, token_b)` → `str` | Return pair address from factory |
| `get_price(token_in, token_out, amount_in)` → `float` | Get spot price via `getReserves()` |
| `get_amounts_out(amount_in, path)` → `list[int]` | Simulate swap output amounts |

---

#### `engine/dex/uniswap_v3.py`
**Class `UniswapV3`** — Interfaces with Uniswap V3 pool contracts.

| Method | Description |
|---|---|
| `get_pool(token_a, token_b, fee)` → `str` | Return pool address from factory |
| `get_price(token_in, token_out, fee, amount_in)` → `float` | Read `slot0` sqrtPriceX96 and decode |
| `quote_exact_input(amount_in, path)` → `int` | Simulate multi-hop swap via Quoter contract |

---

#### `engine/dex/liquidity_monitor.py`
**Class `LiquidityMonitor`** — Tracks pool liquidity depth for slippage estimation.

| Method | Description |
|---|---|
| `register_pool(address, dex)` | Add pool to monitoring set |
| `get_liquidity(address)` → `int` | Return current liquidity tick for a pool |
| `estimate_slippage(address, amount)` → `float` | Estimate slippage for given trade size |

---

#### `engine/execution/executor.py`
**Class `Executor`** — Top-level trade execution dispatcher.

| Method | Description |
|---|---|
| `__init__(portfolio, risk_manager, w3, account)` | Configure paper or live execution context |
| `execute_trade(signal)` → `TxReceipt\|None` | Apply risk checks then route to swap executor or paper trade |
| `paper_trade(signal)` | Record hypothetical trade in portfolio without submitting tx |

---

#### `engine/execution/swap_executor.py`
**Class `SwapExecutor`** — Builds and submits on-chain token swaps.

| Method | Description |
|---|---|
| `approve_token(token, spender, amount)` → `TxReceipt` | Submit ERC-20 `approve()` transaction |
| `swap_exact_input(path, amount_in, min_out, recipient)` → `TxReceipt` | Execute `exactInput()` on Uniswap V3 router |
| `swap_sushiswap(path, amount_in, min_out, recipient)` → `TxReceipt` | Execute `swapExactTokensForTokens()` on SushiSwap |

---

#### `engine/execution/web3_executor.py`
**Class `Web3Executor`** — Low-level transaction builder and broadcaster.

| Method | Description |
|---|---|
| `build_tx(to, data, value, gas_limit)` → `dict` | Assemble EIP-1559 transaction dict |
| `sign_and_send(tx)` → `str` | Sign with private key and submit; return tx hash |
| `wait_for_receipt(tx_hash, timeout)` → `dict` | Poll for mining confirmation |

---

#### `engine/mainnet/alchemy_client.py`
**Class `AlchemyClient`** — Multi-URL Web3 provider with automatic failover.

| Method | Description |
|---|---|
| `_build_w3()` | Construct Web3 instance for current URL |
| `_rotate_url()` | Advance to next RPC URL in list |
| `w3` (property) | Current Web3 instance |
| `is_alchemy` (property) | True if URL matches Alchemy pattern |
| `get_base_fee()` → `int` | Return `baseFeePerGas` from pending block (with retry + failover) |
| `get_balance(address)` → `float` | Return ETH balance in ether (with retry + failover) |
| `call(fn, *args)` → `Any` | Call any web3.eth method with retry + failover |

**Function `_env_fallback_urls()`** → `list[str]` — Parse `RPC_FALLBACK_URLS` from environment (comma-separated).

---

#### `engine/mainnet/rpc_retry.py`
**Function `rpc_retry(max_attempts, min_wait, max_wait)`** — Decorator that retries a function with exponential back-off (using `tenacity`) on RPC errors (`ConnectionError`, `TimeoutError`, `ValueError`).

---

#### `engine/mainnet/transaction_manager.py`
**Transaction lifecycle manager for mainnet.**

| Class | Description |
|---|---|
| `TransactionReverted` | Exception for EVM reverts (status == 0) |
| `ConfirmationTimeout` | Exception when tx is not mined within timeout |
| `TxReceipt` | Structured dataclass: hash, status, gas_used, block_number, contract_address |
| `TransactionManager` | Full nonce management, gas estimation, EIP-1559 fee bumping, confirmation |

**`TransactionManager` key methods:**
- `sync_nonce()` — Force on-chain nonce re-read
- `build_tx(to, data, value, gas_limit)` → `dict` — EIP-1559 tx with nonce + gas
- `send(tx)` → `str` — Sign and broadcast; return tx hash
- `wait(tx_hash, timeout)` → `TxReceipt` — Poll for receipt
- `send_and_wait(tx)` → `TxReceipt` — Combined send + wait
- `bump_gas(tx, multiplier)` → `dict` — Rebuild tx with higher tip for re-submission
- `_parse_receipt(receipt)` → `TxReceipt` — Convert raw dict to `TxReceipt`; raise on revert

---

#### `engine/market_data.py`
**Class `MarketData`** — CoinGecko price fetcher.

| Method | Description |
|---|---|
| `fetch_price(token_id)` → `float` | HTTP GET to CoinGecko `/simple/price`; raise on HTTP error |
| `fetch_prices(token_ids)` → `dict[str, float]` | Batch price fetch for multiple tokens |
| `eth_price()` → `float` | Shortcut for `fetch_price("ethereum")` |
| `token_price(symbol)` → `float` | Look up CoinGecko ID from symbol then fetch |

---

#### `engine/performance_metrics.py`
**Pure-function performance analytics library.**

| Function | Description |
|---|---|
| `returns_from_equity(equity)` → `list[float]` | Arithmetic period returns from NAV curve |
| `sharpe_ratio(returns, rf, periods)` → `float` | Annualised Sharpe ratio |
| `sortino_ratio(returns, rf, periods)` → `float` | Annualised Sortino ratio (downside only) |
| `max_drawdown(equity)` → `float` | Maximum peak-to-trough fraction |
| `win_rate(returns)` → `float` | Fraction of strictly positive periods |
| `profit_factor(returns)` → `float` | Gross gains / gross losses |
| `calmar_ratio(equity, periods)` → `float` | Annualised return / max drawdown |
| `historical_var(returns, confidence)` → `float` | Historical Value-at-Risk |
| `historical_cvar(returns, confidence)` → `float` | Expected Shortfall (CVaR) |
| `performance_summary(equity, rf, periods)` → `dict` | Bundle of all metrics above |

---

#### `engine/portfolio.py`
**Class `Portfolio`** — NAV, equity curve, and PnL tracker.

| Method | Description |
|---|---|
| `record_trade(side, size, entry_price, exit_price, gas_usd)` | Log a completed trade and update running PnL |
| `current_value(eth_price)` → `float` | Current USD portfolio value |
| `equity_curve()` → `list[tuple]` | Time-series of (timestamp, usd_value) |
| `pnl()` → `float` | Total realised PnL in USD |
| `trade_history()` → `list[dict]` | All recorded trades |
| `equity_values()` → `list[float]` | NAV values only (for RiskManager/metrics) |
| `last_eth_price()` → `float\|None` | Last known ETH price from trade history |

---

#### `engine/price_cache.py`
**Class `_PriceCache`** — TTL in-memory price cache singleton.

| Method | Description |
|---|---|
| `get(token, fetcher, ttl)` → `float` | Return cached price or call `fetcher()` on miss |
| `invalidate(token)` | Force next call to refetch |
| `peek(token)` → `float\|None` | Return cached value without triggering fetch |
| `stats()` → `dict` | Return hit/miss counts |
| `set_ttl(token, ttl)` | Adjust TTL per-token at runtime |

---

#### `engine/resilient_price_engine.py`
**Class `ResilientPriceEngine`** — Multi-source price oracle with circuit breaker and Kalman smoothing.

Sources tried in order: Alchemy/Web3 on-chain → Uniswap V3 → SushiSwap → CoinGecko → fallback.

| Class | Description |
|---|---|
| `_CircuitBreaker` | Trips after N consecutive failures; resets after cool-down period |
| `ResilientPriceEngine` | Orchestrates price sources, applies circuit breaker, smooths with IMM-UKF |

**`ResilientPriceEngine` key methods:**
- `get_price(token)` → `float` — Try each source in turn; return smoothed price
- `_kalman_smooth(observations)` → `dict` — Apply IMM-UKF; add `kalman_filtered` key
- `_select_reference(observations)` — Choose deterministic reference price for Kalman init
- `_lazy_dex_clients()` — Lazily import UniswapV3/SushiSwap only when needed

**Function `_safe_float_env(key, default)`** → `float` — Parse float from env var with fallback.

---

#### `engine/risk_manager.py`
**Class `RiskManager`** — Position limits and daily trade caps.

| Method | Description |
|---|---|
| `_today()` → `int` | Current UTC date as integer YYYYMMDD |
| `_maybe_reset()` | Auto-reset daily counter at midnight UTC |
| `check(signal)` → `tuple[bool, str]` | Validate a trade signal against all risk limits; return (pass, reason) |
| `record_trade()` | Increment daily trade counter |
| `reset_daily()` | Manually reset daily counter |
| `daily_count` (property) | Current daily trade count |
| `snapshot()` → `dict` | Full risk state snapshot |

---

#### `engine/strategies/mean_reversion.py`
**Class `MeanReversionStrategy`** — Ornstein-Uhlenbeck mean-reversion signal generator.

| Method | Description |
|---|---|
| `_estimate_phi(prices)` → `float` | OLS AR(1) coefficient estimate |
| `fit(prices)` | Estimate OU parameters (phi, mu, sigma) from price history |
| `signal(prices)` → `float` | Return z-score of current price vs OU mean; >threshold = short, <-threshold = long |
| `is_stationary(prices)` → `bool` | ADF test for stationarity |

---

### `hinsdale/`

**Rust EVM decompiler with Python FFI bindings.**

A high-performance EVM bytecode analysis library compiled to a native shared library (`cdylib`) with optional Python extension via PyO3.

#### `hinsdale/src/` (Rust modules)

| Module | Description |
|---|---|
| `opcodes.rs` | Complete EVM opcode table with gas costs and stack effects |
| `disasm.rs` | Linear-sweep disassembler: bytecode → `Instruction` list |
| `cfg.rs` | Control-flow graph builder: instructions → basic blocks + edges |
| `symbolic.rs` | Symbolic execution engine: tracks stack/memory/storage symbolically |
| `decompiler.rs` | Top-level orchestrator: disasm → CFG → symbolic → decompiled output |
| `signatures.rs` | 4-byte function selector database lookup |
| `security.rs` | Vulnerability scanner: reentrancy, unprotected selfdestruct, tx.origin auth, etc. |
| `defi.rs` | DeFi-specific pattern recognition: AMM invariants, flash-loan patterns, oracle manipulation |
| `mev.rs` | MEV pattern detector: sandwich attacks, frontrunning, backrunning signatures |
| `types.rs` | Shared type definitions: `Address`, `Bytes32`, `U256`, `Instruction`, `Block`, etc. |
| `ffi.rs` | PyO3 bindings: `decompile_bytecode(hex_str)` → `HinsdaleReport` as JSON |
| `lib.rs` | Public API + `HinsdaleReport` struct (metadata, blocks, security, defi, mev) |
| `main.rs` | CLI: read bytecode from file or stdin, print JSON report |

#### `hinsdale/hinsdale.py`
Python FFI wrapper. Imports the native `hinsdale` extension (or falls back to stub). Exposes `decompile(hex_bytecode)` → `dict`.

---

### `hotswap/`

#### `hotswap/loader.py`
**Dynamic Cython/Python extension loader.**

| Function | Description |
|---|---|
| `extension_available(module_name)` → `bool` | Check if `.so`/`.pyd` exists for module |
| `safe_import(module_name)` → `Any` | Import module; return None on failure |
| `reload_extension(module_name)` → `bool` | Force reload of already-loaded module |
| `load_with_fallback(cython_module, python_fallback)` → `Any` | Try Cython extension first, fall back to pure Python |

---

#### `hotswap/controller.py`
**HotSwapController — file-system watcher with automatic rebuild.**

| Class | Description |
|---|---|
| `_WatchTarget` | Dataclass: module path, last mtime, rebuild command |
| `_CythonRebuilder` | Runs `cython + gcc` to rebuild a `.pyx` file |
| `_RustRebuilder` | Runs `cargo build --release` to rebuild a Rust crate |
| `HotSwapController` | Polls watched targets; triggers appropriate rebuilder on mtime change |

**`HotSwapController` methods:**
- `watch(path, rebuilder_type)` — Register a path for watching
- `start()` — Begin polling loop in background thread
- `stop()` — Gracefully stop polling
- `force_rebuild(module_name)` — Manually trigger rebuild

**Helper functions:**
- `_mtime(path)` → `float` — Return file modification time
- `_run(cmd, cwd)` → `CompletedProcess` — Run subprocess and log output

---

### `intelligence/`

#### `intelligence/memory.py`
**Class `Memory`** — Persistent key-value store backed by SQLite.

| Method | Description |
|---|---|
| `set(key, value, namespace)` | Upsert a record; value is JSON-serialised |
| `get(key, namespace)` → `Any\|None` | Retrieve and deserialise a value |
| `delete(key, namespace)` | Remove a record |
| `list(namespace, prefix)` → `list[str]` | List keys matching optional prefix |
| `search(query, namespace)` → `list[dict]` | Full-text search over values |
| `clear(namespace)` | Delete all records in a namespace |

---

#### `intelligence/autonomy.py`
**Class `AgentLoop`** — Autonomous trading decision loop.

Runs a continuous `while True` cycle: fetch prices → scan arb opportunities → evaluate signals → check risk → execute trades → record results → sleep.

| Method | Description |
|---|---|
| `start()` | Begin the async agent loop |
| `stop()` | Set stop flag and await loop exit |
| `step()` → `dict` | Execute one full iteration; return action summary |
| `is_running` (property) | True if loop is active |

---

#### `intelligence/swarm_orchestrator.py`
**Class `SwarmOrchestrator`** — Multi-agent coordination layer.

Manages a pool of `TradingAgent` instances. Distributes market opportunities across agents, aggregates signals using ensemble voting, and applies portfolio-level risk constraints.

| Method | Description |
|---|---|
| `register_agent(agent)` | Add a trading agent to the swarm |
| `broadcast(market_state)` | Send current market state to all agents |
| `collect_signals()` → `list[Signal]` | Gather signals from all agents |
| `vote(signals)` → `Signal\|None` | Ensemble vote: majority wins, weighted by Sharpe |
| `run_cycle(market_state)` → `dict` | Full broadcast → collect → vote cycle |

**Function `build_orchestrator(registry)`** → `SwarmOrchestrator` — Instantiate orchestrator and register all agents from `registry`.

---

#### `intelligence/trading_agent.py`
**Full trading agent lifecycle management.**

| Enum/Class | Description |
|---|---|
| `Strategy(Enum)` | `ARBITRAGE \| MEAN_REVERSION \| MOMENTUM \| MARKET_MAKING \| FLASH_LOAN` |
| `Chain(Enum)` | `MAINNET \| SEPOLIA \| POLYGON \| ARBITRUM \| OPTIMISM` |
| `Token(Enum)` | `ETH \| WETH \| USDC \| USDT \| DAI \| WBTC` |
| `AgentStatus(Enum)` | `IDLE \| RUNNING \| PAUSED \| ERROR \| STOPPED` |
| `TradingAgentConfig` | Pydantic config: strategy, chain, tokens, risk params, RPC, keys |
| `TradingAgent` | Full agent: initialise→scan→signal→execute→record lifecycle |
| `AgentRegistry` | Thread-safe registry mapping agent IDs to `TradingAgent` instances |

**Function `generate_wallet()`** → `dict` — Generate fresh Ethereum wallet; return `{address, private_key}`.

**`TradingAgent` key methods:**
- `start()` / `stop()` / `pause()` / `resume()` — Lifecycle controls
- `scan_opportunities()` → `list[dict]` — Scan configured DEXs for arb gaps
- `evaluate_signal(opportunity)` → `Signal\|None` — Apply strategy logic to opportunity
- `execute_signal(signal)` → `TxReceipt\|None` — Submit trade via executor
- `get_status()` → `dict` — Return full agent status snapshot
- `get_performance()` → `dict` — Return Sharpe, PnL, win rate, drawdown

---

### `kernel/`

#### `kernel/watchdog_kernel.py`
**Class `WatchdogKernel`** — Process and service supervisor kernel.

Monitors a set of registered processes and HTTP services. On failure, escalates through recovery actions (restart → restart with delay → alert → shutdown).

| Method | Description |
|---|---|
| `register_process(pid, name, restart_cmd)` | Add process to supervision |
| `register_service(url, name)` | Add HTTP service to supervision |
| `start()` | Begin supervision loop |
| `stop()` | Gracefully stop supervision |
| `health()` → `dict` | Current health snapshot of all supervised targets |

**Function `_setup_signals(kernel, loop)`** — Register SIGINT/SIGTERM handlers to cleanly stop the kernel.

**Async function `_main()`** — Entry-point: build kernel, register all configured targets, run until signal.

---

### `nexus_arb/`

Advanced arbitrage engine with ML-powered signal generation and mathematical modelling.

#### `nexus_arb/bellman_ford.py`

| Class | Description |
|---|---|
| `ArbRoute` | Dataclass: token path, exchange path, profit_bps, amount |
| `EdgeCache` | Time-stamped price graph edge cache with TTL expiry |
| `BellmanFordScanner` | Builds exchange rate graph; detects negative-weight cycles = profitable arb routes |

---

#### `nexus_arb/cma_es.py`

| Class | Description |
|---|---|
| `OptimResult` | Dataclass: best params, best fitness, generations, evaluations |
| `_SurrogateMLP` | Lightweight MLP for surrogate-assisted fitness approximation |
| `BIPOPCMAESOptimiser` | BIPOP-CMA-ES: restarts with alternating population sizes to escape local optima |

---

#### `nexus_arb/flash_loan_executor.py`
**Class `FlashLoanExecutor`** — Orchestrates end-to-end flash loan arbitrage.

| Method | Description |
|---|---|
| `find_route(token, amount)` → `ArbRoute\|None` | Use BellmanFordScanner to find profitable route |
| `estimate_profit(route)` → `float` | Subtract gas + premium from gross profit |
| `execute(route)` → `TxReceipt\|None` | Build calldata, submit flash loan transaction |

**Function `_resolve_token_address(symbol)`** → `str` — Look up ERC-20 address for token symbol on configured chain.

---

#### `nexus_arb/kalman_filter.py`
**Class `IMMState`** — State vector for Interacting Multiple Models filter.

**Class `KalmanFilter`** — IMM-UKF price filter combining constant-velocity and random-walk models.

| Method | Description |
|---|---|
| `update(price, timestamp)` | Ingest new observation |
| `predict()` → `float` | Return next-step filtered price estimate |
| `smoothed()` → `float` | Current IMM-blended state estimate |
| `uncertainty()` → `float` | Current state covariance (price uncertainty) |

---

#### `nexus_arb/ppo_agent.py`
**Recurrent PPO agent with GRU memory and intrinsic curiosity (ICM).**

| Class | Description |
|---|---|
| `GRUCell` | Manual GRU cell (NumPy implementation) |
| `Linear` | Affine layer with optional activation |
| `ICM` | Intrinsic Curiosity Module: forward + inverse models for exploration bonus |
| `ActorCritic` | Policy + value network sharing GRU encoder |
| `Transition` | Named tuple: state, action, log_prob, value, reward, done |
| `RecurrentPPOAgent` | Full PPO implementation with clipped surrogate + entropy regularization |
| `PPOAgent` | Subclass with trading-specific action/observation adapters |

---

#### `nexus_arb/per_replay.py`
**Prioritised Experience Replay buffer.**

| Class | Description |
|---|---|
| `SumTree` | Binary sum-tree for O(log n) priority sampling |
| `PERBuffer` | Prioritised replay buffer using SumTree; supports importance-sampling weights |

---

#### `nexus_arb/regime_classifier.py`
**Class `RegimeResult`** — Dataclass: regime label, confidence, transition probability.

**Class `RegimeClassifier`** — Hidden Markov Model (Gaussian emissions) for market regime detection (trending/ranging/volatile).

| Method | Description |
|---|---|
| `fit(returns)` | Baum-Welch EM to estimate HMM parameters |
| `predict(returns)` → `RegimeResult` | Viterbi decoding for current regime |
| `transition_matrix()` → `np.ndarray` | Return estimated state transition matrix |

---

#### `nexus_arb/shapley_scorer.py`
**Class `ShapleyScorer`** — Strategy attribution via Shapley values.

| Method | Description |
|---|---|
| `add_result(strategy, profit)` | Record a trade result for a strategy |
| `compute_shapley()` → `dict[str, float]` | Compute Shapley values for all registered strategies |
| `rank_strategies()` → `list[tuple]` | Return strategies sorted by Shapley attribution |

---

#### `nexus_arb/thompson_sampling.py`
**Class `ArmStats`** — Beta distribution parameters (alpha, beta) for one strategy arm.

**Class `HierarchicalThompsonSampler`** — Hierarchical Thompson Sampling: top-level bandit selects strategy family; child bandit selects parameter variant.

| Method | Description |
|---|---|
| `select()` → `str` | Sample from Beta posteriors and return arm with highest draw |
| `update(arm, reward)` | Update Beta parameters after observing reward |
| `arm_stats()` → `dict` | Return mean and variance for all arms |

---

#### `nexus_arb/algorithms/`

| Module | Key Class(es) | Description |
|---|---|---|
| `bellman_ford.py` | `BellmanFordArb`, `PoolPrice`, `ArbitrageOpportunity` | Graph-based negative-cycle arbitrage detection with multi-pool edge construction |
| `cma_es.py` | `CMAES`, `OptimResult` | CMA-ES parameter optimiser for strategy hyperparameter tuning |
| `dqn.py` | `DeepQNetwork`, `_Linear` | Deep Q-Network with experience replay and target network |
| `genetic.py` | `DifferentialEvolution` | Differential evolution for combinatorial strategy optimisation |
| `gpr.py` | `GaussianProcessRegressor`, `Kernel` | GP regression with RBF/Matérn kernels for return forecasting |
| `lstm.py` | `LSTMPredictor` | Multi-layer LSTM (NumPy) for price sequence prediction |
| `market_making.py` | `AvellanedaStoikov`, `Quote` | Avellaneda-Stoikov stochastic control market-making with inventory risk |
| `mcts.py` | `MCTSPlanner`, `MCTSNode` | MCTS with UCB1 exploration for discrete trading decision trees |
| `optimal_execution.py` | `AlmgrenChriss`, `ExecutionSchedule` | Almgren-Chriss optimal execution for large-order TWAP/VWAP slicing |
| `pairs_trading.py` | `PairsTrader`, `SpreadState`, `Signal` | Cointegrated pairs trading: ADF test + OU spread signals |
| `particle_filter.py` | `ParticleFilter`, `ParticleState` | Sequential Monte Carlo for latent state tracking (volatility regime) |
| `pca_arb.py` | `PCAArbitrage`, `PCASignal` | PCA factor model: trade residuals orthogonal to market factors |
| `ppo.py` | `TradingPolicy`, `PPOResult` | PPO with clipped surrogate loss + GAE advantage estimation |
| `sac.py` | `SoftActorCritic`, `_MLP` | SAC with entropy regularisation for continuous action space trading |
| `thompson_sampling.py` | `ThompsonSamplingBandit`, `ArmStats` | Beta-Bernoulli Thompson sampling for strategy selection |
| `ukf.py` | `UnscentedKalmanFilter`, `UKFState` | UKF sigma-point filter for nonlinear price dynamics estimation |

---

#### `nexus_arb/math/`

| Module | Key Class(es) | Description |
|---|---|---|
| `black_scholes.py` | `BlackScholes`, `Greeks` | Closed-form BS pricing for calls/puts; delta, gamma, vega, theta, rho |
| `bonding_curve.py` | `BondingCurve`, `BondingCurveType` | Constant-product, constant-sum, and Bancor bonding curve models |
| `cost_model.py` | `GasCostModel`, `SlippageModel`, `GasEstimate` | Gas cost estimation + power-law slippage models |
| `garch.py` | `GARCHVolatility` | GARCH(1,1) MLE fit + rolling volatility forecast |
| `markov_chain.py` | `MarkovChain` | Discrete Markov chain: stationary distribution, n-step transition, entropy |
| `position_sizing.py` | `KellyCriterion`, `RiskParity` | Full/fractional Kelly sizing; risk-parity equal-volatility allocation |
| `queueing.py` | `MM1Queue`, `MD1Queue`, `QueueMetrics` | M/M/1 and M/D/1 queue theory for order flow and latency modelling |

---

#### `nexus_arb/revenue/`

#### `nexus_arb/revenue/flash_arb_engine.py`
**Class `FlashArbEngine`** — Live flash-arb with integrated GARCH + Thompson Sampling.

| Class | Description |
|---|---|
| `ArbOpportunity` | Dataclass: token_in, token_out, dex_buy, dex_sell, amount, gross_profit_usd |
| `_PriceCache` | Internal TTL cache for DEX prices |
| `_GARCH` | Inline GARCH(1,1) for volatility-adjusted position sizing |
| `_ThompsonSampler` | Beta-Thompson for DEX pair selection |
| `FlashArbEngine` | Orchestrates scanning → sizing → execution → recording |

**`FlashArbEngine` key methods:**
- `scan()` → `list[ArbOpportunity]` — Scan all configured token pairs across DEXs
- `size_position(opp, volatility)` → `float` — Kelly-fraction adjusted for GARCH vol
- `execute(opp)` → `TxReceipt\|None` — Submit flash loan and record outcome
- `run_forever()` — Main loop: scan → select → execute → sleep

---

#### `nexus_arb/revenue/liquidation_scanner.py`
**Class `LiquidationScanner`** — Scans Aave V3 borrowers for undercollateralized positions.

| Class | Description |
|---|---|
| `LiquidationOpportunity` | Dataclass: user, collateral_asset, debt_asset, health_factor, profit_estimate |
| `LiquidationResult` | Dataclass: tx_hash, profit_usd, gas_usd, net_profit_usd |
| `LiquidationScanner` | Queries `getUserAccountData()` for tracked users; ranks by profit potential |

**`LiquidationScanner` key methods:**
- `add_user(address)` — Register user for monitoring
- `scan()` → `list[LiquidationOpportunity]` — Return all liquidatable positions sorted by profit
- `execute(opp)` → `LiquidationResult\|None` — Trigger flash-loan liquidation

---

### `revenue_system/`

#### `revenue_system/revenue_recording.py`
**SQLite revenue recording functions.**

| Function | Description |
|---|---|
| `find_database(base_dir)` → `Path` | Locate or create the revenue SQLite database |
| `_init_database(db_path)` | Create all revenue tables via schema SQL |
| `_connect(base_dir)` → `Connection` | Open connection, initialise if needed |
| `record_flash_arbitrage(...)` → `str` | Insert a flash-arb trade record; return row ID |
| `record_withdrawal(...)` → `str` | Insert a withdrawal record |
| `record_chain_health(...)` | Insert chain health snapshot |
| `record_rpc_diagnostic(...)` | Insert RPC diagnostic record |
| `get_daily_summary(date)` → `dict` | Aggregate trades + withdrawals for a UTC date |
| `get_total_net_profit()` → `float` | Sum of all net profits in database |

---

#### `revenue_system/chain_monitor_fixed.py`
**Multi-chain RPC health monitor.**

| Class | Description |
|---|---|
| `ChainConfig` | Dataclass: chain_id, name, rpc_urls, block_time, expected_block_range |
| `HealthResult` | Dataclass: chain, block_number, latency_ms, is_syncing, peer_count, status |
| `ChainMonitor` | Polls configured chains; records health snapshots; emits alerts on degradation |

**`ChainMonitor` key methods:**
- `add_chain(config)` — Register a chain for monitoring
- `check_chain(chain_config)` → `HealthResult` — Single health check
- `run_forever()` — Continuous polling loop with configurable interval
- `latest_health()` → `dict[str, HealthResult]` — Most recent health per chain

---

#### `revenue_system/revenue_reconciliation.py`
**On-chain vs database revenue reconciliation.**

| Class | Description |
|---|---|
| `AssetBalance` | Dataclass: asset symbol, on-chain balance, db-recorded balance, discrepancy |
| `ReconciliationReport` | Dataclass: timestamp, assets, total_discrepancy_usd, status |
| `ChainConfig` | Extended chain configuration for reconciliation (tokens, explorer URLs) |
| `RevenueReconciler` | Fetches on-chain balances, queries DB net withdrawals, computes discrepancies |

**Functions:**
- `_jsonrpc(url, method, params)` → `Any` — Raw JSON-RPC helper
- `_get_eth_balance(rpc, address)` → `float` — ETH balance via `eth_getBalance`
- `_get_token_balance(rpc, token, address)` → `float` — ERC-20 balance via `balanceOf`
- `fetch_on_chain_balances(chains, address)` → `dict` — Multi-chain balance fetch
- `_get_db_net_withdrawals(db_path, start, end)` → `dict` — Sum withdrawals from DB
- `reconcile(chains, db_path, address)` → `ReconciliationReport` — Full reconcile cycle
- `main(db_path, chains, projects)` — CLI entry-point for scheduled reconciliation

---

### `scripts/`

| File | Description |
|---|---|
| `deploy_termux.sh` | Automates package install + repo setup on Termux Android |
| `lint_alignment.py` | Checks that import aliases, class names, and module exports follow project conventions |
| `merkle_lint.py` | Verifies Merkle proof structures in configuration files for integrity |
| `smoke_test.py` | Sends a quick HTTP request to each critical endpoint and reports pass/fail |

---

### `tests/`

| File | What It Tests |
|---|---|
| `conftest.py` | Shared pytest fixtures (temp DB paths, mock Web3, mock config) |
| `test_config.py` | `_Config`: env loading, validation, placeholder key detection, RPC URL derivation |
| `test_database.py` | `Database`: agent CRUD, task CRUD, concurrent access |
| `test_integrity.py` | `IntegrityChecker`: manifest generation, verify pass, tamper detection |
| `test_memory.py` | `Memory`: set/get/delete/search/namespace isolation |
| `test_price_cache.py` | `_PriceCache`: cache hit, miss, TTL expiry, invalidation, stats |
| `test_risk_manager.py` | `RiskManager`: position limits, daily cap, midnight reset, snapshot |
| `test_state_manager.py` | `StateManager`: atomic writes, checksum verification, concurrent access |

---

### `vault/`

#### `vault/wallet_config.py`
**Class `WalletConfig`** — Wallet settings dataclass.

Fields: `address`, `private_key`, `network`, `rpc_url`, `chain_id`. Validates that address is checksummed EIP-55 format.

---

#### `vault/wallet_manager.py`

**Function `load_wallet()`** → `dict`  
Load wallet credentials from `wallet.json` (falling back to `.env`). Returns `{address, private_key, network}`. Raises `FileNotFoundError` if neither source is available.

**Function `send_transaction(w3, account, to, data, value, gas_limit)`** → `str`  
Build, sign, and send an EIP-1559 transaction. Returns the transaction hash. Applies gas fee buffer from `config.cfg`.

---

### `watchdog/`

Self-healing system monitor. Runs as a parallel service alongside the main trading engine.

#### `watchdog/__init__.py`
Public convenience API:
- `start_watchdog()` — Initialize and start the watchdog kernel
- `stop_watchdog()` — Gracefully stop all watchdog agents and kernel
- `health_snapshot()` → `dict` — Return current health of all monitored targets

---

#### `watchdog/event_bus.py`
**Async pub/sub bus for watchdog events.**

| Class | Description |
|---|---|
| `EventSeverity(Enum)` | `DEBUG \| INFO \| WARNING \| ERROR \| CRITICAL` |
| `EventType(Enum)` | `HEALTH_CHECK \| ALERT \| HEAL_ATTEMPT \| HEAL_SUCCESS \| HEAL_FAILURE \| THRESHOLD_BREACH \| AGENT_REGISTERED \| AGENT_DEREGISTERED` |
| `WatchdogEvent` | Dataclass: type, severity, agent_id, message, metadata, timestamp |
| `EventBus` | Async pub/sub: `subscribe(handler)`, `publish(event)`, `history(n)` |

---

#### `watchdog/kernel.py`
**Class `WatchdogKernel`** — Scheduler and agent runner.

Runs all registered `WatchdogAgent` instances on configurable intervals. Aggregates health results. Triggers `HealingStrategy` on failure.

| Method | Description |
|---|---|
| `register(agent)` | Add agent to supervision |
| `start()` | Start async supervision loop |
| `stop()` | Signal all agents to stop |
| `health()` → `dict` | Aggregate health of all agents |
| `force_heal(agent_id)` | Manually trigger healing for an agent |

---

#### `watchdog/agents/base.py`
**Abstract `WatchdogAgent`** — Base class for all watchdog agents.

All agents implement:
- `check()` → `dict` — Perform health check; return `{status, details}`
- `heal()` → `bool` — Attempt remediation; return True if successful
- `agent_id` (property) — Unique agent identifier
- `name` (property) — Human-readable name

---

#### `watchdog/agents/`

| Agent Class | Module | What It Monitors |
|---|---|---|
| `ResourceAgent` | `resource_agent.py` | CPU usage, RAM usage, disk space. Emits WARNING at configurable thresholds |
| `TradeLoopAgent` | `trade_agent.py` | Trading loop heartbeat timestamp. Alerts if no heartbeat within timeout |
| `DatabaseAgent` | `db_agent.py` | SQLite file existence + write test. Attempts repair on failure |
| `ServiceAgent` | `service_agent.py` | HTTP GET health check to configured endpoint URL |
| `ProcessAgent` | `process_agent.py` | OS process liveness via PID. Restarts process using `restart_cmd` |
| `FileAgent` | `file_agent.py` | Python syntax check (`py_compile`) + SHA-256 hash integrity for critical files |

**`FileAgent` helper functions:**
- `_sha256(path)` → `str\|None` — Compute SHA-256 of file; return None on error
- `_syntax_ok(path)` → `(bool, str)` — Run `py_compile.compile()` in subprocess
- `_import_ok(path, repo_root)` → `(bool, str)` — Attempt `importlib` import; return error string on failure

---

#### `watchdog/healing/actions.py`
**Escalating healing action framework.**

| Class | Description |
|---|---|
| `HealEscalation(Enum)` | `RESTART \| RESTART_DELAYED \| NOTIFY \| SHUTDOWN` |
| `HealRecord` | Dataclass: agent_id, action, timestamp, success, error |
| `HealingAction` | Single healing step: escalation level + execution logic |
| `HealingStrategy` | Ordered list of `HealingAction`s; tries each in sequence on repeated failure |

---

#### `watchdog/mind/`

**Shared cognitive layer for multi-agent consensus.**

| Module | Class | Description |
|---|---|---|
| `core.py` | `MindCore` | Central shared state hub: receives observations from all agent shards; maintains timeline |
| `shard.py` | `AgentShard`, `Observation` | Per-agent observation buffer that pushes updates to MindCore |
| `consensus.py` | `ConsensusEngine`, `HealProposal`, `ConsensusResult`, `Vote` | Raft-inspired voting on heal proposals; requires quorum before acting |
| `sync.py` | `SyncBridge`, `SharedMind` | Synchronisation bridge for distributing MindCore state to remote agents |

---

#### `watchdog/dashboard.py`
**FastAPI dashboard for watchdog observability.**

| Endpoint | Description |
|---|---|
| `GET /health` | Overall system health snapshot |
| `GET /agents` | List all registered watchdog agents |
| `GET /agents/{id}` | Single agent details |
| `GET /events` | Recent event log (filterable by severity, type) |
| `GET /heals` | Healing action history |
| `POST /heals/{agent_id}` | Manually trigger healing for agent |
| `GET /mind/snapshot` | Current MindCore state snapshot |
| `GET /mind/timeline` | Recent MindCore observation timeline |
| `GET /mind/shards/{agent_id}` | Per-agent observation buffer |
| `GET /consensus/stats` | Consensus engine voting statistics |
| `GET /summary` | Combined summary of health + recent events + healing |
| `GET /metrics` | Prometheus-compatible metrics endpoint |

**Internal functions:**
- `_event_to_dict(event)` → `dict` — Convert `WatchdogEvent` to JSON-serialisable dict
- `_capture_event(event)` — Async handler that appends events to in-memory ring buffer
- `_startup()` / `_shutdown()` — Lifespan hooks: start/stop watchdog kernel

---

#### `watchdog/registry.py`
**Class `AgentRegistry`** — Discover and register watchdog agents.

| Function/Method | Description |
|---|---|
| `_should_skip(path, repo_root)` → `bool` | True if path is in `.git`, `__pycache__`, `venv`, etc. |
| `discover_python_files(repo_root)` → `list[Path]` | Walk repo and return all `.py` files not in skip-list |
| `AgentRegistry.discover()` | Auto-discover `WatchdogAgent` subclasses across the repo |
| `AgentRegistry.register(agent)` | Manually register an agent instance |
| `AgentRegistry.get(agent_id)` → `WatchdogAgent\|None` | Look up agent by ID |
| `AgentRegistry.all()` → `list[WatchdogAgent]` | Return all registered agents |

---

## Configuration & Environment

All configuration is loaded from `.env` (or environment variables) via `config.py`. See `.env.example` for the full template.

| Variable | Required | Description |
|---|---|---|
| `RPC_URL` or `ALCHEMY_API_KEY` | Live only | Ethereum JSON-RPC endpoint |
| `PRIVATE_KEY` | Live only | 32-byte hex private key (no `0x` prefix) |
| `WALLET_ADDRESS` | Live only | EIP-55 checksummed Ethereum address |
| `PROFIT_WALLET` | Deploy only | Address to receive arbitrage profits |
| `NETWORK` | Optional | `mainnet` or `sepolia` (default: `sepolia`) |
| `CHAIN_ID` | Optional | EVM chain ID (default: `1`) |
| `FLASH_RECEIVER_ADDRESS` | Flash loans | Deployed `NexusFlashReceiver` address |
| `TRADE_SIZE_ETH` | Optional | Default trade size (default: `0.05`) |
| `MIN_PROFIT_USD` | Optional | Minimum profit threshold (default: `0.01`) |
| `SCAN_INTERVAL` | Optional | Seconds between scans (default: `30`) |
| `DEBUG` | Optional | Enable verbose logging |
| `GALXE_EMAIL` / `GALXE_PASSWORD` | DL_SYSTEM | Galxe quest credentials |
| `LAYER3_EMAIL` / `LAYER3_PASSWORD` | DL_SYSTEM | Layer3 quest credentials |

---

## Key Data Flows

### Flash Loan Arbitrage

```
trade.py / flashloan_terminal.py
    │
    ▼
intelligence/trading_agent.py  ←── intelligence/autonomy.py (AgentLoop)
    │
    ├─► engine/arbitrage/arbitrage_scanner.py
    │       ├─ engine/dex/uniswap_v3.py  (4 concurrent RPC calls)
    │       └─ engine/dex/sushiswap.py
    │
    ├─► engine/risk_manager.py  (position + daily cap checks)
    │
    ├─► engine/compiler/calldata_builder.py  (encode swap steps)
    │
    ├─► engine/execution/executor.py
    │       └─ engine/execution/swap_executor.py
    │               └─ engine/mainnet/transaction_manager.py
    │                       └─ engine/mainnet/alchemy_client.py
    │
    └─► revenue_system/revenue_recording.py  (persist trade)
```

### Watchdog Self-Healing

```
watchdog/__init__.py  (start_watchdog)
    │
    ▼
watchdog/kernel.py (WatchdogKernel)
    │  schedules all agents on configurable intervals
    ├─► watchdog/agents/resource_agent.py   → check CPU/RAM/disk
    ├─► watchdog/agents/trade_agent.py      → check trading heartbeat
    ├─► watchdog/agents/db_agent.py         → check SQLite
    ├─► watchdog/agents/file_agent.py       → check file integrity
    ├─► watchdog/agents/process_agent.py    → check PID liveness
    └─► watchdog/agents/service_agent.py    → check HTTP endpoints
            │
            ▼  (on failure)
        watchdog/healing/actions.py (HealingStrategy)
            │  escalate: RESTART → RESTART_DELAYED → NOTIFY → SHUTDOWN
            ▼
        watchdog/mind/consensus.py (ConsensusEngine)
            │  quorum vote before acting on SHUTDOWN
            ▼
        watchdog/event_bus.py  (publish event)
            │
            ▼
        watchdog/dashboard.py  (expose via REST + Prometheus)
```

### Price Data Pipeline

```
engine/resilient_price_engine.py (ResilientPriceEngine)
    │  tries sources in order:
    ├─ engine/mainnet/alchemy_client.py  (on-chain oracle)
    ├─ engine/dex/uniswap_v3.py          (slot0 sqrtPriceX96)
    ├─ engine/dex/sushiswap.py           (getReserves)
    └─ engine/market_data.py             (CoinGecko HTTP)
            │
            ▼
    nexus_arb/kalman_filter.py (IMM-UKF smoothing)
            │
            ▼
    engine/price_cache.py  (TTL cache)
            │
            ▼
    consumers: ArbitrageScanner, RiskManager, Portfolio
```
