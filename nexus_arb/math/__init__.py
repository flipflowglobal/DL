"""nexus_arb.math — mathematical primitives re-export surface.

26-algorithm suite: 7 math modules + 5 core algorithms + 11 extended algorithms
+ 3 root modules (ShapleyScorer, RegimeClassifier, PERBuffer).
"""

__all__ = [
    # cost_model
    "GasCostModel",
    "SlippageModel",
    "GasEstimate",
    # bonding_curve
    "BondingCurve",
    "BondingCurveType",
    # markov_chain
    "MarkovChain",
    # queueing
    "MM1Queue",
    "MD1Queue",
    "QueueMetrics",
    # garch
    "GARCHVolatility",
    # black_scholes
    "BlackScholes",
    "Greeks",
    # position_sizing
    "KellyCriterion",
    "RiskParity",
]


def __getattr__(name: str):
    _module_map = {
        "GasCostModel":    ("nexus_arb.math.cost_model",     "GasCostModel"),
        "SlippageModel":   ("nexus_arb.math.cost_model",     "SlippageModel"),
        "GasEstimate":     ("nexus_arb.math.cost_model",     "GasEstimate"),
        "BondingCurve":    ("nexus_arb.math.bonding_curve",  "BondingCurve"),
        "BondingCurveType":("nexus_arb.math.bonding_curve",  "BondingCurveType"),
        "MarkovChain":     ("nexus_arb.math.markov_chain",   "MarkovChain"),
        "MM1Queue":        ("nexus_arb.math.queueing",       "MM1Queue"),
        "MD1Queue":        ("nexus_arb.math.queueing",       "MD1Queue"),
        "QueueMetrics":    ("nexus_arb.math.queueing",       "QueueMetrics"),
        "GARCHVolatility": ("nexus_arb.math.garch",          "GARCHVolatility"),
        "BlackScholes":    ("nexus_arb.math.black_scholes",  "BlackScholes"),
        "Greeks":          ("nexus_arb.math.black_scholes",  "Greeks"),
        "KellyCriterion":  ("nexus_arb.math.position_sizing","KellyCriterion"),
        "RiskParity":      ("nexus_arb.math.position_sizing","RiskParity"),
    }
    if name in _module_map:
        mod_path, attr = _module_map[name]
        import importlib
        # Import errors propagate: returning None here would let callers
        # silently run with a missing model instead of failing loudly.
        mod = importlib.import_module(mod_path)
        value = getattr(mod, attr)
        globals()[name] = value          # cache for subsequent lookups
        return value
    raise AttributeError(f"module 'nexus_arb.math' has no attribute {name!r}")
