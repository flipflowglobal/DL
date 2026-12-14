"""Offline tests for flashloan_terminal.py, blockchain_aureon.py, aureon_onthedl.py,
tools.py and setup_cython.py."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest


# ── flashloan_terminal ────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def ft():
    pytest.importorskip("web3")
    import flashloan_terminal
    return flashloan_terminal


def test_net_profit_estimate_deducts_premium_and_gas(ft):
    est = ft.net_profit_estimate(1.004, borrow_eth=10.0, eth_price_usd=2000.0,
                                 premium_bps=5, gas_cost_usd=20.0)
    assert est["gross_eth"] == pytest.approx(0.04)
    assert est["premium_eth"] == pytest.approx(0.005)
    assert est["gas_eth"] == pytest.approx(0.01)
    assert est["net_eth"] == pytest.approx(0.025)
    assert est["net_usd"] == pytest.approx(50.0)
    # a spread smaller than premium + gas is a loss, not an "opportunity"
    assert ft.net_profit_estimate(1.0004, 1.0, 2000.0, 5, 5.0)["net_usd"] < 0
    with pytest.raises(ValueError):
        ft.net_profit_estimate(1.01, 0, 2000.0)


class _Stub:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _terminal(ft, opps, eth_price=2000.0):
    from nexus_arb.algorithms.bellman_ford import BellmanFordArb
    t = ft.FlashLoanTerminal.__new__(ft.FlashLoanTerminal)
    t.market = _Stub(get_price=lambda: eth_price)
    t.liquidity = _Stub(get_price=lambda: 1999.0, last_source="dex_oracle")
    t.arb = _Stub(scan=lambda price: opps)
    t.bellman = BellmanFordArb()
    t.cycle = 0
    t.running = True
    return t


def test_scan_uses_only_executable_quotes(ft, monkeypatch):
    monkeypatch.setattr(ft, "FLASH_LOAN_AMOUNT", 1.0)
    monkeypatch.setattr(ft, "GAS_BUDGET_USD", 0.0)
    # No scanner opportunity → the fee-free mid price alone must NOT create a cycle
    assert _terminal(ft, None).scan_arbitrage()["status"] == "no_opportunity"
    opp = {"sell_on": "sushiswap", "buy_on": "uniswap_v3",
           "sell_price": 2020.0, "buy_price": 2000.0, "spread_pct": 1.0}
    res = _terminal(ft, [opp]).scan_arbitrage()
    assert res["status"] == "opportunity"
    # 1 % gross − 5 bps premium on 1 ETH at $2000
    assert res["est_profit_usd"] == pytest.approx((0.01 - 0.0005) * 2000.0, rel=1e-6)


def test_execute_rejects_reverted_receipt(ft, monkeypatch):
    monkeypatch.setattr(ft, "DRY_RUN", True)
    monkeypatch.setattr(ft, "FLASH_LOAN_AMOUNT", 1.0)
    monkeypatch.setattr(ft, "MIN_PROFIT_USD", 0.0)
    t = _terminal(ft, None)
    logged = []
    t.risk = _Stub(can_trade=lambda: True, record_trade=lambda: logged.append("risk"))
    t.portfolio = _Stub(log_trade=lambda *a: logged.append(a), trades=[])
    t._flash_executor_init = True
    seen = {}

    def _exec(result, borrow_amount_eth, dry_run, min_profit_wei):
        seen["min_profit_wei"] = min_profit_wei
        return SimpleNamespace(tx_hash="0x" + "1" * 64, status=0, block_number=9)

    t.flash_executor = _Stub(execute_from_result=_exec)
    scan = {"status": "opportunity", "eth_price": 2000.0, "result": SimpleNamespace(cycle=[]),
            "est_profit_usd": 10.0, "est_net_eth": 0.005}
    assert t.execute_flash_loan(scan) is None
    assert seen["min_profit_wei"] == int(0.005 * 1e18 * 0.5)
    assert all(not isinstance(x, tuple) for x in logged)  # reverted tx not logged as trade


def test_execute_disabled_when_borrow_cap_zero(ft, monkeypatch):
    monkeypatch.setattr(ft, "FLASH_LOAN_AMOUNT", 0.0)
    t = _terminal(ft, None)
    scan = {"status": "opportunity", "eth_price": 2000.0, "result": None,
            "est_profit_usd": 10.0, "est_net_eth": 0.005}
    assert t.execute_flash_loan(scan) is None


# ── blockchain_aureon / aureon_onthedl (FastAPI optional on Termux) ───────────

@pytest.fixture(scope="module")
def ba():
    pytest.importorskip("fastapi")
    pytest.importorskip("web3")
    import blockchain_aureon
    return blockchain_aureon


def test_blockchain_new_wallet_key_returned_once_and_redacted(ba):
    async def go():
        orch = ba.Orchestrator()
        agent = orch.create_agent(ba.AgentConfig(name="b", agent_type="blockchain"))
        tid = await orch.submit(ba.TaskRequest(agent_id=agent.id, task_type="x",
                                               payload={"command": "new_wallet", "chain": "ethereum"}))
        task_id, task = await orch.task_queue.get()
        await orch.execute_task(task_id, task)
        return orch, tid

    orch, tid = asyncio.run(go())
    rec = orch.pop_result(tid)
    assert rec["status"] == "done" and len(rec["result"]["private_key_hex"]) == 64
    assert orch.pop_result(tid) is None          # handed out exactly once
    assert ba.redact(rec["result"])["private_key_hex"] == "<redacted>"


def test_blockchain_rejects_bad_address(ba):
    res = asyncio.run(ba.blockchain_task({"command": "check_balance", "chain": "bsc",
                                          "address": "0x123"}))
    assert "error" in res


def test_onthedl_file_manager_blocks_traversal(tmp_path):
    pytest.importorskip("fastapi")
    import aureon_onthedl as od
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "a.txt").write_text("x")
    (tmp_path / "proj-evil").mkdir()
    base = tmp_path / "proj"
    assert od.file_manager({"action": "list", "path": "."}, base)["entries"] == ["a.txt"]
    assert "error" in od.file_manager({"action": "list", "path": "../proj-evil"}, base)
    assert "error" in od.file_manager({"action": "delete"}, base)


def test_onthedl_fetch_url_blocks_private_hosts(monkeypatch):
    pytest.importorskip("fastapi")
    import ipaddress
    import aureon_onthedl as od

    async def _resolve(host, port):
        return [ipaddress.ip_address("169.254.169.254")]

    monkeypatch.setattr(od, "_resolve_all", _resolve)
    assert "denied" in asyncio.run(od.fetch_url("http://metadata.internal/"))["error"]
    assert "only http" in asyncio.run(od.fetch_url("file:///etc/passwd"))["error"]


def test_onthedl_analyze_text():
    pytest.importorskip("fastapi")
    import aureon_onthedl as od
    r = od.analyze_text("Hello world. Hello again!\nBye.")
    assert r["words"] == 5 and r["unique_words"] == 4 and r["sentences"] == 3 and r["lines"] == 2


# ── tools.py / setup_cython.py ────────────────────────────────────────────────

def test_tool_registry_executes_and_rejects_unknown():
    import tools
    assert asyncio.run(tools.registry.execute("ping")) == {"message": "pong from aureon"}
    assert "ping" in asyncio.run(tools.registry.execute("list_tools"))["tools"]
    with pytest.raises(ValueError):
        asyncio.run(tools.registry.execute("nope"))


def test_setup_cython_only_removes_stale_engine_ports(tmp_path, monkeypatch):
    import setup_cython
    (tmp_path / "engine" / "strategies").mkdir(parents=True)
    stale = tmp_path / "engine" / "portfolio.cpython-314.so"
    keep = tmp_path / "engine" / "fast_math.cpython-314.so"
    stale.write_bytes(b"x")
    keep.write_bytes(b"x")
    monkeypatch.setattr(setup_cython, "REPO_ROOT", str(tmp_path))
    assert setup_cython._remove_stale_artifacts() == 1
    assert not stale.exists() and keep.exists()
