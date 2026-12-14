# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.particle_filter — Sequential Monte Carlo (Particle Filter).

Theory
------
State-space model:
  x_t = f(x_{t-1}) + q_t        (process noise q_t ~ N(0, Q))
  y_t = h(x_t) + r_t            (observation noise r_t ~ N(0, R))

SIR (Sequential Importance Resampling) filter:
  1. Propagate: x_t^i ~ p(x_t | x_{t-1}^i)
  2. Weight:    w_t^i ∝ p(y_t | x_t^i)
  3. Resample:  systematic resampling when ESS < N/2

State vector: [price, velocity, log-volatility]  (3D)
  price_{t+1} = price_t + velocity_t + N(0, (√Q_p · vol_t · price_t)²)
  velocity (price units/step), AR(1): v_{t+1} = κ·v_t + N(0, (Q_v · price_t)²)
  log-volatility AR(1):  log vol_{t+1} = ρ·log vol_t + N(0, Q_vol)
  observation:  y_t = price_t + N(0, (R_obs · y_t)²)

All price-dimensioned noise is *relative to the price level* (vol_t is a
return volatility, R_obs a fractional quote error), so the filter works
unchanged for any token price.  With absolute noise the defaults
(R = 0.01) would assign zero likelihood to every particle for a $2000
asset and the filter would degenerate.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np


@dataclass
class ParticleState:
    price_mean:    float
    price_std:     float
    velocity_mean: float
    vol_mean:      float
    ess:           float   # effective sample size


class ParticleFilter:
    """
    SIR particle filter for joint price / momentum / volatility estimation.

    Parameters
    ----------
    n_particles  : number of particles (default 500)
    Q_price      : price process-noise multiplier on vol_t (default 0.01 → √=0.1)
    Q_vel        : velocity process-noise std as a fraction of price (default 0.001)
    Q_vol        : process-noise variance of log-volatility (default 0.05)
    R_obs        : observation noise std as a fraction of price (default 0.01)
    kappa        : AR(1) decay on velocity (default 0.95)
    rho          : AR(1) persistence of log-vol (default 0.97)
    seed         : random seed
    """

    def __init__(
        self,
        n_particles: int   = 500,
        Q_price:     float = 0.01,
        Q_vel:       float = 0.001,
        Q_vol:       float = 0.05,
        R_obs:       float = 0.01,
        kappa:       float = 0.95,
        rho:         float = 0.97,
        seed:        Optional[int] = None,
    ) -> None:
        self.N      = n_particles
        self.Q_p    = Q_price
        self.Q_v    = Q_vel
        self.Q_vol  = Q_vol
        self.R      = R_obs
        self.kappa  = kappa
        self.rho    = rho
        self._rng   = np.random.default_rng(seed)

        # Particles: columns = [price, velocity, log_vol]
        self._particles: Optional[np.ndarray] = None
        self._weights:   Optional[np.ndarray] = None

    def _init_particles(self, price: float) -> None:
        P = np.empty((self.N, 3))
        P[:, 0] = self._rng.normal(price, 0.01 * price, self.N)   # price
        P[:, 1] = self._rng.normal(0, 0.001 * price, self.N)      # velocity
        P[:, 2] = self._rng.normal(math.log(0.02), 0.5, self.N)  # log-vol
        self._particles = P
        self._weights   = np.ones(self.N) / self.N

    def _propagate(self) -> None:
        P = self._particles
        lv = P[:, 2]
        vol = np.exp(lv)
        level = np.abs(P[:, 0])
        noise_p   = self._rng.normal(0, np.sqrt(self.Q_p) * vol * level, self.N)
        noise_v   = self._rng.normal(0, self.Q_v * level, self.N)
        noise_vol = self._rng.normal(0, math.sqrt(self.Q_vol), self.N)

        P[:, 0] += P[:, 1] + noise_p
        P[:, 1]  = self.kappa * P[:, 1] + noise_v
        P[:, 2]  = self.rho * P[:, 2] + noise_vol

    def _weight(self, observation: float) -> None:
        sd = self.R * abs(observation)
        diff = observation - self._particles[:, 0]
        log_w = -0.5 * (diff / sd) ** 2 - math.log(sd * math.sqrt(2 * math.pi))
        log_w -= log_w.max()
        w = np.exp(log_w) * self._weights
        total = w.sum()
        if total <= 0:
            self._weights[:] = 1.0 / self.N
        else:
            self._weights[:] = w / total

    def _resample(self) -> None:
        """Systematic resampling when ESS < N/2."""
        ess = 1.0 / np.sum(self._weights ** 2)
        if ess >= self.N / 2:
            return
        positions = (self._rng.random() + np.arange(self.N)) / self.N
        cumsum = np.cumsum(self._weights)
        indices = np.searchsorted(cumsum, positions)
        indices = np.clip(indices, 0, self.N - 1)
        self._particles = self._particles[indices].copy()
        self._weights[:] = 1.0 / self.N

    def update(self, price: float) -> ParticleState:
        """Feed new price observation; returns posterior state estimates."""
        price = float(price)
        if not math.isfinite(price) or price <= 0:
            raise ValueError(f"ParticleFilter.update: invalid price {price!r}")
        if self._particles is None:
            self._init_particles(price)
            return self._summary(price)
        self._propagate()
        self._weight(price)
        self._resample()
        return self._summary(price)

    def _summary(self, obs: float) -> ParticleState:
        w = self._weights
        P = self._particles
        p_mean  = float(w @ P[:, 0])
        p_std   = float(np.sqrt(w @ (P[:, 0] - p_mean) ** 2))
        v_mean  = float(w @ P[:, 1])
        vol_mean = float(w @ np.exp(P[:, 2]))
        ess = 1.0 / float(np.sum(w ** 2))
        return ParticleState(
            price_mean=p_mean, price_std=p_std,
            velocity_mean=v_mean, vol_mean=vol_mean, ess=ess,
        )

    def predict(self, h: int = 1) -> Tuple[np.ndarray, np.ndarray]:
        """
        h-step ahead price forecasts (mean, std) via particle propagation.
        Returns arrays of length h.
        """
        if self._particles is None:
            raise RuntimeError("ParticleFilter.predict: no observations yet — call update() first")
        P = self._particles.copy()
        w = self._weights
        means = []
        stds  = []
        for _ in range(h):
            vol = np.exp(P[:, 2])
            level = np.abs(P[:, 0])
            P[:, 0] += P[:, 1] + self._rng.normal(0, np.sqrt(self.Q_p) * vol * level, self.N)
            P[:, 1]  = self.kappa * P[:, 1] + self._rng.normal(0, self.Q_v * level, self.N)
            P[:, 2]  = self.rho * P[:, 2] + self._rng.normal(0, math.sqrt(self.Q_vol), self.N)
            mu  = float(w @ P[:, 0])
            std = float(np.sqrt(w @ (P[:, 0] - mu) ** 2))
            means.append(mu)
            stds.append(std)
        return np.array(means), np.array(stds)
