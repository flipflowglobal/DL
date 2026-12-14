"""Offline tests for nexus_arb.flash_loan_executor (no RPC, nothing broadcast)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

web3 = pytest.importorskip("web3")
eth_abi = pytest.importorskip("eth_abi")

from web3 import Web3
from eth_abi import decode as abi_decode

from nexus_arb import flash_loan_executor as fle
from nexus_arb.algorithms.bellman_ford import ArbitrageResult

RECEIVER = "0x" + "ab" * 20
WETH_ARB = fle._CHAIN_TOKENS[42161]["WETH"]
USDC_ARB = fle._CHAIN_TOKENS[42161]["USDC"]
DAI_ARB = fle._CHAIN_TOKENS[42161]["DAI"]


class _FakeEth:
    def __init__(self, chain_id: int):
        self.chain_id = chain_id
        self._offline = Web3()

    def contract(self, address, abi):
        return self._offline.eth.contract(address=address, abi=abi)


class _FakeTxManager:
    def __init__(self):
        self.built = []
        self.sent = []

    def build_tx(self, to, value_wei=0, data=b"", gas_limit=None, nonce=None):
        tx = {"to": to, "value": value_wei, "data": data, "gas": gas_limit}
        self.built.append(tx)
        return tx

    def send_and_confirm(self, tx, timeout=None):
        self.sent.append(tx)
        return SimpleNamespace(status=1, tx_hash="0x" + "11" * 32, logs=[])


def _executor(chain_id=42161, paused=False, tx=None):
    w3 = SimpleNamespace(eth=_FakeEth(chain_id))
    ex = fle.FlashLoanExecutor(w3, RECEIVER, tx)
    ex._is_paused = lambda: paused
    ex._token_decimals = lambda addr: 18
    return ex


def test_swap_steps_encode_exactly_as_contract_decodes():
    ex = _executor()
    steps = ex.build_steps([WETH_ARB, USDC_ARB, WETH_ARB], [500, 3000],
                           expected_hop_outs=[2_000_000_000, 10 ** 18])
    raw = fle.encode_swap_steps(steps)
    (decoded,) = abi_decode([f"{fle._SWAP_STEP_TUPLE_TYPE}[]"], raw)
    assert len(decoded) == 2
    d0 = decoded[0]
    assert d0[0] == fle.DEX_UNI_V3
    assert Web3.to_checksum_address(d0[1]) == fle.UNISWAP_V3_ROUTER
    assert Web3.to_checksum_address(d0[2]) == WETH_ARB
    assert Web3.to_checksum_address(d0[3]) == USDC_ARB
    assert d0[4] == int(2_000_000_000 * (1 - ex.slippage))     # min out in OUTPUT units
    assert d0[5] == 500
    assert d0[9] > 0                                           # real deadline


def test_build_steps_validation():
    ex = _executor()
    with pytest.raises(ValueError):
        ex.build_steps([WETH_ARB, USDC_ARB], [500, 500])         # fee count mismatch
    with pytest.raises(ValueError):
        ex.build_steps([WETH_ARB, USDC_ARB], [500])             # not a closed cycle


def test_execute_route_dry_run_does_not_broadcast():
    tx = _FakeTxManager()
    ex = _executor(tx=tx)
    out = ex.execute_route([WETH_ARB, USDC_ARB, WETH_ARB], [500, 500], 10 ** 18, dry_run=True)
    assert out is None and tx.built == [] and tx.sent == []


def test_execute_route_paused_fails_closed():
    tx = _FakeTxManager()
    ex = _executor(paused=True, tx=tx)
    assert ex.execute_route([WETH_ARB, USDC_ARB, WETH_ARB], [500, 500], 10 ** 18, dry_run=False) is None
    assert tx.sent == []


def test_is_paused_unreadable_is_treated_as_paused():
    w3 = SimpleNamespace(eth=_FakeEth(42161))
    ex = fle.FlashLoanExecutor(w3, RECEIVER, None)              # offline: paused() call raises
    assert ex._is_paused() is True


def test_execute_route_live_encodes_initiate_calldata():
    tx = _FakeTxManager()
    ex = _executor(tx=tx)
    ex.execute_route([WETH_ARB, USDC_ARB, WETH_ARB], [500, 500], 5 * 10 ** 18,
                     min_profit_wei=123, dry_run=False)
    assert len(tx.sent) == 1
    data = tx.sent[0]["data"]
    selector = Web3.keccak(text="initiate(address,uint256,bytes,uint256)")[:4]
    assert data[:4] == selector
    asset, amount, steps, min_profit = abi_decode(["address", "uint256", "bytes", "uint256"], data[4:])
    assert Web3.to_checksum_address(asset) == WETH_ARB
    assert amount == 5 * 10 ** 18 and min_profit == 123
    assert tx.sent[0]["gas"] == ex.BASE_GAS + 2 * ex.GAS_PER_STEP


def test_execute_route_rejects_bad_amounts():
    ex = _executor()
    with pytest.raises(ValueError):
        ex.execute_route([WETH_ARB, USDC_ARB, WETH_ARB], [500, 500], 0)
    with pytest.raises(ValueError):
        ex.execute_route([WETH_ARB, USDC_ARB, WETH_ARB], [500, 500], 1, min_profit_wei=-1)


def test_execute_from_result_rotates_to_borrow_asset(monkeypatch):
    ex = _executor()
    seen = {}

    def fake_route(**kw):
        seen.update(kw)
        return None

    monkeypatch.setattr(ex, "execute_route", fake_route)
    res = ArbitrageResult(True, ["USDC", "DAI", "WETH", "USDC"], 1.01, [])
    ex.execute_from_result(res, borrow_amount_eth=2.5, dry_run=True)
    assert seen["addresses"] == [WETH_ARB, USDC_ARB, DAI_ARB, WETH_ARB]
    assert seen["borrow_amount_wei"] == int(2.5 * 10 ** 18)
    assert seen["fees"] == [ex.DEFAULT_FEE_TIER] * 3


def test_execute_from_result_skips_cycle_without_borrow_asset(monkeypatch):
    ex = _executor()
    monkeypatch.setattr(ex, "execute_route", lambda **kw: pytest.fail("must not execute"))
    res = ArbitrageResult(True, ["USDC", "DAI", "USDC"], 1.01, [])
    assert ex.execute_from_result(res, borrow_amount_eth=1.0) is None


def test_symbols_resolve_only_on_their_chain():
    assert fle._resolve_token_address("WETH", 42161) == WETH_ARB
    with pytest.raises(ValueError):
        fle._resolve_token_address("ARB", 1)                  # not a mainnet symbol here
    with pytest.raises(ValueError):
        fle._resolve_token_address("WETH", 999)


def test_flash_executed_topic_and_realised_profit_decoding():
    assert Web3.keccak(text="FlashExecuted(address,uint256,uint256,uint256)").hex().removeprefix("0x") \
        == fle.FLASH_EXECUTED_TOPIC[2:]
    ex = _executor()
    data = (10 ** 18).to_bytes(32, "big") + (777).to_bytes(32, "big") + (3).to_bytes(32, "big")
    log = {"address": RECEIVER, "topics": [bytes.fromhex(fle.FLASH_EXECUTED_TOPIC[2:])], "data": data}
    ok = SimpleNamespace(status=1, logs=[log])
    assert ex.realised_profit_from_receipt(ok) == 777
    assert ex.realised_profit_from_receipt(SimpleNamespace(status=0, logs=[log])) is None
    other = dict(log, address="0x" + "cd" * 20)
    assert ex.realised_profit_from_receipt(SimpleNamespace(status=1, logs=[other])) is None
