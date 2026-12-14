# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.markov_chain — Discrete-time Markov chain analysis.

Stationary distribution π satisfies π P = π, Σπ = 1 (direct linear solve —
power iteration does not converge for periodic chains).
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
        if not np.all(np.isfinite(P)) or np.any(P < 0):
            raise ValueError("Transition probabilities must be finite and non-negative")
        row_sums = P.sum(axis=1, keepdims=True)
        if np.any(row_sums <= 0):
            raise ValueError("Every row of the transition matrix needs positive mass")
        self.P = P / row_sums
        self.n = self.P.shape[0]
        self.state_names = state_names or [str(i) for i in range(self.n)]
        self._stationary: Optional[np.ndarray] = None

    def stationary_distribution(self, tol: float = 1e-10, max_iter: int = 10_000) -> np.ndarray:
        """
        Solve π(P − I) = 0 with Σπ = 1 by least squares (exact for an
        irreducible chain, periodic or not).  ``tol``/``max_iter`` are kept
        for API compatibility.
        """
        if self._stationary is not None:
            return self._stationary
        n = self.n
        A = np.vstack([(self.P - np.eye(n)).T, np.ones((1, n))])
        b = np.zeros(n + 1)
        b[-1] = 1.0
        pi, *_ = np.linalg.lstsq(A, b, rcond=None)
        pi = np.clip(pi, 0.0, None)
        pi /= pi.sum()
        self._stationary = pi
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
        """
        Irreducible AND aperiodic ⇔ P is primitive ⇔ P^k > 0 entrywise for
        k = (n−1)² + 1 (Wielandt bound).  Computed on the boolean support
        so tiny probabilities cannot underflow to a false negative.
        """
        n = self.n
        A = (self.P > 0).astype(np.int64)
        k = (n - 1) ** 2 + 1
        R = np.eye(n, dtype=np.int64)
        base = A
        while k:
            if k & 1:
                R = ((R @ base) > 0).astype(np.int64)
            base = ((base @ base) > 0).astype(np.int64)
            k >>= 1
        return bool(np.all(R > 0))

    def is_irreducible(self) -> bool:
        """All states communicate: (I + P)^(n−1) > 0 on the support."""
        n = self.n
        A = ((self.P > 0) | np.eye(n, dtype=bool)).astype(np.int64)
        R = np.eye(n, dtype=np.int64)
        for _ in range(max(n - 1, 1)):
            R = ((R @ A) > 0).astype(np.int64)
        return bool(np.all(R > 0))
