# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.pairs_trading — Statistical arbitrage via cointegration.

Theory
------
Pairs (Engle-Granger 1987): if X,Y are I(1) but β·X - Y is I(0),
the spread S_t = Y_t - β·X_t is mean-reverting.

Cointegration test (simplified OLS + ADF):
  1. Regress Y on X: β = Cov(X,Y)/Var(X)
  2. Compute spread: S = Y - β·X
  3. ADF test on S to confirm stationarity (unit root absent)

Spread dynamics (Ornstein-Uhlenbeck):
  dS = κ(μ - S)dt + σ dW
  κ = mean-reversion speed, μ = long-run mean, σ = diffusion

Trading signals:
  Entry long:  S < μ - z_entry·σ_S     (spread below lower band)
  Entry short: S > μ + z_entry·σ_S
  Exit:        |S - μ| < z_exit·σ_S    (spread near mean)
  Stop-loss:   |S - μ| > z_stop·σ_S
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import List, Optional, Tuple

import numpy as np


class Signal(Enum):
    ENTER_LONG  = "enter_long"
    ENTER_SHORT = "enter_short"
    EXIT        = "exit"
    STOP        = "stop"
    HOLD        = "hold"


@dataclass
class SpreadState:
    spread:     float
    mean:       float
    std:        float
    z_score:    float
    beta:       float
    signal:     Signal
    kappa:      float   # mean-reversion speed (per period)
    half_life:  float   # log(2)/κ in periods


class PairsTrader:
    """
    Statistical arbitrage via Engle-Granger cointegration + OU spread model.

    Parameters
    ----------
    z_entry   : z-score threshold to enter (default 2.0)
    z_exit    : z-score threshold to exit  (default 0.5)
    z_stop    : z-score stop-loss          (default 3.5)
    window    : rolling window for spread stats estimation
    min_obs   : minimum observations before trading
    """

    def __init__(
        self,
        z_entry:  float = 2.0,
        z_exit:   float = 0.5,
        z_stop:   float = 3.5,
        window:   int   = 60,
        min_obs:  int   = 30,
    ) -> None:
        self.z_entry = z_entry
        self.z_exit  = z_exit
        self.z_stop  = z_stop
        self.window  = window
        self.min_obs = min_obs

        self._X_hist: List[float] = []
        self._Y_hist: List[float] = []
        self._spreads: List[float] = []
        self._beta: Optional[float] = None
        self._in_position: Optional[Signal] = None

    def _estimate_beta(self) -> Optional[float]:
        """OLS hedge ratio β = Cov(X,Y)/Var(X) over the window; None if X is flat."""
        X = np.asarray(self._X_hist[-self.window:], dtype=float)
        Y = np.asarray(self._Y_hist[-self.window:], dtype=float)
        Xc = X - X.mean()
        var_X = float(Xc @ Xc)
        if var_X <= 1e-12 * max(float(X @ X), 1e-300):
            return None
        return float(Xc @ (Y - Y.mean())) / var_X

    def _ou_params(self, spreads: np.ndarray) -> Tuple[float, float, float]:
        """
        Estimate discrete OU parameters via OLS on ΔS_t = a + b·S_{t-1} + e_t.
        κ = −b (per period), μ = −a/b, σ = std(e).  When b ≥ 0 the spread
        shows no mean reversion: κ = 0 and μ = sample mean.
        """
        S  = spreads
        dS = np.diff(S)
        S_lag = S[:-1]
        if len(S_lag) < 5:
            return 0.0, float(np.mean(S)), float(np.std(S))
        Sl = S_lag - S_lag.mean()
        den = float(Sl @ Sl)
        if den <= 0:
            return 0.0, float(np.mean(S)), 0.0
        b  = float(Sl @ dS) / den
        a  = float(np.mean(dS)) - b * float(np.mean(S_lag))
        resid = dS - (a + b * S_lag)
        sigma = float(np.std(resid))
        if b >= 0:
            return 0.0, float(np.mean(S)), sigma
        return -b, -a / b, sigma

    def update(self, price_x: float, price_y: float) -> SpreadState:
        """
        Feed new price pair; returns spread state and trading signal.

        During warm-up (fewer than ``min_obs`` pairs) or when the hedge ratio
        is undefined (flat X), numeric fields are NaN and the signal is HOLD —
        no placeholder values are invented.
        """
        price_x, price_y = float(price_x), float(price_y)
        if not (math.isfinite(price_x) and math.isfinite(price_y)):
            raise ValueError("PairsTrader.update: prices must be finite")
        self._X_hist.append(price_x)
        self._Y_hist.append(price_y)
        # bound memory: only the rolling window is ever used
        if len(self._X_hist) > self.window:
            del self._X_hist[: len(self._X_hist) - self.window]
            del self._Y_hist[: len(self._Y_hist) - self.window]

        nan = float("nan")
        beta = self._estimate_beta() if len(self._X_hist) >= self.min_obs else None
        if beta is None:
            return SpreadState(
                spread=nan, mean=nan, std=nan, z_score=nan,
                beta=nan, signal=Signal.HOLD, kappa=0.0, half_life=float("inf"),
            )
        self._beta = beta

        # Spread series over the window with the CURRENT hedge ratio, so the
        # OU fit is not contaminated by spreads built with stale betas.
        X = np.asarray(self._X_hist, dtype=float)
        Y = np.asarray(self._Y_hist, dtype=float)
        S_arr = Y - beta * X
        self._spreads = S_arr.tolist()
        spread = float(S_arr[-1])
        kappa, mu, _sigma = self._ou_params(S_arr)
        std_s = float(np.std(S_arr))

        z = (spread - mu) / std_s if std_s > 0 else 0.0
        half_life = math.log(2) / kappa if kappa > 0 else float("inf")

        signal = self._classify_signal(z, mean_reverting=kappa > 0)
        return SpreadState(
            spread=spread, mean=mu, std=std_s, z_score=z,
            beta=beta, signal=signal, kappa=kappa, half_life=half_life,
        )

    def _classify_signal(self, z: float, mean_reverting: bool = True) -> Signal:
        if self._in_position is None:
            if not mean_reverting:
                return Signal.HOLD          # never open a position on a non-reverting spread
            if z < -self.z_entry:
                self._in_position = Signal.ENTER_LONG
                return Signal.ENTER_LONG
            if z > self.z_entry:
                self._in_position = Signal.ENTER_SHORT
                return Signal.ENTER_SHORT
            return Signal.HOLD

        # Already in position
        if abs(z) > self.z_stop:
            self._in_position = None
            return Signal.STOP
        if abs(z) < self.z_exit:
            self._in_position = None
            return Signal.EXIT
        return Signal.HOLD

    def reset(self) -> None:
        self._in_position = None

    def adf_statistic(self) -> Optional[float]:
        """
        ADF test statistic for spread stationarity (simplified).
        More negative = stronger evidence of mean reversion.
        """
        if len(self._spreads) < 20:       # requires window >= 20
            return None
        S = np.asarray(self._spreads[-self.window:], dtype=float)
        dS = np.diff(S)
        S_lag = S[:-1] - S[:-1].mean()
        denom = float(S_lag @ S_lag)
        if denom < 1e-12:
            return None
        b = float(S_lag @ dS) / denom
        resid = dS - b * S_lag
        dof = len(resid) - 2                 # intercept + slope estimated
        if dof <= 0:
            return None
        se = math.sqrt(float(resid @ resid) / dof) / math.sqrt(denom)
        return b / (se + 1e-12)
