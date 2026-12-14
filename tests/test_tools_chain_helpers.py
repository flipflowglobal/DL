"""Offline tests for scripts/chain_helpers.py (fake w3 objects, no network)."""

from __future__ import annotations

import pytest

from scripts import chain_helpers as ch


# ── fakes ─────────────────────────────────────────────────────────────────────

class _Eth:
    def __init__(self, *, base_fee=10, priority=2, gas_price=15, code=b"\x60\x80",
                 call_exc=None, gas=100_000, status=1, ts=1_000_000):
        self._base_fee = base_fee
        self._priority = priority
        self.gas_price = gas_price
        self._code = code
        self._call_exc = call_exc
        self._gas = gas
        self._status = status
        self._ts = ts
        self.sent = []

    def get_block(self, which):
        blk = {"timestamp": self._ts}
        if self._base_fee is not None:
            blk["baseFeePerGas"] = self._base_fee
        return blk

    @property
    def max_priority_fee(self):
        if self._priority is None:
            raise ValueError("method not found")
        return self._priority

    def get_code(self, addr):
        return self._code

    def call(self, tx, block):
        if self._call_exc:
            raise self._call_exc
        return b""

    def estimate_gas(self, tx):
        if self._call_exc:
            raise self._call_exc
        return self._gas

    def send_raw_transaction(self, raw):
        self.sent.append(raw)
        return bytes.fromhex("ab" * 32)

    def wait_for_transaction_receipt(self, h, timeout):
        return {"status": self._status, "blockNumber": 42}


class _W3:
    def __init__(self, **kw):
        self.eth = _Eth(**kw)


class _Signed:
    raw_transaction = b"signed"


class _Account:
    def __init__(self):
        self.signed = []

    def sign_transaction(self, tx):
        self.signed.append(tx)
        return _Signed()


# ── display / key helpers ─────────────────────────────────────────────────────

def test_mask_rpc_url_hides_api_key():
    url = "https://eth-mainnet.g.alchemy.com/v2/abcdef1234567890XYZ"
    masked = ch.mask_rpc_url(url)
    assert "abcdef1234567890XYZ" not in masked
    assert masked.startswith("https://eth-mainnet.g.alchemy.com/v2/abcd")
    assert ch.mask_rpc_url(None) == "NOT SET"
    assert "secret" not in ch.mask_rpc_url("https://user:secret@node.example/rpc?token=t")


def test_normalize_private_key_validation():
    k = "0x" + "11" * 32
    assert ch.normalize_private_key(k) == "11" * 32
    with pytest.raises(ValueError):
        ch.normalize_private_key("0x1234")
    with pytest.raises(ValueError):
        ch.normalize_private_key("00" * 32)
    with pytest.raises(ValueError):  # >= secp256k1 order
        ch.normalize_private_key("ff" * 32)


def test_hex_key_is_hexbytes_version_independent():
    raw = bytes(range(32))
    assert ch.hex_key(raw) == raw.hex()
    assert len(ch.hex_key(raw)) == 64


def test_refuse_placeholder_key_blocks_hardhat_default():
    with pytest.raises(ch.PreflightFailed):
        ch.refuse_placeholder_key(
            "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80")
    ch.refuse_placeholder_key("0x" + "12" * 32)  # not a known key → no raise


# ── fees / gas ────────────────────────────────────────────────────────────────

def test_eip1559_fee_params_math():
    assert ch.eip1559_fee_params(100, 3) == {"maxFeePerGas": 203, "maxPriorityFeePerGas": 3}
    assert ch.eip1559_fee_params(None, 0, legacy_gas_price_wei=7) == {"gasPrice": 7}
    with pytest.raises(ch.ChainDataUnavailable):
        ch.eip1559_fee_params(None, 0)
    with pytest.raises(ValueError):
        ch.eip1559_fee_params(1, -1)


def test_fetch_fee_params_uses_live_values_and_tip_fallback():
    assert ch.fetch_fee_params(_W3(base_fee=10, priority=2)) == {
        "maxFeePerGas": 22, "maxPriorityFeePerGas": 2}
    # node without eth_maxPriorityFeePerGas: tip = gasPrice - baseFee
    assert ch.fetch_fee_params(_W3(base_fee=10, priority=None, gas_price=13)) == {
        "maxFeePerGas": 23, "maxPriorityFeePerGas": 3}
    # pre-London chain
    assert ch.fetch_fee_params(_W3(base_fee=None, gas_price=9)) == {"gasPrice": 9}


def test_with_gas_margin_rounds_up():
    assert ch.with_gas_margin(100) == 120
    assert ch.with_gas_margin(101) == 122  # 121.2 → 122
    with pytest.raises(ValueError):
        ch.with_gas_margin(0)


def test_require_contract_rejects_eoa():
    ch.require_contract(_W3(code=b"\x60"), "0x" + "1" * 40, "pool")
    with pytest.raises(ch.PreflightFailed):
        ch.require_contract(_W3(code=b""), "0x" + "1" * 40, "pool")


# ── simulate + send ───────────────────────────────────────────────────────────

def test_simulate_and_send_dry_run_never_signs():
    w3, acct = _W3(gas=50_000), _Account()
    res = ch.simulate_and_send(w3, acct, {"from": "a", "to": "b", "data": "0x", "gas": 1},
                               dry_run=True)
    assert res["gas"] == 60_000 and res["tx_hash"] is None
    assert acct.signed == [] and w3.eth.sent == []


def test_simulate_and_send_revert_raises_before_signing():
    w3, acct = _W3(call_exc=RuntimeError("execution reverted")), _Account()
    with pytest.raises(ch.PreflightFailed):
        ch.simulate_and_send(w3, acct, {"from": "a", "to": "b", "data": "0x"}, dry_run=False)
    assert acct.signed == []


def test_simulate_and_send_live_reports_receipt_status():
    w3, acct = _W3(gas=21_000, status=0), _Account()
    res = ch.simulate_and_send(w3, acct, {"from": "a", "to": "b", "data": "0x"}, dry_run=False)
    assert acct.signed[0]["gas"] == 25_200
    assert res["status"] == 0 and res["block_number"] == 42
    assert res["tx_hash"] == "0x" + "ab" * 32


# ── Chainlink / price ─────────────────────────────────────────────────────────

def test_decode_chainlink_answer_validates_round():
    assert ch.decode_chainlink_answer((1, 250_000_000_000, 0, 1000, 1), 8, 1500) == 2500.0
    with pytest.raises(ch.ChainDataUnavailable):
        ch.decode_chainlink_answer((1, 0, 0, 1000, 1), 8, 1500)
    with pytest.raises(ch.ChainDataUnavailable):
        ch.decode_chainlink_answer((1, 1, 0, 0, 1), 8, 1500)
    with pytest.raises(ch.ChainDataUnavailable):  # stale
        ch.decode_chainlink_answer((1, 1, 0, 1000, 1), 8, 1000 + 3601)


def test_live_eth_usd_falls_back_to_coingecko_then_raises(monkeypatch):
    import requests

    class _Resp:
        def __init__(self, price):
            self._p = price

        def raise_for_status(self):
            pass

        def json(self):
            return {"ethereum": {"usd": self._p}}

    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(3210.5))
    assert ch.live_eth_usd(None) == 3210.5

    def _boom(*a, **k):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(requests, "get", _boom)
    with pytest.raises(ch.ChainDataUnavailable):
        ch.live_eth_usd(None)
    with pytest.raises(SystemExit):
        ch.require_live_eth_usd(None)
