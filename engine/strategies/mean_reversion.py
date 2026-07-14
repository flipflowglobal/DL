"""
engine/strategies/mean_reversion.py — Rolling mean-reversion signal generator.

Generates BUY / SELL / HOLD signals based on deviation of the latest price
from a rolling window mean.  Signals are withheld until the window is full
to avoid acting on insufficient data.

Ornstein-Uhlenbeck confirmation
--------------------------------
A fixed % deviation from a rolling mean fires just as readily in a trending
market as in a genuinely mean-reverting one — in a trend, "buy the dip"
means buying into a series of lower lows. To guard against that, the price
window is also fit to a discretized Ornstein-Uhlenbeck process via AR(1)
regression:

    x_t = c + phi * x_{t-1} + eps_t

The continuous-time mean-reversion speed is theta = -ln(phi), so the
half-life of a deviation is ln(2)/theta. A series only confirms as mean-
reverting when phi in (0, 1) — phi >= 1 indicates a trend/random walk
(no pull back to the mean), and the strategy withholds the signal.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Optional


class MeanReversionStrategy:
    """
    Generates BUY / SELL / HOLD signals based on price deviation from
    a rolling mean.  Signals are produced only once the window is full.

    Args:
        window:    number of price observations to track (rolling window).
        threshold: fractional deviation required to trigger a signal.
                   Default 0.02 = 2 % from the mean.
        require_mean_reversion: if True (default), a deviation only
            triggers BUY/SELL when the AR(1) fit confirms the series is
            actually mean-reverting (0 < phi < 1). Set False to restore
            the original pure-threshold behaviour.
    """

    def __init__(
        self,
        window: int = 10,
        threshold: float = 0.02,
        require_mean_reversion: bool = True,
    ) -> None:
        if window < 1:
            raise ValueError(f"window must be >= 1, got {window}")
        if threshold <= 0:
            raise ValueError(f"threshold must be > 0, got {threshold}")
        self.prices: deque[float] = deque(maxlen=window)
        self.threshold = threshold
        self.require_mean_reversion = require_mean_reversion
        self._phi: Optional[float] = None
        self._half_life: Optional[float] = None

    def _fit_ar1(self) -> Optional[float]:
        """OLS estimate of phi in x_t = c + phi*x_{t-1} + eps (AR(1) / discretized OU)."""
        xs = list(self.prices)
        if len(xs) < 3:
            return None
        x_prev, x_curr = xs[:-1], xs[1:]
        n = len(x_prev)
        mean_prev = sum(x_prev) / n
        mean_curr = sum(x_curr) / n
        cov = sum((a - mean_prev) * (b - mean_curr) for a, b in zip(x_prev, x_curr))
        var = sum((a - mean_prev) ** 2 for a in x_prev)
        if var <= 0:
            return None
        return cov / var

    def half_life(self) -> Optional[float]:
        """
        Ornstein-Uhlenbeck mean-reversion half-life, in ticks.

        Returns None if the series doesn't confirm as mean-reverting
        (phi outside (0, 1)) or there isn't enough data yet.
        """
        phi = self._fit_ar1()
        self._phi = phi
        if phi is None or phi <= 0 or phi >= 1:
            self._half_life = None
            return None
        self._half_life = math.log(2) / -math.log(phi)
        return self._half_life

    def signal(self, price: float) -> str:
        """
        Consume *price* and return a trading signal.

        Returns:
            "BUY"  — price is below the rolling mean by more than *threshold*
                     (and, if require_mean_reversion, the series is confirmed
                     mean-reverting).
            "SELL" — the symmetric case above the mean.
            "HOLD" — window not yet full, deviation within *threshold*, or
                     (if require_mean_reversion) the series looks like a
                     trend/random walk rather than mean-reverting.
        """
        self.prices.append(price)

        if len(self.prices) < self.prices.maxlen:
            return "HOLD"

        mean = sum(self.prices) / len(self.prices)
        if mean <= 0:
            return "HOLD"

        deviation = (price - mean) / mean

        if abs(deviation) <= self.threshold:
            return "HOLD"

        if self.require_mean_reversion and self.half_life() is None:
            return "HOLD"

        return "BUY" if deviation < 0 else "SELL"
