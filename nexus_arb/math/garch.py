# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.garch — GARCH(1,1) volatility model.

σ²_t = ω + α·ε²_{t-1} + β·σ²_{t-1}
  Stationarity: ω>0, α≥0, β≥0, α+β<1
  Unconditional variance: σ²_∞ = ω/(1-α-β)
  Shock half-life: τ½ = log(0.5)/log(α+β)
  h-step forecast: σ²_{t+h} = σ²_∞ + (α+β)^(h−1)·(σ²_{t+1} − σ²_∞)

Here ε_t are log returns of consecutive observations, so every volatility
is *per observation interval* (multiply by √(periods/year) to annualise).
After ``update`` has consumed return r_t, the stored state is σ²_{t+1},
the conditional variance of the NEXT return.

Fitting: Gaussian quasi-maximum likelihood, σ²_t built only from returns
up to t−1 (no look-ahead), grid-search start refined with scipy's Nelder-Mead when available,
otherwise a grid search alone (Nelder-Mead refinement when scipy is present).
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
        if omega <= 0 or alpha < 0 or beta < 0:
            raise ValueError("GARCH requires ω>0, α≥0, β≥0")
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
        """Feed new price; returns σ_{t+1} (next-return vol) or None until min_obs reached."""
        price = float(price)
        if not math.isfinite(price) or price <= 0:
            raise ValueError(f"GARCHVolatility.update: invalid price {price!r}")
        if self._last_price is not None:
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
        """Per-interval volatility forecasts for the next 1..h returns."""
        sigma2_inf = self.long_run_variance
        ab = self._alpha + self._beta
        result = []
        for i in range(1, h + 1):
            s2_h = sigma2_inf + (ab ** (i - 1)) * (self._sigma2 - sigma2_inf)
            result.append(math.sqrt(max(s2_h, 0.0)))
        return result

    def fit(self, prices: np.ndarray) -> Tuple[float, float, float]:
        """
        Gaussian QMLE fit on the log returns of ``prices``; sets the model
        parameters and filters the conditional variance through the sample
        so the state reflects the latest data.  Returns (omega, alpha, beta).
        """
        P = np.asarray(prices, dtype=float)
        if len(P) < 30:
            raise ValueError("GARCH fit needs at least 30 prices")
        if not np.all(np.isfinite(P)) or np.any(P <= 0):
            raise ValueError("prices must be finite and positive")
        returns = np.diff(np.log(P))
        best = _fit_garch(returns)
        self._omega, self._alpha, self._beta = best
        s2 = self._omega / (1 - self._alpha - self._beta)
        for r in returns:
            s2 = self._omega + self._alpha * r * r + self._beta * s2
        self._sigma2 = s2
        self._last_price = float(P[-1])
        self._n_obs = max(self._n_obs, len(returns))
        return best


def _garch_nll(params: Tuple[float, float, float], returns: np.ndarray) -> float:
    """
    Average Gaussian negative log-likelihood (up to constants):
        (1/T) Σ_t [ ln σ²_t + r_t²/σ²_t ],
        σ²_1 = sample variance,  σ²_{t} = ω + α r²_{t−1} + β σ²_{t−1}.
    σ²_t uses only information before r_t.
    """
    omega, alpha, beta = params
    if omega <= 0 or alpha < 0 or beta < 0 or alpha + beta >= 1:
        return 1e10
    sigma2 = float(np.var(returns)) or omega / (1 - alpha - beta)
    ll = 0.0
    for r in returns:
        if sigma2 <= 0 or not math.isfinite(sigma2):
            return 1e10
        ll += math.log(sigma2) + r * r / sigma2
        sigma2 = omega + alpha * r * r + beta * sigma2
    return ll / len(returns)


def _fit_garch(returns: np.ndarray) -> Tuple[float, float, float]:
    var = float(np.var(returns))
    if var <= 0:
        raise ValueError("returns have zero variance — GARCH is not identifiable")
    # Dense grid (variance targeting ω = var·(1−α−β)) for a robust start.
    best_ll = float("inf")
    best = (var * 0.05, 0.10, 0.85)
    for a in np.linspace(0.02, 0.26, 7):
        for b in np.linspace(0.50, 0.97, 12):
            if a + b >= 0.999:
                continue
            w = var * (1 - a - b)
            ll = _garch_nll((w, float(a), float(b)), returns)
            if ll < best_ll:
                best_ll, best = ll, (w, float(a), float(b))
    try:
        from scipy.optimize import minimize
    except ImportError:          # pragma: no cover - scipy optional
        return best
    # Refine all three parameters jointly; ω optimised in log space.
    def obj(theta):
        return _garch_nll((math.exp(theta[0]), theta[1], theta[2]), returns)
    x0 = [math.log(best[0]), best[1], best[2]]
    res = minimize(obj, x0, method="Nelder-Mead",
                   options={"xatol": 1e-6, "fatol": 1e-10, "maxiter": 2000})
    cand = (math.exp(res.x[0]), float(res.x[1]), float(res.x[2]))
    if cand[1] + cand[2] < 1 and _garch_nll(cand, returns) <= best_ll:
        return cand
    return best
