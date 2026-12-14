# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb/revenue/flash_arb_engine.py
=======================================
Enhanced flash-loan arbitrage engine with pattern-recognition timing.

Revenue pathway — zero initial capital
---------------------------------------
  Gas ETH only (~$0.50–5.00 per tx).  Borrow up to $10M from Aave V3,
  execute a cross-DEX arbitrage cycle, repay loan + 0.05% fee, keep profit.

Architecture
------------
  1. Live Uniswap V3 pool state (slot0 sqrtPriceX96 + in-range liquidity)
     for every token pair / fee tier, read through
     nexus_arb.bellman_ford.BellmanFordScanner (cached ≈ 1 block)
  2. Fee-inclusive marginal-rate graph, SPFA negative-cycle detection plus
     bounded DFS over cycles through WETH
  3. Every candidate is re-simulated with the real loan size through the
     concentrated-liquidity swap equations; net profit subtracts the Aave
     premium and gas priced at the node's live ``eth_gasPrice``; USD values
     use the live WETH/USDC pool price — no hard-coded prices or fees
  4. Entry filter: online GARCH(1,1) volatility of the live ETH price
  5. FlashLoanExecutor encodes the swap path → NexusFlashReceiver.initiate()
     with an on-chain minProfit floor; realised profit is decoded from the
     FlashExecuted event, never assumed from the estimate

Only Uniswap V3 legs are modelled and executed (the executor has verified
router addresses for Uniswap V3 only).

Usage
-----
    engine = FlashArbEngine(w3, tx_manager, flash_executor)
    await engine.run(dry_run=True)    # scan only
    await engine.run(dry_run=False)   # live execution
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
from web3 import Web3

log = logging.getLogger("nexus_arb.revenue.flash_arb")

GWEI      = 10 ** 9
WAD       = 10 ** 18
Q96       = 2 ** 96
AAVE_FEE  = 0.0005   # 0.05% flash loan fee

# ── Token registry (Ethereum mainnet) ─────────────────────────────────────────
TOKENS_ETH: Dict[str, str] = {
    "WETH": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
    "USDC": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
    "USDT": "0xdAC17F958D2ee523a2206206994597C13D831ec7",
    "DAI":  "0x6B175474E89094C44Da98b954EedeAC495271d0F",
    "WBTC": "0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599",
    "FRAX": "0x853d955aCEf822Db058eb8505911ED77F175b99e",
    "LINK": "0x514910771AF9Ca656af840dff83E8264EcF986CA",
}

# ── Token registry (Arbitrum One) ─────────────────────────────────────────────
TOKENS_ARB: Dict[str, str] = {
    "WETH": "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",
    "USDC": "0xFF970A61A04b1cA14834A43f5dE4533eBDDB5CC8",
    "USDT": "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
    "DAI":  "0xDA10009cBd5D07dd0CeCc66161FC93D7c9000da1",
    "WBTC": "0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f",
    "LINK": "0xf97f4df75117a78c1A5a0DBb814Af92458539FB4",
    "UNI":  "0xFa7F8980b0f1E64A2062791cc3b0871572f1F7f0",
}

CHAIN_TOKENS: Dict[int, Dict[str, str]] = {
    1:     TOKENS_ETH,
    42161: TOKENS_ARB,
}

UNIV3_FACTORY = "0x1F98431c8aD98523631AE4a59f267346ea31F984"
FEE_TIERS     = [100, 500, 3000, 10000]

FACTORY_ABI = [{
    "name": "getPool", "type": "function", "stateMutability": "view",
    "inputs": [
        {"name": "tokenA", "type": "address"},
        {"name": "tokenB", "type": "address"},
        {"name": "fee",    "type": "uint24"},
    ],
    "outputs": [{"name": "pool", "type": "address"}],
}]

SLOT0_ABI = [{
    "name": "slot0", "type": "function", "stateMutability": "view",
    "inputs": [],
    "outputs": [
        {"name": "sqrtPriceX96",               "type": "uint160"},
        {"name": "tick",                        "type": "int24"},
        {"name": "observationIndex",            "type": "uint16"},
        {"name": "observationCardinality",      "type": "uint16"},
        {"name": "observationCardinalityNext",  "type": "uint16"},
        {"name": "feeProtocol",                 "type": "uint8"},
        {"name": "unlocked",                    "type": "bool"},
    ],
}]

LIQ_ABI = [{
    "name": "liquidity", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"name": "", "type": "uint128"}],
}]


