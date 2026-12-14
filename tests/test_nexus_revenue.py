"""Offline tests for nexus_arb.revenue (fake chain objects, nothing broadcast)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("web3")

from web3 import Web3

from nexus_arb.bellman_ford import ArbRoute
from nexus_arb.revenue import flash_arb_engine as fae
from nexus_arb.revenue import liquidation_scanner as ls

EXECUTOR = "0x" + "ee" * 20
COLL = "0x" + "c0" * 20
DEBT = "0x" + "d0" * 20


# ── LiquidationScanner ───────────────────────────────────────────────────────

class _Call:
    def __init__(self, value):
        self._v = value

    def call(self):
        if isinstance(self._v, Exception):
            raise self._v
        return self._v


class _DataProvider:
    """getUserReserveData for one borrower: WETH-like collateral, USDC-like debt."""
    def __init__(self, rows):
        self.rows = rows
        self.functions = self

    def getUserReserveData(self, asset, user):
        return _Call(self.rows[Web3.to_checksum_address(asset)])


def _scanner(gas_usd_native_price=3000.0, gas_price_wei=10 ** 9):
    sc = ls.LiquidationScanner.__new__(ls.LiquidationScanner)
    sc.w3 = SimpleNamespace(eth=SimpleNamespace(gas_price=gas_price_wei, chain_id=42161))
    sc.executor_addr = EXECUTOR
    sc.eth_price_usd = gas_usd_native_price
    sc.chain_id = 42161
    sc._oracle = None
    sc._base_unit = None
    sc._reserves_cache = None
    sc._token_meta_cache = {}
    return sc


def _wire_positions(sc, coll_bal, debt_bal, coll_price=3000.0, debt_price=1.0, bonus=0.05, pfee=0.10):
    c, d = Web3.to_checksum_address(COLL), Web3.to_checksum_address(DEBT)
    sc._data_provider = _DataProvider({
        c: (coll_bal, 0, 0, 0, 0, 0, 0, 0, True),
        d: (0, 0, debt_bal, 0, 0, 0, 0, 0, False),
    })
    meta = {c: ("WETH", 18), d: ("USDC", 6)}
    prices = {c: coll_price, d: debt_price}
    sc._token_meta = lambda a: meta[Web3.to_checksum_address(a)]
    sc._asset_price_usd = lambda a: prices[Web3.to_checksum_address(a)]
    sc._liquidation_bonus = lambda a: bonus
    sc._liquidation_protocol_fee = lambda a: pfee
    return [c, d]


def test_close_factor_rule():
    assert ls.LiquidationScanner.close_factor(0.97) == 0.5
    assert ls.LiquidationScanner.close_factor(0.90) == 1.0


def test_profit_model_values_debt_with_oracle_price():
    # 10 WETH of debt at $3000 — the old code valued it at $1/unit.
    net = ls.LiquidationScanner.profit_model(10.0, 3000.0, 0.05, 0.10, gas_usd=2.0)
    D = 30_000.0
    seized = D * 1.05 - D * 0.05 * 0.10
    expected = D * 0.05 * 0.9 - seized * 500 / 1e6 - D * 5 / 10_000 - 2.0
    assert net == pytest.approx(expected)


def test_evaluate_account_picks_by_value_caps_by_collateral():
    sc = _scanner()
    reserves = _wire_positions(sc, coll_bal=2 * 10 ** 18, debt_bal=8_000 * 10 ** 6)
    opp = sc._evaluate_account("0x" + "12" * 20, hf=0.90, reserves=reserves, gas_usd=1.0)
    assert opp is not None
    # HF<0.95 ⇒ close factor 100 % (8000 USDC) but collateral $6000 / 1.05 caps it
    cap = int(6000.0 / 1.05 / 1.0 * 10 ** 6)
    assert opp.debt_to_cover == cap
    assert opp.debt_price_usd == 1.0 and opp.debt_decimals == 6
    assert opp.est_profit_usd == pytest.approx(
        ls.LiquidationScanner.profit_model(cap / 1e6, 1.0, 0.05, 0.10, 1.0))


def test_scan_skips_healthy_and_prices_gas_live():
    sc = _scanner(gas_usd_native_price=2000.0, gas_price_wei=2 * 10 ** 9)
    reserves = _wire_positions(sc, coll_bal=100 * 10 ** 18, debt_bal=100_000 * 10 ** 6)
    sc._reserves_cache = reserves
    hf_by_acct = {"0x" + "01" * 20: 0.98 * 10 ** 18, "0x" + "02" * 20: 1.2 * 10 ** 18}
    sc._account_data = lambda a: (1, 1, 0, 0, 0, int(hf_by_acct[a]))
    opps = asyncio.run(sc.scan(list(hf_by_acct), min_profit_usd=1.0))
    assert [o.borrower for o in opps] == ["0x" + "01" * 20]
    gas_usd = 2 * 10 ** 9 * ls.LIQUIDATION_GAS_ESTIMATE / 1e18 * 2000.0
    assert opps[0].est_profit_usd == pytest.approx(
        ls.LiquidationScanner.profit_model(50_000.0, 1.0, 0.05, 0.10, gas_usd))


def test_scan_aborts_when_gas_cannot_be_priced():
    sc = _scanner()
    sc.eth_price_usd = None
    sc.chain_id = 11155111                       # no wrapped-native oracle mapping
    sc._reserves_cache = []
    assert asyncio.run(sc.scan(["0x" + "01" * 20])) == []


def test_min_profit_floor_uses_debt_price():
    opp = ls.LiquidationOpportunity("b", COLL, "WETH", 18, DEBT, "WETH", 18, 10 ** 18,
                                    0.05, 100.0, 0.9, 1, debt_price_usd=2500.0)
    assert ls.LiquidationScanner.min_profit_floor_wei(opp, 10.0) == int(5.0 / 2500.0 * 1e18)


def test_execute_dry_run_reports_no_profit_and_paused_fails_closed():
    sc = _scanner()
    opp = ls.LiquidationOpportunity("0x" + "12" * 20, COLL, "WETH", 18, DEBT, "USDC", 6,
                                    10 ** 9, 0.05, 50.0, 0.9, 42161, debt_price_usd=1.0)
    res = asyncio.run(sc.execute(opp, tx_manager=None, dry_run=True))
    assert res.status == "dry_run" and res.profit_usd == 0.0 and res.tx_hash == ""

    class _Exec:
        functions = SimpleNamespace(paused=lambda: _Call(RuntimeError("rpc down")))
    sc.w3.eth.contract = lambda address, abi: _Exec()
    tx = SimpleNamespace(build_tx=lambda **kw: pytest.fail("must not build"),
                         send_and_confirm=lambda tx: pytest.fail("must not send"))
    res = asyncio.run(sc.execute(opp, tx_manager=tx, dry_run=False))
    assert res.status == "skipped"


def test_liquidation_event_topic_and_profit_decoding():
    assert Web3.keccak(text="LiquidationExecuted(address,address,address,uint256,uint256,uint256)") \
        .hex().removeprefix("0x") == ls.LIQUIDATION_EXECUTED_TOPIC[2:]
    data = (1).to_bytes(32, "big") + (2).to_bytes(32, "big") + (4242).to_bytes(32, "big")
    log = {"address": EXECUTOR, "topics": [ls.LIQUIDATION_EXECUTED_TOPIC], "data": "0x" + data.hex()}
    rcpt = SimpleNamespace(status=1, logs=[log])
    assert ls.LiquidationScanner.realised_profit_from_receipt(rcpt, EXECUTOR) == 4242
    assert ls.LiquidationScanner.realised_profit_from_receipt(SimpleNamespace(status=0, logs=[log]),
                                                             EXECUTOR) is None


# ── FlashArbEngine ───────────────────────────────────────────────────────────

class _FakeScanner:
    def __init__(self, routes, usd=2000.0, graph=True):
        self.routes = routes
        self.usd = usd
        self.graph = {"WETH": {}} if graph else {}
        self.gas_seen = None

    def build_graph_sync(self):
        return self.graph

    def usd_price(self, graph, token):
        return self.usd

    def evaluate_graph(self, graph, gas_price_wei):
        self.gas_seen = gas_price_wei
        return self.routes


def _route():
    return ArbRoute(path=["WETH", "USDC", "WETH"], addresses=["a", "b", "a"], fees=[500, 3000],
                    log_weight_sum=-0.01, gross_profit_pct=0.6, net_profit_usd=50.0,
                    mc_viable_prob=0.95, kelly_fraction=0.1, flash_asset="a",
                    flash_amount_wei=10 ** 19, net_profit_wei=25 * 10 ** 15)


def _engine(scanner, chain_id=42161, gas_price=10 ** 9):
    w3 = SimpleNamespace(eth=SimpleNamespace(chain_id=chain_id, gas_price=gas_price))
    return fae.FlashArbEngine(w3, None, None, scanner=scanner, vol_threshold=0.0)


def test_engine_rejects_unknown_chain():
    with pytest.raises(ValueError):
        _engine(_FakeScanner([]), chain_id=56)


def test_engine_scan_uses_live_data_and_real_fee_tiers():
    sc = _FakeScanner([_route()])
    eng = _engine(sc, gas_price=7 * 10 ** 9)
    opp = eng.scan(2000.0)
    assert sc.gas_seen == 7 * 10 ** 9
    assert opp.fees == [500, 3000]                   # actual tiers, not a hardcoded 500
    assert opp.net_profit_wei == 25 * 10 ** 15
    assert 0.0 <= opp.kelly_fraction <= 1.0


def test_engine_scan_without_pool_data_returns_none():
    assert _engine(_FakeScanner([_route()], graph=False)).scan(2000.0) is None
    assert _engine(_FakeScanner([_route()], usd=None)).scan(2000.0) is None


def test_engine_kelly_formula():
    # p = 0.75, win 3, loss 1 ⇒ f* = 0.75 − 0.25/3 = 2/3 ; quarter-Kelly
    assert fae.FlashArbEngine._kelly(0.75, 3.0, 1.0) == pytest.approx(0.25 * (0.75 - 0.25 / 3))
    assert fae.FlashArbEngine._kelly(0.1, 1.0, 1.0) == 0.0


def test_engine_execute_books_realised_profit_only():
    eng = _engine(_FakeScanner([_route()]))
    opp = eng.scan(2000.0)
    seen = {}

    class _Exec:
        def execute_route(self, **kw):
            seen.update(kw)
            return SimpleNamespace(tx_hash="0x" + "ab" * 32, status=1)

        def realised_profit_from_receipt(self, receipt):
            return 10 ** 16                          # 0.01 WETH realised

    eng.flash_executor = _Exec()
    eng._execute(opp, eth_price=2000.0)
    assert seen["min_profit_wei"] == opp.net_profit_wei // 2
    assert eng.stats()["total_profit_usd"] == pytest.approx(20.0)

    class _Reverted(_Exec):
        def realised_profit_from_receipt(self, receipt):
            return None
    eng.flash_executor = _Reverted()
    eng._execute(opp, eth_price=2000.0)
    assert eng.stats()["trade_count"] == 1          # unchanged
