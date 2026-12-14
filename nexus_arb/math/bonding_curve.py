# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.bonding_curve — AMM bonding curve price models.

Supported curves:
  CONSTANT_PRODUCT  x·y = k                        (Uniswap V2)
  CONSTANT_SUM      x + y = k                      (stable, no slip)
  STABLESWAP        A·Σx + D = A·n^n·D + D^(n+1)/(n^n·Πx)  (Curve)
  CONCENTRATED      Uniswap V3 within one tick range: constant product
                    on the VIRTUAL reserves x_v = L/√P, y_v = L·√P
                    (callers must pass virtual reserves; trades that would
                    cross an initialised tick are not modelled)

StableSwap is the 2-coin Curve invariant with Ann = A·n^n (whitepaper form).
"""
from __future__ import annotations

import enum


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
        """Marginal price −dy/dx (y per x, before fee) at current reserves."""
        if reserve_x <= 0 or reserve_y <= 0:
            raise ValueError("reserves must be positive")
        if self.curve_type in (BondingCurveType.CONSTANT_PRODUCT, BondingCurveType.CONCENTRATED):
            return reserve_y / reserve_x
        if self.curve_type == BondingCurveType.CONSTANT_SUM:
            return 1.0
        return self._stableswap_price(reserve_x, reserve_y)

    def _stableswap_price(self, x: float, y: float) -> float:
        A, n = self.amp, 2
        D = self._stableswap_D(x, y)
        # Invariant G(x,y) = Ann(x+y) + D − Ann·D − D³/(4xy) = 0
        # −dy/dx = G_x / G_y = (Ann + D³/(4x²y)) / (Ann + D³/(4xy²))
        Ann = A * n**n
        gx = Ann + D**(n + 1) / (n**n * x * x * y)
        gy = Ann + D**(n + 1) / (n**n * x * y * y)
        return gx / gy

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
        if dx < 0:
            raise ValueError("dx must be non-negative")
        if reserve_x <= 0 or reserve_y <= 0:
            raise ValueError("reserves must be positive")
        dx_fee = dx * (1.0 - self.fee)
        if self.curve_type in (BondingCurveType.CONSTANT_PRODUCT, BondingCurveType.CONCENTRATED):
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
        if dy < 0:
            raise ValueError("dy must be non-negative")
        if dy >= reserve_y:
            raise ValueError("requested output exceeds pool reserve")
        if self.curve_type in (BondingCurveType.CONSTANT_PRODUCT, BondingCurveType.CONCENTRATED):
            k = reserve_x * reserve_y
            dx_raw = k / (reserve_y - dy) - reserve_x
            return dx_raw / (1.0 - self.fee)
        if self.curve_type == BondingCurveType.CONSTANT_SUM:
            return dy / (1.0 - self.fee)
        lo, hi = 0.0, max(reserve_x, dy)
        while self.out_given_in(hi, reserve_x, reserve_y) < dy:
            hi *= 2.0
            if hi > 1e12 * (reserve_x + reserve_y):
                raise ValueError("output not reachable on this StableSwap pool")
        for _ in range(200):
            mid = (lo + hi) / 2
            if self.out_given_in(mid, reserve_x, reserve_y) < dy:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2
