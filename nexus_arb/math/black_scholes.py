# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.black_scholes — Black-Scholes option pricing and Greeks.

  d1 = [ln(S/K) + (r + σ²/2)·T] / (σ√T)
  d2 = d1 - σ√T
  Call = S·N(d1) - K·e^{-rT}·N(d2)
  Put  = K·e^{-rT}·N(-d2) - S·N(-d1)

Greeks (call):
  Δ = N(d1)                              Γ = n(d1)/(S·σ√T)
  Θ = [-S·n(d1)·σ/(2√T) - rKe^{-rT}N(d2)] / 365
  ν = S·n(d1)·√T / 100                  ρ = K·T·e^{-rT}·N(d2) / 100

Implied vol: Newton-Raphson inversion C(σ)=market_price.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional


@dataclass
class Greeks:
    delta: float
    gamma: float
    theta: float   # per calendar day
    vega:  float   # per 1% vol move
    rho:   float   # per 1% rate move


class BlackScholes:
    """
    Black-Scholes European option pricer.

    Parameters
    ----------
    S     : spot price
    K     : strike price
    T     : time to expiry (years)
    r     : risk-free rate (annualised, continuous)
    sigma : implied/historical volatility (annualised)
    """

    def __init__(self, S: float, K: float, T: float, r: float, sigma: float) -> None:
        self.S = S
        self.K = K
        self.T = T
        self.r = r
        self.sigma = sigma

    @staticmethod
    def _N(x: float) -> float:
        return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

    @staticmethod
    def _n(x: float) -> float:
        return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)

    def _d1_d2(self):
        if self.T <= 0 or self.sigma <= 0:
            return float("nan"), float("nan")
        d1 = (math.log(self.S / self.K) + (self.r + 0.5 * self.sigma**2) * self.T) / (
            self.sigma * math.sqrt(self.T)
        )
        return d1, d1 - self.sigma * math.sqrt(self.T)

    def call_price(self) -> float:
        d1, d2 = self._d1_d2()
        if math.isnan(d1):
            return max(self.S - self.K * math.exp(-self.r * self.T), 0.0)
        return self.S * self._N(d1) - self.K * math.exp(-self.r * self.T) * self._N(d2)

    def put_price(self) -> float:
        d1, d2 = self._d1_d2()
        if math.isnan(d1):
            return max(self.K * math.exp(-self.r * self.T) - self.S, 0.0)
        return self.K * math.exp(-self.r * self.T) * self._N(-d2) - self.S * self._N(-d1)

    def greeks(self, option_type: str = "call") -> Greeks:
        d1, d2 = self._d1_d2()
        is_call = option_type == "call"
        if math.isnan(d1):
            # At expiry (T=0 or sigma=0): delta is binary on moneyness; all other Greeks vanish
            if is_call:
                delta = 1.0 if self.S > self.K else 0.0
            else:
                delta = -1.0 if self.S < self.K else 0.0
            return Greeks(delta=delta, gamma=0.0, theta=0.0, vega=0.0, rho=0.0)

        sT = math.sqrt(max(self.T, 1e-10))
        nd1 = self._n(d1)
        disc = math.exp(-self.r * self.T)

        delta = self._N(d1) if is_call else self._N(d1) - 1.0
        gamma = nd1 / (self.S * self.sigma * sT)
        vega  = self.S * nd1 * sT / 100.0
        theta = (
            -self.S * nd1 * self.sigma / (2 * sT)
            + (-self.r * self.K * disc * self._N(d2) if is_call else self.r * self.K * disc * self._N(-d2))
        ) / 365.0
        rho = (
            self.K * self.T * disc * self._N(d2) / 100.0 if is_call
            else -self.K * self.T * disc * self._N(-d2) / 100.0
        )
        return Greeks(delta=delta, gamma=gamma, theta=theta, vega=vega, rho=rho)

    def implied_vol(
        self,
        market_price: float,
        option_type: str = "call",
        tol: float = 1e-8,
        max_iter: int = 200,
    ) -> Optional[float]:
        """
        Implied volatility by safeguarded Newton-Raphson (bisection fallback
        on the bracket [1e-6, 10]).  Returns None when ``market_price`` lies
        outside the no-arbitrage bounds or no root is found — never an
        unconverged guess.  ``self.sigma`` is left unchanged.
        """
        if option_type not in ("call", "put"):
            raise ValueError("option_type must be 'call' or 'put'")
        if self.T <= 0 or self.S <= 0 or self.K <= 0:
            return None
        disc_K = self.K * math.exp(-self.r * self.T)
        if option_type == "call":
            lower, upper = max(self.S - disc_K, 0.0), self.S
        else:
            lower, upper = max(disc_K - self.S, 0.0), disc_K
        if not (lower < market_price < upper):
            return None

        saved = self.sigma

        def price_at(sig: float) -> float:
            self.sigma = sig
            return self.call_price() if option_type == "call" else self.put_price()

        try:
            lo, hi = 1e-6, 10.0
            if price_at(hi) < market_price or price_at(lo) > market_price:
                return None
            sigma = 0.3
            for _ in range(max_iter):
                diff = price_at(sigma) - market_price
                if abs(diff) < tol:
                    return sigma
                if diff > 0:
                    hi = sigma
                else:
                    lo = sigma
                d1, _ = self._d1_d2()
                vega_raw = self.S * self._n(d1) * math.sqrt(self.T)
                step_ok = vega_raw > 1e-14
                if step_ok:
                    cand = sigma - diff / vega_raw
                    step_ok = lo < cand < hi
                sigma = cand if step_ok else 0.5 * (lo + hi)
                if hi - lo < 1e-12:
                    return sigma
            return None
        finally:
            self.sigma = saved

    @classmethod
    def put_call_parity_check(cls, call: float, put: float, S: float, K: float, T: float, r: float) -> float:
        """C - P - S + K·e^{-rT} should equal 0 (returns deviation)."""
        return call - put - S + K * math.exp(-r * T)
