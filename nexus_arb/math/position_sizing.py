# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.position_sizing — Kelly criterion and risk-parity sizing.

Kelly Criterion
  f* = (p·b - (1-p)) / b   where p=win prob, b=net odds
  Fractional Kelly: κ·f*  (default κ=0.5, half-Kelly)
  Growth rate: E[log(1+f·X)] maximised at f=f*

Risk Parity (inverse-vol)
  w_i = (1/σ_i) / Σ_j(1/σ_j)

Equal Risk Contribution (Maillard, Roncalli & Teïletche 2010)
  Solved by cyclical coordinate descent on the convex program
      min_y ½ yᵀΣy − (1/n) Σ ln y_i,   w = y / Σy
  (Griveau-Billion, Richard & Roncalli 2013): each coordinate update is the
  positive root of Σ_ii y_i² + (Σ_{j≠i} Σ_ij y_j) y_i − 1/n = 0.  At the
  optimum y_i (Σy)_i = 1/n for all i, i.e. equal risk contributions.
"""
from __future__ import annotations

from typing import Sequence

try:
    import numpy as np
    _HAS_NP = True
except ImportError:
    np = None  # type: ignore[assignment]
    _HAS_NP = False


class KellyCriterion:
    """
    Kelly criterion position sizer.

    Parameters
    ----------
    max_fraction   : hard cap on position size (default 0.25)
    kelly_fraction : fractional Kelly multiplier κ (default 0.5)
    """

    def __init__(self, max_fraction: float = 0.25, kelly_fraction: float = 0.5) -> None:
        self.max_fraction = max_fraction
        self.kelly_fraction = kelly_fraction

    def fraction(self, win_prob: float, win_return: float, loss_return: float = 1.0) -> float:
        """
        Optimal fraction of bankroll to risk.

        Parameters
        ----------
        win_prob    : probability of winning (p ∈ (0,1))
        win_return  : profit per unit staked on win (b > 0)
        loss_return : fraction of stake lost on loss (default 1)
        """
        if not 0.0 <= win_prob <= 1.0:
            raise ValueError("win_prob must be in [0, 1]")
        if loss_return <= 0:
            raise ValueError("loss_return must be positive")
        if win_prob <= 0 or win_return <= 0:
            return 0.0
        q = 1.0 - win_prob
        f = (win_prob * win_return - q * loss_return) / (win_return * loss_return)
        return min(max(0.0, f * self.kelly_fraction), self.max_fraction)

    def multi_asset(self, win_probs: np.ndarray, returns: np.ndarray) -> np.ndarray:
        """Independent Kelly fractions for uncorrelated positions."""
        fracs = np.array([self.fraction(p, r) for p, r in zip(win_probs, returns)])
        total = fracs.sum()
        if total > self.max_fraction:
            fracs *= self.max_fraction / total
        return fracs

    def expected_log_growth(self, f: float, win_prob: float, win_return: float) -> float:
        """E[log(1 + f·X)] where X ∈ {win_return, -1}."""
        q = 1.0 - win_prob
        gain = 1 + f * win_return
        loss = 1 - f
        if gain <= 0 or loss <= 0:
            return float("-inf")
        return win_prob * np.log(gain) + q * np.log(loss)

    def optimal_fraction_analytical(self, win_prob: float, win_return: float) -> float:
        """Full Kelly without fractional multiplier (for reference)."""
        q = 1.0 - win_prob
        f = (win_prob * win_return - q) / win_return
        return max(0.0, f)


class RiskParity:
    """
    Risk-parity portfolio construction.

    Parameters
    ----------
    target_vol : target portfolio annualised volatility (default 0.10)
    """

    def __init__(self, target_vol: float = 0.10) -> None:
        self.target_vol = target_vol

    def inverse_vol_weights(self, vols: Sequence[float]) -> np.ndarray:
        """Simple inverse-volatility weights."""
        v = np.asarray(vols, dtype=float)
        if v.size == 0 or not np.all(np.isfinite(v)) or np.any(v <= 0):
            raise ValueError("volatilities must be finite and strictly positive")
        w = 1.0 / v
        return w / w.sum()

    def risk_contribution_weights(
        self,
        cov: np.ndarray,
        tol: float = 1e-8,
        max_iter: int = 1000,
    ) -> np.ndarray:
        """
        Equal risk-contribution weights via cyclical coordinate descent.
        Each asset i contributes RC_i = w_i·(Σw)_i = σ_P²/n.
        """
        cov = np.asarray(cov, dtype=float)
        n = cov.shape[0]
        if cov.shape != (n, n) or not np.allclose(cov, cov.T):
            raise ValueError("cov must be a symmetric square matrix")
        diag = np.diag(cov)
        if np.any(diag <= 0):
            raise ValueError("cov must have strictly positive variances")
        b = 1.0 / n
        y = 1.0 / np.sqrt(diag)              # inverse-vol start
        y *= 1.0 / np.sqrt(n * float(y @ cov @ y))
        for _ in range(max_iter):
            y_prev = y.copy()
            for i in range(n):
                off = float(cov[i] @ y) - cov[i, i] * y[i]
                y[i] = (-off + np.sqrt(off * off + 4.0 * cov[i, i] * b)) / (2.0 * cov[i, i])
            if np.max(np.abs(y - y_prev)) < tol * max(float(np.max(np.abs(y))), 1e-300):
                break
        return y / y.sum()

    def scale_to_target_vol(self, weights: np.ndarray, cov: np.ndarray) -> np.ndarray:
        """Scale weights so portfolio volatility = target_vol."""
        port_var = float(weights @ cov @ weights)
        if port_var <= 0:
            raise ValueError("portfolio variance is zero — cannot scale to a volatility target")
        return weights * (self.target_vol / np.sqrt(port_var))
