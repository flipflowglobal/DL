# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.markov_chain — Discrete-time Markov chain analysis.

Stationary distribution π satisfies π P = π  (power iteration).
Mixing time: smallest t s.t. max_i d_TV(P^t(i,·), π) < ε.
Expected return time to state i: E[T_i] = 1/π_i.
"""
from __future__ import annotations

from typing import List, Optional, Sequence

try:
    import numpy as np
    _HAS_NP = True
except ImportError:
    np = None  # type: ignore[assignment]
    _HAS_NP = False


class MarkovChain:
    """
    Discrete-time Markov chain with stationary distribution and mixing analysis.

    Parameters
    ----------
    transition_matrix : array-like (n, n)  row-stochastic P[i,j]
    state_names : list[str]  optional state labels
    """

    def __init__(
        self,
        transition_matrix: Sequence[Sequence[float]],
        state_names: Optional[List[str]] = None,
    ) -> None:
        P = np.asarray(transition_matrix, dtype=float)
        if P.ndim != 2 or P.shape[0] != P.shape[1]:
            raise ValueError("Transition matrix must be square")
        row_sums = P.sum(axis=1, keepdims=True)
        self.P = P / np.where(row_sums > 0, row_sums, 1.0)
        self.n = self.P.shape[0]
        self.state_names = state_names or [str(i) for i in range(self.n)]
        self._stationary: Optional[np.ndarray] = None

    def stationary_distribution(self, tol: float = 1e-10, max_iter: int = 10_000) -> np.ndarray:
        """Power-iteration solve for π P = π."""
        if self._stationary is not None:
            return self._stationary
        pi = np.ones(self.n) / self.n
        for _ in range(max_iter):
            pi_new = pi @ self.P
            if np.max(np.abs(pi_new - pi)) < tol:
                break
            pi = pi_new
        self._stationary = pi_new / pi_new.sum()
        return self._stationary

    def step(self, state: int, rng: Optional[np.random.Generator] = None) -> int:
        rng = rng or np.random.default_rng()
        return int(rng.choice(self.n, p=self.P[state]))

    def simulate(self, n_steps: int, start_state: int = 0, seed: Optional[int] = None) -> np.ndarray:
        rng = np.random.default_rng(seed)
        path = np.empty(n_steps + 1, dtype=int)
        path[0] = start_state
        for t in range(n_steps):
            path[t + 1] = self.step(path[t], rng)
        return path

    def n_step_distribution(self, start_state: int, n: int) -> np.ndarray:
        """Distribution over states after n steps."""
        dist = np.zeros(self.n)
        dist[start_state] = 1.0
        Pn = np.linalg.matrix_power(self.P, n)
        return dist @ Pn

    def mixing_time(self, eps: float = 0.01) -> int:
        """Smallest t s.t. max_i d_TV(P^t(i,·), π) < eps."""
        pi = self.stationary_distribution()

        def _tv(t: int) -> float:
            return float(np.max(np.sum(np.abs(np.linalg.matrix_power(self.P, t) - pi), axis=1)) / 2)

        # Exponential search for upper bracket: O(log(t_mix) · n³)
        hi = 1
        while hi < 10_000 and _tv(hi) >= eps:
            hi = min(hi * 2, 10_000)
        if _tv(hi) >= eps:
            return 10_000

        # Binary search within [hi//2, hi]: O(log(t_mix) · n³)
        lo = hi // 2
        while lo < hi:
            mid = (lo + hi) // 2
            if _tv(mid) < eps:
                hi = mid
            else:
                lo = mid + 1
        return lo

    def expected_return_time(self, state: int) -> float:
        pi = self.stationary_distribution()
        return 1.0 / pi[state] if pi[state] > 0 else float("inf")

    def is_ergodic(self) -> bool:
        """Check if chain is irreducible and aperiodic (all states communicate)."""
        reachable = np.linalg.matrix_power(self.P + np.eye(self.n), self.n)
        return bool(np.all(reachable > 0))
