# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.algorithms.lstm — LSTM price sequence predictor (numpy).

LSTM equations (Hochreiter & Schmidhuber 1997):
  f_t = σ(W_f·[h_{t-1},x_t] + b_f)        forget gate
  i_t = σ(W_i·[h_{t-1},x_t] + b_i)        input gate
  g_t = tanh(W_g·[h_{t-1},x_t] + b_g)     cell gate
  o_t = σ(W_o·[h_{t-1},x_t] + b_o)        output gate
  c_t = f_t ⊙ c_{t-1} + i_t ⊙ g_t
  h_t = o_t ⊙ tanh(c_t)

Output layer: y_t = W_y·h_t + b_y (scalar price prediction)

Training: TBPTT with Adam; teacher-forcing on training sequences.
Online update: sliding window of last `seq_len` prices.
"""
from __future__ import annotations

import math
from typing import List, Optional, Tuple

import numpy as np


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return np.where(x >= 0, 1 / (1 + np.exp(-x)), np.exp(x) / (1 + np.exp(x)))


def _tanh(x: np.ndarray) -> np.ndarray:
    return np.tanh(x)


class LSTMPredictor:
    """
    Single-layer LSTM + linear output for next-step price prediction.

    Parameters
    ----------
    input_dim  : number of features per timestep (default 1 = price only)
    hidden_dim : LSTM hidden state size
    seq_len    : history window length for inference
    lr         : Adam learning rate
    seed       : RNG seed
    """

    def __init__(
        self,
        input_dim:  int   = 1,
        hidden_dim: int   = 32,
        seq_len:    int   = 20,
        lr:         float = 1e-3,
        seed:       Optional[int] = None,
    ) -> None:
        self.d  = input_dim
        self.h  = hidden_dim
        self.seq_len = seq_len
        self.lr = lr
        rng = np.random.default_rng(seed)

        # Combined input-hidden matrix  [W_f, W_i, W_g, W_o] ∈ R^{4h × (d+h)}
        scale = 1.0 / math.sqrt(hidden_dim)
        dh = input_dim + hidden_dim
        self.W = rng.uniform(-scale, scale, (4 * hidden_dim, dh))
        self.b = np.zeros(4 * hidden_dim)
        self.W_y = rng.uniform(-scale, scale, (1, hidden_dim))
        self.b_y = np.zeros(1)

        # Adam state
        self._mW = np.zeros_like(self.W);  self._vW = np.zeros_like(self.W)
        self._mb = np.zeros_like(self.b);  self._vb = np.zeros_like(self.b)
        self._mWy = np.zeros_like(self.W_y); self._vWy = np.zeros_like(self.W_y)
        self._mby = np.zeros_like(self.b_y); self._vby = np.zeros_like(self.b_y)
        self._t = 0

        self._price_buf: List[float] = []
        self._losses: List[float] = []

    def _lstm_step(
        self, x: np.ndarray, h: np.ndarray, c: np.ndarray
    ) -> Tuple[np.ndarray, np.ndarray, dict]:
        xh = np.concatenate([x, h])
        z  = self.W @ xh + self.b
        f  = _sigmoid(z[0 * self.h: 1 * self.h])
        i  = _sigmoid(z[1 * self.h: 2 * self.h])
        g  = _tanh(  z[2 * self.h: 3 * self.h])
        o  = _sigmoid(z[3 * self.h: 4 * self.h])
        c_new = f * c + i * g
        h_new = o * _tanh(c_new)
        cache = dict(xh=xh, f=f, i=i, g=g, o=o, c_prev=c, c_new=c_new, h_new=h_new, z=z)
        return h_new, c_new, cache

    def forward_sequence(
        self, X: np.ndarray
    ) -> Tuple[np.ndarray, List[dict], np.ndarray, np.ndarray]:
        """
        Run LSTM over T×d input; return (predictions T×1, caches, h_T, c_T).
        """
        T = X.shape[0]
        h = np.zeros(self.h)
        c = np.zeros(self.h)
        caches = []
        preds  = []
        for t in range(T):
            h, c, cache = self._lstm_step(X[t], h, c)
            y = self.W_y @ h + self.b_y
            preds.append(float(y[0]))
            caches.append(cache)
        return np.array(preds), caches, h, c

    def train_step(self, X: np.ndarray, y_true: np.ndarray) -> float:
        """
        One BPTT step on sequence X (T×d) with targets y_true (T,).
        Returns MSE loss.
        """
        T = len(y_true)
        preds, caches, _, _ = self.forward_sequence(X)
        loss = float(np.mean((preds - y_true) ** 2))
        dy   = 2 * (preds - y_true) / T

        dW   = np.zeros_like(self.W)
        db   = np.zeros_like(self.b)
        dW_y = np.zeros_like(self.W_y)
        db_y = np.zeros_like(self.b_y)
        dh_next = np.zeros(self.h)
        dc_next = np.zeros(self.h)

        for t in reversed(range(T)):
            ca = caches[t]
            d_out = dy[t]
            dW_y += d_out * ca["h_new"][None, :]
            db_y += d_out
            dh   = self.W_y.T.ravel() * d_out + dh_next

            # Backprop through LSTM cell
            do   = dh * _tanh(ca["c_new"])
            dc   = dh * ca["o"] * (1 - _tanh(ca["c_new"])**2) + dc_next
            df   = dc * ca["c_prev"]
            di   = dc * ca["g"]
            dg   = dc * ca["i"]
            dc_next = dc * ca["f"]

            dz = np.concatenate([
                df * ca["f"] * (1 - ca["f"]),
                di * ca["i"] * (1 - ca["i"]),
                dg * (1 - ca["g"]**2),
                do * ca["o"] * (1 - ca["o"]),
            ])
            dW  += np.outer(dz, ca["xh"])
            db  += dz
            dxh  = self.W.T @ dz
            dh_next = dxh[self.d:]

        np.clip(dW,   -5, 5, out=dW)
        np.clip(db,   -5, 5, out=db)
        np.clip(dW_y, -5, 5, out=dW_y)
        np.clip(db_y, -5, 5, out=db_y)
        self._adam_step(dW, db, dW_y, db_y)
        self._losses.append(loss)
        return loss

    def _adam_step(self, dW, db, dW_y, db_y) -> None:
        self._t += 1
        b1, b2, eps = 0.9, 0.999, 1e-8
        t = self._t

        def _update(p, dp, m, v):
            m[:] = b1 * m + (1 - b1) * dp
            v[:] = b2 * v + (1 - b2) * dp**2
            p -= self.lr * (m / (1 - b1**t)) / (np.sqrt(v / (1 - b2**t)) + eps)

        _update(self.W,   dW,   self._mW,  self._vW)
        _update(self.b,   db,   self._mb,  self._vb)
        _update(self.W_y, dW_y, self._mWy, self._vWy)
        _update(self.b_y, db_y, self._mby, self._vby)

    def update(self, price: float) -> Optional[float]:
        """
        Online update: buffer price, take one BPTT step on the latest
        (seq_len → seq_len) window once seq_len+1 prices are available, and
        return the next-step price prediction (None while warming up).

        Training and inference use the same representation: a window of
        ``seq_len`` prices normalised by its first price, run from a zero
        state; the prediction for the step after the window is the model
        output at the window's last element, de-normalised by that same
        first price.
        """
        price = float(price)
        if not math.isfinite(price) or price <= 0:
            raise ValueError(f"LSTMPredictor.update: invalid price {price!r}")
        self._price_buf.append(price)
        if len(self._price_buf) > self.seq_len + 1:
            del self._price_buf[: len(self._price_buf) - (self.seq_len + 1)]
        if len(self._price_buf) < self.seq_len + 1:
            return None
        window = np.array(self._price_buf, dtype=float)
        scale = window[0]
        X = window[:-1].reshape(-1, 1) / scale
        y = window[1:] / scale
        self.train_step(X, y)
        return self.predict_next(self._price_buf[1:])

    def predict_next(self, prices: List[float]) -> float:
        """Predict the next price from the most recent ``seq_len`` prices."""
        if not prices:
            raise ValueError("predict_next requires at least one price")
        p = np.array(prices[-self.seq_len:], dtype=float)
        if len(p) < 2:
            return float(p[-1])          # naive (random-walk) forecast for a single point
        scale = p[0]
        if scale <= 0:
            raise ValueError("prices must be positive")
        X = (p / scale).reshape(-1, 1)
        preds, _, _, _ = self.forward_sequence(X)
        return float(preds[-1]) * scale

    @property
    def mean_loss(self) -> float:
        return float(np.mean(self._losses[-50:])) if self._losses else 0.0
