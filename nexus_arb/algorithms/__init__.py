"""nexus_arb.algorithms — re-export surface."""

from nexus_arb.algorithms.bellman_ford      import BellmanFordArb
from nexus_arb.algorithms.thompson_sampling import ThompsonSamplingBandit

try:
    from nexus_arb.algorithms.cma_es import CMAES
    from nexus_arb.algorithms.ukf    import UnscentedKalmanFilter
    from nexus_arb.algorithms.ppo    import TradingPolicy
except ImportError:
    CMAES = None
    UnscentedKalmanFilter = None
    TradingPolicy = None

__all__ = [
    "BellmanFordArb",
    "CMAES",
    "UnscentedKalmanFilter",
    "ThompsonSamplingBandit",
    "TradingPolicy",
]
