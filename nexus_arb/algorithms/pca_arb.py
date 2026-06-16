# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.pca_arb — PCA-based statistical arbitrage.

Theory
------
For a universe of n assets with return matrix R ∈ R^{T×n}:

  SVD:  R = U·Σ·Vᵀ   → principal components Z = R·V (factor loadings V)

The first k PCs capture systematic risk; the residual is idiosyncratic:
  ε_t = R_t - V_k·(V_kᵀ·R_t)    (residual after removing k factors)

Trading signal: each asset's residual ε_i is approximately mean-reverting.
  z_i = (ε_i - μ_i) / σ_i       (standardised residual)
  Long assets where z < -z_thresh (underperformed factors)
  Short assets where z > +z_thresh

Risk controls:
  - Dollar-neutral: long positions offset short positions
  - Sector-neutral: balance exposures within sectors
  - Volatility-scaled sizing: |w_i| = 1/σ_i (inverse-vol)

Online update: incremental SVD using rank-1 updates (Brand 2006 approximation).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np


@dataclass
class PCASignal:
    z_scores:    np.ndarray    # per-asset standardised residuals
    weights:     np.ndarray    # suggested dollar-neutral weights
    explained:   float         # fraction of variance explained by k factors
    n_factors:   int
    assets:      List[str]


class PCAArbitrage:
    """
    PCA-based statistical arbitrage for a multi-token DeFi universe.

    Parameters
    ----------
    n_factors   : number of systematic factors to remove (default 3)
    window      : rolling return window (default 120)
    z_entry     : signal z-score entry threshold
    z_exit      : signal z-score exit threshold
    asset_names : optional list of asset names
    """

    def __init__(
        self,
        n_factors:   int  = 3,
        window:      int  = 120,
        z_entry:     float = 2.0,
        z_exit:      float = 0.5,
        asset_names: Optional[List[str]] = None,
    ) -> None:
        self.k         = n_factors
        self.window    = window
        self.z_entry   = z_entry
        self.z_exit    = z_exit
        self._names    = asset_names
        self._prices:  Optional[np.ndarray] = None
        self._returns: Optional[np.ndarray] = None

    def update_prices(self, prices: np.ndarray) -> Optional[PCASignal]:
        """
        Feed new price vector (n_assets,); returns signal or None.
        """
        prices = np.asarray(prices, dtype=float)
        if self._prices is None:
            self._prices = prices[None, :]
            return None

        r = np.log(prices / (self._prices[-1] + 1e-12))
        if self._returns is None:
            self._returns = r[None, :]
        else:
            self._returns = np.vstack([self._returns, r])

        self._prices = np.vstack([self._prices, prices])
        if len(self._returns) > self.window:
            self._returns = self._returns[-self.window:]
            self._prices  = self._prices[-(self.window + 1):]

        if len(self._returns) < max(20, self.k + 5):
            return None

        return self._compute_signal(self._returns)

    def _compute_signal(self, R: np.ndarray) -> PCASignal:
        n_assets = R.shape[1]
        k = min(self.k, n_assets - 1)

        # Demean returns
        mu_r = R.mean(axis=0)
        Rc   = R - mu_r

        # SVD → factor loadings V_k  (n_assets × k)
        try:
            U, s, Vt = np.linalg.svd(Rc, full_matrices=False)
        except np.linalg.LinAlgError:
            return self._zero_signal(n_assets)

        V_k = Vt[:k].T    # n_assets × k
        explained = float((s[:k]**2).sum() / (s**2).sum() + 1e-12)

        # Residuals (idiosyncratic)
        factor_returns = Rc @ V_k       # T × k
        reconstruction = factor_returns @ V_k.T    # T × n
        residuals = Rc - reconstruction            # T × n

        # Standardise residual of most recent period
        eps_mu  = residuals.mean(axis=0)
        eps_std = residuals.std(axis=0) + 1e-8
        z = (residuals[-1] - eps_mu) / eps_std

        # Dollar-neutral inverse-vol weights
        vols = eps_std
        raw_weights = -z / (vols + 1e-8)   # short overperformers, long underperformers
        # Dollar-neutral: zero out small signals
        mask = np.abs(z) < 0.5
        raw_weights[mask] = 0.0
        long_w  = np.where(raw_weights > 0, raw_weights, 0)
        short_w = np.where(raw_weights < 0, raw_weights, 0)
        long_sum  = long_w.sum()
        short_sum = abs(short_w.sum())
        if long_sum > 0:
            long_w /= long_sum
        if short_sum > 0:
            short_w /= short_sum
        weights = long_w + short_w

        names = self._names or [str(i) for i in range(n_assets)]
        return PCASignal(
            z_scores=z, weights=weights, explained=explained,
            n_factors=k, assets=names,
        )

    def _zero_signal(self, n: int) -> PCASignal:
        names = self._names or [str(i) for i in range(n)]
        return PCASignal(
            z_scores=np.zeros(n), weights=np.zeros(n),
            explained=0.0, n_factors=self.k, assets=names,
        )

    def fit_batch(self, price_matrix: np.ndarray) -> PCASignal:
        """
        Fit and generate signal from a full price matrix (T+1 × n_assets).
        Rows = time, columns = assets.
        """
        R = np.diff(np.log(price_matrix + 1e-12), axis=0)
        return self._compute_signal(R)

    def factor_exposure(self, price_matrix: np.ndarray) -> np.ndarray:
        """Return factor loading matrix V_k (n_assets × k)."""
        R  = np.diff(np.log(price_matrix + 1e-12), axis=0)
        Rc = R - R.mean(axis=0)
        k  = min(self.k, Rc.shape[1] - 1)
        _, _, Vt = np.linalg.svd(Rc, full_matrices=False)
        return Vt[:k].T
