# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb/kalman_filter.py — Interacting Multiple Model (IMM) filter with
three Unscented Kalman Filters.

Backward-compat class name: KalmanFilter.

State  x = [price, velocity]   (velocity in price units per observation)
Obs    z = price                (H = [1, 0])

Mode Markov matrix (row i → column j = P(mode_{t+1}=j | mode_t=i)):
    pi = [[0.90,0.08,0.02],[0.05,0.93,0.02],[0.10,0.10,0.80]]

Modes (dt = 1 observation):
  0 Trending        x' = [p + v·dt, 0.99·v]          small process noise
  1 Mean-reverting  x' = [p + θ(m − p)·dt, 0]        θ = 0.30, m = slow EWMA
                                                    of the observed prices
  2 Jump-diffusion  x' = [p, 0]                      large process noise
                                                    (jump σ_J = 2 % of price)

The jump is modelled as inflated process noise, not by drawing random
numbers inside the transition function (which would make the sigma-point
propagation stochastic and the filter non-deterministic).  All process and
measurement noise is expressed *relative to the price level* so the filter
behaves identically for a $1 token and a $60 000 token.  The measurement
noise R is adapted online by covariance matching on the fused innovation.

Cycle (Blom & Bar-Shalom IMM):
  1. mixing probabilities μ_{i|j} = π_ij μ_i / c̄_j,  c̄_j = Σ_i π_ij μ_i
  2. mixed initial conditions per mode
  3. UKF predict + update per mode, Gaussian likelihood Λ_j = N(ν_j; 0, S_j)
  4. μ_j ∝ Λ_j c̄_j
  5. moment-matched fused estimate
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np

logger = logging.getLogger("nexus_arb.kalman_filter")

_REGIME_NAMES = ["trending", "mean_reverting", "jump_diffusion"]


@dataclass
class IMMState:
    price_est: float
    velocity_est: float
    price_variance: float
    regime_probs: List[float]
    dominant_regime: str
    dominant_confidence: float
    innovation: float
    filter_healthy: bool
    ts: float = field(default_factory=time.time)


