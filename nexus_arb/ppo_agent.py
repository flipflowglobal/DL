# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb/ppo_agent.py — specialized recurrent PPO agent with GRU, ICM, PER,
and dual-clip PPO updates.

This module intentionally exposes a specialized agent wrapper rather than the
project's canonical generic PPO policy implementation.

Training (``update``) performs real parameter updates with exact analytic
gradients:
  * actor/critic heads and the GRU cell are trained on the dual-clip PPO
    objective + value loss − entropy bonus, back-propagating through one GRU
    step from the stored recurrent state (truncated BPTT, k = 1);
  * the ICM forward model is trained on ½‖f(φ_t, a_t) − φ_{t+1}‖² and the
    inverse model on cross-entropy of a_t given (φ_t, φ_{t+1}), with the
    GRU features φ held fixed (no feature gradient from the ICM).
Returns use the *raw* GAE advantages (R = A + V); only the policy-gradient
term uses normalised advantages.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from nexus_arb.per_replay import PERBuffer

__all__ = ["RecurrentPPOAgent", "PPOAgent"]

logger = logging.getLogger("nexus_arb.ppo_agent")

PPO_CLIP_EPS = 0.20
DUAL_CLIP_C2 = 3.0
C_VALUE      = 0.5
C_ENTROPY    = 0.01
GAMMA        = 0.99
GAE_LAMBDA   = 0.95
GRU_HIDDEN   = 64
ICM_ETA      = 0.01
ICM_BETA     = 0.2
LR           = 3e-4
BATCH_SIZE   = 64
N_EPOCHS     = 4
GRAD_CLIP    = 0.5


class GRUCell:
    def __init__(self, input_dim: int, hidden_dim: int, seed: int = 0) -> None:
        rng = np.random.default_rng(seed)
        si, sh = math.sqrt(2.0 / input_dim), math.sqrt(2.0 / hidden_dim)
        self.Wr = rng.normal(0, si, (hidden_dim, input_dim))
        self.Ur = rng.normal(0, sh, (hidden_dim, hidden_dim))
        self.br = np.zeros(hidden_dim)
        self.Wz = rng.normal(0, si, (hidden_dim, input_dim))
        self.Uz = rng.normal(0, sh, (hidden_dim, hidden_dim))
        self.bz = np.zeros(hidden_dim)
        self.Wn = rng.normal(0, si, (hidden_dim, input_dim))
        self.Un = rng.normal(0, sh, (hidden_dim, hidden_dim))
        self.bn = np.zeros(hidden_dim)
        self.hidden_dim = hidden_dim

    def forward(self, x: np.ndarray, h: np.ndarray) -> np.ndarray:
        def sig(v: np.ndarray) -> np.ndarray:
            return 1.0 / (1.0 + np.exp(-np.clip(v, -30, 30)))
        r = sig(self.Wr @ x + self.Ur @ h + self.br)
        z = sig(self.Wz @ x + self.Uz @ h + self.bz)
        n = np.tanh(self.Wn @ x + self.Un @ (r * h) + self.bn)
        return (1.0 - z) * n + z * h

    def forward_cache(self, x: np.ndarray, h: np.ndarray) -> Tuple[np.ndarray, tuple]:
        def sig(v: np.ndarray) -> np.ndarray:
            return 1.0 / (1.0 + np.exp(-np.clip(v, -30, 30)))
        r = sig(self.Wr @ x + self.Ur @ h + self.br)
        z = sig(self.Wz @ x + self.Uz @ h + self.bz)
        n = np.tanh(self.Wn @ x + self.Un @ (r * h) + self.bn)
        h_new = (1.0 - z) * n + z * h
        return h_new, (x, h, r, z, n)

    def backward(self, cache: tuple, d_h_new: np.ndarray) -> List[np.ndarray]:
        """Gradients w.r.t. params() for one step, treating the input h as constant."""
        x, h, r, z, n = cache
        dn = d_h_new * (1.0 - z)
        dz = d_h_new * (h - n)
        da_n = dn * (1.0 - n * n)
        rh = r * h
        d_rh = self.Un.T @ da_n
        da_r = d_rh * h * r * (1.0 - r)
        da_z = dz * z * (1.0 - z)
        return [
            np.outer(da_r, x), np.outer(da_r, h), da_r,
            np.outer(da_z, x), np.outer(da_z, h), da_z,
            np.outer(da_n, x), np.outer(da_n, rh), da_n,
        ]

    def zero_state(self) -> np.ndarray:
        return np.zeros(self.hidden_dim)

    def params(self) -> List[np.ndarray]:
        return [self.Wr, self.Ur, self.br, self.Wz, self.Uz, self.bz, self.Wn, self.Un, self.bn]


