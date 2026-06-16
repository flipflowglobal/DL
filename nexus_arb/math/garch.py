# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.garch — GARCH(1,1) volatility model.

σ²_t = ω + α·ε²_{t-1} + β·σ²_{t-1}
  Stationarity: ω>0, α≥0, β≥0, α+β<1
  Unconditional variance: σ²_∞ = ω/(1-α-β)
  Shock half-life: τ½ = log(0.5)/log(α+β)
  h-step forecast: σ²_{t+h} = σ²_∞ + (α+β)^h·(σ²_t - σ²_∞)
"""
from __future__ import annotations

import math
from typing import List, Optional, Tuple

try:
    import numpy as np
    _HAS_NP = True
except ImportError:
    np = None  # type: ignore[assignment]
    _HAS_NP = False


class GARCHVolatility:
    """
    Online GARCH(1,1) volatility estimator.

    Parameters
    ----------
    omega, alpha, beta : GARCH parameters
    min_obs : minimum price observations before returning estimates
    """

    def __init__(
        self,
        omega: float = 1e-6,
        alpha: float = 0.10,
        beta:  float = 0.85,
        min_obs: int = 30,
    ) -> None:
        if alpha + beta >= 1.0:
            raise ValueError("GARCH requires α+β<1 for stationarity")
        self._omega   = omega
        self._alpha   = alpha
        self._beta    = beta
        self._min_obs = min_obs
        self._sigma2: float = omega / (1 - alpha - beta)
        self._last_price: Optional[float] = None
        self._n_obs: int = 0

    @property
    def long_run_variance(self) -> float:
        return self._omega / (1 - self._alpha - self._beta)

    @property
    def half_life(self) -> float:
        ab = self._alpha + self._beta
        return math.log(0.5) / math.log(ab) if 0 < ab < 1 else float("inf")

    def update(self, price: float) -> Optional[float]:
        """Feed new price; returns σ_t or None until min_obs reached."""
        if self._last_price is not None and self._last_price > 0:
            r = math.log(price / self._last_price)
            eps2 = r * r
            self._sigma2 = self._omega + self._alpha * eps2 + self._beta * self._sigma2
            self._n_obs += 1
        self._last_price = price
        if self._n_obs < self._min_obs:
            return None
        return math.sqrt(max(self._sigma2, 0.0))

    def current_vol(self) -> float:
        return math.sqrt(max(self._sigma2, 0.0))

    def forecast(self, h: int) -> List[float]:
        """h-step ahead annualised daily volatility forecasts."""
        sigma2_inf = self.long_run_variance
        ab = self._alpha + self._beta
        result = []
        for i in range(1, h + 1):
            s2_h = sigma2_inf + (ab ** i) * (self._sigma2 - sigma2_inf)
            result.append(math.sqrt(max(s2_h, 0.0)))
        return result

    def fit(self, prices: np.ndarray) -> Tuple[float, float, float]:
        """Grid-search QMLE fit. Returns (omega, alpha, beta)."""
        if len(prices) < 30:
            return self._omega, self._alpha, self._beta
        returns = np.diff(np.log(np.asarray(prices, dtype=float) + 1e-12))
        best = _fit_garch(returns)
        self._omega, self._alpha, self._beta = best
        self._sigma2 = self._omega / (1 - self._alpha - self._beta)
        return best


def _garch_nll(params: Tuple[float, float, float], returns: np.ndarray) -> float:
    omega, alpha, beta = params
    if omega <= 0 or alpha < 0 or beta < 0 or alpha + beta >= 1:
        return 1e10
    sigma2 = omega / (1 - alpha - beta)
    ll = 0.0
    for r in returns:
        sigma2 = omega + alpha * r * r + beta * sigma2
        if sigma2 <= 0:
            return 1e10
        ll += math.log(sigma2) + r * r / sigma2
    return ll / len(returns)


def _fit_garch(returns: np.ndarray) -> Tuple[float, float, float]:
    best_ll = float("inf")
    best = (1e-6, 0.10, 0.85)
    var = float(np.var(returns))
    for a in (0.05, 0.10, 0.15, 0.20):
        for b in (0.70, 0.80, 0.85, 0.88):
            if a + b >= 1:
                continue
            w = var * (1 - a - b)
            ll = _garch_nll((w, a, b), returns)
            if ll < best_ll:
                best_ll, best = ll, (w, a, b)
    return best
