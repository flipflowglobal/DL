# D.L Repository Codebase Analysis

Generated repository inventory.

## File Tree

.
├── .env.example
├── .env.termux
├── .github
│   └── workflows
│       └── python-package.yml
├── .gitignore
├── .opencode
│   ├── agent
│   │   └── aureon.md
│   └── skills
│       └── aureon
│           └── SKILL.md
├── .solhint.json
├── DL_SYSTEM
│   ├── __init__.py
│   ├── agents
│   │   ├── __init__.py
│   │   ├── task_agent.py
│   │   ├── web_agent.py
│   │   └── web_agent_v2.py
│   ├── core
│   │   ├── __init__.py
│   │   ├── config_loader.py
│   │   ├── logger.py
│   │   ├── orchestrator.py
│   │   └── state_manager.py
│   ├── integrations
│   │   ├── __init__.py
│   │   ├── galxe.py
│   │   └── layer3.py
│   └── main.py
├── Dockerfile
├── LICENSE
├── LICENSES
│   └── LicenseRef-Proprietary.txt
├── Makefile
├── PRODUCTION_DEPLOYMENT_GUIDE.md
├── README.md
├── TERMUX_FLASHLOAN_GUIDE.md
├── TERMUX_QUICK_REFERENCE.md
├── aave_flashloan.py
├── agents
│   ├── __init__.py
│   └── watchdog_agent.py
├── aureon-gateway
│   ├── aureon-gateway.exe
│   ├── go.mod
│   ├── go.sum
│   └── main.go
├── aureon.sh
├── aureon_daemon.sh
├── aureon_onthedl.py
├── aureon_server.py
├── blockchain_aureon.py
├── check_balance.py
├── compiler.py
├── config.py
├── contracts
│   ├── FlashLoanArbitrage.sol
│   ├── LiquidationExecutor.sol
│   ├── NexusFlashReceiver.sol
│   └── interfaces
│       ├── IAaveV3Pool.sol
│       ├── IBalancerVault.sol
│       ├── ICurvePool.sol
│       ├── IFlashLoanSimpleReceiver.sol
│       └── IUniswapV3Router.sol
├── core
│   ├── __init__.py
│   ├── integrity.py
│   └── state_manager.py
├── database
│   └── revenue_schema.sql
├── database.py
├── docs
│   ├── INTEGRATION_GUIDE.txt
│   ├── README_REVENUE_SYSTEM.md
│   └── REPOSITORY_CODEBASE_ANALYSIS.md
├── engine
│   ├── __init__.py
│   ├── arbitrage
│   │   ├── __init__.py
│   │   └── arbitrage_scanner.py
│   ├── compiler
│   │   ├── __init__.py
│   │   ├── calldata_builder.py
│   │   ├── contract_registry.py
│   │   └── solidity_engine.py
│   ├── dex
│   │   ├── __init__.py
│   │   ├── liquidity_monitor.py
│   │   ├── sushiswap.py
│   │   └── uniswap_v3.py
│   ├── execution
│   │   ├── __init__.py
│   │   ├── executor.py
│   │   ├── swap_executor.py
│   │   └── web3_executor.py
│   ├── mainnet
│   │   ├── __init__.py
│   │   ├── alchemy_client.py
│   │   ├── rpc_retry.py
│   │   └── transaction_manager.py
│   ├── market_data.py
│   ├── performance_metrics.py
│   ├── portfolio.py
│   ├── price_cache.py
│   ├── resilient_price_engine.py
│   ├── risk_manager.py
│   └── strategies
│       ├── __init__.py
│       └── mean_reversion.py
├── flash_loan_bot.py
├── flashloan_terminal.py
├── generate_wallet.py
├── hinsdale
│   ├── Cargo.lock
│   ├── Cargo.toml
│   ├── hinsdale.py
│   └── src
│       ├── cfg.rs
│       ├── decompiler.rs
│       ├── defi.rs
│       ├── disasm.rs
│       ├── ffi.rs
│       ├── lib.rs
│       ├── main.rs
│       ├── mev.rs
│       ├── opcodes.rs
│       ├── security.rs
│       ├── signatures.rs
│       ├── symbolic.rs
│       └── types.rs
├── hotswap
│   ├── __init__.py
│   ├── controller.py
│   └── loader.py
├── intelligence
│   ├── __init__.py
│   ├── autonomy.py
│   ├── memory.py
│   ├── swarm_orchestrator.py
│   └── trading_agent.py
├── kernel
│   ├── __init__.py
│   └── watchdog_kernel.py
├── main.py
├── nexus_arb
│   ├── __init__.py
│   ├── algorithms
│   │   ├── __init__.py
│   │   ├── bellman_ford.py
│   │   ├── cma_es.py
│   │   ├── dqn.py
│   │   ├── genetic.py
│   │   ├── gpr.py
│   │   ├── lstm.py
│   │   ├── market_making.py
│   │   ├── mcts.py
│   │   ├── optimal_execution.py
│   │   ├── pairs_trading.py
│   │   ├── particle_filter.py
│   │   ├── pca_arb.py
│   │   ├── ppo.py
│   │   ├── sac.py
│   │   ├── thompson_sampling.py
│   │   └── ukf.py
│   ├── bellman_ford.py
│   ├── cma_es.py
│   ├── flash_loan_executor.py
│   ├── kalman_filter.py
│   ├── math
│   │   ├── __init__.py
│   │   ├── black_scholes.py
│   │   ├── bonding_curve.py
│   │   ├── cost_model.py
│   │   ├── garch.py
│   │   ├── markov_chain.py
│   │   ├── position_sizing.py
│   │   └── queueing.py
│   ├── per_replay.py
│   ├── ppo_agent.py
│   ├── regime_classifier.py
│   ├── revenue
│   │   ├── __init__.py
│   │   ├── flash_arb_engine.py
│   │   └── liquidation_scanner.py
│   ├── shapley_scorer.py
│   └── thompson_sampling.py
├── pytest.ini
├── requirements-optional.txt
├── requirements-termux.txt
├── requirements.txt
├── revenue_system
│   ├── __init__.py
│   ├── chain_monitor_fixed.py
│   ├── revenue_reconciliation.py
│   └── revenue_recording.py
├── scripts
│   ├── __init__.py
│   ├── deploy_termux.sh
│   ├── lint_alignment.py
│   ├── merkle_lint.py
│   └── smoke_test.py
├── setup_cython.py
├── setup_wallet.py
├── start_aureon.sh
├── start_aureon_full.sh
├── start_system.sh
├── stop_aureon.sh
├── termux-dependencies.sh
├── termux-run.sh
├── termux-setup.sh
├── termux-ssh.sh
├── test_harness.py
├── tests
│   ├── __init__.py
│   ├── conftest.py
│   ├── test_config.py
│   ├── test_database.py
│   ├── test_integrity.py
│   ├── test_memory.py
│   ├── test_price_cache.py
│   ├── test_risk_manager.py
│   └── test_state_manager.py
├── tools.py
├── trade.py
├── vault
│   ├── __init__.py
│   ├── wallet_config.py
│   └── wallet_manager.py
└── watchdog
    ├── __init__.py
    ├── agents
    │   ├── __init__.py
    │   ├── base.py
    │   ├── db_agent.py
    │   ├── file_agent.py
    │   ├── process_agent.py
    │   ├── resource_agent.py
    │   ├── service_agent.py
    │   └── trade_agent.py
    ├── config.py
    ├── dashboard.py
    ├── event_bus.py
    ├── healing
    │   ├── __init__.py
    │   └── actions.py
    ├── kernel.py
    ├── mind
    │   ├── __init__.py
    │   ├── consensus.py
    │   ├── core.py
    │   ├── shard.py
    │   └── sync.py
    └── registry.py

