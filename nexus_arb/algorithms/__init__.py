"""nexus_arb.algorithms — 23-algorithm re-export surface.

Core (pure Python, always available):
  BellmanFordArb, ThompsonSamplingBandit, AvellanedaStoikov, AlmgrenChriss,
  PairsTrader, MCTSPlanner

numpy-dependent (graceful fallback when numpy unavailable — instantiation
raises ImportError with a clear "install numpy" message):
  DeepQNetwork, SoftActorCritic, GaussianProcessRegressor, ParticleFilter,
  DifferentialEvolution, LSTMPredictor, PCAArbitrage,
  CMAES, UnscentedKalmanFilter, TradingPolicy
"""

from nexus_arb.algorithms.bellman_ford      import BellmanFordArb
from nexus_arb.algorithms.thompson_sampling import ThompsonSamplingBandit
from nexus_arb.algorithms.market_making     import AvellanedaStoikov
from nexus_arb.algorithms.optimal_execution import AlmgrenChriss
from nexus_arb.algorithms.mcts              import MCTSPlanner


def _numpy_stub(cls_name: str) -> type:
    """Return a class that raises ImportError with a clear message when instantiated."""
    def __new__(cls, *args, **kwargs):
        raise ImportError(
            f"{cls_name} requires numpy — install it with: pip install numpy"
        )
    return type(cls_name, (), {"__new__": __new__})


try:
    from nexus_arb.algorithms.pairs_trading import PairsTrader
except ImportError:
    PairsTrader = _numpy_stub("PairsTrader")  # type: ignore[assignment]

try:
    from nexus_arb.algorithms.dqn import DeepQNetwork
except ImportError:
    DeepQNetwork = _numpy_stub("DeepQNetwork")  # type: ignore[assignment]

try:
    from nexus_arb.algorithms.sac import SoftActorCritic
except ImportError:
    SoftActorCritic = _numpy_stub("SoftActorCritic")  # type: ignore[assignment]

try:
    from nexus_arb.algorithms.gpr import GaussianProcessRegressor
except ImportError:
    GaussianProcessRegressor = _numpy_stub("GaussianProcessRegressor")  # type: ignore[assignment]

try:
    from nexus_arb.algorithms.particle_filter import ParticleFilter
except ImportError:
    ParticleFilter = _numpy_stub("ParticleFilter")  # type: ignore[assignment]

try:
    from nexus_arb.algorithms.genetic import DifferentialEvolution
except ImportError:
    DifferentialEvolution = _numpy_stub("DifferentialEvolution")  # type: ignore[assignment]

try:
    from nexus_arb.algorithms.lstm import LSTMPredictor
except ImportError:
    LSTMPredictor = _numpy_stub("LSTMPredictor")  # type: ignore[assignment]

try:
    from nexus_arb.algorithms.pca_arb import PCAArbitrage
except ImportError:
    PCAArbitrage = _numpy_stub("PCAArbitrage")  # type: ignore[assignment]

try:
    from nexus_arb.algorithms.cma_es import CMAES
    from nexus_arb.algorithms.ukf    import UnscentedKalmanFilter
    from nexus_arb.algorithms.ppo    import TradingPolicy
except (ImportError, TypeError):
    CMAES                = _numpy_stub("CMAES")               # type: ignore[assignment]
    UnscentedKalmanFilter = _numpy_stub("UnscentedKalmanFilter")  # type: ignore[assignment]
    TradingPolicy        = _numpy_stub("TradingPolicy")        # type: ignore[assignment]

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
