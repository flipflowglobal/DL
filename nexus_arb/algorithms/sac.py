# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.sac — Soft Actor-Critic (Haarnoja et al. 2018, numpy).

Objective: π* = argmax_π E[Σ γ^t (r_t + α·H(π(·|s_t)))]
  where H(π) = -E[log π(a|s)]  (entropy)  and  α = temperature.

Discrete SAC (Christodoulou 2019):
  Q-networks: Q₁, Q₂  (twin critics for pessimistic target)
  Policy: π(a|s) = softmax(logits(s))
  Value target: V(s') = π(s')·[min(Q₁,Q₂) - α·log π(s')]
  Policy update: maximise E[min(Q₁,Q₂) - α·log π] (entropy-regularised)
  Temperature α: auto-tuned to match target entropy H_target = -log(1/|A|)·0.98
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np


def _relu(x: np.ndarray) -> np.ndarray:
    return np.maximum(x, 0.0)


def _softmax(x: np.ndarray) -> np.ndarray:
    e = np.exp(x - x.max(axis=-1, keepdims=True))
    return e / e.sum(axis=-1, keepdims=True)


class _MLP:
    """2-hidden-layer MLP with Adam, He init."""

    def __init__(self, dims: Tuple[int, ...], rng: np.random.Generator) -> None:
        self.layers = []
        for i in range(len(dims) - 1):
            s = np.sqrt(2.0 / dims[i])
            W = rng.normal(0, s, (dims[i], dims[i + 1]))
            b = np.zeros(dims[i + 1])
            mW = np.zeros_like(W); vW = np.zeros_like(W)
            mb = np.zeros_like(b); vb = np.zeros_like(b)
            self.layers.append([W, b, mW, vW, mb, vb])
        self.t = 0

    def forward(self, x: np.ndarray, activate_last: bool = True) -> np.ndarray:
        self._acts = [x]
        h = x
        for i, (W, b, *_) in enumerate(self.layers):
            h = h @ W + b
            if i < len(self.layers) - 1 or activate_last:
                h = _relu(h)
            self._acts.append(h)
        return h

    def backward(self, grad: np.ndarray) -> np.ndarray:
        self._grads = []
        g = grad
        for i in reversed(range(len(self.layers))):
            W, b, *_ = self.layers[i]
            if i < len(self.layers) - 1:
                g = g * (self._acts[i + 1] > 0)
            dW = self._acts[i].T @ g
            db = g.sum(axis=0)
            g  = g @ W.T
            self._grads.insert(0, (dW, db))
        return g

    def step(self, lr: float, beta1: float = 0.9, beta2: float = 0.999, eps: float = 1e-8) -> None:
        self.t += 1
        for i, (W, b, mW, vW, mb, vb) in enumerate(self.layers):
            dW, db = self._grads[i]
            np.clip(dW, -10, 10, out=dW)
            mW[:] = beta1 * mW + (1 - beta1) * dW
            vW[:] = beta2 * vW + (1 - beta2) * dW**2
            W  -= lr * (mW / (1 - beta1**self.t)) / (np.sqrt(vW / (1 - beta2**self.t)) + eps)
            mb[:] = beta1 * mb + (1 - beta1) * db
            vb[:] = beta2 * vb + (1 - beta2) * db**2
            b  -= lr * (mb / (1 - beta1**self.t)) / (np.sqrt(vb / (1 - beta2**self.t)) + eps)

    def soft_update(self, other: "_MLP", tau: float) -> None:
        for (W, b, *_), (oW, ob, *_) in zip(self.layers, other.layers):
            W[:] = tau * oW + (1 - tau) * W
            b[:] = tau * ob + (1 - tau) * b


class SoftActorCritic:
    """
    Discrete Soft Actor-Critic for trading action selection.

    Parameters
    ----------
    state_dim  : input feature dimension
    n_actions  : discrete action count
    gamma      : discount factor (default 0.99)
    tau        : soft update rate (default 0.005)
    lr         : learning rate for all networks
    alpha_init : initial temperature (auto-tuned if tune_alpha=True)
    tune_alpha : whether to auto-tune temperature
    seed       : RNG seed
    """

    def __init__(
        self,
        state_dim:  int   = 10,
        n_actions:  int   = 3,
        gamma:      float = 0.99,
        tau:        float = 0.005,
        lr:         float = 3e-4,
        alpha_init: float = 0.2,
        tune_alpha: bool  = True,
        seed:       Optional[int] = None,
    ) -> None:
        self.gamma = gamma
        self.tau   = tau
        self.lr    = lr
        self.log_alpha = np.log(alpha_init)
        self.tune_alpha = tune_alpha
        self.target_entropy = -np.log(1.0 / n_actions) * 0.98
        self.n_actions = n_actions
        rng = np.random.default_rng(seed)
        self._rng = rng

        dims = (state_dim, 128, 128, n_actions)
        self.actor   = _MLP(dims, rng)
        self.critic1 = _MLP(dims, rng)
        self.critic2 = _MLP(dims, rng)
        self.target1 = _MLP(dims, rng)
        self.target2 = _MLP(dims, rng)
        self.target1.soft_update(self.critic1, 1.0)
        self.target2.soft_update(self.critic2, 1.0)

        self._m_alpha = 0.0; self._v_alpha = 0.0; self._t_alpha = 0
        self._losses: List[float] = []

    @property
    def alpha(self) -> float:
        return float(np.exp(self.log_alpha))

    def _policy(self, s: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        logits = self.actor.forward(s, activate_last=False)
        shifted = logits - logits.max(axis=-1, keepdims=True)
        log_probs = shifted - np.log(np.exp(shifted).sum(axis=-1, keepdims=True))   # exact log-softmax
        probs = np.exp(log_probs)
        return probs, log_probs

    def select_action(self, state: np.ndarray, rng: Optional[np.random.Generator] = None) -> int:
        s = np.atleast_2d(state).astype(float)
        probs, _ = self._policy(s)
        rng = rng or self._rng
        return int(rng.choice(self.n_actions, p=probs[0]))

    def train_step(
        self,
        states:      np.ndarray,
        actions:     np.ndarray,
        rewards:     np.ndarray,
        next_states: np.ndarray,
        dones:       np.ndarray,
    ) -> float:
        s  = states.astype(float)
        ns = next_states.astype(float)
        B  = len(s)
        alpha = self.alpha

        # Critic targets
        with np.errstate(divide="ignore", invalid="ignore"):
            probs_ns, lp_ns = self._policy(ns)
        q1_ns = self.target1.forward(ns, activate_last=False)
        q2_ns = self.target2.forward(ns, activate_last=False)
        v_ns  = (probs_ns * (np.minimum(q1_ns, q2_ns) - alpha * lp_ns)).sum(axis=1)
        targets = rewards + self.gamma * v_ns * (1 - dones)

        # Critic 1 update
        q1 = self.critic1.forward(s, activate_last=False)[np.arange(B), actions]
        td1 = q1 - targets
        g1  = np.zeros((B, self.n_actions))
        for i, a in enumerate(actions):
            g1[i, a] = 2 * td1[i] / B
        self.critic1.backward(g1)
        self.critic1.step(self.lr)

        # Critic 2 update
        q2 = self.critic2.forward(s, activate_last=False)[np.arange(B), actions]
        td2 = q2 - targets
        g2  = np.zeros((B, self.n_actions))
        for i, a in enumerate(actions):
            g2[i, a] = 2 * td2[i] / B
        self.critic2.backward(g2)
        self.critic2.step(self.lr)

        # Actor update
        probs_s, lp_s = self._policy(s)
        q1_s = self.critic1.forward(s, activate_last=False)
        q2_s = self.critic2.forward(s, activate_last=False)
        min_q = np.minimum(q1_s, q2_s)
        # L_π = mean_s Σ_a π_a (α log π_a − Q_a).  ∂L/∂π_a = α(log π_a + 1) − Q_a;
        # chain through the softmax: ∂L/∂z_k = π_k (g_k − Σ_a π_a g_a).
        g_pi = alpha * (lp_s + 1.0) - min_q
        g_logits = probs_s * (g_pi - (probs_s * g_pi).sum(axis=1, keepdims=True)) / B
        self._policy(s)                      # re-cache actor activations for backward
        self.actor.backward(g_logits)
        self.actor.step(self.lr)

        # Temperature update
        if self.tune_alpha:
            # J(α) = E_s[ α · (H(π(·|s)) − H_target) ]  (Christodoulou 2019);
            # gradient descent on log α lowers α when entropy exceeds target
            # and raises it when the policy is too deterministic.
            entropy = float(-(probs_s * lp_s).sum(axis=1).mean())
            d_la = alpha * (entropy - self.target_entropy)
            self._t_alpha += 1
            beta1, beta2, eps = 0.9, 0.999, 1e-8
            self._m_alpha = beta1 * self._m_alpha + (1 - beta1) * d_la
            self._v_alpha = beta2 * self._v_alpha + (1 - beta2) * d_la**2
            m_hat = self._m_alpha / (1 - beta1**self._t_alpha)
            v_hat = self._v_alpha / (1 - beta2**self._t_alpha)
            self.log_alpha -= self.lr * m_hat / (np.sqrt(v_hat) + eps)

        self.target1.soft_update(self.critic1, self.tau)
        self.target2.soft_update(self.critic2, self.tau)

        loss = float(np.mean(td1**2 + td2**2) / 2)
        self._losses.append(loss)
        return loss

    @property
    def mean_loss(self) -> float:
        return float(np.mean(self._losses[-100:])) if self._losses else 0.0
