# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb/bellman_ford.py — SPFA Bellman-Ford arbitrage scanner over live
Uniswap V3 pool state (Arbitrum One).

Pipeline
--------
1. For every token pair / fee tier, read the pool's ``slot0().sqrtPriceX96``
   and in-range ``liquidity()`` from chain.  Pool addresses are cached
   (they are immutable); pool state is cached for one block (~12 s).
2. Build a directed graph whose edge a→b carries the best *fee-inclusive*
   marginal exchange rate (raw token units) over all fee tiers:

       zero_for_one (a = token0):  rate = P · (1 - fee)
       one_for_zero (a = token1):  rate = (1 / P) · (1 - fee)
       where P = (sqrtPriceX96 / 2^96)^2  (token1 per token0, raw units)

   Edge weight w(a,b) = -ln(rate).  A negative cycle ⟺ Π rates > 1.
   (Raw-unit rates are fine for cycle detection: the decimal factors
   10^(d_b - d_a) cancel around any closed cycle.)
3. Candidate cycles through WETH are found with SPFA (negative-cycle
   detection) plus a bounded DFS (≤ MAX_HOPS).
4. Each candidate is *re-simulated* with the actual flash-loan size through
   every pool using the concentrated-liquidity swap equations
   (single-initialised-tick-range approximation, see ``clmm_swap_out``):

       token0 in:  √P' = L·√P / (L + Δx·√P),   Δy = L·(√P − √P')
       token1 in:  √P' = √P + Δy / L,          Δx = L·(1/√P − 1/√P')

5. Net profit (WETH wei) = out − in − Aave premium (5 bps) − gas, where gas
   = live ``eth.gas_price`` × (250k + 150k·hops).  USD values use the live
   WETH/USDC pool price from the same graph — no hard-coded ETH price.
6. Monte-Carlo execution-noise check and quarter-Kelly sizing.

If no pool data can be read (no RPC / network failure), ``scan()`` returns
an empty list — it never substitutes synthetic prices.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger("nexus_arb.bellman_ford")

# Arbitrum One token registry (verified canonical bridged/native addresses)
TOKENS: Dict[str, str] = {
    "WETH": "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",
    "USDC": "0xFF970A61A04b1cA14834A43f5dE4533eBDDB5CC8",   # USDC.e (bridged)
    "USDT": "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
    "DAI":  "0xDA10009cBd5D07dd0CeCc66161FC93D7c9000da1",
    "WBTC": "0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f",
    "ARB":  "0x912CE59144191C1204E64559FE8253a0e49E6548",
    "LINK": "0xf97f4df75117a78c1A5a0DBb814Af92458539FB4",
    "UNI":  "0xFa7F8980b0f1E64A2062791cc3b0871572f1F7f0",
    "FRAX": "0x17FC002b466eEc40DaE837Fc4bE5c67993ddBd6F",
}

TOKEN_DECIMALS: Dict[str, int] = {
    "WETH": 18, "USDC": 6, "USDT": 6, "DAI": 18, "WBTC": 8,
    "ARB": 18, "LINK": 18, "UNI": 18, "FRAX": 18,
}

UNISWAP_V3_FACTORY = "0x1F98431c8aD98523631AE4a59f267346ea31F984"
FEE_TIERS = [100, 500, 3000, 10000]      # hundredths of a basis point (1e-6)
FEE_DENOM = 1_000_000
AAVE_FEE_BPS = 5                         # Aave V3 flash-loan premium (0.05 %)
CACHE_TTL_S = 12.0
Q96 = 2 ** 96
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"

# Gas model — mirrors FlashLoanExecutor.BASE_GAS / GAS_PER_STEP
BASE_GAS = 250_000
GAS_PER_STEP = 150_000