# Verified decimals for the registries above (needed for USD valuation).
TOKEN_DECIMALS_ETH: Dict[str, int] = {
    "WETH": 18, "USDC": 6, "USDT": 6, "DAI": 18, "WBTC": 8, "FRAX": 18, "LINK": 18,
}
TOKEN_DECIMALS_ARB: Dict[str, int] = {
    "WETH": 18, "USDC": 6, "USDT": 6, "DAI": 18, "WBTC": 8, "LINK": 18, "UNI": 18,
}
CHAIN_DECIMALS: Dict[int, Dict[str, int]] = {
    1:     TOKEN_DECIMALS_ETH,
    42161: TOKEN_DECIMALS_ARB,
}


@dataclass
class ArbOpportunity:
    path:             List[str]   # token symbols e.g. ["WETH","USDC","DAI","WETH"]
    addresses:        List[str]   # token addresses
    fees:             List[int]   # Uniswap fee tier actually used per hop
    gross_profit_pct: float
    net_profit_usd:   float
    mc_viable_prob:   float       # Monte-Carlo viability [0,1]
    kelly_fraction:   float       # Kelly criterion optimal size fraction
    borrow_asset:     str         # address of the flash-borrowed asset (first in path)
    borrow_amount:    int         # base units of the borrowed asset
    net_profit_wei:   int = 0     # simulated net profit in borrowed-asset base units


# ── GARCH(1,1) volatility estimator ───────────────────────────────────────────

class _GARCH:
    """
    Lightweight online GARCH(1,1) on log returns of successive observations:
        σ²_t = ω + α·r²_{t−1} + β·σ²_{t−1}
    ``update`` returns σ_t, the conditional vol of the return just observed.
    """
    def __init__(self, omega=1e-6, alpha=0.1, beta=0.85) -> None:
        self.omega = omega; self.alpha = alpha; self.beta = beta
        self.sigma2 = omega / (1.0 - alpha - beta)
        self._prev_ret = 0.0
        self.n_obs = 0

    def update(self, price: float, prev_price: float) -> float:
        if prev_price <= 0 or price <= 0:
            return math.sqrt(self.sigma2)
        ret = math.log(price / prev_price)
        self.sigma2 = (
            self.omega
            + self.alpha * self._prev_ret ** 2
            + self.beta  * self.sigma2
        )
        self._prev_ret = ret
        self.n_obs += 1
        return math.sqrt(self.sigma2)

    def sigma(self) -> float:
        return math.sqrt(self.sigma2)


# ── Thompson Sampling DEX router ──────────────────────────────────────────────

class _ThompsonSampler:
    """Beta-Bernoulli bandit tracking execution success per token pair."""
    def __init__(self, pairs: List[str], seed: Optional[int] = None) -> None:
        self._alpha = {p: 1.0 for p in pairs}
        self._beta  = {p: 1.0 for p in pairs}
        self._rng = np.random.default_rng(seed)

    def sample_order(self) -> List[str]:
        scores = {p: self._rng.beta(self._alpha[p], self._beta[p])
                  for p in self._alpha}
        return sorted(scores, key=lambda p: scores[p], reverse=True)

    def reward(self, pair: str, success: bool) -> None:
        if pair not in self._alpha:
            self._alpha[pair] = 1.0
            self._beta[pair] = 1.0
        if success:
            self._alpha[pair] += 1
        else:
            self._beta[pair] += 1


# ── Main engine ───────────────────────────────────────────────────────────────

