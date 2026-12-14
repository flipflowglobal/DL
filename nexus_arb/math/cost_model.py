# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.math.cost_model — EIP-1559 gas cost and CLMM slippage models.

GasCostModel
  cost_usd = (base_fee + priority_fee) × gas_used × 1e-9 × eth_price
  Fee and ETH-price inputs must come from live data (``update`` /
  ``update_from_chain``); the model refuses to price gas without them
  rather than assume a fee level or an ETH price.

SlippageModel (Uniswap V3 CLMM, single active tick range, liquidity L)
  token1 in (Δy):  √P' = √P + Δy/L,             impact = 1 − √P/√P'
  token0 in (Δx):  √P' = L·√P/(L + Δx·√P),      impact = 1 − √P'/√P
  where impact = 1 − (execution rate / spot rate), fee excluded.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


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
    """EIP-1559 gas cost estimator (inputs must be live values)."""

    # Typical gas usage (engineering estimates; override per route if measured)
    GAS_SWAP_V3    = 130_000
    GAS_FLASH_LOAN = 350_000
    GAS_APPROVE    =  46_000
    GAS_TRANSFER   =  21_000

    def __init__(
        self,
        base_fee_gwei: Optional[float] = None,
        priority_fee_gwei: Optional[float] = None,
        eth_price_usd: Optional[float] = None,
    ) -> None:
        self.base_fee_gwei = base_fee_gwei
        self.priority_fee_gwei = priority_fee_gwei
        self.eth_price_usd = eth_price_usd

    def _require_inputs(self) -> None:
        missing = [name for name, v in (("base_fee_gwei", self.base_fee_gwei),
                                        ("priority_fee_gwei", self.priority_fee_gwei),
                                        ("eth_price_usd", self.eth_price_usd)) if v is None]
        if missing:
            raise ValueError(
                f"GasCostModel: live {', '.join(missing)} not set — call update()/update_from_chain() "
                "with real network data before estimating costs")
        if self.base_fee_gwei < 0 or self.priority_fee_gwei < 0 or self.eth_price_usd <= 0:
            raise ValueError("GasCostModel: fees must be >= 0 and eth_price_usd > 0")

    def estimate(self, gas_used: int) -> GasEstimate:
        self._require_inputs()
        return GasEstimate(
            gas_used=int(gas_used),
            base_fee_gwei=float(self.base_fee_gwei),
            priority_fee_gwei=float(self.priority_fee_gwei),
            eth_price_usd=float(self.eth_price_usd),
        )

    def swap_cost_usd(self, n_hops: int = 1) -> float:
        gas = self.GAS_SWAP_V3 * n_hops + self.GAS_APPROVE
        return self.estimate(gas).cost_usd

    def flash_loan_cost_usd(self, n_swaps: int = 2) -> float:
        gas = self.GAS_FLASH_LOAN + self.GAS_SWAP_V3 * n_swaps
        return self.estimate(gas).cost_usd

    def update(self, base_fee_gwei: float, eth_price_usd: float,
               priority_fee_gwei: Optional[float] = None) -> None:
        self.base_fee_gwei = float(base_fee_gwei)
        self.eth_price_usd = float(eth_price_usd)
        if priority_fee_gwei is not None:
            self.priority_fee_gwei = float(priority_fee_gwei)

    def update_from_chain(self, w3, eth_price_usd: float) -> None:
        """
        Refresh base fee (latest block ``baseFeePerGas``) and priority fee
        (``eth_maxPriorityFeePerGas``) from a live web3 connection.
        Raises if the node does not report them — no fallback values.
        """
        block = w3.eth.get_block("latest")
        base_wei = block["baseFeePerGas"] if isinstance(block, dict) else getattr(block, "baseFeePerGas")
        prio_wei = w3.eth.max_priority_fee
        self.update(int(base_wei) / 1e9, eth_price_usd, int(prio_wei) / 1e9)


class SlippageModel:
    """
    Uniswap V3 CLMM slippage estimator (no tick crossing).

    Parameters
    ----------
    liquidity : active in-range liquidity L (pool ``liquidity()``, raw units)
    fee_bps   : pool fee in basis points — Uniswap's 500 tier is 5 bps,
                the 3000 tier is 30 bps.
    """

    def __init__(self, liquidity: float, fee_bps: float = 5) -> None:
        if fee_bps < 0 or fee_bps >= 10_000:
            raise ValueError("fee_bps must be in [0, 10000)")
        self.liquidity = liquidity
        self.fee_bps = fee_bps

    @property
    def fee_fraction(self) -> float:
        return self.fee_bps / 10_000

    def price_impact(self, trade_size: float, sqrt_price: float,
                     zero_for_one: bool = False) -> float:
        """
        Fractional execution shortfall vs. the spot rate, ∈ [0, 1).
        ``trade_size`` is the (post-fee) input amount in raw units of
        token0 if ``zero_for_one`` else token1; ``sqrt_price`` = √P with
        P = token1 per token0 (raw units).
        """
        if self.liquidity <= 0 or sqrt_price <= 0:
            raise ValueError("liquidity and sqrt_price must be positive")
        if trade_size < 0:
            raise ValueError("trade_size must be non-negative")
        L = float(self.liquidity)
        if zero_for_one:
            sp_new = L * sqrt_price / (L + trade_size * sqrt_price)
            return 1.0 - sp_new / sqrt_price
        sp_new = sqrt_price + trade_size / L
        return 1.0 - sqrt_price / sp_new

    def effective_rate(self, trade_size: float, sqrt_price: float,
                       zero_for_one: bool = False) -> float:
        """Execution rate as a fraction of the spot rate, after fee and impact."""
        dx = trade_size * (1.0 - self.fee_fraction)
        impact = self.price_impact(dx, sqrt_price, zero_for_one)
        return (1.0 - impact) * (1.0 - self.fee_fraction)

    def minimum_liquidity_for_impact(
        self, trade_size: float, sqrt_price: float, max_impact: float,
        zero_for_one: bool = False,
    ) -> float:
        """Minimum L such that price_impact(trade_size) ≤ max_impact."""
        if not 0.0 < max_impact < 1.0:
            raise ValueError("max_impact must be in (0, 1)")
        if sqrt_price <= 0:
            raise ValueError("sqrt_price must be positive")
        if zero_for_one:
            # L/(L + Δx√P) ≥ 1 − m  ⇔  L ≥ (1 − m)·Δx·√P / m
            return (1.0 - max_impact) * trade_size * sqrt_price / max_impact
        # √P/(√P + Δy/L) ≥ 1 − m  ⇔  L ≥ Δy·(1 − m) / (√P·m)
        return trade_size * (1.0 - max_impact) / (sqrt_price * max_impact)