FACTORY_ABI = [{"inputs": [{"internalType": "address","name": "tokenA","type": "address"},{"internalType": "address","name": "tokenB","type": "address"},{"internalType": "uint24","name": "fee","type": "uint24"}],"name": "getPool","outputs": [{"internalType": "address","name": "pool","type": "address"}],"stateMutability": "view","type": "function"}]
POOL_SLOT0_ABI = [{"inputs": [],"name": "slot0","outputs": [{"internalType": "uint160","name": "sqrtPriceX96","type": "uint160"},{"internalType": "int24","name": "tick","type": "int24"},{"internalType": "uint16","name": "observationIndex","type": "uint16"},{"internalType": "uint16","name": "observationCardinality","type": "uint16"},{"internalType": "uint16","name": "observationCardinalityNext","type": "uint16"},{"internalType": "uint8","name": "feeProtocol","type": "uint8"},{"internalType": "bool","name": "unlocked","type": "bool"}],"stateMutability": "view","type": "function"}]
POOL_LIQ_ABI = [{"inputs": [],"name": "liquidity","outputs": [{"internalType": "uint128","name": "","type": "uint128"}],"stateMutability": "view","type": "function"}]


@dataclass(frozen=True)
class PoolState:
    """Live Uniswap V3 pool snapshot (raw on-chain values)."""
    sqrt_price_x96: int
    liquidity: int
    fee: int                 # e.g. 500 = 0.05 %
    token0: str              # symbol of the lower-address token


@dataclass
class ArbRoute:
    path: List[str]
    addresses: List[str]
    fees: List[int]
    log_weight_sum: float
    gross_profit_pct: float
    net_profit_usd: float
    mc_viable_prob: float
    kelly_fraction: float
    flash_asset: str
    flash_amount_wei: int
    slippage_adjusted: bool = True
    block_number: int = 0
    ts: float = field(default_factory=time.time)
    net_profit_wei: int = 0          # net profit in flash-asset base units


# ── Pure CLMM math ────────────────────────────────────────────────────────────

def marginal_rate(state: PoolState, token_in: str) -> Optional[float]:
    """Fee-inclusive marginal raw-unit rate for selling ``token_in`` into the pool."""
    if state.sqrt_price_x96 <= 0 or state.liquidity <= 0:
        return None
    p = (state.sqrt_price_x96 / Q96) ** 2          # token1 per token0 (raw)
    if p <= 0 or not math.isfinite(p):
        return None
    fee_mult = 1.0 - state.fee / FEE_DENOM
    return (p if token_in == state.token0 else 1.0 / p) * fee_mult


def clmm_swap_out(state: PoolState, token_in: str, amount_in: float) -> Optional[float]:
    """
    Exact-input swap output (raw units) for a Uniswap V3 pool, assuming the
    swap stays within the currently active liquidity range (no tick crossing).

    This is the standard single-range approximation: within one initialised
    tick range liquidity L is constant and the closed-form equations below are
    exact.  Larger trades that would cross ticks are not modelled; callers
    must treat the result as an estimate and rely on the on-chain profit
    floor (``minProfit``) for protection.
    """
    if amount_in <= 0 or state.liquidity <= 0 or state.sqrt_price_x96 <= 0:
        return None
    L = float(state.liquidity)
    sp = state.sqrt_price_x96 / Q96
    dx = amount_in * (1.0 - state.fee / FEE_DENOM)
    # Algebraically equivalent, cancellation-free forms of the equations in
    # the module docstring (L·(√P − √P') loses all precision in float64 when
    # the trade is tiny relative to L):
    #   token0 in:  Δy = L·Δx·P / (L + Δx·√P)
    #   token1 in:  Δx = Δy / (√P·√P'),  √P' = √P + Δy/L
    if token_in == state.token0:
        out = L * dx * sp * sp / (L + dx * sp)
    else:
        sp_new = sp + dx / L
        out = dx / (sp * sp_new)
    if not math.isfinite(out) or out <= 0:
        return None
    return out


