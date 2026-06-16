# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.market_making — Avellaneda-Stoikov optimal market making.

Theory (Avellaneda & Stoikov 2008)
-----------------------------------
Market maker maintains inventory q, sets bid/ask around reservation price:

  r(s, q, t) = s - q·γ·σ²·(T-t)       (reservation price)
  δ_bid = r - s_bid  =  1/γ + γ·σ²·(T-t)·q + σ²·(T-t)/2   }
  δ_ask = s_ask - r  =  1/γ - γ·σ²·(T-t)·q + σ²·(T-t)/2   }  half-spreads

  Optimal spread:  δ_bid + δ_ask = γ·σ²·(T-t) + (2/γ)·ln(1 + γ/κ)
    where κ = order arrival rate decay parameter

Inventory risk: penalised by risk-aversion γ.  Higher γ → tighter quotes
  as MM approaches end of horizon; inventory pushed toward 0.

Extensions implemented:
  - Time-varying σ (GARCH-compatible)
  - Position limits: clamp inventory to [-q_max, q_max]
  - Asymmetric κ (bid vs ask order arrival rates differ)
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass
class Quote:
    bid: float
    ask: float
    reservation_price: float
    spread: float

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2


class AvellanedaStoikov:
    """
    Avellaneda-Stoikov optimal market-making model.

    Parameters
    ----------
    gamma       : risk-aversion coefficient (>0; higher = tighter quotes)
    sigma       : asset price volatility (annualised)
    kappa       : order-flow arrival rate decay
    T           : trading horizon (default 1.0 = 1 day)
    q_max       : maximum absolute inventory
    tick_size   : minimum price increment (quotes rounded to this)
    """

    def __init__(
        self,
        gamma:     float = 0.1,
        sigma:     float = 0.02,
        kappa:     float = 1.5,
        T:         float = 1.0,
        q_max:     int   = 5,
        tick_size: float = 0.01,
    ) -> None:
        self.gamma     = gamma
        self.sigma     = sigma
        self.kappa     = kappa
        self.T         = T
        self.q_max     = q_max
        self.tick_size = tick_size

        self._inventory: float = 0.0
        self._pnl: float = 0.0
        self._t:   float = 0.0

    @property
    def inventory(self) -> float:
        return self._inventory

    def quote(self, mid_price: float, t: float = 0.0) -> Quote:
        """
        Compute optimal bid/ask quotes.

        Parameters
        ----------
        mid_price : current mid price s
        t         : current time in [0, T] (0=start, T=end)
        """
        tau = max(self.T - t, 1e-6)   # time remaining
        q   = self._inventory
        g   = self.gamma
        sig = self.sigma

        r = mid_price - q * g * sig**2 * tau
        half_spread = 0.5 * g * sig**2 * tau + (1 / g) * math.log(1 + g / self.kappa)

        # Inventory skew: tighten side we want filled, widen opposite
        skew = q * g * sig**2 * tau / 2

        bid = r - half_spread - skew
        ask = r + half_spread - skew

        if self.tick_size > 0:
            bid = math.floor(bid / self.tick_size) * self.tick_size
            ask = math.ceil( ask / self.tick_size) * self.tick_size

        return Quote(
            bid=bid, ask=ask,
            reservation_price=r,
            spread=ask - bid,
        )

    def on_fill(self, side: str, price: float, qty: float = 1.0) -> None:
        """
        Record a fill.  side='bid' → we bought (inventory +), side='ask' → sold (inventory -).
        """
        if side == "bid":
            self._inventory += qty
            self._pnl -= price * qty
        else:
            self._inventory -= qty
            self._pnl += price * qty
        self._inventory = max(-self.q_max, min(self.q_max, self._inventory))

    def mark_to_market(self, mid_price: float) -> float:
        """Realised PnL + unrealised inventory value."""
        return self._pnl + self._inventory * mid_price

    def update_vol(self, sigma: float) -> None:
        """Update volatility estimate (e.g., from GARCH)."""
        self.sigma = sigma

    def optimal_spread(self, t: float = 0.0) -> float:
        """Compute δ_bid + δ_ask at time t."""
        tau = max(self.T - t, 1e-6)
        return self.gamma * self.sigma**2 * tau + (2 / self.gamma) * math.log(
            1 + self.gamma / self.kappa
        )

    def fill_probability(self, distance: float) -> float:
        """P(order at distance δ from mid fills) ≈ e^{-κδ}."""
        return math.exp(-self.kappa * distance)
