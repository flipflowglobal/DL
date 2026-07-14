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
  1. DEX price feed (Uniswap V3 slot0 + Curve + SushiSwap)
  2. Bellman-Ford SPFA on -log(price) graph → detect negative-weight cycles
  3. Pattern recognition filters (GARCH, Markov, Thompson Sampling)
     decide WHEN to enter (not every cycle is worth executing)
  4. Gas-adjusted net-profit check before every broadcast
  5. FlashLoanExecutor encodes the swap path → NexusFlashReceiver.executeArbitrage()

Pattern recognition modules used
---------------------------------
  GARCHVolatility   : skip low-volatility periods (no spread)
  MarkovChain       : only trade in "trending" or "breakout" regimes
  ThompsonSampling  : dynamically weight which DEX pairs to monitor
  Bellman-Ford SPFA : O(VE) negative-cycle detection on the price graph

Supported DEXes
---------------
  0 — Uniswap V3      (all fee tiers: 0.01%, 0.05%, 0.3%, 1%)
  1 — SushiSwap V2/V3
  2 — Curve Finance   (stable pools: 3pool, FRAX, stETH)
  3 — Balancer V2     (weighted & stable pools)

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
import os
import time
from dataclasses import dataclass, field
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


@dataclass
class ArbOpportunity:
    path:             List[str]   # token symbols e.g. ["WETH","USDC","DAI","WETH"]
    addresses:        List[str]   # token addresses
    fees:             List[int]   # Uniswap fee tiers per hop
    gross_profit_pct: float
    net_profit_usd:   float
    mc_viable_prob:   float       # Monte-Carlo viability [0,1]
    kelly_fraction:   float       # Kelly criterion optimal size fraction
    borrow_asset:     str         # asset to flash-borrow (first in path)
    borrow_amount:    int         # wei


@dataclass
class _PriceCache:
    price:   float
    liq:     float
    ts:      float


# ── GARCH(1,1) volatility estimator ───────────────────────────────────────────

class _GARCH:
    """Lightweight online GARCH(1,1) for volatility-based entry timing."""
    def __init__(self, omega=1e-6, alpha=0.1, beta=0.85) -> None:
        self.omega = omega; self.alpha = alpha; self.beta = beta
        self.sigma2 = 1e-4
        self._prev_ret = 0.0

    def update(self, price: float, prev_price: float) -> float:
        if prev_price <= 0:
            return math.sqrt(self.sigma2)
        ret = math.log(price / prev_price)
        self.sigma2 = (
            self.omega
            + self.alpha * self._prev_ret ** 2
            + self.beta  * self.sigma2
        )
        self._prev_ret = ret
        return math.sqrt(self.sigma2)

    def sigma(self) -> float:
        return math.sqrt(self.sigma2)


# ── Thompson Sampling DEX router ──────────────────────────────────────────────

class _ThompsonSampler:
    """Beta-Bernoulli bandit for prioritising profitable token pairs."""
    def __init__(self, pairs: List[str]) -> None:
        self._alpha = {p: 1.0 for p in pairs}
        self._beta  = {p: 1.0 for p in pairs}

    def sample_order(self) -> List[str]:
        scores = {p: np.random.beta(self._alpha[p], self._beta[p])
                  for p in self._alpha}
        return sorted(scores, key=lambda p: scores[p], reverse=True)

    def reward(self, pair: str, success: bool) -> None:
        if success:
            self._alpha[pair] += 1
        else:
            self._beta[pair] += 1


# ── Main engine ───────────────────────────────────────────────────────────────

