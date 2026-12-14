# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.dqn — Double-DQN with Dueling architecture (numpy).

Architecture
------------
  Input: state vector s ∈ R^d
  Shared encoder: Linear(d → 64) → ReLU → Linear(64 → 64) → ReLU
  Value stream:   Linear(64 → 32) → ReLU → Linear(32 → 1)       V(s)
  Advantage stream: Linear(64 → 32) → ReLU → Linear(32 → n_act)  A(s,a)
  Q(s,a) = V(s) + (A(s,a) - mean_a A(s,a))    (Wang et al. 2016)

Double-DQN (van Hasselt 2016)
  Target: r + γ · Q_target(s', argmax_a Q_online(s', a))
  Decouples action selection from value estimation → reduces overestimation.

Training
  Adam weight updates on exact back-propagated gradients through both the
  value and advantage streams and the shared encoder; dL/dQ clipped at ±10.
  Target network soft-update: θ_target ← τ·θ + (1-τ)·θ_target
"""
from __future__ import annotations

from typing import List, Optional

import numpy as np


def _relu(x: np.ndarray) -> np.ndarray:
    return np.maximum(x, 0.0)


def _relu_grad(x: np.ndarray) -> np.ndarray:
    return (x > 0).astype(float)


class _Linear:
    """Single fully-connected layer with Adam optimiser state."""

    def __init__(self, in_dim: int, out_dim: int, rng: np.random.Generator) -> None:
        scale = np.sqrt(2.0 / in_dim)
        self.W = rng.normal(0, scale, (in_dim, out_dim))
        self.b = np.zeros(out_dim)
        self.mW = np.zeros_like(self.W)
        self.vW = np.zeros_like(self.W)
        self.mb = np.zeros_like(self.b)
        self.vb = np.zeros_like(self.b)
        self.t  = 0

    def forward(self, x: np.ndarray) -> np.ndarray:
        self._x = x
        return x @ self.W + self.b

    def backward(self, grad_out: np.ndarray) -> np.ndarray:
        self._dW = self._x.T @ grad_out
        self._db = grad_out.sum(axis=0)
        return grad_out @ self.W.T

    def step(self, lr: float, beta1: float = 0.9, beta2: float = 0.999, eps: float = 1e-8) -> None:
        self.t += 1
        for (p, dp, m, v) in [
            (self.W, self._dW, self.mW, self.vW),
            (self.b, self._db, self.mb, self.vb),
        ]:
            m[:] = beta1 * m + (1 - beta1) * dp
            v[:] = beta2 * v + (1 - beta2) * dp**2
            m_hat = m / (1 - beta1**self.t)
            v_hat = v / (1 - beta2**self.t)
            p -= lr * m_hat / (np.sqrt(v_hat) + eps)

    def copy_from(self, other: "_Linear", tau: float) -> None:
        self.W = tau * other.W + (1 - tau) * self.W
        self.b = tau * other.b + (1 - tau) * self.b


class DeepQNetwork:
    """
    Double-DQN with Dueling streams for discrete trading actions.

    Parameters
    ----------
    state_dim  : dimension of state vector
    n_actions  : number of discrete actions (e.g. BUY, HOLD, SELL = 3)
    gamma      : discount factor
    tau        : soft target-network update rate
    lr         : Adam learning rate
    epsilon    : initial ε-greedy exploration
    epsilon_min: minimum epsilon after decay
    epsilon_decay: multiplicative decay per step
    seed       : random seed
    """

    def __init__(
        self,
        state_dim:     int   = 10,
        n_actions:     int   = 3,
        gamma:         float = 0.99,
        tau:           float = 0.005,
        lr:            float = 1e-3,
        epsilon:       float = 1.0,
        epsilon_min:   float = 0.05,
        epsilon_decay: float = 0.995,
        seed:          Optional[int] = None,
    ) -> None:
        self.state_dim  = state_dim
        self.n_actions  = n_actions
        self.gamma      = gamma
        self.tau        = tau
        self.lr         = lr
        self.epsilon    = epsilon
        self.epsilon_min = epsilon_min
        self.epsilon_decay = epsilon_decay
        rng = np.random.default_rng(seed)
        self._rng = rng

        # Online network
        self._enc1  = _Linear(state_dim, 64, rng)
        self._enc2  = _Linear(64, 64, rng)
        self._val1  = _Linear(64, 32, rng)
        self._val2  = _Linear(32, 1, rng)
        self._adv1  = _Linear(64, 32, rng)
        self._adv2  = _Linear(32, n_actions, rng)

        # Target network (copy of online)
        self._tenc1 = _Linear(state_dim, 64, rng)
        self._tenc2 = _Linear(64, 64, rng)
        self._tval1 = _Linear(64, 32, rng)
        self._tval2 = _Linear(32, 1, rng)
        self._tadv1 = _Linear(64, 32, rng)
        self._tadv2 = _Linear(32, n_actions, rng)
        self._sync_target(tau=1.0)

        self._losses: List[float] = []

    def _forward(self, s: np.ndarray, target: bool = False) -> np.ndarray:
        e1, e2 = (self._tenc1, self._tenc2) if target else (self._enc1, self._enc2)
        v1, v2 = (self._tval1, self._tval2) if target else (self._val1, self._val2)
        a1, a2 = (self._tadv1, self._tadv2) if target else (self._adv1, self._adv2)

        h = _relu(e2.forward(_relu(e1.forward(s))))
        V = v2.forward(_relu(v1.forward(h)))
        A = a2.forward(_relu(a1.forward(h)))
        return V + (A - A.mean(axis=-1, keepdims=True))

    def select_action(self, state: np.ndarray, rng: Optional[np.random.Generator] = None) -> int:
        if rng is None:
            rng = self._rng
        if rng.random() < self.epsilon:
            return int(rng.integers(self.n_actions))
        s = np.atleast_2d(state).astype(float)
        return int(np.argmax(self._forward(s)[0]))

    def train_step(
        self,
        states:      np.ndarray,
        actions:     np.ndarray,
        rewards:     np.ndarray,
        next_states: np.ndarray,
        dones:       np.ndarray,
    ) -> float:
        """One gradient step. Returns TD loss."""
        s  = states.astype(float)
        ns = next_states.astype(float)
        B  = len(s)

        # Double-DQN target
        online_q_ns  = self._forward(ns, target=False)
        best_actions = np.argmax(online_q_ns, axis=1)
        target_q_ns  = self._forward(ns, target=True)
        q_ns_sel = target_q_ns[np.arange(B), best_actions]
        targets  = rewards + self.gamma * q_ns_sel * (1 - dones)

        # Forward online, caching pre-activations for exact backprop
        z1 = self._enc1.forward(s);   h1 = _relu(z1)
        z2 = self._enc2.forward(h1);  h  = _relu(z2)
        zv = self._val1.forward(h);   hv = _relu(zv)
        V  = self._val2.forward(hv)
        za = self._adv1.forward(h);   ha = _relu(za)
        A  = self._adv2.forward(ha)
        q_pred_all = V + (A - A.mean(axis=1, keepdims=True))
        q_pred = q_pred_all[np.arange(B), actions]

        td_err  = q_pred - targets
        loss    = float(np.mean(td_err**2))
        # dL/dQ_pred, element-wise clipped at ±10 (Huber-style robustness)
        grad_q  = np.clip(2 * td_err / B, -10.0, 10.0)

        G = np.zeros((B, self.n_actions))
        G[np.arange(B), actions] = grad_q
        # Dueling head: Q_j = V + A_j − mean_k A_k
        dV = G.sum(axis=1, keepdims=True)
        dA = G - G.mean(axis=1, keepdims=True)

        d_ha = self._adv2.backward(dA)
        d_h_adv = self._adv1.backward(d_ha * _relu_grad(za))
        d_hv = self._val2.backward(dV)
        d_h_val = self._val1.backward(d_hv * _relu_grad(zv))
        d_h = d_h_adv + d_h_val
        d_h1 = self._enc2.backward(d_h * _relu_grad(z2))
        self._enc1.backward(d_h1 * _relu_grad(z1))

        for layer in (self._enc1, self._enc2, self._val1, self._val2, self._adv1, self._adv2):
            layer.step(self.lr)

        self._sync_target(self.tau)
        self.epsilon = max(self.epsilon_min, self.epsilon * self.epsilon_decay)
        self._losses.append(loss)
        return loss

    def _sync_target(self, tau: float) -> None:
        for online, target in [
            (self._enc1, self._tenc1), (self._enc2, self._tenc2),
            (self._val1, self._tval1), (self._val2, self._tval2),
            (self._adv1, self._tadv1), (self._adv2, self._tadv2),
        ]:
            target.copy_from(online, tau)

    @property
    def mean_loss(self) -> float:
        return float(np.mean(self._losses[-100:])) if self._losses else 0.0
