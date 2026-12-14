"""
tests/test_api_revenue.py — revenue_system recording, chain monitor and
reconciliation, fully offline (httpx.MockTransport, temp SQLite DBs).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from revenue_system import revenue_recording as rec
from revenue_system import chain_monitor_fixed as cm
from revenue_system import revenue_reconciliation as recon

WALLET = "0x" + "ab" * 20
TX1 = "0x" + "11" * 32
TX2 = "0x" + "22" * 32


def _trade(**kw):
    base = {
        "project": "P", "chain": "arbitrum", "asset_borrowed": "USDC",
        "amount_borrowed": 1000.0, "fee_paid": 0.5, "gross_profit": 3.0,
        "gas_cost": 0.25,
    }
    base.update(kw)
    return base


def _summary(base: Path):
    db = rec.find_database(base)
    with sqlite3.connect(db) as c:
        return c.execute(
            "SELECT trade_count, total_net FROM revenue_summary"
        ).fetchall()


# ── recording ────────────────────────────────────────────────────────────────

class TestRecording:
    def test_find_database_creates_schema(self, tmp_path):
        db = rec.find_database(tmp_path)
        assert db == (tmp_path / "data" / "revenue.db").resolve()
        with sqlite3.connect(db) as c:
            names = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
        assert {"flash_trades", "withdrawals", "v_daily_revenue",
                "trg_flash_trade_summary_revert"} <= names

    def test_success_requires_tx_hash(self, tmp_path):
        assert rec.record_flash_arbitrage(tmp_path, _trade(status="success")) is None
        assert rec.get_total_net_profit(tmp_path) == 0.0

    def test_invalid_status_rejected(self, tmp_path):
        assert rec.record_flash_arbitrage(tmp_path, _trade(status="won")) is None

    def test_missing_amount_rejected(self, tmp_path):
        t = _trade()
        del t["amount_borrowed"]
        assert rec.record_flash_arbitrage(tmp_path, t) is None

    def test_success_counts_and_duplicate_not_double_counted(self, tmp_path):
        rid = rec.record_flash_arbitrage(tmp_path, _trade(status="success", tx_hash=TX1))
        assert isinstance(rid, int)
        again = rec.record_flash_arbitrage(tmp_path, _trade(status="success", tx_hash=TX1))
        assert again == rid
        assert rec.get_total_net_profit(tmp_path) == pytest.approx(3.0 - 0.5 - 0.25)
        assert _summary(tmp_path) == [(1, pytest.approx(2.25))]

    def test_pending_not_counted_until_confirmed_then_reverted(self, tmp_path):
        rec.record_flash_arbitrage(tmp_path, _trade(status="pending", tx_hash=TX2))
        assert rec.get_total_net_profit(tmp_path) == 0.0
        assert _summary(tmp_path) == []

        assert rec.update_trade_status(tmp_path, TX2, "success", block_number=123) is True
        assert rec.get_total_net_profit(tmp_path) == pytest.approx(2.25)
        assert _summary(tmp_path) == [(1, pytest.approx(2.25))]

        # reorg: no longer success -> removed from summary again
        assert rec.update_trade_status(tmp_path, TX2, "reverted") is True
        assert rec.get_total_net_profit(tmp_path) == 0.0
        assert _summary(tmp_path) == [(0, pytest.approx(0.0))]

    def test_update_unknown_or_invalid(self, tmp_path):
        assert rec.update_trade_status(tmp_path, TX1, "success") is False
        assert rec.update_trade_status(tmp_path, TX1, "bogus") is False

    def test_total_filters(self, tmp_path):
        rec.record_flash_arbitrage(tmp_path, _trade(status="success", tx_hash=TX1, chain="base"))
        rec.record_flash_arbitrage(tmp_path, _trade(status="success", tx_hash=TX2, chain="arbitrum"))
        assert rec.get_total_net_profit(tmp_path, chain="base") == pytest.approx(2.25)
        assert rec.get_total_net_profit(tmp_path, project="nope") == 0.0

    def test_daily_summary(self, tmp_path):
        rec.record_flash_arbitrage(tmp_path, _trade(status="success", tx_hash=TX1))
        rows = rec.get_daily_summary(tmp_path)
        assert len(rows) == 1 and rows[0]["trades"] == 1
        assert rows[0]["net_usd"] == pytest.approx(2.25)
        assert rec.get_daily_summary(tmp_path, "1999-01-01") == []
        with pytest.raises(ValueError):
            rec.get_daily_summary(tmp_path, "yesterday")

    def test_unreadable_database_returns_none(self, tmp_path, monkeypatch):
        def boom(_):
            raise sqlite3.OperationalError("disk I/O error")
        monkeypatch.setattr(rec, "find_database", boom)
        assert rec.get_total_net_profit(tmp_path) is None
        assert rec.get_daily_summary(tmp_path) is None

    def test_withdrawal_validation(self, tmp_path):
        ok = {"chain": "base", "asset": "ETH", "amount": 1.0,
              "to_address": WALLET, "from_address": "0x" + "cd" * 20}
        assert rec.record_withdrawal(tmp_path, {**ok, "status": "confirmed"}) is None
        assert isinstance(rec.record_withdrawal(tmp_path, {**ok, "status": "confirmed", "tx_hash": TX1}), int)
        assert rec.record_withdrawal(tmp_path, {**ok, "to_address": None}) is None

    def test_embedded_schema_equivalent(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rec, "SCHEMA_FILE", tmp_path / "missing.sql")
        base = tmp_path / "proj"
        base.mkdir()
        rec.record_flash_arbitrage(base, _trade(status="pending", tx_hash=TX1))
        assert rec.update_trade_status(base, TX1, "success")
        assert _summary(base) == [(1, pytest.approx(2.25))]


# ── chain monitor ────────────────────────────────────────────────────────────

def _mock_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class TestChainMonitor:
    def test_redact_rpc_url_hides_key(self):
        assert cm.redact_rpc_url("https://eth-mainnet.g.alchemy.com/v2/SECRET") == \
            "https://eth-mainnet.g.alchemy.com/…"
        assert cm.redact_rpc_url("not a url") == "<invalid-url>"

    def _cfg(self):
        return cm.ChainConfig(name="testnet", chain_id=1, rpc_env="AUREON_TEST_UNSET_RPC",
                              rpc_url="https://rpc.example/v2/SECRET", warn_ms=10_000)

    def test_ok_block_parsed(self, monkeypatch):
        monkeypatch.delenv("AUREON_TEST_UNSET_RPC", raising=False)

        def handler(req):
            assert json.loads(req.content)["method"] == "eth_blockNumber"
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x10"})

        async def go():
            async with _mock_client(handler) as c:
                return await cm.ChainMonitor()._check_chain(self._cfg(), c)

        r = asyncio.run(go())
        assert r.status == "ok" and r.block_number == 16 and r.error is None
        assert "SECRET" not in r.rpc_url

    def test_rpc_error_and_malformed(self, monkeypatch):
        monkeypatch.delenv("AUREON_TEST_UNSET_RPC", raising=False)
        payloads = iter([
            {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "x"}},
            {"jsonrpc": "2.0", "id": 1, "result": None},
        ])

        def handler(req):
            return httpx.Response(200, json=next(payloads))

        async def go():
            async with _mock_client(handler) as c:
                m = cm.ChainMonitor()
                return [await m._check_chain(self._cfg(), c) for _ in range(2)]

        a, b = asyncio.run(go())
        assert a.status == "error" and a.block_number is None
        assert b.status == "error" and "malformed" in b.error

    def test_http_error_scrubs_url(self, monkeypatch):
        monkeypatch.delenv("AUREON_TEST_UNSET_RPC", raising=False)

        def handler(req):
            return httpx.Response(429, text="rate limited")

        async def go():
            async with _mock_client(handler) as c:
                return await cm.ChainMonitor()._check_chain(self._cfg(), c)

        r = asyncio.run(go())
        assert r.status == "error" and "SECRET" not in (r.error or "")

    def test_check_all_records_to_db(self, tmp_path, monkeypatch):
        monkeypatch.delenv("AUREON_TEST_UNSET_RPC", raising=False)
        real = httpx.AsyncClient

        def handler(req):
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x2a"})

        monkeypatch.setattr(cm.httpx, "AsyncClient",
                            lambda *a, **k: real(transport=httpx.MockTransport(handler)))
        mon = cm.ChainMonitor(base_dir=str(tmp_path), chains=[self._cfg()])
        results = asyncio.run(mon.check_all())
        assert [r.block_number for r in results] == [42]
        with sqlite3.connect(rec.find_database(tmp_path)) as c:
            rows = c.execute("SELECT chain, block_number, status, rpc_url FROM chain_health").fetchall()
        assert rows == [("testnet", 42, "ok", "https://rpc.example/…")]


# ── reconciliation ───────────────────────────────────────────────────────────

class TestReconciliation:
    def test_encode_balance_of(self):
        data = recon.encode_balance_of(WALLET)
        assert data.startswith("0x70a08231") and len(data) == 10 + 64
        assert data.endswith("ab" * 20)
        with pytest.raises(ValueError):
            recon.encode_balance_of("0x1234")

    def test_classify(self):
        assert recon.classify(1.0, 1.0)[0] == "ok"
        assert recon.classify(1.0, 0.0) == ("stuck", 1.0)
        assert recon.classify(0.5, 1.0)[0] == "discrepancy"
        assert recon.classify(None, 1.0) == ("error", None)

    def test_token_decimals(self):
        # Binance-Peg USDC on BSC has 18 decimals, native USDC elsewhere 6
        assert recon._TOKENS["bsc"]["USDC"][1] == 18
        assert recon._TOKENS["arbitrum"]["USDC"][1] == 6

    def test_reconcile_end_to_end(self, tmp_path, monkeypatch):
        monkeypatch.setenv("BASE_RPC_URL", "https://base.rpc.test/")
        usdc_base = recon._TOKENS["base"]["USDC"][0].lower()

        def handler(req):
            body = json.loads(req.content)
            if body["method"] == "eth_getBalance":
                result = hex(2 * 10 ** 18)                       # 2 ETH
            elif body["params"][0]["to"].lower() == usdc_base:
                result = "0x" + format(5_000_000, "064x")        # 5 USDC
            else:
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1,
                                                 "error": {"code": 3, "message": "revert"}})
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

        real = httpx.AsyncClient
        monkeypatch.setattr(recon.httpx, "AsyncClient",
                            lambda *a, **k: real(transport=httpx.MockTransport(handler)))

        rec.record_withdrawal(tmp_path, {
            "chain": "base", "asset": "ETH", "amount": 2.0, "status": "confirmed",
            "to_address": WALLET.upper().replace("0X", "0x"),
            "from_address": "0x" + "cd" * 20, "tx_hash": TX1,
        })

        report = asyncio.run(recon.reconcile(
            WALLET, base_dir=str(tmp_path), chains=["base"], output_format="none",
        ))
        by_asset = {b.asset: b for b in report.balances}
        assert by_asset["ETH"].status == "ok"
        assert by_asset["USDC"].status == "stuck" and by_asset["USDC"].on_chain == 5.0
        assert by_asset["WETH"].status == "error" and by_asset["WETH"].on_chain is None
        assert report.total_on_chain_usd is None  # never fabricated
        with sqlite3.connect(rec.find_database(tmp_path)) as c:
            assert c.execute("SELECT COUNT(*) FROM reconciliation_log").fetchone()[0] == 3

    def test_invalid_wallet(self):
        with pytest.raises(ValueError):
            asyncio.run(recon.fetch_on_chain_balances("0xnope"))