class Linear:
    def __init__(self, in_dim: int, out_dim: int, seed: int = 0) -> None:
        rng = np.random.default_rng(seed)
        self.W = rng.normal(0, math.sqrt(2.0 / in_dim), (out_dim, in_dim))
        self.b = np.zeros(out_dim)

    def forward(self, x: np.ndarray) -> np.ndarray:
        return self.W @ x + self.b

    def params(self) -> List[np.ndarray]:
        return [self.W, self.b]


class ICM:
    def __init__(self, feat_dim: int, action_dim: int, seed: int = 0) -> None:
        self._fd = feat_dim
        self._ad = action_dim
        self._fwd = Linear(feat_dim + action_dim, feat_dim, seed)
        self._inv = Linear(2 * feat_dim, action_dim, seed + 1)

    def forward_model(self, phi_s: np.ndarray, a_onehot: np.ndarray) -> np.ndarray:
        return self._fwd.forward(np.concatenate([phi_s, a_onehot]))

    def inverse_model(self, phi_s: np.ndarray, phi_s_next: np.ndarray) -> np.ndarray:
        logits = self._inv.forward(np.concatenate([phi_s, phi_s_next]))
        e = np.exp(logits - logits.max())
        return e / e.sum()

    def intrinsic_reward(self, phi_s: np.ndarray, a_onehot: np.ndarray, phi_s_next: np.ndarray) -> float:
        phi_hat = self.forward_model(phi_s, a_onehot)
        return float(ICM_ETA * np.mean((phi_hat - phi_s_next) ** 2))


class ActorCritic:
    def __init__(self, obs_dim: int, n_actions: int, hidden_dim: int = GRU_HIDDEN,
                 rng: Optional[np.random.Generator] = None) -> None:
        self._rng    = rng if rng is not None else np.random.default_rng()
        self._gru    = GRUCell(obs_dim, hidden_dim)
        self._actor  = Linear(hidden_dim, n_actions, seed=1)
        self._critic = Linear(hidden_dim, 1, seed=2)
        self.hidden_dim = hidden_dim
        self.n_actions = n_actions

    def forward(self, obs: np.ndarray, h: np.ndarray) -> Tuple[np.ndarray, float, np.ndarray]:
        h_new = self._gru.forward(obs, h)
        logits = self._actor.forward(h_new)
        e = np.exp(logits - logits.max())
        probs = e / e.sum()
        value = float(self._critic.forward(h_new)[0])
        return probs, value, h_new

    def zero_state(self) -> np.ndarray:
        return self._gru.zero_state()

    def select_action(self, obs: np.ndarray, h: np.ndarray) -> Tuple[int, float, float, np.ndarray]:
        probs, value, h_new = self.forward(obs, h)
        probs = np.clip(probs, 1e-8, 1.0)
        probs /= probs.sum()
        action = int(self._rng.choice(self.n_actions, p=probs))
        log_prob = math.log(float(probs[action]))
        return action, log_prob, value, h_new


@dataclass
class Transition:
    obs:      np.ndarray
    action:   int
    reward:   float
    value:    float
    log_prob: float
    done:     bool
    h_state:  np.ndarray
    info:     Dict = field(default_factory=dict)
    h_next:   Optional[np.ndarray] = None


