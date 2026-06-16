# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.gpr — Gaussian Process Regression for price prediction.

Theory
------
GP prior: f ~ GP(0, k(x,x'))
Posterior (Rasmussen & Williams 2006):
  μ(x*) = k(x*,X) [K(X,X) + σ²I]^{-1} y
  σ²(x*) = k(x*,x*) - k(x*,X) [K(X,X) + σ²I]^{-1} k(X,x*)

Kernels implemented:
  RBF:      k(x,x') = σ_f² · exp(-||x-x'||²/(2ℓ²))
  Matern52: k = σ_f²(1 + √5r/ℓ + 5r²/(3ℓ²))·exp(-√5r/ℓ)  [r=||x-x'||]
  Linear:   k(x,x') = σ_f²·x·x'

Log-marginal-likelihood used for kernel hyperparameter selection.
"""
from __future__ import annotations

import math
from enum import Enum
from typing import Optional, Tuple

import numpy as np


class Kernel(Enum):
    RBF      = "rbf"
    MATERN52 = "matern52"
    LINEAR   = "linear"


class GaussianProcessRegressor:
    """
    Gaussian Process Regressor with RBF / Matérn-5/2 / Linear kernels.

    Parameters
    ----------
    kernel       : kernel type
    length_scale : ℓ (for RBF/Matern)
    signal_var   : σ_f² (output scale)
    noise_var    : σ² (observation noise)
    max_points   : maximum training points (sliding window)
    """

    def __init__(
        self,
        kernel:       Kernel = Kernel.RBF,
        length_scale: float  = 1.0,
        signal_var:   float  = 1.0,
        noise_var:    float  = 0.01,
        max_points:   int    = 200,
    ) -> None:
        self.kernel       = kernel
        self.length_scale = length_scale
        self.signal_var   = signal_var
        self.noise_var    = noise_var
        self.max_points   = max_points

        self._X: Optional[np.ndarray] = None
        self._y: Optional[np.ndarray] = None
        self._L: Optional[np.ndarray] = None   # Cholesky of K+σ²I
        self._alpha: Optional[np.ndarray] = None  # (K+σ²I)^{-1} y

    def _k(self, X1: np.ndarray, X2: np.ndarray) -> np.ndarray:
        """Compute kernel matrix K[i,j] = k(X1[i], X2[j])."""
        X1 = np.atleast_2d(X1)
        X2 = np.atleast_2d(X2)
        if self.kernel == Kernel.LINEAR:
            return self.signal_var * (X1 @ X2.T)
        # Euclidean distance
        d2 = np.sum((X1[:, None, :] - X2[None, :, :]) ** 2, axis=-1)
        r  = np.sqrt(np.maximum(d2, 0.0))
        if self.kernel == Kernel.RBF:
            return self.signal_var * np.exp(-0.5 * d2 / self.length_scale**2)
        # Matern 5/2
        s = math.sqrt(5) * r / self.length_scale
        return self.signal_var * (1 + s + s**2 / 3.0) * np.exp(-s)

    def fit(self, X: np.ndarray, y: np.ndarray) -> None:
        """Fit GP to training data (X, y). Slides window at max_points."""
        X = np.atleast_2d(X)
        y = np.asarray(y, dtype=float)
        if self._X is None:
            self._X = X
            self._y = y
        else:
            self._X = np.vstack([self._X, X])
            self._y = np.concatenate([self._y, y])
        if len(self._X) > self.max_points:
            self._X = self._X[-self.max_points:]
            self._y = self._y[-self.max_points:]
        self._update_cache()

    def _update_cache(self) -> None:
        K = self._k(self._X, self._X)
        K += (self.noise_var + 1e-6) * np.eye(len(self._X))
        try:
            self._L = np.linalg.cholesky(K)
            self._alpha = np.linalg.solve(self._L.T, np.linalg.solve(self._L, self._y))
        except np.linalg.LinAlgError:
            self._L = None
            self._alpha = None

    def predict(self, X_star: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """
        Returns (mean, std) at X_star.
        If no data, returns prior mean=0, std=√signal_var.
        """
        X_star = np.atleast_2d(X_star)
        if self._X is None or self._alpha is None:
            n = len(X_star)
            return np.zeros(n), np.full(n, math.sqrt(self.signal_var))

        K_star = self._k(X_star, self._X)
        mu = K_star @ self._alpha

        v = np.linalg.solve(self._L, K_star.T)
        k_ss = np.array([self._k(x[None], x[None])[0, 0] for x in X_star])
        var  = np.maximum(k_ss - np.sum(v**2, axis=0), 0.0)
        return mu, np.sqrt(var)

    def log_marginal_likelihood(self) -> float:
        """Log P(y|X,θ) for kernel hyperparameter selection."""
        if self._L is None or self._y is None:
            return -float("inf")
        n = len(self._y)
        sign, log_det = np.linalg.slogdet(self._L @ self._L.T)
        return float(
            -0.5 * self._y @ self._alpha
            - 0.5 * log_det
            - 0.5 * n * math.log(2 * math.pi)
        )

    def update_point(self, x: float, y: float) -> Tuple[float, float]:
        """Add single observation and return (mu, std) at x."""
        self.fit(np.array([[x]]), np.array([y]))
        mu, std = self.predict(np.array([[x]]))
        return float(mu[0]), float(std[0])
