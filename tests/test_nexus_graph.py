"""Offline tests for nexus_arb Bellman-Ford arbitrage code (no RPC, no network)."""
from __future__ import annotations

import asyncio
import math

import pytest

np = pytest.importorskip("numpy")

from nexus_arb.algorithms.bellman_ford import BellmanFordArb
from nexus_arb import bellman_ford as bf
from nexus_arb.bellman_ford import (
    BellmanFordScanner, PoolState, Q96, clmm_swap_out, marginal_rate,
)


# ── algorithms.bellman_ford.BellmanFordArb ────────────────────────────────────

def test_bf_detects_profitable_triangle_and_rotates_to_source():
    arb = BellmanFordArb()
    arb.add_edge("WETH", "USDC", 2000.0, "uni")
    arb.add_edge("USDC", "DAI", 1.0, "curve")
    arb.add_edge("DAI", "WETH", 1 / 1990.0, "sushi")       # 0.5 % edge
    res = arb.find_arbitrage("WETH")
    assert res.has_cycle
    assert res.cycle[0] == res.cycle[-1] == "WETH"
    assert res.profit_ratio == pytest.approx(2000.0 / 1990.0)
    # edges are consecutive along the path
    for (a, b, _), (x, y) in zip(res.cycle_edges, zip(res.cycle, res.cycle[1:])):
        assert (a, b) == (x, y)


def test_bf_no_cycle_when_rates_are_consistent():
    arb = BellmanFordArb()
    arb.add_edge("A", "B", 2.0)
    arb.add_edge("B", "A", 0.499)
    arb.add_edge("B", "C", 3.0)
    arb.add_edge("C", "B", 1 / 3.01)
    res = arb.find_arbitrage("A")
    assert not res.has_cycle and res.cycle == []


def test_bf_finds_cycle_in_component_not_containing_source():
    arb = BellmanFordArb()
    arb.add_edge("A", "B", 1.0)
    arb.add_edge("X", "Y", 2.0)
    arb.add_edge("Y", "X", 0.6)                             # 1.2x cycle
    res = arb.find_arbitrage("A")
    assert res.has_cycle and set(res.cycle) == {"X", "Y"}
    assert res.profit_ratio == pytest.approx(1.2)


def test_bf_rejects_non_positive_rate():
    with pytest.raises(ValueError):
        BellmanFordArb().add_edge("A", "B", 0.0)


# ── CLMM math ─────────────────────────────────────────────────────────────────

def _state(price_token1_per_token0: float, liquidity: int, fee: int, token0: str) -> PoolState:
    sp = int(math.sqrt(price_token1_per_token0) * Q96)
    return PoolState(sp, liquidity, fee, token0)


def test_clmm_small_trade_matches_marginal_rate_and_large_trade_slips():
    st = _state(2000.0, 10 ** 24, 500, "A")
    for t_in in ("A", "B"):
        m = marginal_rate(st, t_in)
        small = 1e6
        assert clmm_swap_out(st, t_in, small) / small == pytest.approx(m, rel=1e-6)
        big = 1e22 if t_in == "A" else 1e25
        assert clmm_swap_out(st, t_in, big) / big < m


def test_clmm_swap_is_invariant_preserving_token0_in():
    st = _state(4.0, 10 ** 20, 0, "A")
    L = float(st.liquidity)
    sp = st.sqrt_price_x96 / Q96
    dx = 1e18
    out = clmm_swap_out(st, "A", dx)
    # virtual reserves x = L/√P, y = L√P  ⇒ (x+dx)(y−out) = L²
    x, y = L / sp, L * sp
    assert (x + dx) * (y - out) == pytest.approx(L * L, rel=1e-9)


# ── BellmanFordScanner on a synthetic (but fully-specified) live graph ───────

def _graph_with_cycle(scanner: BellmanFordScanner, edge: float):
    """WETH/USDC/DAI triangle with a mispriced DAI/WETH pool."""
    toks = scanner._tokens
    order = lambda a, b: a if int(toks[a], 16) < int(toks[b], 16) else b
    L = 10 ** 30
    def pool(a, b, rate_a_to_b, fee):
        t0 = order(a, b)
        # P = token1 per token0 (raw)
        p = rate_a_to_b if t0 == a else 1.0 / rate_a_to_b
        return a, b, _state(p, L, fee, t0)

    weth_usdc = 2000.0 * 10 ** 6 / 10 ** 18          # raw USDC per raw WETH
    usdc_dai = 1.0 * 10 ** 18 / 10 ** 6
    dai_weth = (1.0 + edge) / 2000.0                   # raw WETH per raw DAI (both 18)
    graph = {}
    for a, b, st in (pool("WETH", "USDC", weth_usdc, 500),
                     pool("USDC", "DAI", usdc_dai, 100),
                     pool("DAI", "WETH", dai_weth, 500)):
        scanner._add_pool_edges(graph, a, b, st)
    return graph


def test_scanner_spfa_and_evaluate_graph_find_real_profit():
    sc = BellmanFordScanner(w3=None, config={"MIN_NET_PROFIT_USD": 1.0, "MC_SAMPLES": 200,
                                             "MC_VIABILITY_PROB": 0.5})
    graph = _graph_with_cycle(sc, edge=0.02)                # 2 % mispricing
    cycles = sc.spfa_detect_cycles(graph, "WETH")
    assert cycles and all(ls < 0 for _, ls in cycles)
    usd = sc.usd_price(graph, "WETH")
    assert usd == pytest.approx(2000.0, rel=1e-6)
    routes = sc.evaluate_graph(graph, gas_price_wei=10 * 10 ** 9)
    assert routes
    r = routes[0]
    assert r.path[0] == r.path[-1] == "WETH"
    # gross edge ≈ 2 % minus three pool fees (0.05+0.01+0.05 %)
    assert 1.5 < r.gross_profit_pct < 2.0
    gas_wei = 10 * 10 ** 9 * (bf.BASE_GAS + bf.GAS_PER_STEP * 3)
    expected_net_wei = r.gross_profit_pct / 100 * 1e18 - 1e18 * 5 / 10_000 - gas_wei
    assert r.net_profit_wei == pytest.approx(expected_net_wei, rel=1e-6)
    assert r.fees and len(r.fees) == len(r.path) - 1


def test_scanner_evaluate_refuses_without_gas_price_or_usd_pool():
    sc = BellmanFordScanner(w3=None)
    graph = _graph_with_cycle(sc, edge=0.02)
    assert sc.evaluate_graph(graph, None) == []
    del graph["WETH"]["USDC"]
    assert sc.evaluate_graph(graph, 10 ** 9) == []


def test_scanner_returns_no_routes_without_rpc():
    sc = BellmanFordScanner(w3=None)
    assert asyncio.run(sc.scan()) == []
    assert sc.build_graph_sync() == {}


def test_scanner_requires_decimals_for_custom_registry():
    with pytest.raises(ValueError):
        BellmanFordScanner(config={"TOKENS": {"FOO": "0x" + "1" * 40}, "TOKEN_DECIMALS": {}})


def test_spfa_no_cycle_on_fair_graph():
    sc = BellmanFordScanner(w3=None)
    graph = _graph_with_cycle(sc, edge=0.0)                  # fees make every cycle lose
    assert sc.spfa_detect_cycles(graph, "WETH") == []
    assert sc._dfs_enumerate(graph, "WETH", 4) == []
