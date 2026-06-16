# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.bonding_curve — AMM bonding curve price models.

Supported curves:
  CONSTANT_PRODUCT  x·y = k                        (Uniswap V2)
  CONSTANT_SUM      x + y = k                      (stable, no slip)
  STABLESWAP        A·Σx + D = A·n^n·D + D^(n+1)/(n^n·Πx)  (Curve)
  CONCENTRATED      CLMM tick-range approximation  (Uniswap V3)
"""
from __future__ import annotations

import enum
import math
from dataclasses import dataclass


class BondingCurveType(enum.Enum):
    CONSTANT_PRODUCT = "constant_product"
    CONSTANT_SUM     = "constant_sum"
    STABLESWAP       = "stableswap"
    CONCENTRATED     = "concentrated"


class BondingCurve:
    """
    Unified AMM bonding curve with price query and trade simulation.

    Parameters
    ----------
    curve_type : BondingCurveType
    amp        : float  StableSwap amplification A (default 100)
    fee        : float  swap fee fraction (default 0.003)
    """

    def __init__(
        self,
        curve_type: BondingCurveType = BondingCurveType.CONSTANT_PRODUCT,
        amp: float = 100.0,
        fee: float = 0.003,
    ) -> None:
        self.curve_type = curve_type
        self.amp = amp
        self.fee = fee

    # ── Spot price ────────────────────────────────────────────────────────────

    def price(self, reserve_x: float, reserve_y: float) -> float:
        """Marginal price dy/dx at current reserves."""
        if reserve_x <= 0 or reserve_y <= 0:
            return 0.0
        if self.curve_type == BondingCurveType.CONSTANT_PRODUCT:
            return reserve_y / reserve_x
        if self.curve_type == BondingCurveType.CONSTANT_SUM:
            return 1.0
        return self._stableswap_price(reserve_x, reserve_y)

    def _stableswap_price(self, x: float, y: float) -> float:
        A, n = self.amp, 2
        D = self._stableswap_D(x, y)
        num = A * n**n * y + D**(n + 1) / (n**n * x**2)
        den = A * n**n * x + D**(n + 1) / (n**n * y**2)
        return num / den if den > 0 else 1.0

    def _stableswap_D(self, x: float, y: float, tol: float = 1e-9) -> float:
        """Newton-Raphson for StableSwap invariant D."""
        A, n = self.amp, 2
        S = x + y
        D = S
        An = A * n**n
        for _ in range(256):
            D_prev = D
            D_P = D**3 / (n**n * x * y + 1e-30)
            D = (An * S + D_P * n) * D / ((An - 1) * D + (n + 1) * D_P)
            if abs(D - D_prev) < tol:
                break
        return D

    # ── Trade simulation ──────────────────────────────────────────────────────

    def out_given_in(self, dx: float, reserve_x: float, reserve_y: float) -> float:
        """Amount of y received for dx input (post-fee)."""
        dx_fee = dx * (1.0 - self.fee)
        if self.curve_type == BondingCurveType.CONSTANT_PRODUCT:
            k = reserve_x * reserve_y
            return reserve_y - k / (reserve_x + dx_fee)
        if self.curve_type == BondingCurveType.CONSTANT_SUM:
            return min(dx_fee, reserve_y)
        return self._stableswap_out(dx_fee, reserve_x, reserve_y)

    def _stableswap_out(self, dx: float, x: float, y: float, tol: float = 1e-9) -> float:
        A, n = self.amp, 2
        D = self._stableswap_D(x, y)
        x_new = x + dx
        An = A * n**n
        c = D**(n + 1) / (An * n**n * x_new + 1e-30)
        b = x_new + D / (An + 1e-30)
        y_new = D
        for _ in range(256):
            y_prev = y_new
            y_new = (y_new**2 + c) / (2 * y_new + b - D)
            if abs(y_new - y_prev) < tol:
                break
        return max(y - y_new, 0.0)

    def in_given_out(self, dy: float, reserve_x: float, reserve_y: float) -> float:
        """Amount of x required to receive dy output (incl. fee)."""
        if self.curve_type == BondingCurveType.CONSTANT_PRODUCT:
            k = reserve_x * reserve_y
            dx_raw = k / (reserve_y - dy) - reserve_x
            return dx_raw / (1.0 - self.fee)
        if self.curve_type == BondingCurveType.CONSTANT_SUM:
            return dy / (1.0 - self.fee)
        lo, hi = 0.0, reserve_x * 10
        for _ in range(64):
            mid = (lo + hi) / 2
            if self.out_given_in(mid, reserve_x, reserve_y) < dy:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2