43 directories, 214 files

## File List
./hotswap/__init__.py
./hotswap/controller.py
./hotswap/loader.py
./revenue_system/chain_monitor_fixed.py
./revenue_system/__init__.py
./revenue_system/revenue_reconciliation.py
./revenue_system/revenue_recording.py
./termux-setup.sh
./aave_flashloan.py
./intelligence/memory.py
./intelligence/trading_agent.py
./intelligence/__init__.py
./intelligence/swarm_orchestrator.py
./intelligence/autonomy.py
./.solhint.json
./aureon-gateway/go.mod
./aureon-gateway/aureon-gateway.exe
./aureon-gateway/main.go
./aureon-gateway/go.sum
./LICENSES/LicenseRef-Proprietary.txt
./requirements.txt
./PRODUCTION_DEPLOYMENT_GUIDE.md
./main.py
./nexus_arb/flash_loan_executor.py
./nexus_arb/thompson_sampling.py
./nexus_arb/kalman_filter.py
./nexus_arb/revenue/liquidation_scanner.py
./nexus_arb/revenue/__init__.py
./nexus_arb/revenue/flash_arb_engine.py
./nexus_arb/cma_es.py
./nexus_arb/__init__.py
./nexus_arb/bellman_ford.py
./nexus_arb/shapley_scorer.py
./nexus_arb/ppo_agent.py
./nexus_arb/math/position_sizing.py
./nexus_arb/math/__init__.py
./nexus_arb/math/garch.py
./nexus_arb/math/bonding_curve.py
./nexus_arb/math/black_scholes.py
./nexus_arb/math/markov_chain.py
./nexus_arb/math/queueing.py
./nexus_arb/math/cost_model.py
./nexus_arb/algorithms/__init__.py
./nexus_arb/algorithms/market_making.py
./nexus_arb/algorithms/mcts.py
./nexus_arb/algorithms/gpr.py
./nexus_arb/algorithms/ukf.py
./nexus_arb/algorithms/sac.py
./nexus_arb/algorithms/optimal_execution.py
./nexus_arb/algorithms/dqn.py
./nexus_arb/algorithms/pairs_trading.py
./nexus_arb/algorithms/cma_es.py
./nexus_arb/algorithms/thompson_sampling.py
./nexus_arb/algorithms/particle_filter.py
./nexus_arb/algorithms/pca_arb.py
./nexus_arb/algorithms/lstm.py
./nexus_arb/algorithms/genetic.py
./nexus_arb/algorithms/ppo.py
./nexus_arb/algorithms/bellman_ford.py
./nexus_arb/per_replay.py
./nexus_arb/regime_classifier.py
./.opencode/agent/aureon.md
./.opencode/skills/aureon/SKILL.md
./aureon.sh
./requirements-optional.txt
./trade.py
./start_aureon.sh
./agents/__init__.py
./agents/watchdog_agent.py
./TERMUX_QUICK_REFERENCE.md
./tests/test_memory.py
./tests/test_integrity.py
./tests/__init__.py
./tests/test_price_cache.py
./tests/test_config.py
./tests/test_risk_manager.py
./tests/test_database.py
./tests/conftest.py
./tests/test_state_manager.py
./scripts/deploy_termux.sh
./scripts/lint_alignment.py
./scripts/merkle_lint.py
./scripts/smoke_test.py
./scripts/__init__.py
./hinsdale/Cargo.toml
./hinsdale/hinsdale.py
./hinsdale/Cargo.lock
./hinsdale/src/defi.rs
./hinsdale/src/disasm.rs
./hinsdale/src/types.rs
./hinsdale/src/ffi.rs
./hinsdale/src/security.rs
./hinsdale/src/symbolic.rs
./hinsdale/src/mev.rs
./hinsdale/src/opcodes.rs
./hinsdale/src/cfg.rs
./hinsdale/src/signatures.rs
./hinsdale/src/decompiler.rs
./hinsdale/src/main.rs
./hinsdale/src/lib.rs
./.env.termux
./flashloan_terminal.py
./README.md
./aureon_onthedl.py
./database.py
./termux-ssh.sh
./termux-dependencies.sh
./termux-run.sh
./contracts/NexusFlashReceiver.sol
./contracts/FlashLoanArbitrage.sol
./contracts/LiquidationExecutor.sol
./contracts/interfaces/IBalancerVault.sol
./contracts/interfaces/ICurvePool.sol
./contracts/interfaces/IUniswapV3Router.sol
./contracts/interfaces/IFlashLoanSimpleReceiver.sol
./contracts/interfaces/IAaveV3Pool.sol
./engine/strategies/__init__.py
./engine/strategies/mean_reversion.py
./engine/resilient_price_engine.py
./engine/execution/web3_executor.py
./engine/execution/swap_executor.py
./engine/execution/executor.py
./engine/execution/__init__.py
./engine/__init__.py
./engine/price_cache.py
./engine/arbitrage/__init__.py
./engine/arbitrage/arbitrage_scanner.py
./engine/performance_metrics.py
./engine/mainnet/transaction_manager.py
./engine/mainnet/__init__.py
./engine/mainnet/alchemy_client.py
./engine/mainnet/rpc_retry.py
./engine/market_data.py
./engine/portfolio.py
./engine/risk_manager.py
./engine/dex/liquidity_monitor.py
./engine/dex/__init__.py
./engine/dex/uniswap_v3.py
./engine/dex/sushiswap.py
./engine/compiler/calldata_builder.py
./engine/compiler/solidity_engine.py
./engine/compiler/contract_registry.py
./engine/compiler/__init__.py
./.github/workflows/python-package.yml
./Dockerfile
./DL_SYSTEM/main.py
./DL_SYSTEM/integrations/layer3.py
./DL_SYSTEM/integrations/galxe.py
./DL_SYSTEM/integrations/__init__.py
./DL_SYSTEM/__init__.py
./DL_SYSTEM/agents/task_agent.py
./DL_SYSTEM/agents/web_agent_v2.py
./DL_SYSTEM/agents/web_agent.py
./DL_SYSTEM/agents/__init__.py
./DL_SYSTEM/core/state_manager.py
./DL_SYSTEM/core/config_loader.py
./DL_SYSTEM/core/__init__.py
./DL_SYSTEM/core/logger.py
./DL_SYSTEM/core/orchestrator.py
./compiler.py
./aureon_daemon.sh
./docs/INTEGRATION_GUIDE.txt
./docs/README_REVENUE_SYSTEM.md
./docs/REPOSITORY_CODEBASE_ANALYSIS.md
./core/__init__.py
./core/state_manager.py
./core/integrity.py
./pytest.ini
./Makefile
./aureon_server.py
./.env.example
./LICENSE
./start_aureon_full.sh
./flash_loan_bot.py
./setup_cython.py
./requirements-termux.txt
./TERMUX_FLASHLOAN_GUIDE.md
./setup_wallet.py
./start_system.sh
./watchdog/dashboard.py
./watchdog/registry.py
./watchdog/event_bus.py
./watchdog/healing/actions.py
./watchdog/healing/__init__.py
./watchdog/__init__.py
./watchdog/mind/__init__.py
./watchdog/mind/consensus.py
./watchdog/mind/sync.py
./watchdog/mind/core.py
./watchdog/mind/shard.py
./watchdog/kernel.py
./watchdog/agents/process_agent.py
./watchdog/agents/service_agent.py
./watchdog/agents/file_agent.py
./watchdog/agents/base.py
./watchdog/agents/__init__.py
./watchdog/agents/resource_agent.py
./watchdog/agents/trade_agent.py
./watchdog/agents/db_agent.py
./watchdog/config.py
./stop_aureon.sh
./database/revenue_schema.sql
./test_harness.py
./check_balance.py
./.gitignore
./generate_wallet.py
./tools.py
./config.py
./vault/wallet_config.py
./vault/wallet_manager.py
./vault/__init__.py
./kernel/watchdog_kernel.py
./kernel/__init__.py
./blockchain_aureon.py
