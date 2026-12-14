"""
nexus_arb.algorithms.bellman_ford
==================================

Negative-cycle detection for multi-hop DEX arbitrage.

Theory
------
Represent the token exchange graph as a directed weighted graph where:
  - Nodes  = token addresses / symbols
  - Edges  = (token_a, token_b, dex_name) with weight = -log(exchange_rate)

A negative-weight cycle in this graph corresponds to a profitable
arbitrage route: trading around the cycle returns more tokens than started.

Bellman-Ford finds shortest paths from a source node, relaxing all edges
V-1 times.  Any edge that can still be relaxed in the V-th pass lies on a
negative cycle.

Complexity
----------
  Time  : O(V · E)   where V = #tokens, E = #(token_pair, DEX) combinations
  Space : O(V)       distance + predecessor arrays only

Formal Specification
---------------------
  Preconditions:
    - edges: list[tuple[str, str, float]]  (from_token, to_token, rate>0)
    - source token must appear in the graph

  Postconditions:
    - Returns ArbitrageResult with has_cycle, cycle, profit_ratio
    - profit_ratio > 1.0  ⟺  has_cycle is True
    - cycle is a closed path (first == last) when has_cycle is True

  Invariants:
    - Weights stored as -log(rate); negative sum ⟺ positive product > 1
    - Cycle traversal is deterministic given consistent edge ordering
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass
class ArbitrageResult:
    """Result of a Bellman-Ford negative-cycle search."""
    has_cycle:    bool
    cycle:        List[str]        # token path; first == last when has_cycle
    profit_ratio: float            # product of exchange rates along cycle (>1 = profit)
    cycle_edges:  List[Tuple[str, str, float]]  # (from, to, rate) tuples


class BellmanFordArb:
    """
    Multi-hop DEX arbitrage finder via Bellman-Ford negative-cycle detection.

    Usage
    -----
    >>> arb = BellmanFordArb()
    >>> arb.add_edge("WETH", "USDC", 2000.0, "uniswap_v3")
    >>> arb.add_edge("USDC", "WETH", 0.0005005, "sushiswap")   # slightly better
    >>> result = arb.find_arbitrage("WETH")
    >>> result.has_cycle
    True
    >>> result.profit_ratio > 1.0
    True
    """

    def __init__(self) -> None:
        # edges: list of (from_node, to_node, log_weight, rate, dex)
        self._edges: List[Tuple[str, str, float, float, str]] = []
        self._nodes: set = set()

    # ── graph construction ────────────────────────────────────────────────────

    def add_edge(
        self,
        from_token: str,
        to_token: str,
        rate: float,
        dex: str = "unknown",
    ) -> None:
        """
        Add a directed exchange edge.

        Parameters
        ----------
        from_token : token being sold
        to_token   : token being received
        rate       : units of to_token per one from_token  (must be > 0)
        dex        : exchange name (for result annotation)
        """
        if rate <= 0:
            raise ValueError(f"Exchange rate must be positive, got {rate}")
        log_w = -math.log(rate)    # negative because Bellman-Ford finds min-cost paths
        self._edges.append((from_token, to_token, log_w, rate, dex))
        self._nodes.add(from_token)
        self._nodes.add(to_token)

    def add_price_matrix(self, prices: Dict[str, Dict[str, float]], dex: str = "matrix") -> None:
        """
        Convenience method: add all pairs from a {from: {to: rate}} matrix.

        Example
        -------
        prices = {
            "WETH": {"USDC": 2000.0, "DAI": 1999.5},
            "USDC": {"WETH": 0.0005, "DAI": 0.999},
            "DAI":  {"USDC": 1.001,  "WETH": 0.0005002},
        }
        """
        for from_t, tos in prices.items():
            for to_t, rate in tos.items():
                if from_t != to_t and rate > 0:
                    self.add_edge(from_t, to_t, rate, dex)

    def clear(self) -> None:
        """Remove all edges and nodes."""
        self._edges.clear()
        self._nodes.clear()

    # ── core algorithm ────────────────────────────────────────────────────────

    def find_arbitrage(self, source: Optional[str] = None) -> ArbitrageResult:
        """
        Run Bellman-Ford from `source` and detect negative-weight cycles.

        If source is None, uses an arbitrary node from the graph.

        Returns
        -------
        ArbitrageResult with has_cycle, cycle path, profit_ratio.
        """
        if not self._nodes:
            return ArbitrageResult(False, [], 1.0, [])

        nodes = sorted(self._nodes)
        V = len(nodes)

        # Implicit virtual super-source: every node starts at distance 0, which
        # is equivalent to a zero-weight edge from a virtual node to every
        # token.  This makes every negative cycle detectable regardless of
        # which component `source` lives in.
        dist: Dict[str, float] = {n: 0.0 for n in nodes}
        pred: Dict[str, Optional[str]] = {n: None for n in nodes}
        pred_edge: Dict[str, Optional[Tuple[str, str, float, str]]] = {n: None for n in nodes}

        # Standard Bellman-Ford: V passes over all edges (V-1 would suffice for
        # shortest paths over the V real nodes + virtual source; the V-th pass
        # is the detection pass).  Remember the last vertex relaxed in the
        # final pass — it is guaranteed to be reachable from a negative cycle.
        last_relaxed: Optional[str] = None
        for _ in range(V):
            last_relaxed = None
            for (u, v, w, rate, dex) in self._edges:
                if dist[u] + w < dist[v] - 1e-12:
                    dist[v] = dist[u] + w
                    pred[v] = u
                    pred_edge[v] = (u, v, rate, dex)
                    last_relaxed = v
            if last_relaxed is None:
                return ArbitrageResult(False, [], 1.0, [])   # converged: no cycle

        # Walk V predecessor steps to guarantee we are inside the cycle.
        node = last_relaxed
        for _ in range(V):
            p = pred[node]
            if p is None:          # cannot happen in exact arithmetic
                return ArbitrageResult(False, [], 1.0, [])
            node = p
        cycle_start = node

        # Extract the cycle by following predecessors until we return.
        rev_nodes: List[str] = [cycle_start]
        rev_edges: List[Tuple[str, str, float]] = []
        node = cycle_start
        for _ in range(V + 1):
            e = pred_edge[node]
            if e is None:
                return ArbitrageResult(False, [], 1.0, [])
            rev_edges.append((e[0], e[1], e[2]))
            node = e[0]
            rev_nodes.append(node)
            if node == cycle_start:
                break
        else:
            return ArbitrageResult(False, [], 1.0, [])

        cycle_path = list(reversed(rev_nodes))        # trading direction
        cycle_edge_list = list(reversed(rev_edges))

        # Rotate so the cycle starts at `source` when it passes through it.
        if source is not None and source in cycle_path[:-1]:
            k = cycle_path.index(source)
            body = cycle_path[:-1]
            body = body[k:] + body[:k]
            cycle_path = body + [body[0]]
            cycle_edge_list = cycle_edge_list[k:] + cycle_edge_list[:k]

        profit_ratio = 1.0
        for (_, _, r) in cycle_edge_list:
            profit_ratio *= r

        return ArbitrageResult(
            has_cycle=profit_ratio > 1.0,
            cycle=cycle_path,
            profit_ratio=profit_ratio,
            cycle_edges=cycle_edge_list,
        )

    # ── multi-source search ───────────────────────────────────────────────────

    def find_best_arbitrage(self) -> ArbitrageResult:
        """
        Run find_arbitrage from every node and return the highest-profit cycle.
        Useful when the graph has multiple disconnected components.

        Complexity: O(V² · E)  — use only on small graphs (<20 tokens).
        """
        best = ArbitrageResult(False, [], 1.0, [])
        for node in list(self._nodes):
            result = self.find_arbitrage(source=node)
            if result.has_cycle and result.profit_ratio > best.profit_ratio:
                best = result
        return best


# ── Legacy compatibility classes ──────────────────────────────────────────────

@dataclass
class PoolPrice:
    """Legacy PoolPrice descriptor used by FlashLoanExecutor.execute() and tests."""
    token_in:       str
    token_out:      str
    price:          float
    price_after_fee: float
    fee_bps:        int
    liquidity:      float
    dex:            str


@dataclass
class ArbitrageOpportunity:
    """Legacy ArbitrageOpportunity used by FlashLoanExecutor.execute() and tests."""
    cycle:               List[str]
    pools:               List[PoolPrice]
    gross_rate:          float
    net_rate:            float
    expected_profit_pct: float
    max_input_eth:       float
    score:               float
