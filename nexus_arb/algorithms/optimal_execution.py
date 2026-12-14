# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.optimal_execution — Almgren-Chriss optimal execution.

Theory (Almgren & Chriss 2000)
--------------------------------
Liquidate X shares over N periods of length τ (T = Nτ) to minimise
  E[C] + λ·Var[C]   where λ = risk-aversion (1 / currency)

Price dynamics (arithmetic, σ_abs = sigma · S0 in currency/√time):
  S_k = S_{k-1} + σ_abs·√τ·ξ_k − γ·n_k            permanent impact
  S̃_k = S_{k-1} − η·n_k/τ                         execution price (temporary)

Expected cost / variance of a schedule (holdings x_k after period k):
  E[C]   = ½γX² + (η̃/τ)·Σ n_k²,   η̃ = η − γτ/2  (must be > 0)
  Var[C] = σ_abs²·τ·Σ_{k=1..N} x_k²

Optimal trajectory:
  x_k = sinh(κ(T − t_k)) / sinh(κT) · X,   t_k = kτ
  with  (2/τ²)(cosh(κτ) − 1) = λσ_abs²/η̃
  ⇔  κτ = 2·asinh( ½·τ·σ_abs·√(λ/η̃) )   (closed form)

Special cases:
  λ→0: TWAP (uniform liquidation)
  λ→∞: accelerated front-loading
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Tuple


@dataclass
class ExecutionSchedule:
    trades:     List[float]   # shares to sell each period
    prices:     List[float]   # expected execution price per period
    total_cost: float         # expected implementation shortfall vs S0
    variance:   float         # variance of the shortfall
    is_twap:    bool = False


class AlmgrenChriss:
    """
    Almgren-Chriss optimal liquidation scheduler.

    Parameters
    ----------
    X0        : initial position (shares to liquidate)
    N         : number of trading periods
    sigma     : relative price volatility per unit time (0.01 = 1 %·S0 per √time)
    eta       : temporary impact coefficient  (S̃ = S − η·n/τ)
    gamma     : permanent impact coefficient  (S drops γ per share sold)
    lam       : risk-aversion λ (0 = pure TWAP, large = front-load)
    tau       : duration of each period (default 1.0)
    """

    def __init__(
        self,
        X0:    float = 1000.0,
        N:     int   = 10,
        sigma: float = 0.01,
        eta:   float = 2.5e-7,
        gamma: float = 2.5e-8,
        lam:   float = 1e-6,
        tau:   float = 1.0,
    ) -> None:
        if N < 1:
            raise ValueError("N must be >= 1")
        if tau <= 0 or eta <= 0 or gamma < 0 or lam < 0 or sigma < 0:
            raise ValueError("require tau>0, eta>0, gamma>=0, lam>=0, sigma>=0")
        self.X0    = X0
        self.N     = N
        self.sigma = sigma
        self.eta   = eta
        self.gamma = gamma
        self.lam   = lam
        self.tau   = tau

    @property
    def eta_tilde(self) -> float:
        """η̃ = η − γτ/2 — the effective temporary-impact coefficient."""
        return self.eta - 0.5 * self.gamma * self.tau

    def _kappa(self, S0: float = 1.0) -> float:
        """
        Per-unit-time urgency κ solving (2/τ²)(cosh(κτ) − 1) = λσ_abs²/η̃,
        σ_abs = sigma·S0.  Returns 0 for λ = 0 (TWAP).
        """
        et = self.eta_tilde
        if et <= 0:
            raise ValueError("eta − gamma·tau/2 must be positive for a well-posed AC problem")
        sig_abs = self.sigma * S0
        arg = 0.5 * self.tau * sig_abs * math.sqrt(self.lam / et)
        return 2.0 * math.asinh(arg) / self.tau

    def optimal_schedule(self, S0: float = 100.0) -> ExecutionSchedule:
        """
        Compute optimal sell schedule starting at price S0.
        Returns ExecutionSchedule with per-period trade sizes.
        """
        N   = self.N
        kap = self._kappa(S0)
        T   = N * self.tau

        if kap * T < 1e-10:
            trades = [self.X0 / N] * N
            return self._build_schedule(trades, S0, is_twap=True)

        sh_T = math.sinh(kap * T)
        x = [math.sinh(kap * (T - k * self.tau)) / sh_T * self.X0 for k in range(N + 1)]
        x[0] = self.X0
        x[-1] = 0.0
        trades = [x[k] - x[k + 1] for k in range(N)]
        return self._build_schedule(trades, S0, is_twap=False)

    def twap_schedule(self, S0: float = 100.0) -> ExecutionSchedule:
        """Time-Weighted Average Price schedule (uniform liquidation)."""
        trades = [self.X0 / self.N] * self.N
        return self._build_schedule(trades, S0, is_twap=True)

    def vwap_schedule(self, volume_profile: List[float], S0: float = 100.0) -> ExecutionSchedule:
        """Volume-Weighted schedule proportional to expected volume (len == N)."""
        v = [float(x) for x in volume_profile]
        if len(v) != self.N:
            raise ValueError(f"volume_profile must have exactly N={self.N} entries")
        if any(x < 0 for x in v) or sum(v) <= 0:
            raise ValueError("volume_profile must be non-negative with a positive sum")
        total = sum(v)
        v = [x / total * self.X0 for x in v]
        return self._build_schedule(v, S0, is_twap=False)

    def _build_schedule(self, trades: List[float], S0: float, is_twap: bool) -> ExecutionSchedule:
        """
        Expected execution prices, expected shortfall and its variance for a
        given trade list, under the AC linear-impact model.
        """
        prices = []
        S = S0                     # expected unaffected-by-noise price before trade k
        total_cost = 0.0
        holdings = self.X0
        variance = 0.0
        sig_abs = self.sigma * S0
        for n_k in trades:
            exec_price = S - self.eta * n_k / self.tau     # temporary impact on this trade
            prices.append(exec_price)
            total_cost += n_k * (S0 - exec_price)
            S -= self.gamma * n_k                          # permanent impact after the trade
            holdings -= n_k
            variance += sig_abs ** 2 * self.tau * holdings ** 2
        return ExecutionSchedule(
            trades=trades,
            prices=prices,
            total_cost=total_cost,
            variance=variance,
            is_twap=is_twap,
        )

    def efficient_frontier(
        self, S0: float = 100.0, n_points: int = 20
    ) -> Tuple[List[float], List[float]]:
        """
        Compute E[cost] vs Var[cost] frontier for different λ values.
        Returns (costs, variances).
        """
        lam_orig = self.lam
        costs, variances = [], []
        log_lo, log_hi = -10.0, -3.0
        lam_values = [10 ** (log_lo + (log_hi - log_lo) * i / max(n_points - 1, 1)) for i in range(n_points)]
        for lam in lam_values:
            self.lam = lam
            sched = self.optimal_schedule(S0)
            costs.append(sched.total_cost)
            variances.append(sched.variance)
        self.lam = lam_orig
        return costs, variances
