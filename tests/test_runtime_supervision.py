"""
tests/test_runtime_supervision.py — offline tests for agents/watchdog_agent.py,
kernel/watchdog_kernel.py and core/state_manager.py (HTTP is faked with
httpx.MockTransport; no sockets are opened).
"""

from __future__ import annotations

import json

import pytest

httpx = pytest.importorskip("httpx")

from agents.watchdog_agent import (
    MAX_RESTARTS_PER_WINDOW,
    STUCK_THRESHOLD_ROUNDS,
    AgentWatchdog,
    HttpAgentSource,
)


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class _Source:
    def __init__(self, agents):
        self.agents = agents
        self.restarts = []

    async def list_agents(self):
        return [dict(a) for a in self.agents]

    async def restart(self, agent_id):
        self.restarts.append(agent_id)
        return True


def _info(aid="a1", status="running", cycle=1, scan=30, cerr=0, alive=None):
    return {"agent_id": aid, "status": status, "cycle_count": cycle,
            "scan_interval": scan, "consecutive_errors": cerr, "task_alive": alive}


# ── AgentWatchdog ─────────────────────────────────────────────────────────────


async def test_slow_agent_is_not_stuck_until_its_interval_elapses():
    clock = _Clock()
    src = _Source([_info(scan=300)])
    wd = AgentWatchdog(source=src, clock=clock)
    await wd.check_all()                              # baseline
    for _ in range(STUCK_THRESHOLD_ROUNDS + 2):
        clock.t += 15
        rep = await wd.check_all()
        assert rep["restarted"] == []                 # 300 s interval: not stuck yet
    clock.t += 3 * 300 + 30
    rep = await wd.check_all()
    assert rep["restarted"] == ["a1"] and src.restarts == ["a1"]


async def test_progressing_agent_stays_healthy():
    clock = _Clock()
    src = _Source([_info(scan=1)])
    wd = AgentWatchdog(source=src, clock=clock)
    for i in range(10):
        src.agents[0]["cycle_count"] = i
        clock.t += 100
        rep = await wd.check_all()
        assert rep["healthy"] == ["a1"]
    assert src.restarts == []


async def test_error_zombie_and_failed_cycles_trigger_restart():
    src = _Source([
        _info("err", status="error"),
        _info("zombie", alive=False),
        _info("failing", cerr=5),
        _info("idle", status="idle"),
    ])
    rep = await AgentWatchdog(source=src, clock=_Clock()).check_all()
    assert sorted(rep["restarted"]) == ["err", "failing", "zombie"]
    assert rep["healthy"] == ["idle"]


async def test_restart_budget_is_capped():
    clock = _Clock()
    src = _Source([_info("err", status="error")])
    wd = AgentWatchdog(source=src, clock=clock)
    for _ in range(MAX_RESTARTS_PER_WINDOW):
        clock.t += 1
        assert (await wd.check_all())["restarted"] == ["err"]
    clock.t += 1
    rep = await wd.check_all()
    assert rep["errors"] == ["err"] and len(src.restarts) == MAX_RESTARTS_PER_WINDOW
    clock.t += 3601                                    # window expires
    assert (await wd.check_all())["restarted"] == ["err"]


async def test_http_agent_source_lists_and_restarts():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/agents":
            return httpx.Response(200, json={"count": 1, "agents": [{
                "agent_id": "abc", "status": "error", "cycle_count": 3,
                "scan_interval": 30, "consecutive_errors": 0,
            }]})
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        wd = AgentWatchdog(source=HttpAgentSource("http://api", client))
        rep = await wd.check_all()
    assert rep["restarted"] == ["abc"]
    assert ("POST", "/agents/abc/stop") in calls and ("POST", "/agents/abc/start") in calls