class RecurrentPPOAgent:
    def __init__(self, obs_dim: int, n_actions: int, hidden_dim: int = GRU_HIDDEN,
                 use_icm: bool = True, use_per: bool = True, event_bus=None,
                 lr: float = LR, seed: Optional[int] = None) -> None:
        self._obs_dim   = obs_dim
        self._n_actions = n_actions
        self._bus       = event_bus
        self._lr        = float(lr)
        self._rng       = np.random.default_rng(seed)
        self._ac        = ActorCritic(obs_dim, n_actions, hidden_dim, rng=self._rng)
        self._icm       = ICM(hidden_dim, n_actions) if use_icm else None
        self._per       = PERBuffer(capacity=10_000) if use_per else None
        self._h         = self._ac.zero_state()
        self._ep_buf:   List[Transition] = []
        self._total_steps = 0
        self._total_updates = 0
        self._metrics: Dict[str, float] = {}

    def act(self, obs: np.ndarray) -> Tuple[int, float]:
        obs = np.asarray(obs, dtype=float)
        action, log_prob, value, h_new = self._ac.select_action(obs, self._h)
        intr = 0.0
        if self._icm is not None:
            a_oh = np.zeros(self._n_actions)
            a_oh[action] = 1.0
            intr = self._icm.intrinsic_reward(self._h, a_oh, h_new)
        self._last_transition = Transition(
            obs=obs, action=action, reward=0.0, value=value,
            log_prob=log_prob, done=False, h_state=self._h.copy(),
            h_next=h_new.copy(),
        )
        self._h = h_new
        self._total_steps += 1
        return action, intr

    def observe(self, reward: float, done: bool) -> None:
        if not hasattr(self, "_last_transition"):
            return
        t = self._last_transition
        t.reward = float(reward)
        t.done = bool(done)
        self._ep_buf.append(t)
        if self._per is not None:
            self._per.push(
                {"obs": t.obs, "action": t.action, "reward": t.reward,
                 "log_prob": t.log_prob, "value": t.value, "done": t.done},
                td_error=abs(t.reward - t.value) + 1e-6,
            )
        if done:
            self._h = self._ac.zero_state()

    def _compute_gae(self, transitions: List[Transition], last_value: float = 0.0) -> np.ndarray:
        n = len(transitions)
        advantages = np.zeros(n)
        gae = 0.0
        for i in reversed(range(n)):
            t = transitions[i]
            next_val = transitions[i + 1].value if i + 1 < n else last_value
            delta = t.reward + GAMMA * next_val * (1.0 - float(t.done)) - t.value
            gae = delta + GAMMA * GAE_LAMBDA * (1.0 - float(t.done)) * gae
            advantages[i] = gae
        return advantages

    @staticmethod
    def _clip_and_step(params: List[np.ndarray], grads: List[np.ndarray], lr: float) -> float:
        norm = math.sqrt(sum(float(np.sum(g * g)) for g in grads))
        scale = GRAD_CLIP / norm if norm > GRAD_CLIP else 1.0
        for p, g in zip(params, grads):
            p -= lr * scale * g
        return norm

    def update(self, last_value: float = 0.0) -> Dict[str, float]:
        """
        Run N_EPOCHS of mini-batch SGD on the collected episode buffer.
        ``last_value`` bootstraps V(s_T) for an episode that has not ended.
        """
        if len(self._ep_buf) < 2:
            return {}
        transitions = list(self._ep_buf)
        self._ep_buf.clear()
        adv_raw = self._compute_gae(transitions, last_value)
        values = np.array([t.value for t in transitions])
        returns = adv_raw + values                       # λ-returns use RAW advantages
        adv = adv_raw.copy()
        adv_std = float(np.std(adv))
        if adv_std > 1e-8:
            adv = (adv - adv.mean()) / adv_std

        gru, actor, critic = self._ac._gru, self._ac._actor, self._ac._critic
        total_pg_loss = total_v_loss = total_ent = total_icm = 0.0
        n = len(transitions)
        for _epoch in range(N_EPOCHS):
            idxs = self._rng.permutation(n)
            for start in range(0, n, BATCH_SIZE):
                batch_idx = idxs[start: start + BATCH_SIZE]
                B = len(batch_idx)
                g_gru = [np.zeros_like(p) for p in gru.params()]
                g_act = [np.zeros_like(p) for p in actor.params()]
                g_crt = [np.zeros_like(p) for p in critic.params()]
                for bi in batch_idx:
                    t = transitions[bi]
                    h_new, cache = gru.forward_cache(t.obs, t.h_state)
                    logits = actor.forward(h_new)
                    e = np.exp(logits - logits.max())
                    probs = e / e.sum()
                    log_probs = np.log(np.maximum(probs, 1e-300))
                    value = float(critic.forward(h_new)[0])
                    ratio = math.exp(min(max(float(log_probs[t.action]) - t.log_prob, -50.0), 50.0))
                    a_i = float(adv[bi])
                    surr1 = ratio * a_i
                    surr2 = float(np.clip(ratio, 1.0 - PPO_CLIP_EPS, 1.0 + PPO_CLIP_EPS)) * a_i
                    clipped_obj = min(surr1, surr2)
                    flows = surr1 <= surr2                 # gradient flows through r
                    if a_i < 0 and DUAL_CLIP_C2 * a_i > clipped_obj:
                        pg_obj = DUAL_CLIP_C2 * a_i        # dual clip: constant, no gradient
                        flows = False
                    else:
                        pg_obj = clipped_obj
                    entropy = -float(np.sum(probs * log_probs))
                    v_err = value - float(returns[bi])
                    total_pg_loss += -pg_obj
                    total_v_loss += 0.5 * v_err * v_err
                    total_ent += entropy

                    # ∂(−pg − c_H·H)/∂logits
                    onehot = np.zeros_like(probs)
                    onehot[t.action] = 1.0
                    d_logits = np.zeros_like(probs)
                    if flows:
                        d_logits -= a_i * ratio * (onehot - probs)
                    d_logits -= C_ENTROPY * (-probs * (log_probs + entropy))
                    d_logits /= B
                    d_v = C_VALUE * v_err / B
                    g_act[0] += np.outer(d_logits, h_new)
                    g_act[1] += d_logits
                    g_crt[0] += d_v * h_new[None, :]
                    g_crt[1] += np.array([d_v])
                    d_h = actor.W.T @ d_logits + critic.W[0] * d_v
                    for acc, g in zip(g_gru, gru.backward(cache, d_h)):
                        acc += g
                self._clip_and_step(gru.params() + actor.params() + critic.params(),
                                    g_gru + g_act + g_crt, self._lr)
                if self._icm is not None:
                    total_icm += self._icm_step([transitions[bi] for bi in batch_idx])
        self._total_updates += 1
        N_total = n * N_EPOCHS
        metrics = {
            "pg_loss":   total_pg_loss / max(N_total, 1),
            "v_loss":    total_v_loss  / max(N_total, 1),
            "entropy":   total_ent     / max(N_total, 1),
            "n_steps":   float(n),
            "update_no": float(self._total_updates),
        }
        if self._icm is not None:
            metrics["icm_loss"] = total_icm / max(N_total, 1)
        self._metrics = metrics
        return metrics

    def _icm_step(self, batch: List[Transition]) -> float:
        """One SGD step on the ICM forward (MSE) and inverse (CE) models."""
        icm = self._icm
        fwd, inv = icm._fwd, icm._inv
        g_fwd = [np.zeros_like(p) for p in fwd.params()]
        g_inv = [np.zeros_like(p) for p in inv.params()]
        loss = 0.0
        used = [t for t in batch if t.h_next is not None]
        if not used:
            return 0.0
        B = len(used)
        for t in used:
            a_oh = np.zeros(self._n_actions)
            a_oh[t.action] = 1.0
            x_f = np.concatenate([t.h_state, a_oh])
            err = fwd.forward(x_f) - t.h_next
            f_loss = 0.5 * float(err @ err)
            g_fwd[0] += np.outer(err, x_f) * ((1.0 - ICM_BETA) / B)
            g_fwd[1] += err * ((1.0 - ICM_BETA) / B)
            x_i = np.concatenate([t.h_state, t.h_next])
            p = icm.inverse_model(t.h_state, t.h_next)
            i_loss = -math.log(max(float(p[t.action]), 1e-300))
            d_logit = (p - a_oh) * (ICM_BETA / B)
            g_inv[0] += np.outer(d_logit, x_i)
            g_inv[1] += d_logit
            loss += (1.0 - ICM_BETA) * f_loss + ICM_BETA * i_loss
        self._clip_and_step(fwd.params() + inv.params(), g_fwd + g_inv, self._lr)
        return loss

    def reset_hidden(self) -> None:
        self._h = self._ac.zero_state()

    @property
    def total_steps(self) -> int:
        return self._total_steps

    @property
    def metrics(self) -> Dict[str, float]:
        return dict(self._metrics)


class PPOAgent(RecurrentPPOAgent):
    """Backward-compatible alias for the specialized recurrent PPO agent."""