class KalmanFilter:
    """IMM filter with 3 UKFs. Drop-in replacement for the old KalmanFilter."""

    _PI = np.array([
        [0.90, 0.08, 0.02],
        [0.05, 0.93, 0.02],
        [0.10, 0.10, 0.80],
    ], dtype=float)

    # Per-step process-noise standard deviations, as fractions of the price
    # level: (price σ, velocity σ) for each mode.
    _Q_REL = (
        (2e-4, 1e-4),     # trending
        (5e-4, 1e-6),     # mean-reverting
        (2e-2, 1e-6),     # jump (σ_J = 2 %)
    )
    _THETA = 0.30         # mean-reversion speed per observation
    _ANCHOR_ALPHA = 0.02  # EWMA weight of the mean-reversion anchor
    _R_ALPHA = 0.05       # covariance-matching adaptation rate for R
    _R_REL_INIT = 1e-4    # initial measurement σ = 1 bp of price
    _R_REL_FLOOR = 1e-6   # R never below (0.01 bp · price)²

    def __init__(self, event_bus=None) -> None:
        self._bus = event_bus
        self.n = 2
        self._n_modes = 3
        # Unscented transform with α=1, β=2, κ=3−n: all weights positive
        # and well conditioned (the α=1e-3 choice gives W0 ≈ −10⁶ which
        # cancels catastrophically at realistic price magnitudes).
        alpha, beta, kappa = 1.0, 2.0, 3.0 - self.n
        lam = alpha ** 2 * (self.n + kappa) - self.n
        self._lam = lam
        n_sig = 2 * self.n + 1
        self._Wm = np.full(n_sig, 1.0 / (2.0 * (self.n + lam)))
        self._Wc = self._Wm.copy()
        self._Wm[0] = lam / (self.n + lam)
        self._Wc[0] = lam / (self.n + lam) + (1.0 - alpha ** 2 + beta)
        self._reset_state()

    # ── state management ─────────────────────────────────────────────────────

    def _reset_state(self) -> None:
        self._mu = np.array([1.0 / 3.0] * 3)
        self._x: List[np.ndarray] = [np.zeros(self.n) for _ in range(self._n_modes)]
        self._P: List[np.ndarray] = [np.eye(self.n) for _ in range(self._n_modes)]
        self._R = 0.0
        self._anchor = 0.0
        self._initialized = False
        self._last_state: Optional[IMMState] = None
        self._prev_regime: Optional[str] = None

    def _initialize(self, z: float) -> None:
        r0 = (self._R_REL_INIT * z) ** 2
        for j in range(self._n_modes):
            self._x[j] = np.array([z, 0.0])
            self._P[j] = np.diag([r0, (self._R_REL_INIT * z) ** 2])
        self._R = r0
        self._anchor = z
        self._initialized = True

    # ── model ────────────────────────────────────────────────────────────────

    def _f(self, x: np.ndarray, mode: int, dt: float = 1.0) -> np.ndarray:
        p, v = float(x[0]), float(x[1])
        if mode == 0:
            return np.array([p + v * dt, 0.99 * v])
        if mode == 1:
            return np.array([p + self._THETA * (self._anchor - p) * dt, 0.0])
        return np.array([p, 0.0])

    def _Q(self, mode: int, level: float) -> np.ndarray:
        qp, qv = self._Q_REL[mode]
        return np.diag([(qp * level) ** 2, (qv * level) ** 2])

    def _sigma_pts(self, x: np.ndarray, P: np.ndarray) -> np.ndarray:
        n = self.n
        A = (n + self._lam) * (0.5 * (P + P.T))
        try:
            L = np.linalg.cholesky(A)
        except np.linalg.LinAlgError:
            w, V = np.linalg.eigh(A)
            L = V @ np.diag(np.sqrt(np.maximum(w, 0.0)))
        pts = np.empty((2 * n + 1, n))
        pts[0] = x
        for i in range(n):
            pts[i + 1] = x + L[:, i]
            pts[n + i + 1] = x - L[:, i]
        return pts

    def _ukf_step(self, x: np.ndarray, P: np.ndarray, z: float,
                  mode: int) -> Tuple[np.ndarray, np.ndarray, float, float, float]:
        """One UKF predict/update.  Returns (x⁺, P⁺, likelihood, ν, S)."""
        level = max(abs(float(x[0])), 1e-12)
        sig = self._sigma_pts(x, P)
        sp = np.array([self._f(s, mode) for s in sig])
        x_p = self._Wm @ sp
        dev = sp - x_p
        P_p = (dev.T * self._Wc) @ dev + self._Q(mode, level)
        z_s = sp[:, 0]
        z_p = float(self._Wm @ z_s)
        dz = z_s - z_p
        S = float(self._Wc @ (dz * dz)) + self._R
        S = max(S, 1e-300)
        Pxz = (dev.T * self._Wc) @ dz
        K = Pxz / S
        nu = z - z_p
        x_n = x_p + K * nu
        P_n = P_p - np.outer(K, K) * S
        P_n = 0.5 * (P_n + P_n.T)
        # keep P positive semi-definite in the face of round-off
        w, V = np.linalg.eigh(P_n)
        P_n = (V * np.maximum(w, 1e-30 * level * level)) @ V.T
        log_lik = -0.5 * (nu * nu / S + math.log(2.0 * math.pi * S))
        return x_n, P_n, log_lik, nu, S

    # ── public API ───────────────────────────────────────────────────────────

    async def update(self, z: float) -> IMMState:
        async def _emit(name: str, data: dict) -> None:
            if self._bus is not None:
                try:
                    await self._bus.emit(name, {**data, "component": "kalman_filter"})
                except Exception:
                    pass

        z = float(z)
        if not math.isfinite(z) or z <= 0:
            await _emit("filter_anomaly", {"field": "observation", "value": z})
            if self._last_state is not None:
                return self._last_state
            # Never fabricate a starting price.
            raise ValueError(f"KalmanFilter.update: invalid first price observation {z!r}")

        if not self._initialized:
            self._initialize(z)

        m = self._n_modes
        # 1. mixing
        c_bar = self._PI.T @ self._mu                      # c̄_j
        c_bar = np.maximum(c_bar, 1e-300)
        mu_ij = (self._PI * self._mu[:, None]) / c_bar[None, :]   # [i, j] = μ_{i|j}
        x_mix, P_mix = [], []
        for j in range(m):
            xj = sum(mu_ij[i, j] * self._x[i] for i in range(m))
            Pj = np.zeros((self.n, self.n))
            for i in range(m):
                d = self._x[i] - xj
                Pj += mu_ij[i, j] * (self._P[i] + np.outer(d, d))
            x_mix.append(xj)
            P_mix.append(Pj)

        # 2. mode-matched filtering
        log_l = np.empty(m)
        nus = np.empty(m)
        Ss = np.empty(m)
        new_x, new_P = [], []
        for j in range(m):
            xj, Pj, ll, nu, S = self._ukf_step(x_mix[j], P_mix[j], z, j)
            new_x.append(xj)
            new_P.append(Pj)
            log_l[j], nus[j], Ss[j] = ll, nu, S

        # 3. mode probabilities (log-sum-exp for numerical safety)
        log_post = log_l + np.log(c_bar)
        log_post -= log_post.max()
        mu_new = np.exp(log_post)
        mu_new /= mu_new.sum()
        mu_new = np.clip(mu_new, 1e-6, 1.0)
        mu_new /= mu_new.sum()

        # 4. fused prior innovation (before overwriting) for R adaptation
        nu_f = float(c_bar @ nus / c_bar.sum())
        hph_f = float(c_bar @ (Ss - self._R) / c_bar.sum())

        self._mu = mu_new
        self._x = new_x
        self._P = new_P

        x_fus = sum(self._mu[j] * self._x[j] for j in range(m))
        P_fus = np.zeros((self.n, self.n))
        for j in range(m):
            d = self._x[j] - x_fus
            P_fus += self._mu[j] * (self._P[j] + np.outer(d, d))

        # 5. covariance-matching R update and anchor update
        r_floor = (self._R_REL_FLOOR * z) ** 2
        r_obs = max(nu_f * nu_f - hph_f, r_floor)
        self._R = (1.0 - self._R_ALPHA) * self._R + self._R_ALPHA * r_obs
        self._anchor = (1.0 - self._ANCHOR_ALPHA) * self._anchor + self._ANCHOR_ALPHA * z

        dom_idx = int(np.argmax(self._mu))
        dom_regime = _REGIME_NAMES[dom_idx]
        price_var = float(max(P_fus[0, 0], 0.0))
        innovation = z - float(x_fus[0])
        healthy = bool(np.all(np.isfinite(x_fus)) and math.isfinite(price_var)
                       and price_var < (0.5 * z) ** 2)

        state = IMMState(
            price_est=float(x_fus[0]),
            velocity_est=float(x_fus[1]),
            price_variance=price_var,
            regime_probs=self._mu.tolist(),
            dominant_regime=dom_regime,
            dominant_confidence=float(self._mu[dom_idx]),
            innovation=float(innovation),
            filter_healthy=healthy,
        )
        if not healthy:
            await _emit("imm_divergence", {"reason": "non-finite or exploding fused estimate"})
            self.reset()
            # fall back to the observation itself — a real price, not a guess
            state.price_est = z
            state.velocity_est = 0.0
            return state

        await _emit("imm_update", {"price_est": state.price_est, "regime": dom_regime})
        if self._prev_regime and self._prev_regime != dom_regime:
            await _emit("regime_change", {"from": self._prev_regime, "to": dom_regime})
        self._prev_regime = dom_regime
        self._last_state = state
        return state

    @property
    def price_estimate(self) -> Optional[float]:
        """Latest fused price estimate, or None before the first observation."""
        return self._last_state.price_est if self._last_state else None

    def predict(self, steps: int = 1) -> Optional[float]:
        """Linear extrapolation of the fused estimate; None before any data."""
        if self._last_state is None:
            return None
        return self._last_state.price_est + self._last_state.velocity_est * steps

    def reset(self) -> None:
        self._reset_state()
        logger.info("KalmanFilter (IMM) reset")
