# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.optimal_execution — Almgren-Chriss optimal execution.

Theory (Almgren & Chriss 2000)
--------------------------------
Liquidate X shares over N periods to minimise:
  E[C] + λ·Var[C]   where λ = risk-aversion

Temporary impact: g(v) = η·v           (linear, η = temporary impact factor)
Permanent impact:  h(v) = γ·v          (linear, γ = permanent impact factor)

Optimal strategy (discrete): sell n_k shares in period k
  n_k = 2 sinh(κ/2) / sinh(Nκ) · cosh(κ·(N-k+0.5)) · X₀
  where κ solves: 2 sinh²(κ/2) = λ·σ²·τ / η  (τ = period length)

Special cases:
  λ→0: TWAP (uniform liquidation)
  λ→∞: accelerated front-loading

Extensions:
  - VWAP target: volume-weighted scheduling
  - Adaptive rebalancing: re-solve at each step given remaining inventory
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import math as _math


@dataclass
class ExecutionSchedule:
    trades:     List[float]   # shares to sell each period
    prices:     List[float]   # expected price per period
    total_cost: float
    variance:   float
    is_twap:    bool = False


class AlmgrenChriss:
    """
    Almgren-Chriss optimal liquidation scheduler.

    Parameters
    ----------
    X0        : initial position (shares to liquidate)
    N         : number of trading periods
    sigma     : price volatility per period (e.g., 0.01 = 1% per period)
    eta       : temporary impact coefficient  (cost = η × trade_rate²)
    gamma     : permanent impact coefficient  (cost = γ × cumulative_trade)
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
        self.X0    = X0
        self.N     = N
        self.sigma = sigma
        self.eta   = eta
        self.gamma = gamma
        self.lam   = lam
        self.tau   = tau

    def _kappa(self) -> float:
        """Solve 2·sinh²(κ/2) = λ·σ²·τ/η for κ."""
        rhs = self.lam * self.sigma**2 * self.tau / (self.eta + 1e-30)
        # Approximate: 2sinh²(κ/2) ≈ κ² for small κ → κ ≈ √rhs
        kappa = math.sqrt(rhs)
        # Refine with one Newton step
        for _ in range(50):
            sk2 = math.sinh(kappa / 2)
            fk  = 2 * sk2**2 - rhs
            dfk = 2 * sk2 * math.cosh(kappa / 2)
            if abs(dfk) < 1e-15:
                break
            kappa -= fk / dfk
            kappa = max(kappa, 1e-8)
        return kappa

    def optimal_schedule(self, S0: float = 100.0) -> ExecutionSchedule:
        """
        Compute optimal sell schedule starting at price S0.
        Returns ExecutionSchedule with per-period trade sizes.
        """
        N   = self.N
        kap = self._kappa()

        if kap < 1e-8 or math.sinh(N * kap) < 1e-12:
            # Degenerate: TWAP
            trades = [self.X0 / N] * N
            return self._build_schedule(trades, S0, is_twap=True)

        # Optimal trajectory x_k = holdings after period k
        c1 = 2 * math.sinh(kap / 2) / math.sinh(N * kap)
        x  = [c1 * math.cosh(kap * (N - k + 0.5)) * self.X0 for k in range(N + 1)]
        x[0] = self.X0
        x[-1] = 0.0
        trades = [x[k] - x[k + 1] for k in range(N)]
        return self._build_schedule(trades, S0, is_twap=False)

    def twap_schedule(self, S0: float = 100.0) -> ExecutionSchedule:
        """Time-Weighted Average Price schedule (uniform liquidation)."""
        trades = [self.X0 / self.N] * self.N
        return self._build_schedule(trades, S0, is_twap=True)

    def vwap_schedule(self, volume_profile: List[float], S0: float = 100.0) -> ExecutionSchedule:
        """Volume-Weighted schedule proportional to expected volume."""
        v = [float(x) for x in volume_profile[:self.N]]
        total = sum(v) or 1.0
        v = [x / total * self.X0 for x in v]
        return self._build_schedule(v, S0, is_twap=False)

    def _build_schedule(self, trades: List[float], S0: float, is_twap: bool) -> ExecutionSchedule:
        prices = []
        S = S0
        cumulative_impact = 0.0
        total_cost = 0.0
        variance = 0.0

        for n_k in trades:
            v_k = n_k / (self.tau + 1e-30)
            S   -= self.gamma * n_k   # permanent impact
            cumulative_impact += self.gamma * n_k
            exec_price = S - self.eta * v_k   # temporary impact
            prices.append(exec_price)
            total_cost += n_k * (S0 - exec_price)
            variance += (n_k * self.sigma * S0) ** 2 * self.tau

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
