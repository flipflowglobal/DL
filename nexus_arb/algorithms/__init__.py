"""nexus_arb.algorithms — 23-algorithm re-export surface.

Core (pure Python, always available):
  BellmanFordArb, ThompsonSamplingBandit, AvellanedaStoikov, AlmgrenChriss,
  PairsTrader, MCTSPlanner

numpy-dependent (graceful fallback to None if numpy unavailable):
  DeepQNetwork, SoftActorCritic, GaussianProcessRegressor, ParticleFilter,
  DifferentialEvolution, LSTMPredictor, PCAArbitrage,
  CMAES, UnscentedKalmanFilter, TradingPolicy
"""

from nexus_arb.algorithms.bellman_ford      import BellmanFordArb
from nexus_arb.algorithms.thompson_sampling import ThompsonSamplingBandit
from nexus_arb.algorithms.market_making     import AvellanedaStoikov
from nexus_arb.algorithms.optimal_execution import AlmgrenChriss
from nexus_arb.algorithms.mcts              import MCTSPlanner

try:
    from nexus_arb.algorithms.pairs_trading import PairsTrader
except ImportError:
    PairsTrader = None

try:
    from nexus_arb.algorithms.dqn import DeepQNetwork
except ImportError:
    DeepQNetwork = None

try:
    from nexus_arb.algorithms.sac import SoftActorCritic
except ImportError:
    SoftActorCritic = None

try:
    from nexus_arb.algorithms.gpr import GaussianProcessRegressor
except ImportError:
    GaussianProcessRegressor = None

try:
    from nexus_arb.algorithms.particle_filter import ParticleFilter
except ImportError:
    ParticleFilter = None

try:
    from nexus_arb.algorithms.genetic import DifferentialEvolution
except ImportError:
    DifferentialEvolution = None

try:
    from nexus_arb.algorithms.lstm import LSTMPredictor
except ImportError:
    LSTMPredictor = None

try:
    from nexus_arb.algorithms.pca_arb import PCAArbitrage
except ImportError:
    PCAArbitrage = None

try:
    from nexus_arb.algorithms.cma_es import CMAES
    from nexus_arb.algorithms.ukf    import UnscentedKalmanFilter
    from nexus_arb.algorithms.ppo    import TradingPolicy
except (ImportError, TypeError):
    CMAES = None
    UnscentedKalmanFilter = None
    TradingPolicy = None

__all__ = [
    # Core arbitrage
    "BellmanFordArb",
    # Bandits & routing
    "ThompsonSamplingBandit",
    # Deep RL
    "DeepQNetwork",
    "SoftActorCritic",
    "TradingPolicy",
    # Bayesian & probabilistic
    "GaussianProcessRegressor",
    "ParticleFilter",
    "UnscentedKalmanFilter",
    # Evolutionary
    "DifferentialEvolution",
    "CMAES",
    # Sequence models
    "LSTMPredictor",
    # Market microstructure
    "AvellanedaStoikov",
    "AlmgrenChriss",
    # Statistical arbitrage
    "PairsTrader",
    "PCAArbitrage",
    # Planning
    "MCTSPlanner",
]