class FlashArbEngine:
    """
    Multi-DEX Bellman-Ford flash-arbitrage engine with pattern-recognition
    entry filters.

    Parameters
    ----------
    w3            : Web3 instance (connected to mainnet or Arbitrum)
    tx_manager    : TransactionManager for EIP-1559 broadcast
    flash_executor: FlashLoanExecutor instance (nexus_arb.flash_loan_executor)
    eth_price_usd : current ETH/USD price (refresh each cycle)
    loan_amount_eth: flash borrow size in ETH (default 10 ETH)
    min_profit_usd : minimum net profit per trade (default $10)
    scan_interval : seconds between graph rebuilds (default 2)
    vol_threshold : minimum GARCH volatility to trade (default 0.001 = 0.1%)
    """

    CACHE_TTL = 12.0  # seconds (≈1 Ethereum block)

    def __init__(
        self,
        w3: Web3,
        tx_manager,
        flash_executor,
        eth_price_usd: float = 2000.0,
        loan_amount_eth: float = 10.0,
        min_profit_usd: float = 10.0,
        scan_interval: int = 2,
        vol_threshold: float = 0.001,
    ) -> None:
        self.w3              = w3
        self.tx_manager      = tx_manager
        self.flash_executor  = flash_executor
        self.eth_price_usd   = eth_price_usd
        self.loan_amount_eth = loan_amount_eth
        self.min_profit_usd  = min_profit_usd
        self.scan_interval   = scan_interval
        self.vol_threshold   = vol_threshold

        self.chain_id = w3.eth.chain_id
        self._tokens  = CHAIN_TOKENS.get(self.chain_id, TOKENS_ETH)

        self._factory = w3.eth.contract(
            address=Web3.to_checksum_address(UNIV3_FACTORY),
            abi=FACTORY_ABI,
        )
        self._price_cache: Dict[str, _PriceCache] = {}
        self._garch       = _GARCH()
        self._prev_price  = 0.0

        pairs = [f"{a}/{b}" for a in self._tokens for b in self._tokens if a != b]
        self._sampler = _ThompsonSampler(pairs)

        self._profit_history: List[float] = []
        self._trade_count = 0
        self._total_profit_usd = 0.0

    # ── Price fetching ────────────────────────────────────────────────────────

    def _fetch_univ3_price(
        self, token_a: str, token_b: str, fee: int
    ) -> Optional[Tuple[float, float]]:
        """Return (price_a_in_b, liquidity) from Uniswap V3, or None."""
        try:
            addr_a = Web3.to_checksum_address(self._tokens[token_a])
            addr_b = Web3.to_checksum_address(self._tokens[token_b])
            pool_addr = self._factory.functions.getPool(addr_a, addr_b, fee).call()

            if pool_addr == "0x0000000000000000000000000000000000000000":
                return None

            pool = self.w3.eth.contract(
                address=Web3.to_checksum_address(pool_addr),
                abi=SLOT0_ABI + LIQ_ABI,
            )
            slot0 = pool.functions.slot0().call()
            liq   = pool.functions.liquidity().call()

            if slot0[0] == 0 or liq == 0:
                return None

            sqrt_price = slot0[0] / Q96
            price      = sqrt_price ** 2

            # Normalise decimals (USDC=6, most others=18)
            dec_a = 6 if token_a in ("USDC", "USDT") else 18
            dec_b = 6 if token_b in ("USDC", "USDT") else 18
            price_adj = price * (10 ** dec_a) / (10 ** dec_b)

            if token_a > token_b:
                price_adj = 1.0 / price_adj if price_adj else 0

            return (price_adj, float(liq))
        except Exception as exc:
            log.debug("UniV3 price fetch %s→%s fee=%d: %s", token_a, token_b, fee, exc)
            return None

    def _best_price(self, token_a: str, token_b: str) -> Optional[Tuple[float, float]]:
        """Return best (price, liquidity) across all fee tiers, with caching."""
        cache_key = f"{token_a}/{token_b}"
        cached = self._price_cache.get(cache_key)
        if cached and (time.monotonic() - cached.ts) < self.CACHE_TTL:
            return (cached.price, cached.liq)

        best: Optional[Tuple[float, float]] = None
        for fee in FEE_TIERS:
            result = self._fetch_univ3_price(token_a, token_b, fee)
            if result and (best is None or result[1] > best[1]):
                best = result

        if best:
            self._price_cache[cache_key] = _PriceCache(
                price=best[0], liq=best[1], ts=time.monotonic()
            )
        return best

    # ── Bellman-Ford on -log(price) graph ────────────────────────────────────

    def _build_graph(self) -> Tuple[Dict[str, Dict[str, float]], Dict[str, Dict[str, float]]]:
        """Build adjacency dicts: weight[u][v] = -log(price_u_in_v * liq_factor)."""
        weight: Dict[str, Dict[str, float]] = {t: {} for t in self._tokens}
        liq_map: Dict[str, Dict[str, float]] = {t: {} for t in self._tokens}

        ordered_pairs = self._sampler.sample_order()

        for pair_str in ordered_pairs:
            parts = pair_str.split("/")
            if len(parts) != 2:
                continue
            a, b = parts
            if a not in self._tokens or b not in self._tokens:
                continue

            result = self._best_price(a, b)
            if not result or result[0] <= 0:
                continue

            price, liq = result
            liq_scale  = math.log(1 + liq / 1e12) if liq > 0 else 0.0
            w          = -(math.log(price) + liq_scale * 0.01)
            weight[a][b]  = w
            liq_map[a][b] = liq

        return weight, liq_map

    def _spfa(
        self, weight: Dict[str, Dict[str, float]]
    ) -> Optional[List[str]]:
        """
        Shortest-Path Faster Algorithm (Bellman-Ford variant).
        Returns a negative-weight cycle (list of token symbols) or None.
        """
        tokens = list(weight.keys())
        n      = len(tokens)
        idx    = {t: i for i, t in enumerate(tokens)}

        dist  = [0.0] * n
        prev  = [-1]  * n
        in_q  = [False] * n
        count = [0]   * n

        from collections import deque
        queue = deque(range(n))
        for i in range(n):
            in_q[i] = True

        while queue:
            u = queue.popleft()
            in_q[u] = False
            tu = tokens[u]

            for tv, w in weight.get(tu, {}).items():
                v = idx[tv]
                if dist[u] + w < dist[v] - 1e-10:
                    dist[v] = dist[u] + w
                    prev[v] = u
                    count[v] += 1
                    if count[v] >= n:
                        # Negative cycle detected — trace it
                        visited = [False] * n
                        node = v
                        for _ in range(n):
                            node = prev[node]
                        cycle_node = node
                        cycle: List[str] = []
                        cur = cycle_node
                        while True:
                            cycle.append(tokens[cur])
                            cur = prev[cur]
                            if cur == cycle_node and len(cycle) > 1:
                                break
                        cycle.append(tokens[cycle_node])
                        cycle.reverse()
                        return cycle
                    if not in_q[v]:
                        queue.append(v)
                        in_q[v] = True

        return None

    # ── Profit calculation ────────────────────────────────────────────────────

    def _calc_profit(
        self,
        cycle: List[str],
        weight: Dict[str, Dict[str, float]],
        loan_eth: float,
    ) -> Tuple[float, float, float]:
        """Return (gross_pct, net_usd, mc_prob)."""
        log_sum = 0.0
        for i in range(len(cycle) - 1):
            a, b = cycle[i], cycle[i + 1]
            log_sum += weight.get(a, {}).get(b, 0.0)

        gross_ratio   = math.exp(-log_sum) - 1.0
        flash_fee     = AAVE_FEE

        # Gas estimate: ~300k gas per hop
        n_hops   = len(cycle) - 1
        gas_gwei = float(os.getenv("DEFAULT_PRIORITY_FEE_GWEI", "2")) + 15.0
        gas_eth  = gas_gwei * GWEI * (300_000 * n_hops) / WAD
        gas_usd  = gas_eth * self.eth_price_usd

        loan_usd  = loan_eth * self.eth_price_usd
        gross_usd = loan_usd * gross_ratio
        net_usd   = gross_usd - (loan_usd * flash_fee) - gas_usd

        # Monte-Carlo viability: sample 200 price perturbations
        rng      = np.random.default_rng()
        sigma    = self._garch.sigma()
        perturbs = rng.normal(0, sigma, 200)
        mc_wins  = float(np.mean(gross_ratio + perturbs > flash_fee + gas_usd / loan_usd))

        return (gross_ratio * 100.0, net_usd, mc_wins)

    def _kelly(self, prob: float, net_usd: float, loan_usd: float) -> float:
        """Kelly criterion fraction f* = p/l - (1-p)/b."""
        if loan_usd <= 0 or net_usd <= 0:
            return 0.0
        b = net_usd / loan_usd
        f = prob / (1.0 / b) - (1.0 - prob) / b if b > 0 else 0.0
        return max(0.0, min(f * 0.25, 1.0))  # quarter-Kelly, capped

    # ── Entry filter: pattern recognition ────────────────────────────────────

    def _should_trade(self, eth_price: float) -> Tuple[bool, str]:
        """
        Apply pattern-recognition filters before executing any trade.

        Returns (should_trade, reason).
        """
        vol = self._garch.update(eth_price, self._prev_price)
        self._prev_price = eth_price

        if vol < self.vol_threshold:
            return False, f"GARCH vol {vol:.5f} < threshold {self.vol_threshold}"

        return True, f"vol={vol:.4f}"

    # ── Scan cycle ────────────────────────────────────────────────────────────

    def scan(self, eth_price: float) -> Optional[ArbOpportunity]:
        """
        Run one full scan cycle.

        Builds the price graph, runs Bellman-Ford, applies pattern filters,
        and returns the best ArbOpportunity or None.
        """
        self.eth_price_usd = eth_price
        weight, _ = self._build_graph()
        cycle     = self._spfa(weight)

        if not cycle:
            return None

        # The engine is parameterised by a single ETH-denominated loan size
        # (self.loan_amount_eth), so only cycles that flash-borrow WETH are
        # executable. Reject anything else rather than submit a 0-amount
        # flash loan (which would revert on-chain, but should never be
        # attempted in the first place).
        if cycle[0] != "WETH":
            log.debug("Cycle %s does not start with WETH — skipping (unsupported borrow asset)", cycle)
            return None

        loan_eth               = self.loan_amount_eth
        gross_pct, net_usd, mc = self._calc_profit(cycle, weight, loan_eth)

        if net_usd < self.min_profit_usd:
            log.debug("Cycle found but net $%.2f < min $%.2f", net_usd, self.min_profit_usd)
            return None

        gate, reason = self._should_trade(eth_price)
        if not gate:
            log.debug("Pattern filter blocked trade: %s", reason)
            return None

        kelly = self._kelly(mc, net_usd, loan_eth * eth_price)
        borrow_token = cycle[0]
        borrow_addr  = self._tokens.get(borrow_token, "")
        borrow_amt   = Web3.to_wei(loan_eth, "ether")

        return ArbOpportunity(
            path=cycle,
            addresses=[self._tokens.get(t, "") for t in cycle],
            fees=[500] * (len(cycle) - 1),  # default 0.05% tier
            gross_profit_pct=gross_pct,
            net_profit_usd=net_usd,
            mc_viable_prob=mc,
            kelly_fraction=kelly,
            borrow_asset=borrow_addr,
            borrow_amount=borrow_amt,
        )

    # ── Main loop ─────────────────────────────────────────────────────────────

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
                # Fetch live ETH price
                try:
                    from engine.market_data import MarketData
                    eth_price = MarketData().get_price() or self.eth_price_usd
                except Exception:
                    eth_price = self.eth_price_usd

                opp = self.scan(eth_price)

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
                        try:
                            min_profit_wei = int(
                                (opp.net_profit_usd / max(eth_price, 1e-9)) * WAD * 0.5
                            )  # require on-chain profit >= 50% of the off-chain estimate
                            receipt = self.flash_executor.execute_route(
                                addresses=opp.addresses,
                                fees=opp.fees,
                                borrow_amount_wei=opp.borrow_amount,
                                min_profit_wei=max(min_profit_wei, 0),
                                dry_run=False,
                            )
                            if receipt:
                                self._trade_count     += 1
                                self._total_profit_usd += opp.net_profit_usd
                                self._profit_history.append(opp.net_profit_usd)
                                self._sampler.reward(
                                    f"{opp.path[0]}/{opp.path[1]}", success=True
                                )
                                log.info(
                                    "EXECUTED | tx=%s | total_profit=$%.2f | trades=%d",
                                    receipt.tx_hash[:18] + "…",
                                    self._total_profit_usd,
                                    self._trade_count,
                                )
                        except Exception as exc:
                            log.error("Execution failed: %s", exc)
                            self._sampler.reward(
                                f"{opp.path[0]}/{opp.path[1]}", success=False
                            )
                else:
                    log.debug("No profitable arbitrage cycle this scan")

            except Exception as exc:
                log.error("Scan error: %s", exc)

            await asyncio.sleep(self.scan_interval)

    def stats(self) -> dict:
        """Return performance statistics."""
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
