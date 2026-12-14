"""nexus_arb.algorithms — 23-algorithm re-export surface.

Core (pure Python, always available):
  BellmanFordArb, ThompsonSamplingBandit, AvellanedaStoikov, AlmgrenChriss,
  PairsTrader, MCTSPlanner

numpy-dependent (only a *missing numpy/scipy* is tolerated at import time;
the placeholder raises ImportError on instantiation or any attribute access.
Every other import error propagates):
  DeepQNetwork, SoftActorCritic, GaussianProcessRegressor, ParticleFilter,
  DifferentialEvolution, LSTMPredictor, PCAArbitrage,
  CMAES, UnscentedKalmanFilter, TradingPolicy
"""

from typing import Optional

from nexus_arb.algorithms.bellman_ford      import BellmanFordArb
from nexus_arb.algorithms.thompson_sampling import ThompsonSamplingBandit
from nexus_arb.algorithms.market_making     import AvellanedaStoikov
from nexus_arb.algorithms.optimal_execution import AlmgrenChriss
from nexus_arb.algorithms.mcts              import MCTSPlanner


import importlib as _importlib

# Third-party packages whose absence is tolerated at import time.  Any other
# ImportError (a bug: missing internal module, misspelled name, ...) is
# re-raised immediately instead of being hidden behind a stub.
_OPTIONAL_DEPS = frozenset({"numpy", "scipy"})


def _numpy_stub(cls_name: str, cause: Optional[BaseException] = None) -> type:
    """
    Return a placeholder class for an algorithm whose optional numerical
    dependency is not installed.  It fails LOUDLY: instantiating it, calling
    any classmethod/staticmethod or reading any attribute raises ImportError
    (chained to the original import failure) — it never returns a fake object.
    """
    reason = f"{cls_name} requires numpy — install it with: pip install numpy"
    if cause is not None:
        reason += f" (import failed: {cause})"

    class _Meta(type):
        def __getattr__(cls, item):              # class-level attribute access
            if item.startswith("__") and item.endswith("__"):
                # keep introspection (hasattr(x, "__wrapped__"), pickling...) sane
                raise AttributeError(item)
            raise ImportError(reason) from cause

        def __call__(cls, *args, **kwargs):
            raise ImportError(reason) from cause

    stub = _Meta(cls_name, (), {"__doc__": reason, "_unavailable_reason": reason,
                                "__module__": __name__})
    return stub


def _load(module: str, name: str):
    """Import ``name`` from ``module``; stub it only if an optional dep is missing."""
    try:
        mod = _importlib.import_module(module)
    except ModuleNotFoundError as exc:
        root = (exc.name or "").split(".")[0]
        if root in _OPTIONAL_DEPS:
            return _numpy_stub(name, exc)
        raise
    return getattr(mod, name)          # AttributeError here is a real bug: surface it


PairsTrader              = _load("nexus_arb.algorithms.pairs_trading",   "PairsTrader")
DeepQNetwork             = _load("nexus_arb.algorithms.dqn",             "DeepQNetwork")
SoftActorCritic          = _load("nexus_arb.algorithms.sac",             "SoftActorCritic")
GaussianProcessRegressor = _load("nexus_arb.algorithms.gpr",             "GaussianProcessRegressor")
ParticleFilter           = _load("nexus_arb.algorithms.particle_filter", "ParticleFilter")
DifferentialEvolution    = _load("nexus_arb.algorithms.genetic",         "DifferentialEvolution")
LSTMPredictor            = _load("nexus_arb.algorithms.lstm",            "LSTMPredictor")
PCAArbitrage             = _load("nexus_arb.algorithms.pca_arb",         "PCAArbitrage")
CMAES                    = _load("nexus_arb.algorithms.cma_es",          "CMAES")
UnscentedKalmanFilter    = _load("nexus_arb.algorithms.ukf",             "UnscentedKalmanFilter")
TradingPolicy            = _load("nexus_arb.algorithms.ppo",             "TradingPolicy")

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