async def test_http_restart_reports_failure():
    def handler(request):
        if request.url.path.endswith("/stop"):
            return httpx.Response(404)
        return httpx.Response(200, json={"agents": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await HttpAgentSource("http://api", client).restart("x") is False


# ── Kernel: remote snapshots ──────────────────────────────────────────────────


def _api_handler(saved):
    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/agents":
            return httpx.Response(200, json={"count": 1, "agents": [
                {"agent_id": "a1", "status": "running", "cycle_count": 4}]})
        if p == "/agents/a1/performance":
            return httpx.Response(200, json={"agent_id": "a1", "equity_usd": 10.0})
        if p == "/registry/save":
            saved.append(True)
            return httpx.Response(200, json={"saved": 1})
        return httpx.Response(404)
    return handler


async def test_kernel_snapshot_reads_api_process(tmp_db, monkeypatch):
    import core.state_manager as smod
    from kernel import watchdog_kernel as wk

    sm = smod.StateManager(db_path=tmp_db)
    monkeypatch.setattr(smod, "state_manager", sm)
    saved = []
    k = wk.WatchdogKernel()
    k._client = httpx.AsyncClient(transport=httpx.MockTransport(_api_handler(saved)))
    try:
        snap = await k._take_snapshot()
    finally:
        await k._client.aclose()
    assert snap["agent_count"] == 1 and saved == [True]
    state = await sm.recover()
    assert state["agents"][0]["agent_id"] == "a1"
    assert state["agent_performance"][0]["equity_usd"] == 10.0
    assert state["source"] == "api"


async def test_kernel_skips_snapshot_when_api_unreachable(tmp_db, monkeypatch):
    import core.state_manager as smod
    from kernel import watchdog_kernel as wk

    sm = smod.StateManager(db_path=tmp_db)
    monkeypatch.setattr(smod, "state_manager", sm)

    def down(request):
        raise httpx.ConnectError("refused", request=request)

    k = wk.WatchdogKernel()
    k._client = httpx.AsyncClient(transport=httpx.MockTransport(down))
    try:
        assert await k._take_snapshot() is None
    finally:
        await k._client.aclose()
    assert await sm.recover() is None                 # no empty snapshot written


# ── StateManager: full restorable agent state ─────────────────────────────────


async def test_state_manager_round_trips_agent_state(tmp_db, monkeypatch):
    pytest.importorskip("eth_account")
    pytest.importorskip("numpy")
    import intelligence.trading_agent as ta
    from core.state_manager import StateManager

    reg = ta.AgentRegistry()
    a = reg.create(ta.TradingAgentConfig(name="keep", initial_capital=777.0, trade_size_eth=0.2))
    a._capital = 500.0
    a._position_eth = 0.1
    monkeypatch.setattr(ta, "registry", reg)

    sm = StateManager(db_path=tmp_db)
    await sm.snapshot()
    raw = json.dumps(await sm.recover())
    assert a.wallet["private_key"] not in raw          # never persisted

    fresh = ta.AgentRegistry()
    monkeypatch.setattr(ta, "registry", fresh)
    assert await sm.recover_agents() == 1
    b = fresh.get(a.id)
    assert b.config.initial_capital == 777.0 and b.config.trade_size_eth == 0.2
    assert b._capital == 500.0 and b._position_eth == 0.1
    assert await sm.recover_agents() == 0              # idempotent — no duplicates


# ── Integrity ─────────────────────────────────────────────────────────────────


def test_integrity_corrupt_manifest_fails_closed(tmp_path, repo_root):
    from core.integrity import IntegrityChecker

    m = tmp_path / "m.json"
    m.write_text("{not json")
    chk = IntegrityChecker(manifest_path=m, repo_root=repo_root)
    res = chk.verify_all()
    assert res["passed"] is False and "error" in res
    assert m.read_text() == "{not json"               # not silently regenerated


def test_integrity_rejects_paths_outside_root(tmp_path):
    from core.integrity import IntegrityChecker

    root = tmp_path / "repo"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("x")
    m = tmp_path / "m.json"
    m.write_text(json.dumps({"files": {"../secret.txt": {"sha256": "0" * 64, "size": 1}}}))
    res = IntegrityChecker(manifest_path=m, repo_root=root).verify_all()
    assert res["passed"] is False and res["failures"] == ["../secret.txt"]