class EdgeCache:
    """12-second TTL cache (≈ 1 block)."""

    def __init__(self, ttl: float = CACHE_TTL_S) -> None:
        self._ttl = ttl
        self._store: Dict[tuple, Tuple[Any, float]] = {}
        self._hits = 0
        self._misses = 0

    def get(self, key: tuple) -> Optional[Any]:
        entry = self._store.get(key)
        if entry is None:
            self._misses += 1
            return None
        value, ts = entry
        if time.monotonic() - ts > self._ttl:
            del self._store[key]
            self._misses += 1
            return None
        self._hits += 1
        return value

    def set(self, key: tuple, value: Any) -> None:
        self._store[key] = (value, time.monotonic())

    def hit_rate(self) -> float:
        total = self._hits + self._misses
        return self._hits / total if total > 0 else 0.0

    def evict_stale(self) -> int:
        now = time.monotonic()
        stale = [k for k, (_, ts) in self._store.items() if now - ts > self._ttl]
        for k in stale:
            del self._store[k]
        return len(stale)


# graph[a][b] = (rate, fee, liquidity, PoolState)
Graph = Dict[str, Dict[str, Tuple[float, int, int, PoolState]]]


class BellmanFordScanner:
    """SPFA Bellman-Ford arbitrage scanner with CLMM swap simulation."""

    _DEFAULT_CONFIG = {
        "MIN_NET_PROFIT_USD": 8.0,
        "REF_LOAN_ETH": 1.0,
        "MAX_HOPS": 4,
        "MC_SAMPLES": 500,
        "MC_VIABILITY_PROB": 0.90,
        "SLIPPAGE_BPS": 30,
        "SOURCE": "WETH",
        "USD_TOKEN": "USDC",
    }

    def __init__(self, w3=None, event_bus=None, config: Optional[Dict] = None) -> None:
        self._w3 = w3
        self._bus = event_bus
        self._cfg = {**self._DEFAULT_CONFIG, **(config or {})}
        # Token registry / decimals: Arbitrum One by default; other chains
        # pass their own verified registry via config["TOKENS"] and
        # config["TOKEN_DECIMALS"] (every token needs its decimals).
        self._tokens: Dict[str, str] = dict(self._cfg.get("TOKENS") or TOKENS)
        self._decimals: Dict[str, int] = dict(self._cfg.get("TOKEN_DECIMALS") or TOKEN_DECIMALS)
        missing = [t for t in self._tokens if t not in self._decimals]
        if missing:
            raise ValueError(f"BellmanFordScanner: decimals missing for {missing}")
        self._cache = EdgeCache()
        self._pool_addr_cache: Dict[tuple, Optional[str]] = {}
        self._cycle_count = 0
        self._last_routes: List[ArbRoute] = []
        self._rng = np.random.default_rng()

    # ── on-chain reads ────────────────────────────────────────────────────────

    def _read_pool_sync(self, sym_a: str, sym_b: str, fee: int) -> Optional[PoolState]:
        addr_a, addr_b = self._tokens.get(sym_a), self._tokens.get(sym_b)
        if not addr_a or not addr_b:
            return None
        w3 = self._w3
        key = (sym_a, sym_b, fee)
        if key not in self._pool_addr_cache:
            factory = w3.eth.contract(
                address=w3.to_checksum_address(UNISWAP_V3_FACTORY), abi=FACTORY_ABI,
            )
            pool_addr = factory.functions.getPool(
                w3.to_checksum_address(addr_a), w3.to_checksum_address(addr_b), fee,
            ).call()
            self._pool_addr_cache[key] = None if (not pool_addr or int(pool_addr, 16) == 0) else pool_addr
        pool_addr = self._pool_addr_cache[key]
        if pool_addr is None:
            return None
        pool = w3.eth.contract(
            address=w3.to_checksum_address(pool_addr), abi=POOL_SLOT0_ABI + POOL_LIQ_ABI,
        )
        slot0 = pool.functions.slot0().call()
        liquidity = int(pool.functions.liquidity().call())
        sqrt_px96 = int(slot0[0])
        if sqrt_px96 <= 0 or liquidity <= 0:
            return None
        token0 = sym_a if int(addr_a, 16) < int(addr_b, 16) else sym_b
        return PoolState(sqrt_px96, liquidity, fee, token0)

    async def _fetch_edge(self, sym_a: str, sym_b: str, fee: int) -> Optional[PoolState]:
        cache_key = (sym_a, sym_b, fee)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        if self._w3 is None:
            return None
        try:
            loop = asyncio.get_running_loop()
            state = await loop.run_in_executor(None, self._read_pool_sync, sym_a, sym_b, fee)
        except Exception as exc:
            logger.debug("_fetch_edge(%s,%s,%d): %s", sym_a, sym_b, fee, exc)
            return None
        if state is not None:
            self._cache.set(cache_key, state)
        return state

    def build_graph_sync(self) -> Graph:
        """Blocking variant of ``_build_graph`` (sequential RPC reads, same cache)."""
        syms = list(self._tokens.keys())
        graph: Graph = {}
        if self._w3 is None:
            return graph
        for i, sym_a in enumerate(syms):
            for sym_b in syms[i + 1:]:
                for fee in FEE_TIERS:
                    key = (sym_a, sym_b, fee)
                    state = self._cache.get(key)
                    if state is None:
                        try:
                            state = self._read_pool_sync(sym_a, sym_b, fee)
                        except Exception as exc:
                            logger.debug("build_graph_sync(%s,%s,%d): %s", sym_a, sym_b, fee, exc)
                            state = None
                        if state is not None:
                            self._cache.set(key, state)
                    if state is not None:
                        self._add_pool_edges(graph, sym_a, sym_b, state)
        return graph

    @staticmethod
    def _add_pool_edges(graph: Graph, sym_a: str, sym_b: str, state: PoolState) -> None:
        for t_in, t_out in ((sym_a, sym_b), (sym_b, sym_a)):
            rate = marginal_rate(state, t_in)
            if rate is None or rate <= 0 or not math.isfinite(rate):
                continue
            existing = graph.setdefault(t_in, {}).get(t_out)
            # keep the pool tier offering the best fee-inclusive rate
            if existing is None or rate > existing[0]:
                graph[t_in][t_out] = (rate, state.fee, state.liquidity, state)

    async def _build_graph(self) -> Graph:
        syms = list(self._tokens.keys())
        tasks, pairs = [], []
        for i, sym_a in enumerate(syms):
            for sym_b in syms[i + 1:]:
                for fee in FEE_TIERS:
                    tasks.append(self._fetch_edge(sym_a, sym_b, fee))
                    pairs.append((sym_a, sym_b))
        if not tasks:
            return {}
        results = await asyncio.gather(*tasks, return_exceptions=True)
        graph: Graph = {}
        for (sym_a, sym_b), state in zip(pairs, results):
            if isinstance(state, BaseException) or state is None:
                continue
            self._add_pool_edges(graph, sym_a, sym_b, state)
        return graph

    # ── cycle detection ───────────────────────────────────────────────────────

    @staticmethod
    def _edge_weight(edge: tuple) -> float:
        return -math.log(max(edge[0], 1e-300))

    def spfa_detect_cycles(self, graph: Graph, source: str = "WETH") -> List[Tuple[List[str], float]]:
        """
        SPFA with a virtual super-source (all distances start at 0).  The
        number of real edges on each vertex's current shortest path is
        tracked; once it reaches n (> n-1 edges is impossible for a simple
        path) a negative cycle exists and is traced through the predecessor
        graph.  Returns closed cycles
        in trading direction, each with its total weight Σ w (< 0).
        """
        nodes = sorted(set(graph.keys()) | {v for nb in graph.values() for v in nb})
        if not nodes:
            return []
        n = len(nodes)
        idx = {sym: i for i, sym in enumerate(nodes)}
        dist = [0.0] * n
        prev = [-1] * n
        count = [0] * n
        in_q = [True] * n
        q = deque(range(n))
        cycles: List[Tuple[List[str], float]] = []
        seen: set = set()
        poisoned = [False] * n
        while q:
            u_i = q.popleft()
            in_q[u_i] = False
            for v_sym, edge in graph.get(nodes[u_i], {}).items():
                v_i = idx[v_sym]
                ndst = dist[u_i] + self._edge_weight(edge)
                if ndst < dist[v_i] - 1e-12:
                    dist[v_i] = ndst
                    prev[v_i] = u_i
                    count[v_i] = count[u_i] + 1      # edges on current path
                    if count[v_i] >= n:
                        if not poisoned[v_i]:
                            poisoned[v_i] = True
                            traced = self._trace_cycle(v_i, prev, nodes, graph)
                            if traced is not None:
                                key = self._cycle_key(traced[0])
                                if key not in seen:
                                    seen.add(key)
                                    cycles.append(traced)
                        continue          # do not re-enqueue: cycle found
                    if not in_q[v_i]:
                        q.append(v_i)
                        in_q[v_i] = True
        return cycles

    @staticmethod
    def _cycle_key(path: List[str]) -> tuple:
        body = path[:-1]
        k = body.index(min(body))
        return tuple(body[k:] + body[:k])

    def _trace_cycle(self, start: int, prev: List[int], nodes: List[str], graph: Graph) -> Optional[Tuple[List[str], float]]:
        n = len(nodes)
        node = start
        for _ in range(n):
            if prev[node] < 0:
                return None
            node = prev[node]
        cycle_start = node
        rev = [cycle_start]
        cur = prev[cycle_start]
        for _ in range(n + 1):
            if cur < 0:
                return None
            rev.append(cur)
            if cur == cycle_start:
                break
            cur = prev[cur]
        else:
            return None
        path_syms = [nodes[i] for i in reversed(rev)]       # trading direction
        log_sum = 0.0
        for a, b in zip(path_syms, path_syms[1:]):
            edge = graph.get(a, {}).get(b)
            if edge is None:
                return None
            log_sum += self._edge_weight(edge)
        if log_sum >= 0:
            return None
        return (path_syms, log_sum)

    def _dfs_enumerate(self, graph: Graph, source: str = "WETH", max_hops: int = 4) -> List[Tuple[List[str], List[int], float]]:
        """All simple cycles through ``source`` with 2..max_hops hops and Σw < 0."""
        results: List[Tuple[List[str], List[int], float]] = []

        def _dfs(cur: str, path: List[str], fees: List[int], log_sum: float, visited: set) -> None:
            hops = len(path) - 1
            if hops >= max_hops:
                return
            for nxt, edge in graph.get(cur, {}).items():
                new_sum = log_sum + self._edge_weight(edge)
                if nxt == source:
                    if hops + 1 >= 2 and new_sum < -1e-12:
                        results.append((path + [source], fees + [edge[1]], new_sum))
                    continue
                if nxt in visited or hops + 1 >= max_hops:
                    continue
                visited.add(nxt)
                _dfs(nxt, path + [nxt], fees + [edge[1]], new_sum, visited)
                visited.discard(nxt)

        if source in graph:
            _dfs(source, [source], [], 0.0, {source})
        return results

    @staticmethod
    def _rotate_to(path: List[str], source: str) -> Optional[List[str]]:
        body = path[:-1]
        if source not in body:
            return None
        k = body.index(source)
        body = body[k:] + body[:k]
        return body + [source]

    # ── execution simulation ──────────────────────────────────────────────────

    def simulate_path(self, path: List[str], graph: Graph, amount_in: float) -> Optional[List[float]]:
        """Return the raw amount after each hop (len = hops), or None if not executable."""
        outs: List[float] = []
        amt = float(amount_in)
        for a, b in zip(path, path[1:]):
            edge = graph.get(a, {}).get(b)
            if edge is None:
                return None
            out = clmm_swap_out(edge[3], a, amt)
            if out is None:
                return None
            outs.append(out)
            amt = out
        return outs

    def usd_price(self, graph: Graph, token: str = "WETH") -> Optional[float]:
        """Live token/USD mid price from the graph's token→USD-stable pool (fee removed)."""
        usd = self._cfg["USD_TOKEN"]
        edge = graph.get(token, {}).get(usd)
        if edge is None:
            return None
        state: PoolState = edge[3]
        p = (state.sqrt_price_x96 / Q96) ** 2
        raw = p if token == state.token0 else 1.0 / p       # raw usd units per raw token unit
        return raw * 10 ** (self._decimals[token] - self._decimals[usd])

    def _gas_price_wei(self) -> Optional[int]:
        try:
            return int(self._w3.eth.gas_price)
        except Exception as exc:
            logger.warning("BellmanFordScanner: gas price unavailable (%s)", exc)
            return None

    def monte_carlo_validate(self, rates: List[float], loan_usd: float, min_profit: float,
                             slippage_bps: int = 30, n: int = 500, cost_usd: float = 0.0) -> float:
        """
        P(net profit > min_profit) when each hop's realised rate deviates from
        the simulated one by a multiplicative lognormal shock ε_i ~ N(0, σ²),
        σ = slippage_bps / 1e4 / √3 (uniform-equivalent dispersion).
        ``rates`` are the realised per-hop rates (fees/slippage included);
        ``cost_usd`` is premium + gas.
        """
        if not rates or loan_usd <= 0:
            return 0.0
        profits = self._sim_profits(rates, loan_usd, cost_usd, n, slippage_bps)
        return float(np.mean(profits > min_profit))

    def _sim_profits(self, rates: List[float], loan_usd: float, cost_usd: float, n: int, bps: int) -> np.ndarray:
        if not rates:
            return np.zeros(n)
        sigma = bps / 10000.0 / math.sqrt(3)
        eps = self._rng.normal(0.0, sigma, (n, len(rates)))
        gross = np.prod(np.asarray(rates, dtype=float) * np.exp(eps), axis=1)
        return gross * loan_usd - loan_usd - cost_usd

    def kelly_position_size(self, mc_prob: float, profits: np.ndarray) -> float:
        """Quarter-Kelly f* = p − (1−p)/b with b = E[win]/E[|loss|] from the MC sample."""
        wins = profits[profits > 0]
        losses = profits[profits <= 0]
        if len(wins) == 0:
            return 0.0
        p = float(np.clip(mc_prob, 0.0, 1.0))
        if len(losses) == 0 or float(np.mean(np.abs(losses))) <= 0:
            return 0.25        # no losing outcomes in sample: full (capped) quarter-Kelly
        b = float(np.mean(wins)) / float(np.mean(np.abs(losses)))
        f_star = p - (1.0 - p) / max(b, 1e-9)
        return float(min(max(f_star, 0.0), 1.0) * 0.25)

    def _path_fees(self, path: List[str], graph: Graph) -> List[int]:
        return [graph[path[i]][path[i + 1]][1] for i in range(len(path) - 1)]

    # ── main entry ────────────────────────────────────────────────────────────

    async def scan(self) -> List[ArbRoute]:
        self._cycle_count += 1

        async def _emit(name: str, data: dict) -> None:
            if self._bus is not None:
                try:
                    await self._bus.emit(name, {**data, "component": "bellman_ford"})
                except Exception as exc:
                    logger.debug("event emit %s failed: %s", name, exc)

        await _emit("bf_scan_start", {"cycle": self._cycle_count})
        try:
            t0 = time.monotonic()
            graph = await self._build_graph()
            if not graph:
                logger.warning("BellmanFordScanner: no live pool data (RPC unavailable) — no routes")
                await _emit("bf_scan_complete", {"profitable": 0, "duration_ms": 0.0,
                                                  "cache_hit_rate": self._cache.hit_rate(),
                                                  "data_available": False})
                self._last_routes = []
                return []
            results = self.evaluate_graph(graph, self._gas_price_wei())
            for r in results:
                await _emit("bf_new_route", {"path": "->".join(r.path), "profit_usd": r.net_profit_usd})
            self._last_routes = results
            await _emit("bf_scan_complete", {
                "profitable": len(results),
                "duration_ms": (time.monotonic() - t0) * 1000,
                "cache_hit_rate": self._cache.hit_rate(),
                "data_available": True,
            })
            return results
        except Exception as exc:
            logger.error("BellmanFordScanner.scan(): %s", exc, exc_info=True)
            await _emit("bf_scan_error", {"error": str(exc)})
            return []

    def evaluate_graph(self, graph: Graph, gas_price_wei: Optional[int]) -> List[ArbRoute]:
        """Find, simulate and rank arbitrage cycles through SOURCE on a live graph."""
        source = self._cfg["SOURCE"]
        if gas_price_wei is None:
            logger.warning("BellmanFordScanner: cannot price gas — skipping evaluation")
            return []
        eth_usd = self.usd_price(graph, source)
        if eth_usd is None or eth_usd <= 0:
            logger.warning("BellmanFordScanner: no live %s/%s pool — cannot value profit",
                           source, self._cfg["USD_TOKEN"])
            return []

        candidates: Dict[tuple, Tuple[List[str], float]] = {}
        for path, log_sum in self.spfa_detect_cycles(graph, source):
            rot = self._rotate_to(path, source)
            if rot is not None:
                candidates.setdefault(tuple(rot), (rot, log_sum))
        for path, _fees, log_sum in self._dfs_enumerate(graph, source, self._cfg["MAX_HOPS"]):
            candidates.setdefault(tuple(path), (path, log_sum))

        dec = self._decimals[source]
        loan_raw = int(self._cfg["REF_LOAN_ETH"] * 10 ** dec)
        premium_raw = loan_raw * AAVE_FEE_BPS // 10_000
        min_prof = self._cfg["MIN_NET_PROFIT_USD"]
        results: List[ArbRoute] = []
        for path, log_sum in candidates.values():
            hops = len(path) - 1
            if hops > self._cfg["MAX_HOPS"]:
                continue
            outs = self.simulate_path(path, graph, loan_raw)
            if outs is None:
                continue
            gas_raw = gas_price_wei * (BASE_GAS + GAS_PER_STEP * hops)  # wei == WETH raw
            net_raw = outs[-1] - loan_raw - premium_raw - gas_raw
            to_usd = eth_usd / 10 ** dec
            net_usd = net_raw * to_usd
            if net_usd < min_prof:
                continue
            ins = [float(loan_raw)] + outs[:-1]
            rates = [o / i for o, i in zip(outs, ins)]
            loan_usd = loan_raw * to_usd
            cost_usd = (premium_raw + gas_raw) * to_usd
            mc_p = self.monte_carlo_validate(rates, loan_usd, min_prof,
                                             self._cfg["SLIPPAGE_BPS"], self._cfg["MC_SAMPLES"], cost_usd)
            if mc_p < self._cfg["MC_VIABILITY_PROB"]:
                continue
            profits = self._sim_profits(rates, loan_usd, cost_usd, self._cfg["MC_SAMPLES"], self._cfg["SLIPPAGE_BPS"])
            results.append(ArbRoute(
                path=path,
                addresses=[self._tokens[s] for s in path],
                fees=self._path_fees(path, graph),
                log_weight_sum=log_sum,
                gross_profit_pct=(outs[-1] / loan_raw - 1.0) * 100.0,
                net_profit_usd=net_usd,
                mc_viable_prob=mc_p,
                kelly_fraction=self.kelly_position_size(mc_p, profits),
                flash_asset=self._tokens[source],
                flash_amount_wei=loan_raw,
                net_profit_wei=int(net_raw),
            ))
        results.sort(key=lambda r: r.net_profit_usd, reverse=True)
        return results

    @property
    def last_routes(self) -> List[ArbRoute]:
        return list(self._last_routes)