class FlashArbEngine:
    """
    Uniswap V3 Bellman-Ford flash-arbitrage engine with a volatility entry
    filter.

    Parameters
    ----------
    w3            : Web3 instance (connected to Ethereum mainnet or Arbitrum One)
    tx_manager    : TransactionManager for EIP-1559 broadcast
    flash_executor: FlashLoanExecutor instance (nexus_arb.flash_loan_executor)
    eth_price_usd : optional last known live ETH/USD price (never a default guess)
    loan_amount_eth: flash borrow size in WETH (default 10)
    min_profit_usd : minimum simulated net profit per trade (default $10)
    scan_interval : seconds between graph rebuilds (default 2)
    vol_threshold : minimum GARCH volatility to trade (default 0.001 = 0.1%)
    scanner       : optional pre-built BellmanFordScanner (tests / reuse)
    """

    CACHE_TTL = 12.0  # seconds (≈1 Ethereum block)

    def __init__(
        self,
        w3: Web3,
        tx_manager,
        flash_executor,
        eth_price_usd: Optional[float] = None,
        loan_amount_eth: float = 10.0,
        min_profit_usd: float = 10.0,
        scan_interval: int = 2,
        vol_threshold: float = 0.001,
        scanner=None,
    ) -> None:
        self.w3              = w3
        self.tx_manager      = tx_manager
        self.flash_executor  = flash_executor
        self.eth_price_usd   = eth_price_usd
        self.loan_amount_eth = loan_amount_eth
        self.min_profit_usd  = min_profit_usd
        self.scan_interval   = scan_interval
        self.vol_threshold   = vol_threshold

        self.chain_id = int(w3.eth.chain_id)
        if self.chain_id not in CHAIN_TOKENS:
            # Never fall back to another chain's addresses.
            raise ValueError(f"FlashArbEngine: no verified token registry for chain {self.chain_id}")
        self._tokens   = CHAIN_TOKENS[self.chain_id]
        self._decimals = CHAIN_DECIMALS[self.chain_id]

        if scanner is None:
            from nexus_arb.bellman_ford import BellmanFordScanner
            scanner = BellmanFordScanner(w3=w3, config={
                "TOKENS": self._tokens,
                "TOKEN_DECIMALS": self._decimals,
                "REF_LOAN_ETH": loan_amount_eth,
                "MIN_NET_PROFIT_USD": min_profit_usd,
                "SOURCE": "WETH",
                "USD_TOKEN": "USDC",
            })
        self._scanner = scanner
        self._garch       = _GARCH()
        self._prev_price  = 0.0

        pairs = [f"{a}/{b}" for a in self._tokens for b in self._tokens if a != b]
        self._sampler = _ThompsonSampler(pairs)

        self._profit_history: List[float] = []
        self._trade_count = 0
        self._total_profit_usd = 0.0

    # ── Kelly sizing ──────────────────────────────────────────────────────────

    @staticmethod
    def _kelly(prob: float, win_usd: float, loss_usd: float) -> float:
        """
        Quarter-Kelly fraction for a binary bet that wins ``win_usd`` with
        probability ``prob`` and loses ``loss_usd`` otherwise:
            f* = p/L − (1 − p)/W  (as a fraction of the amount at risk),
        i.e. f* = p − (1 − p)/b with odds b = W/L.  Capped to [0, 1].
        """
        if win_usd <= 0 or loss_usd <= 0:
            return 0.0
        p = min(max(float(prob), 0.0), 1.0)
        b = win_usd / loss_usd
        f = p - (1.0 - p) / b
        return max(0.0, min(f * 0.25, 1.0))

    # ── Entry filter: pattern recognition ────────────────────────────────────

    def _should_trade(self, eth_price: float) -> Tuple[bool, str]:
        """
        Volatility gate: update GARCH with the live ETH price and require
        σ ≥ vol_threshold (no dislocations are expected in a dead market).
        """
        vol = self._garch.update(eth_price, self._prev_price)
        self._prev_price = eth_price

        if vol < self.vol_threshold:
            return False, f"GARCH vol {vol:.5f} < threshold {self.vol_threshold}"

        return True, f"vol={vol:.4f}"

    # ── Scan cycle ────────────────────────────────────────────────────────────

    def scan(self, eth_price: Optional[float] = None) -> Optional[ArbOpportunity]:
        """
        Run one full scan on live pool state and return the best executable
        WETH-borrowing opportunity, or None.

        ``eth_price`` (live ETH/USD from an external feed) only drives the
        volatility filter; profit is valued with the on-chain WETH/USDC pool
        price from the same graph.  When it is None the pool price is used.
        """
        graph = self._scanner.build_graph_sync()
        if not graph:
            log.warning("FlashArbEngine: no live pool data — skipping scan")
            return None
        pool_eth_usd = self._scanner.usd_price(graph, "WETH")
        if pool_eth_usd is None or pool_eth_usd <= 0:
            log.warning("FlashArbEngine: no live WETH/USDC pool price — skipping scan")
            return None
        ref_price = float(eth_price) if eth_price else pool_eth_usd
        self.eth_price_usd = ref_price

        gate, reason = self._should_trade(ref_price)

        try:
            gas_price_wei = int(self.w3.eth.gas_price)
        except Exception as exc:
            log.warning("FlashArbEngine: gas price unavailable (%s) — skipping scan", exc)
            return None

        routes = self._scanner.evaluate_graph(graph, gas_price_wei)
        if not routes:
            return None
        if not gate:
            log.debug("Pattern filter blocked trade: %s", reason)
            return None

        best = routes[0]
        loan_usd = best.flash_amount_wei / 10 ** self._decimals["WETH"] * pool_eth_usd
        # Downside if the trade executes at the on-chain floor of zero profit
        # is the gas already spent; use the route's cost in USD as the loss leg.
        gas_cost_usd = max(loan_usd * best.gross_profit_pct / 100.0 - best.net_profit_usd
                           - loan_usd * AAVE_FEE, 1e-9)
        kelly = self._kelly(best.mc_viable_prob, best.net_profit_usd, gas_cost_usd)

        return ArbOpportunity(
            path=list(best.path),
            addresses=list(best.addresses),
            fees=list(best.fees),
            gross_profit_pct=best.gross_profit_pct,
            net_profit_usd=best.net_profit_usd,
            mc_viable_prob=best.mc_viable_prob,
            kelly_fraction=kelly,
            borrow_asset=best.flash_asset,
            borrow_amount=int(best.flash_amount_wei),
            net_profit_wei=int(best.net_profit_wei),
        )

    # ── Main loop ─────────────────────────────────────────────────────────────

    def _live_eth_price(self) -> Optional[float]:
        try:
            from engine.market_data import MarketData
            price = MarketData().get_price()
        except Exception as exc:
            log.debug("MarketData unavailable: %s", exc)
            return None
        return float(price) if price else None

    def _execute(self, opp: ArbOpportunity, eth_price: float) -> None:
        # require on-chain profit >= 50% of the simulated estimate (WETH wei)
        min_profit_wei = max(int(opp.net_profit_wei) // 2, 0)
        pair = f"{opp.path[0]}/{opp.path[1]}"
        try:
            receipt = self.flash_executor.execute_route(
                addresses=opp.addresses,
                fees=opp.fees,
                borrow_amount_wei=opp.borrow_amount,
                min_profit_wei=min_profit_wei,
                dry_run=False,
            )
        except Exception as exc:
            log.error("Execution failed: %s", exc)
            self._sampler.reward(pair, success=False)
            return
        if not receipt:
            self._sampler.reward(pair, success=False)
            return
        realised_wei = None
        decoder = getattr(self.flash_executor, "realised_profit_from_receipt", None)
        if callable(decoder):
            realised_wei = decoder(receipt)
        if realised_wei is None:
            log.error("Execution receipt carries no FlashExecuted event (reverted?) tx=%s",
                      getattr(receipt, "tx_hash", "?"))
            self._sampler.reward(pair, success=False)
            return
        realised_usd = realised_wei / 10 ** self._decimals["WETH"] * eth_price
        self._trade_count      += 1
        self._total_profit_usd += realised_usd
        self._profit_history.append(realised_usd)
        self._sampler.reward(pair, success=realised_wei > 0)
        log.info(
            "EXECUTED | tx=%s | realised=$%.2f | total_profit=$%.2f | trades=%d",
            str(getattr(receipt, "tx_hash", ""))[:18] + "…",
            realised_usd, self._total_profit_usd, self._trade_count,
        )

    async def run(self, dry_run: bool = True) -> None:
        """
        Continuous flash-arbitrage scanning loop.

        Parameters
        ----------
        dry_run : if True, log opportunities but do not broadcast transactions
        """
        log.info(
            "FlashArbEngine started | chain=%d | loan=%.1f ETH | dry_run=%s",
            self.chain_id, self.loan_amount_eth, dry_run,
        )

        while True:
            try:
                eth_price = self._live_eth_price()
                opp = await asyncio.get_running_loop().run_in_executor(None, self.scan, eth_price)

                if opp:
                    log.info(
                        "ARB CYCLE  %s | gross=%.3f%% | net=$%.2f | MC=%.0f%% | kelly=%.3f",
                        " → ".join(opp.path),
                        opp.gross_profit_pct,
                        opp.net_profit_usd,
                        opp.mc_viable_prob * 100,
                        opp.kelly_fraction,
                    )
                    if dry_run:
                        log.info("[DRY_RUN] Would execute %d-hop flash arb", len(opp.path) - 1)
                    else:
                        self._execute(opp, self.eth_price_usd)
                else:
                    log.debug("No profitable arbitrage cycle this scan")

            except Exception as exc:
                log.error("Scan error: %s", exc)

            await asyncio.sleep(self.scan_interval)

    def stats(self) -> dict:
        """Return performance statistics (realised, from on-chain events)."""
        return {
            "trade_count":       self._trade_count,
            "total_profit_usd":  round(self._total_profit_usd, 2),
            "avg_profit_usd":    round(
                self._total_profit_usd / self._trade_count, 2
            ) if self._trade_count else 0.0,
            "best_trade_usd":    round(max(self._profit_history), 2) if self._profit_history else 0.0,
            "current_vol":       round(self._garch.sigma(), 6),
            "chain_id":          self.chain_id,
        }
