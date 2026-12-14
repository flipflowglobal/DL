# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.genetic — Differential Evolution (DE/rand/1/bin) optimizer.

Theory
------
DE (Storn & Price 1997) is a population-based global optimizer:

  Mutation:  v = x_r1 + F·(x_r2 - x_r3)          (F ∈ [0,2])
  Crossover: u_i = v_i if rand<CR else x_i          (CR ∈ [0,1])
  Selection: x' = u if f(u) ≤ f(x) else x

Variants implemented:
  DE/rand/1/bin  (classic, most robust)
  DE/best/1/bin  (faster convergence, exploits best individual)

JADE (Zhang & Sanderson 2009) adaptive parameter control:
  F_i ~ Cauchy(μ_F, 0.1),  CR_i ~ N(μ_CR, 0.1)
  μ_F, μ_CR updated towards successful values via Lehmer mean / arithmetic mean.
"""
from __future__ import annotations

from typing import Callable, List, Optional, Tuple

import numpy as np


class DifferentialEvolution:
    """
    JADE-style Differential Evolution for black-box function minimisation.

    Parameters
    ----------
    bounds      : list of (lo, hi) per dimension
    pop_size    : population size (default max(10, 5×dim))
    max_iter    : maximum generations
    F_init      : initial mutation factor μ_F
    CR_init     : initial crossover rate μ_CR
    strategy    : "rand1bin" or "best1bin"
    tol         : convergence tolerance on population spread
    seed        : random seed
    """

    def __init__(
        self,
        bounds:   List[Tuple[float, float]],
        pop_size: Optional[int] = None,
        max_iter: int   = 1000,
        F_init:   float = 0.5,
        CR_init:  float = 0.9,
        strategy: str   = "rand1bin",
        tol:      float = 1e-8,
        seed:     Optional[int] = None,
    ) -> None:
        if not bounds:
            raise ValueError("bounds must be non-empty")
        if any(not (lo < hi) for lo, hi in bounds):
            raise ValueError("each bound must satisfy lo < hi")
        if strategy not in ("rand1bin", "best1bin"):
            raise ValueError(f"unknown strategy {strategy!r}")
        self.bounds   = bounds
        self.dim      = len(bounds)
        self.pop_size = pop_size or max(10, 5 * self.dim)
        if self.pop_size < 4:
            raise ValueError("pop_size must be >= 4 (DE needs 3 distinct donors)")
        self.max_iter = max_iter
        self.strategy = strategy
        self.tol      = tol
        self._rng     = np.random.default_rng(seed)

        lo = np.array([b[0] for b in bounds])
        hi = np.array([b[1] for b in bounds])
        self._lo = lo
        self._hi = hi
        self._scale = hi - lo

        # JADE adaptive parameters
        self._mu_F  = F_init
        self._mu_CR = CR_init
        self._c = 0.1   # adaptation rate

        self.population: Optional[np.ndarray] = None
        self.fitness:    Optional[np.ndarray] = None
        self.best_x:     Optional[np.ndarray] = None
        self.best_f:     float = float("inf")
        self.n_evals:    int = 0
        self._history:   List[float] = []

    def _init_population(self, fn: Callable) -> None:
        self.population = self._lo + self._rng.uniform(size=(self.pop_size, self.dim)) * self._scale
        self.fitness    = np.array([fn(x) for x in self.population])
        self.n_evals   += self.pop_size
        best_idx = int(np.argmin(self.fitness))
        self.best_x = self.population[best_idx].copy()
        self.best_f = float(self.fitness[best_idx])

    def minimize(self, fn: Callable[[np.ndarray], float]) -> Tuple[np.ndarray, float]:
        """
        Minimise fn over bounds.

        Returns
        -------
        (best_x, best_f)
        """
        self._init_population(fn)
        S_F: List[float] = []
        S_CR: List[float] = []

        for gen in range(self.max_iter):
            if np.std(self.fitness) < self.tol:
                break

            for i in range(self.pop_size):
                # Adaptive F, CR
                # JADE: F ~ Cauchy(μ_F, 0.1), regenerated while F ≤ 0, truncated at 1
                F = 0.0
                while F <= 0.0:
                    F = self._rng.standard_cauchy() * 0.1 + self._mu_F
                F = min(F, 1.0)
                CR = np.clip(self._rng.normal(self._mu_CR, 0.1), 0, 1)

                # Mutation
                idxs = [j for j in range(self.pop_size) if j != i]
                r1, r2, r3 = self._rng.choice(idxs, 3, replace=False)

                if self.strategy == "best1bin":
                    base = self.best_x
                else:
                    base = self.population[r1]

                mutant = np.clip(
                    base + F * (self.population[r2] - self.population[r3]),
                    self._lo, self._hi
                )

                # Crossover
                mask = self._rng.random(self.dim) < CR
                mask[self._rng.integers(self.dim)] = True
                trial = np.where(mask, mutant, self.population[i])

                # Selection
                f_trial = fn(trial)
                self.n_evals += 1
                if f_trial <= self.fitness[i]:
                    self.population[i] = trial
                    self.fitness[i]    = f_trial
                    S_F.append(F)
                    S_CR.append(CR)
                    if f_trial < self.best_f:
                        self.best_f = f_trial
                        self.best_x = trial.copy()

            self._history.append(self.best_f)

            # JADE parameter adaptation
            if S_F:
                lm = sum(f**2 for f in S_F) / (sum(S_F) + 1e-12)   # Lehmer mean
                self._mu_F  = (1 - self._c) * self._mu_F  + self._c * lm
            if S_CR:
                self._mu_CR = (1 - self._c) * self._mu_CR + self._c * float(np.mean(S_CR))
            S_F.clear(); S_CR.clear()

        return self.best_x, self.best_f

    @property
    def convergence_history(self) -> List[float]:
        return self._history.copy()
