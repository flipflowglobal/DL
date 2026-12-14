# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.queueing — M/M/1 and M/D/1 queueing models for mempool analysis.

M/M/1  (Poisson arrivals, exponential service):
  ρ=λ/μ, E[N]=ρ/(1-ρ), E[T]=1/(μ-λ), E[W]=ρ/(μ(1-ρ))

M/D/1  (Poisson arrivals, deterministic service):
  E[N] = ρ + ρ²/(2(1-ρ))   Pollaczek-Khinchine with CV=0
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class QueueMetrics:
    rho: float
    mean_queue_length: float
    mean_sojourn_time: float
    mean_wait_time: float
    throughput: float

    def is_stable(self) -> bool:
        return self.rho < 1.0


class MM1Queue:
    """
    M/M/1 queue — Poisson arrivals λ, exponential service μ.

    Mempool application: λ = tx/s arrival, μ = block processing rate (tx/s).
    """

    def __init__(self, arrival_rate: float, service_rate: float) -> None:
        if arrival_rate <= 0 or service_rate <= 0:
            raise ValueError("Rates must be positive")
        self.lam = arrival_rate
        self.mu = service_rate

    @property
    def rho(self) -> float:
        return self.lam / self.mu

    def metrics(self) -> QueueMetrics:
        rho = self.rho
        if rho >= 1.0:
            inf = float("inf")
            return QueueMetrics(rho=rho, mean_queue_length=inf, mean_sojourn_time=inf,
                                mean_wait_time=inf, throughput=self.mu)
        return QueueMetrics(
            rho=rho,
            mean_queue_length=rho / (1 - rho),
            mean_sojourn_time=1.0 / (self.mu - self.lam),
            mean_wait_time=rho / (self.mu * (1 - rho)),
            throughput=self.lam,
        )

    def tail_probability(self, k: int) -> float:
        """P(N > k) = ρ^(k+1)."""
        return self.rho ** (k + 1)

    def percentile_wait(self, p: float) -> float:
        """
        p-quantile of the queueing delay W (time before service starts).
        M/M/1 FCFS: P(W = 0) = 1 − ρ,  P(W > t) = ρ·e^{−(μ−λ)t}.
        """
        if not 0.0 <= p < 1.0:
            raise ValueError("p must be in [0, 1)")
        rate = self.mu - self.lam
        if rate <= 0:
            return float("inf")
        if p <= 1.0 - self.rho:
            return 0.0
        return -math.log((1.0 - p) / self.rho) / rate

    def percentile_sojourn(self, p: float) -> float:
        """p-quantile of the sojourn time T = W + service;  T ~ Exp(μ − λ)."""
        if not 0.0 <= p < 1.0:
            raise ValueError("p must be in [0, 1)")
        rate = self.mu - self.lam
        return -math.log(1.0 - p) / rate if rate > 0 else float("inf")

    def optimal_arrival_rate(self, target_wait: float) -> float:
        """Max λ s.t. E[W] ≤ target_wait."""
        return self.mu**2 * target_wait / (1 + self.mu * target_wait)


class MD1Queue:
    """
    M/D/1 queue — Poisson arrivals λ, deterministic service time 1/μ.

    Models EIP-1559 blocks: fixed gas cap (deterministic service),
    random tx arrival.
    """

    def __init__(self, arrival_rate: float, service_rate: float) -> None:
        if arrival_rate <= 0 or service_rate <= 0:
            raise ValueError("Rates must be positive")
        self.lam = arrival_rate
        self.mu = service_rate

    @property
    def rho(self) -> float:
        return self.lam / self.mu

    def metrics(self) -> QueueMetrics:
        rho = self.rho
        if rho >= 1.0:
            inf = float("inf")
            return QueueMetrics(rho=rho, mean_queue_length=inf, mean_sojourn_time=inf,
                                mean_wait_time=inf, throughput=self.mu)
        return QueueMetrics(
            rho=rho,
            mean_queue_length=rho + rho**2 / (2 * (1 - rho)),
            mean_sojourn_time=1.0 / self.mu + rho / (2 * self.mu * (1 - rho)),
            mean_wait_time=rho / (2 * self.mu * (1 - rho)),
            throughput=self.lam,
        )

    def inclusion_probability(self, higher_priority_share: float) -> float:
        """
        Probability that a newly arriving transaction finds no
        higher-priority work in the system, under a non-preemptive priority
        M/D/1 queue: only the fraction ``higher_priority_share`` ∈ [0, 1] of
        arrivals that bid a higher priority fee competes ahead of it, so the
        server is free of such work with probability 1 − ρ_h, ρ_h = share·ρ
        (PASTA).  The share must be measured from live mempool fee data;
        no fee-to-probability curve is assumed.
        """
        if not 0.0 <= higher_priority_share <= 1.0:
            raise ValueError("higher_priority_share must be in [0, 1]")
        return max(0.0, 1.0 - higher_priority_share * self.rho)
