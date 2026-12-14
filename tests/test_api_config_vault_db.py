"""
tests/test_api_config_vault_db.py — config helpers, vault wallet manager
(fake Web3, no network) and database.py error semantics.
"""

from __future__ import annotations

import asyncio
import json

import pytest

import config


# ── config ───────────────────────────────────────────────────────────────────

class TestConfigHelpers:
    def test_safe_float_rejects_non_finite(self):
        assert config._safe_float("nan", 1.5) == 1.5
        assert config._safe_float("inf", 2.0) == 2.0
        assert config._safe_float("0.25", 1.0) == 0.25
        assert config._safe_float(None, 3.0) == 3.0
        assert config._safe_float("abc", 3.0) == 3.0

    @pytest.mark.parametrize("key", [
        "ac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
        "0x2a871d0798f97d79848a013d4936a73bf4cc922c825d33c1cf7073dff6d409c6",
        "  0X" + "0" * 63 + "1  ",
    ])
    def test_known_test_keys_refused(self, key):
        assert config.is_placeholder_key(key) is True

    def test_real_looking_key_and_non_string(self):
        assert config.is_placeholder_key("12" * 32) is False
        assert config.is_placeholder_key(None) is False  # type: ignore[arg-type]

    def test_parse_env_rpc_urls(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text(
            "# comment\n"
            "RPC_URL=https://a.example\n"
            "export RPC_URL='https://b.example'\n"
            "RPC_URL=https://a.example\n"
            "RPC_URL=https://c.example  # inline\n"
            "OTHER_RPC_URL=https://x\n",
            encoding="utf-8",
        )
        assert config._parse_env_rpc_urls(str(env)) == [
            "https://a.example", "https://b.example", "https://c.example",
        ]

    def test_validate_live_refuses_placeholder(self):
        c = config._Config()
        c.RPC_URL = "https://rpc.example"
        c.WALLET_ADDRESS = "0x" + "11" * 20
        c.PRIVATE_KEY = "0x" + "f" * 64
        with pytest.raises(ValueError, match="publicly-known"):
            c.validate_live()


# ── vault ────────────────────────────────────────────────────────────────────

web3 = pytest.importorskip("web3")
from eth_account import Account  # noqa: E402

from vault import wallet_manager as wm  # noqa: E402

REAL_KEY = "4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a3f362318"
HARDHAT0 = "ac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TO = "0x" + "22" * 20
GWEI = 10 ** 9


class FakeEth:
    def __init__(self, chain_id=1, base_fee=10 * GWEI, tip=1 * GWEI, balance=10 ** 18):
        self.chain_id = chain_id
        self._base_fee = base_fee
        self.max_priority_fee = tip
        self._balance = balance
        self.account = Account
        self.sent = []

    def get_block(self, _):
        return {"baseFeePerGas": self._base_fee}

    def estimate_gas(self, tx):
        return 21_000

    def get_balance(self, _):
        return self._balance

    def get_transaction_count(self, addr, tag):
        assert tag == "pending"
        return 7

    def send_raw_transaction(self, raw):
        self.sent.append(raw)
        return b"\x12" * 32

    def wait_for_transaction_receipt(self, tx_hash, timeout):
        return {"status": 0}


class FakeW3:
    def __init__(self, **kw):
        self.eth = FakeEth(**kw)

    def is_connected(self):
        return True


def _wallet(key):
    return {"address": Account.from_key(key).address, "private_key": key}


class TestWalletManager:
    def test_load_wallet_validation(self, tmp_path, monkeypatch):
        f = tmp_path / "wallet.json"
        monkeypatch.setattr(wm, "WALLET_FILE", f)
        with pytest.raises(FileNotFoundError):
            wm.load_wallet()
        f.write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError):
            wm.load_wallet()
        f.write_text(json.dumps({"address": "0x1", "private_key": ""}), encoding="utf-8")
        with pytest.raises(ValueError, match="private_key"):
            wm.load_wallet()
        f.write_text(json.dumps(_wallet(REAL_KEY)), encoding="utf-8")
        assert wm.load_wallet()["private_key"] == REAL_KEY

    def test_refuses_test_key_on_mainnet(self):
        w3 = FakeW3(chain_id=1)
        with pytest.raises(ValueError, match="publicly-known"):
            wm.send_transaction(TO, 0.01, "http://x", wallet=_wallet(HARDHAT0), w3=w3)
        assert w3.eth.sent == []

    def test_test_key_allowed_on_local_chain(self):
        w3 = FakeW3(chain_id=31337)
        tx = wm.send_transaction(TO, 0.01, "http://x", wallet=_wallet(HARDHAT0), w3=w3)
        assert tx == "0x" + "12" * 32 and len(w3.eth.sent) == 1

    def test_signed_tx_fields(self):
        w3 = FakeW3(chain_id=1, base_fee=10 * GWEI, tip=5 * GWEI)
        wm.send_transaction(TO, 0.5, "http://x", wallet=_wallet(REAL_KEY), w3=w3,
                            priority_fee_gwei=2.0, max_fee_gwei=100.0)
        from eth_account.typed_transactions import TypedTransaction
        from hexbytes import HexBytes
        tx = TypedTransaction.from_bytes(HexBytes(w3.eth.sent[0])).as_dict()
        assert tx["value"] == 5 * 10 ** 17
        assert tx["maxPriorityFeePerGas"] == 2 * GWEI          # node tip capped
        assert tx["maxFeePerGas"] == 2 * 10 * GWEI + 2 * GWEI  # 2*base + tip
        assert tx["nonce"] == 7 and tx["chainId"] == 1 and tx["gas"] == 21_000

    def test_fee_cap_exceeded(self):
        w3 = FakeW3(base_fee=200 * GWEI)
        with pytest.raises(ValueError, match="exceeds max_fee_gwei"):
            wm.send_transaction(TO, 0.01, "http://x", wallet=_wallet(REAL_KEY), w3=w3)

    def test_insufficient_funds(self):
        w3 = FakeW3(balance=10 ** 15)
        with pytest.raises(ValueError, match="insufficient funds"):
            wm.send_transaction(TO, 0.01, "http://x", wallet=_wallet(REAL_KEY), w3=w3)
        assert w3.eth.sent == []

    def test_address_mismatch_and_bad_amount(self):
        w = _wallet(REAL_KEY)
        w["address"] = TO
        with pytest.raises(ValueError, match="does not match"):
            wm.send_transaction(TO, 0.01, "http://x", wallet=w, w3=FakeW3())
        for bad in (0, -1, float("nan"), "abc"):
            with pytest.raises(ValueError):
                wm.send_transaction(TO, bad, "http://x", wallet=_wallet(REAL_KEY), w3=FakeW3())

    def test_reverted_receipt_raises(self):
        with pytest.raises(RuntimeError, match="reverted"):
            wm.send_transaction(TO, 0.01, "http://x", wallet=_wallet(REAL_KEY),
                                w3=FakeW3(), wait_for_receipt=True)

    def test_wallet_config_rejects_non_hex(self):
        from vault.wallet_config import WalletConfig
        with pytest.raises(ValueError, match="hexadecimal"):
            WalletConfig("z" * 64, "http://127.0.0.1:1")
        wc = WalletConfig("0x" + REAL_KEY, "http://127.0.0.1:1")
        assert wc.address == Account.from_key(REAL_KEY).address


# ── database.py ──────────────────────────────────────────────────────────────

class TestDatabaseSemantics:
    def test_add_task_failure_raises_not_fake_id(self, tmp_path):
        from database import Database
        db = Database(db_path=tmp_path / "missing_dir" / "x.db")
        with pytest.raises(Exception):
            asyncio.run(db.add_task("A", "scan"))

    def test_update_and_add_agent_report_outcome(self, tmp_path):
        from database import Database

        async def go():
            db = Database(db_path=tmp_path / "t.db")
            await db.initialize()
            assert await db.add_agent("A", "a", "trader") is True
            assert await db.add_agent("A", "a2", "trader") is False
            assert await db.update_task("nope", "done") is False
            tid = await db.add_task("A", "scan")
            assert await db.update_task(tid, "done", "{}") is True
            return (await db.get_task(tid))["status"]

        assert asyncio.run(go()) == "done"
