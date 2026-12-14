"""Offline tests for aave_flashloan.py, flash_loan_bot.py, setup_wallet.py,
generate_wallet.py and verify_tx.py."""

from __future__ import annotations

import json
import stat
from decimal import Decimal

import pytest

pytest.importorskip("web3")
pytest.importorskip("eth_account")

import aave_flashloan  # noqa: E402
import flash_loan_bot  # noqa: E402
import setup_wallet  # noqa: E402
import verify_tx  # noqa: E402
from scripts.chain_helpers import PreflightFailed  # noqa: E402


# ── aave_flashloan ────────────────────────────────────────────────────────────

def test_parse_amount_wei_is_exact():
    assert aave_flashloan.parse_amount_wei("0.1") == 10**17
    assert aave_flashloan.parse_amount_wei("1.000000000000000001") == 10**18 + 1
    assert aave_flashloan.parse_amount_wei("2.5", decimals=6) == 2_500_000
    for bad in ("0", "-1", "abc", "1e-30", "nan"):
        with pytest.raises(ValueError):
            aave_flashloan.parse_amount_wei(bad)


def test_resolve_pool_and_asset_sepolia_defaults_only_on_sepolia():
    pool, asset = aave_flashloan.resolve_pool_and_asset(11155111, {})
    assert pool == aave_flashloan.SEPOLIA_AAVE_POOL and asset == aave_flashloan.SEPOLIA_WETH
    with pytest.raises(PreflightFailed):
        aave_flashloan.resolve_pool_and_asset(1, {})
    assert aave_flashloan.resolve_pool_and_asset(
        1, {"AAVE_POOL_ADDRESS": "0xP", "WETH_ADDRESS": "0xW"}) == ("0xP", "0xW")


# ── flash_loan_bot ────────────────────────────────────────────────────────────

class _FakeFn:
    def __init__(self, record):
        self.record = record

    def build_transaction(self, params):
        self.record["params"] = params
        return {**params, "to": "0xpool", "data": "0xdead"}


class _FakePool:
    address = "0x6Ae43d3271ff6888e7Fc43Fd7321a503ff738951"

    def __init__(self):
        self.record = {}

        class _F:
            def flashLoanSimple(_s, *args):
                self.record["args"] = args
                return _FakeFn(self.record)
        self.functions = _F()


class _Eth:
    def __init__(self, code=b"\x60\x80"):
        self.code = code

    def get_code(self, a):
        return self.code

    def get_transaction_count(self, a, tag):
        return 7

    def get_block(self, tag):
        return {"baseFeePerGas": 10, "timestamp": 0}

    max_priority_fee = 1
    gas_price = 11

    def call(self, tx, block):
        return b""

    def estimate_gas(self, tx):
        return 300_000


@pytest.fixture
def bot_ctx(monkeypatch):
    from web3 import Web3

    class _W3:
        eth = _Eth()

    class _Acct:
        address = "0x" + "a" * 40

        def sign_transaction(self, tx):  # pragma: no cover - dry run never signs
            raise AssertionError("dry run must not sign")

    pool = _FakePool()
    monkeypatch.setattr(flash_loan_bot, "_ctx", {
        "Web3": Web3, "w3": _W3(), "chain_id": 11155111, "account": _Acct(),
        "pool": pool, "weth": "0xC558DBdd856501FCd9aaF1E62eae57A9F0629a3c"})
    return pool


def test_execute_flash_loan_requires_receiver(bot_ctx, monkeypatch):
    monkeypatch.delenv("FLASH_RECEIVER_ADDRESS", raising=False)
    with pytest.raises(PreflightFailed):
        flash_loan_bot.execute_flash_loan(10**16, bot_ctx.address, dry_run=True)


def test_execute_flash_loan_dry_run_simulates_without_signing(bot_ctx, monkeypatch):
    monkeypatch.setenv("FLASH_RECEIVER_ADDRESS", "0x" + "b" * 40)
    assert flash_loan_bot.execute_flash_loan(
        10**16, "0xC558DBdd856501FCd9aaF1E62eae57A9F0629a3c", dry_run=True) is None
    receiver, asset, amount, params, ref = bot_ctx.record["args"]
    assert amount == 10**16 and params == b"" and ref == 0
    p = bot_ctx.record["params"]
    assert p["nonce"] == 7 and p["maxFeePerGas"] == 21 and p["maxPriorityFeePerGas"] == 1


def test_execute_flash_loan_rejects_non_positive_amount(bot_ctx):
    with pytest.raises(ValueError):
        flash_loan_bot.execute_flash_loan(0, bot_ctx.address, dry_run=True)


# ── setup_wallet / generate_wallet ────────────────────────────────────────────

def test_validate_key_refuses_public_test_key():
    with pytest.raises(ValueError):
        setup_wallet._validate_key(
            "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80")
    assert setup_wallet._validate_key("0x" + "AB" * 32) == "ab" * 32


def test_patch_env_and_save_wallet_are_private(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("RPC_URL=x\nexport PRIVATE_KEY=old\nWALLET_ADDRESS=old")
    monkeypatch.setattr(setup_wallet, "ENV_FILE", str(env))
    monkeypatch.setattr(setup_wallet, "WALLET_FILE", str(tmp_path / "vault" / "wallet.json"))
    setup_wallet._patch_env("0xADDR", "k" * 64)
    assert env.read_text() == f"RPC_URL=x\nPRIVATE_KEY={'k' * 64}\nWALLET_ADDRESS=0xADDR\n"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    setup_wallet._save_wallet("0xADDR", "k" * 64)
    wf = tmp_path / "vault" / "wallet.json"
    assert json.loads(wf.read_text())["address"] == "0xADDR"
    assert stat.S_IMODE(wf.stat().st_mode) == 0o600


def test_generate_wallet_prints_full_64_hex_key(capsys):
    import generate_wallet
    generate_wallet.main()
    out = capsys.readouterr().out
    key_line = next(line for line in out.splitlines() if line.startswith("Private Key"))
    key = key_line.split("0x", 1)[1].strip()
    assert len(key) == 64
    from eth_account import Account
    addr_line = next(line for line in out.splitlines() if line.startswith("Address"))
    assert Account.from_key(key).address in addr_line


# ── verify_tx ─────────────────────────────────────────────────────────────────

def test_normalize_tx_hash():
    h = "AB" * 32
    assert verify_tx.normalize_tx_hash(h) == "0x" + "ab" * 32
    with pytest.raises(ValueError):
        verify_tx.normalize_tx_hash("0x1234")


def test_summarize_fee_math_eip1559_and_legacy():
    tx = {"from": "0xf", "to": "0xt", "value": 10**18, "gas": 50_000, "gasPrice": 99}
    rcpt = {"status": 1, "blockNumber": 100, "gasUsed": 21_000,
            "effectiveGasPrice": 2 * 10**9, "logs": [1, 2]}
    s = verify_tx.summarize(tx, rcpt, latest_block=104)
    assert s["success"] and s["confirmations"] == 5 and s["log_count"] == 2
    assert s["fee_eth"] == Decimal(21_000 * 2 * 10**9) / Decimal(10**18)
    assert s["value_eth"] == Decimal(1)
    legacy = dict(rcpt)
    del legacy["effectiveGasPrice"]
    assert verify_tx.summarize(tx, legacy, 100)["gas_price_gwei"] == Decimal(99) / Decimal(10**9)


def test_verify_tx_main_usage_errors(capsys):
    assert verify_tx.main([]) == 1
    assert verify_tx.main(["0x12"]) == 1
