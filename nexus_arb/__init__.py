# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb — AUREON Mathematical Engine  (26-algorithm suite)
=============================================================

Algorithm inventory
-------------------
Math layer  (nexus_arb.math):
  1.  GasCostModel / SlippageModel   EIP-1559 cost + CLMM slippage
  2.  BondingCurve                   AMM curve models (xy=k, StableSwap, CLMM)
  3.  MarkovChain                    Regime transition & mixing analysis
  4.  MM1Queue / MD1Queue            Mempool queueing theory
  5.  GARCHVolatility                Stochastic volatility (GARCH-1,1)
  6.  BlackScholes + Greeks          European option pricing
  7.  KellyCriterion / RiskParity    Position sizing

Algorithm layer  (nexus_arb.algorithms):
  8.  BellmanFordArb                 SPFA negative-cycle arbitrage
  9.  ThompsonSamplingBandit         Beta-Bernoulli DEX routing bandit
 10.  CMAES                          BIPOP CMA-ES + surrogate optimizer
 11.  UnscentedKalmanFilter          IMM-UKF price / regime filter
 12.  TradingPolicy (PPO)            Recurrent PPO + GRU + ICM
 13.  DeepQNetwork                   Double-DQN with Dueling streams
 14.  SoftActorCritic                Max-entropy SAC (discrete actions)
 15.  GaussianProcessRegressor       RBF / Matérn-5/2 / Linear GP
 16.  ParticleFilter                 SIR particle filter (price+vol+momentum)
 17.  DifferentialEvolution          JADE adaptive DE/rand/1/bin
 18.  LSTMPredictor                  Single-layer LSTM price predictor
 19.  AvellanedaStoikov              Optimal market-making model
 20.  AlmgrenChriss                  Optimal execution / TWAP / VWAP
 21.  PairsTrader                    Engle-Granger cointegration + OU spreads
 22.  PCAArbitrage                   Principal-component stat-arb
 23.  MCTSPlanner                    UCT Monte Carlo tree search

Root modules  (nexus_arb.*):
 24.  ShapleyScorer                  Monte-Carlo Shapley value attribution
 25.  RegimeClassifier               HMM (Baum-Welch + Viterbi, 4 regimes)
 26.  PERBuffer                      Prioritized Experience Replay (SumTree)

Design Invariants
-----------------
  - All modules are pure-Python / numpy — safe to import without RPC
  - Offline-first: every class has a simulation / offline path
  - Zero external network calls at import time
  - Thread-safe stateless computations
"""

from nexus_arb.algorithms import (
    BellmanFordArb,
    ThompsonSamplingBandit,
    AvellanedaStoikov,
    AlmgrenChriss,
    MCTSPlanner,
    CMAES,
    UnscentedKalmanFilter,
    TradingPolicy,
    DeepQNetwork,
    SoftActorCritic,
    GaussianProcessRegressor,
    ParticleFilter,
    DifferentialEvolution,
    LSTMPredictor,
    PairsTrader,
    PCAArbitrage,
)

try:
    from .flash_loan_executor import (
        FlashLoanExecutor,
        SwapStep,
        DEX_UNISWAP_V3,
        DEX_CURVE,
        DEX_BALANCER,
        DEX_CAMELOT_V3,
    )
except ModuleNotFoundError as _exc:
    # Only a missing optional web3 / eth_abi install is tolerated; any other
    # import failure inside flash_loan_executor is a bug and must surface.
    if (_exc.name or "").split(".")[0] not in ("web3", "eth_abi", "eth_utils", "eth_typing"):
        raise
    FlashLoanExecutor = None
    SwapStep          = None
    DEX_UNISWAP_V3    = None
    DEX_CURVE         = None
    DEX_BALANCER      = None
    DEX_CAMELOT_V3    = None

try:
    from .shapley_scorer    import ShapleyScorer
except ImportError:
    ShapleyScorer = None

try:
    from .regime_classifier import RegimeClassifier
except ImportError:
    RegimeClassifier = None

try:
    from .per_replay        import PERBuffer, SumTree
except ImportError:
    PERBuffer = None
    SumTree   = None

__all__ = [
    # Math layer (lazy via nexus_arb.math)
    "math",
    # Algorithm layer
    "BellmanFordArb",
    "ThompsonSamplingBandit",
    "CMAES",
    "UnscentedKalmanFilter",
    "TradingPolicy",
    "DeepQNetwork",
    "SoftActorCritic",
    "GaussianProcessRegressor",
    "ParticleFilter",
    "DifferentialEvolution",
    "LSTMPredictor",
    "AvellanedaStoikov",
    "AlmgrenChriss",
    "PairsTrader",
    "PCAArbitrage",
    "MCTSPlanner",
    # Root modules
    "ShapleyScorer",
    "RegimeClassifier",
    "PERBuffer",
    "SumTree",
    # Flash loan executor
    "FlashLoanExecutor",
    "SwapStep",
    "DEX_UNISWAP_V3",
    "DEX_CURVE",
    "DEX_BALANCER",
    "DEX_CAMELOT_V3",
]
