# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb/per_replay.py — Prioritized Experience Replay (SumTree + PERBuffer).

Priority:  p_i = (|TD_error_i| + eps)^alpha  alpha=0.6, eps=1e-6
           new transitions without a TD error get max_j p_j (Schaul et al.)
Sample:    P(i) = p_i / sum(p_j)
IS weight: w_i = (N * P(i))^{-beta} / max_j(w_j)
beta anneal: beta(t) = beta0 + (1-beta0)*min(t/T, 1)  beta0=0.4
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np


class SumTree:
    """Binary sum-tree for O(log N) prioritised sampling."""

    def __init__(self, capacity: int, rng: Optional[np.random.Generator] = None) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        cap = 1
        while cap < capacity:
            cap <<= 1
        # Leaves are padded to a power of two, but only ``capacity`` slots are
        # ever written: the ring buffer wraps at the requested capacity.
        self.capacity = cap
        self.max_items = int(capacity)
        self._rng = rng if rng is not None else np.random.default_rng()
        self.tree = np.zeros(2 * cap, dtype=float)
        self.data: List[Any] = [None] * cap
        self._ptr = 0
        self._size = 0

    def _propagate(self, leaf_node: int, change: float) -> None:
        idx = leaf_node
        while idx > 1:
            idx //= 2
            self.tree[idx] += change

    def _retrieve(self, idx: int, target: float) -> int:
        """
        Descend to the leaf whose cumulative-priority interval contains
        ``target``.  Never descends into an all-zero subtree, so (when the
        total is positive) the returned leaf always has priority > 0 even if
        floating-point round-off pushes ``target`` past a boundary.
        """
        while True:
            left = 2 * idx
            right = left + 1
            if left >= len(self.tree):
                return idx
            if self.tree[right] <= 0.0 or (target < self.tree[left] and self.tree[left] > 0.0):
                idx = left
            else:
                target = max(target - self.tree[left], 0.0)
                idx = right

    def add(self, priority: float, data: Any) -> None:
        leaf_node = self._ptr + self.capacity
        change = float(priority) - self.tree[leaf_node]
        self.tree[leaf_node] = float(priority)
        self._propagate(leaf_node, change)
        self.data[self._ptr] = data
        self._ptr = (self._ptr + 1) % self.max_items
        self._size = min(self._size + 1, self.max_items)

    def update(self, data_idx: int, priority: float) -> None:
        if not (0 <= data_idx < self._size):
            raise IndexError(f"SumTree.update: index {data_idx} out of range (size {self._size})")
        leaf_node = data_idx + self.capacity
        change = float(priority) - self.tree[leaf_node]
        self.tree[leaf_node] = float(priority)
        self._propagate(leaf_node, change)

    def sample(self, n: int) -> List[Tuple[int, float, Any]]:
        results = []
        total = self.total()
        if total <= 0 or self._size == 0:
            return results
        segment = total / n
        for k in range(n):
            lo = segment * k
            hi = segment * (k + 1)
            target = float(self._rng.uniform(lo, hi))
            node = self._retrieve(1, target)
            data_idx = node - self.capacity
            results.append((data_idx, float(self.tree[node]), self.data[data_idx]))
        return results

    def total(self) -> float:
        return float(self.tree[1])

    def __len__(self) -> int:
        return self._size


class PERBuffer:
    """Prioritized Experience Replay buffer backed by SumTree."""

    def __init__(
        self,
        capacity: int = 10_000,
        alpha: float = 0.6,
        beta_start: float = 0.4,
        beta_end: float = 1.0,
        T_anneal: int = 100_000,
        eps: float = 1e-6,
        seed: Optional[int] = None,
    ) -> None:
        self._tree = SumTree(capacity, rng=np.random.default_rng(seed))
        self._capacity = capacity
        self._alpha = alpha
        self._beta_s = beta_start
        self._beta_e = beta_end
        self._T = T_anneal
        self._eps = eps
        self._step = 0
        self._max_p = 1.0

    def _priority(self, td_error: float) -> float:
        return (abs(float(td_error)) + self._eps) ** self._alpha

    def _beta(self) -> float:
        frac = min(self._step / max(self._T, 1), 1.0)
        return self._beta_s + (self._beta_e - self._beta_s) * frac

    def push(self, transition: Dict, td_error: Optional[float] = None) -> None:
        """Store a transition; without a TD error it gets the current max priority."""
        p = self._max_p if td_error is None else self._priority(td_error)
        self._max_p = max(self._max_p, p)
        self._tree.add(p, transition)
        self._step += 1

    def sample(self, batch_size: int) -> Tuple[List[Dict], List[int], np.ndarray]:
        beta = self._beta()
        n = len(self._tree)
        if n == 0:
            return [], [], np.array([])
        batch_size = min(batch_size, n)
        raw = self._tree.sample(batch_size)
        total = self._tree.total()
        idxs, weights, transitions = [], [], []
        for idx, priority, data in raw:
            if data is None:
                continue
            prob = priority / max(total, 1e-12)
            w = (n * prob) ** (-beta)
            idxs.append(idx)
            weights.append(w)
            transitions.append(data)
        if not weights:
            return [], [], np.array([])
        w_arr = np.array(weights, dtype=float)
        w_arr /= w_arr.max()
        return transitions, idxs, w_arr

    def update_priorities(self, indices: List[int], td_errors) -> None:
        td_errors = np.asarray(td_errors, dtype=float)
        if len(td_errors) != len(indices):
            raise ValueError("update_priorities: indices and td_errors length mismatch")
        for k, idx in enumerate(indices):
            p = self._priority(float(td_errors[k]))
            self._max_p = max(self._max_p, p)
            self._tree.update(idx, p)

    def __len__(self) -> int:
        return len(self._tree)

    def hit_rate(self) -> float:
        return len(self._tree) / self._capacity
