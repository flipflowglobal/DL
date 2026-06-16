# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.cost_model — EIP-1559 gas cost and CLMM slippage models.

GasCostModel
  cost_usd = (base_fee + priority_fee) × gas_used × 1e-9 × eth_price

SlippageModel (Uniswap V3 CLMM)
  sqrt_P_new = sqrt_P + Δx / (2L)
  price_impact = 1 - (sqrt_P / sqrt_P_new)²
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class GasEstimate:
    gas_used: int
    base_fee_gwei: float
    priority_fee_gwei: float
    eth_price_usd: float

    @property
    def cost_eth(self) -> float:
        return self.gas_used * (self.base_fee_gwei + self.priority_fee_gwei) * 1e-9

    @property
    def cost_usd(self) -> float:
        return self.cost_eth * self.eth_price_usd


class GasCostModel:
    """EIP-1559 gas cost estimator."""

    GAS_SWAP_V3    = 130_000
    GAS_FLASH_LOAN = 350_000
    GAS_APPROVE    =  46_000
    GAS_TRANSFER   =  21_000

    def __init__(
        self,
        base_fee_gwei: float = 30.0,
        priority_fee_gwei: float = 2.0,
        eth_price_usd: float = 3000.0,
    ) -> None:
        self.base_fee_gwei = base_fee_gwei
        self.priority_fee_gwei = priority_fee_gwei
        self.eth_price_usd = eth_price_usd

    def estimate(self, gas_used: int) -> GasEstimate:
        return GasEstimate(
            gas_used=gas_used,
            base_fee_gwei=self.base_fee_gwei,
            priority_fee_gwei=self.priority_fee_gwei,
            eth_price_usd=self.eth_price_usd,
        )

    def swap_cost_usd(self, n_hops: int = 1) -> float:
        gas = self.GAS_SWAP_V3 * n_hops + self.GAS_APPROVE
        return self.estimate(gas).cost_usd

    def flash_loan_cost_usd(self, n_swaps: int = 2) -> float:
        gas = self.GAS_FLASH_LOAN + self.GAS_SWAP_V3 * n_swaps
        return self.estimate(gas).cost_usd

    def update(self, base_fee_gwei: float, eth_price_usd: float) -> None:
        self.base_fee_gwei = base_fee_gwei
        self.eth_price_usd = eth_price_usd


class SlippageModel:
    """
    Uniswap V3 CLMM slippage estimator.

    For swap Δx in pool with liquidity L and current sqrt-price √P:
      √P_new = √P + Δx / (2L)
      price_impact = 1 - (√P / √P_new)²
    """

    def __init__(self, liquidity: float = 1e6, fee_bps: int = 500) -> None:
        self.liquidity = liquidity
        self.fee_bps = fee_bps

    @property
    def fee_fraction(self) -> float:
        return self.fee_bps / 10_000

    def price_impact(self, trade_size: float, sqrt_price: float) -> float:
        """Fractional price impact ∈ [0, 1]."""
        if self.liquidity <= 0 or sqrt_price <= 0:
            return 1.0
        delta_sqrt_p = trade_size / (2.0 * self.liquidity)
        sqrt_p_new = sqrt_price + delta_sqrt_p
        impact = 1.0 - (sqrt_price / sqrt_p_new) ** 2
        return min(impact, 1.0)

    def effective_rate(self, trade_size: float, sqrt_price: float) -> float:
        """Net rate after fee and price impact."""
        impact = self.price_impact(trade_size, sqrt_price)
        return (1.0 - impact) * (1.0 - self.fee_fraction)

    def minimum_liquidity_for_impact(
        self, trade_size: float, sqrt_price: float, max_impact: float
    ) -> float:
        """Min L to keep price_impact ≤ max_impact."""
        if max_impact <= 0 or max_impact >= 1:
            return float("inf")
        denom = math.sqrt(1.0 - max_impact)
        return trade_size / (2.0 * sqrt_price * (1.0 / denom - 1.0))
