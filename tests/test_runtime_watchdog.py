"""
tests/test_runtime_watchdog.py — offline tests for the watchdog legion
(event bus, file/db/trade/resource agents, kernel heal routing, dashboard
metrics) and the hotswap controller.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import time

import pytest

pytest.importorskip("httpx")
pytest.importorskip("aiosqlite")

from watchdog.event_bus import EventBus, EventSeverity, EventType, WatchdogEvent


def _ev(et=EventType.FILE_OK, sev=EventSeverity.INFO, aid="x"):
    return WatchdogEvent(event_type=et, severity=sev, agent_id=aid, source="s", message="m")


# ── EventBus ──────────────────────────────────────────────────────────────────


async def test_event_bus_dispatches_sync_and_async_and_drains_on_stop():
    bus = EventBus(maxsize=4)
    got_sync, got_async = [], []
    bus.subscribe(lambda e: got_sync.append(e))          # plain function

    async def h(e):
        got_async.append(e)

    bus.subscribe(h, EventType.FILE_MISSING)
    await bus.publish(_ev(EventType.FILE_MISSING))
    await bus.publish(_ev())
    await bus.stop()                                     # never started → drain
    assert len(got_sync) == 2 and len(got_async) == 1
    assert bus.stats["events_dispatched"] == 2


async def test_event_bus_drops_oldest_when_full():
    bus = EventBus(maxsize=2)
    for i in range(3):
        await bus.publish(_ev(aid=str(i)))
    assert bus.stats["events_dropped"] == 1
    seen = []
    bus.subscribe(lambda e: seen.append(e.agent_id))
    await bus.stop()
    assert seen == ["1", "2"]


# ── FileAgent: static import check never executes the file ────────────────────


def test_import_check_is_static(tmp_path):
    from watchdog.agents.file_agent import _import_ok

    marker = tmp_path / "executed"
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "helper.py").write_text("X = 1\n")
    good = pkg / "good.py"
    good.write_text(
        "import os\nfrom . import helper\nfrom .helper import X\n"
        f"open({str(marker)!r}, 'w').write('ran')\n"
    )
    ok, err = _import_ok(good, tmp_path)
    assert ok, err
    assert not marker.exists()                          # module body never ran

    bad = pkg / "bad.py"
    bad.write_text("import definitely_not_a_module_xyz\nfrom .missing import y\n")
    ok, err = _import_ok(bad, tmp_path)
    assert not ok and "definitely_not_a_module_xyz" in err and ".missing" in err

    optional = pkg / "opt.py"
    optional.write_text("try:\n    import definitely_not_a_module_xyz\nexcept ImportError:\n    pass\n")
    assert _import_ok(optional, tmp_path)[0]


async def test_syntax_error_is_debounced(tmp_path):
    from watchdog.agents.file_agent import FileAgent

    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    agent = FileAgent(path=f, repo_root=tmp_path, bus=EventBus())
    assert (await agent.check()).severity == EventSeverity.INFO
    f.write_text("def broken(:\n")
    first = await agent.check()
    assert first.event_type == EventType.FILE_SYNTAX_ERROR
    assert first.severity == EventSeverity.WARNING        # maybe mid-save
    second = await agent.check()
    assert second.severity == EventSeverity.CRITICAL


def test_git_restore_backs_up_before_checkout(tmp_path, monkeypatch):
    from watchdog.agents import file_agent as fa

    f = tmp_path / "m.py"
    f.write_text("def broken(:\n")
    agent = fa.FileAgent(path=f, repo_root=tmp_path, bus=EventBus())
    calls = []

    class _R:
        returncode = 0
        stderr = ""

    monkeypatch.setattr(fa.subprocess, "run", lambda *a, **k: calls.append(a) or _R())
    assert agent._git_restore() is True
    backups = list((tmp_path / ".watchdog_backups").iterdir())
    assert len(backups) == 1 and backups[0].read_text() == "def broken(:\n"
    assert calls and calls[0][0][:3] == ["git", "checkout", "HEAD"]


def test_registry_skips_agent_worktrees(tmp_path):
    from watchdog.registry import discover_python_files

    (tmp_path / "a.py").write_text("")
    wt = tmp_path / ".claude" / "worktrees" / "x"
    wt.mkdir(parents=True)
    (wt / "b.py").write_text("")
    assert [p.name for p in discover_python_files(tmp_path)] == ["a.py"]


# ── DatabaseAgent ─────────────────────────────────────────────────────────────


async def test_db_agent_ok_and_large_db_still_integrity_checked(tmp_path, monkeypatch):
    from watchdog.agents import db_agent as dba

    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.execute("create table t(x)")
    con.commit()
    con.close()
    agent = dba.DatabaseAgent(db_path=db, bus=EventBus())
    assert (await agent.check()).event_type == EventType.DB_OK

    monkeypatch.setattr(dba, "SIZE_WARN_MB", 0.0)
    checked = []
    orig = agent._integrity_check

    async def spy():
        checked.append(True)
        return await orig()

    monkeypatch.setattr(agent, "_integrity_check", spy)
    ev = await agent.check()
    assert ev.severity == EventSeverity.WARNING and checked == [True]


async def test_db_agent_lock_is_not_corruption(tmp_path, monkeypatch):
    from watchdog.agents.db_agent import DatabaseAgent

    db = tmp_path / "t.db"
    sqlite3.connect(db).close()
    agent = DatabaseAgent(db_path=db, bus=EventBus())

    async def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(agent, "_integrity_check", locked)
    ev = await agent.check()
    assert ev.severity == EventSeverity.WARNING and ev.event_type == EventType.DB_OK


# ── TradeLoopAgent ────────────────────────────────────────────────────────────


def test_trade_agent_parses_json_results_and_scales_threshold(monkeypatch):
    from watchdog.agents.trade_agent import STALE_THRESHOLD, result_is_error, stale_threshold

    assert result_is_error('{"status": "error", "error": "boom"}')
    assert result_is_error("{'status': 'error'}")
    assert not result_is_error('{"status": "ok"}')
    assert not result_is_error(None)
    monkeypatch.setenv("SCAN_INTERVAL", "300")
    assert stale_threshold() == 3 * 300 + 30
    monkeypatch.setenv("SCAN_INTERVAL", "5")
    assert stale_threshold() == STALE_THRESHOLD


async def test_trade_agent_heal_uses_loop_restart():
    from watchdog.agents.trade_agent import TradeLoopAgent

    class FakeLoop:
        running = False
        agent_id = "MYBOT"
        cycle_count = 0

        def __init__(self):
            self.restarted = []

        async def restart(self, agent_id=None):
            self.restarted.append(agent_id)
            self.running = True
            return asyncio.get_running_loop().create_future()   # pending task stand-in

    agent = TradeLoopAgent(bus=EventBus(), auto_heal=True)
    agent._loop_ref = FakeLoop()
    agent._memory_ref = object()
    import watchdog.agents.trade_agent as tmod
    orig_sleep = tmod.asyncio.sleep

    async def fast_sleep(_s):
        await orig_sleep(0)

    tmod.asyncio.sleep = fast_sleep
    try:
        ok = await agent.heal(_ev(EventType.TRADE_LOOP_DEAD, EventSeverity.CRITICAL))
    finally:
        tmod.asyncio.sleep = orig_sleep
    assert ok is True and agent._loop_ref.restarted == ["MYBOT"]


# ── Resource agent cleanup scope ──────────────────────────────────────────────


def test_resource_cleanup_only_old_logs_outside_protected_dirs(tmp_path):
    pytest.importorskip("psutil")
    from watchdog.agents.resource_agent import ResourceAgent

    old = time.time() - 40 * 86400
    files = {
        "app.log": True, "app.log.3": True, "keep.bak": False,
        "x.corrupt_1.bak": False, ".claude/w/app.log": False, ".git/x.log": False,
    }
    for rel in files:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
        os.utime(p, (old, old))
    (tmp_path / "fresh.log").write_text("x")
    agent = ResourceAgent(bus=EventBus(), repo_root=tmp_path)
    found = {str(p.relative_to(tmp_path)) for p in agent._stale_log_files()}
    assert found == {"app.log", "app.log.3"}


# ── Kernel heal routing ───────────────────────────────────────────────────────


class _HealAgent:
    def __init__(self, aid):
        self.agent_id = aid
        self.calls = 0

    async def _try_heal(self, event):
        self.calls += 1
        return True


async def test_kernel_heals_once_through_gates_and_ignores_outcomes():
    from watchdog.healing.actions import HealingStrategy
    from watchdog.kernel import WatchdogKernel
    from watchdog.mind.core import MindCore
    from watchdog.mind.consensus import ConsensusEngine
    from watchdog.mind.sync import SharedMind

    k = WatchdogKernel(bus=EventBus(), strategy=HealingStrategy(cooldown_sec=60),
                       mind=SharedMind(core=MindCore(), consensus=ConsensusEngine()))
    a = _HealAgent("file:x.py")
    k.registry._agents[a.agent_id] = a

    await k._on_event(_ev(EventType.HEALING_FAILED, EventSeverity.CRITICAL, a.agent_id))
    assert a.calls == 0
    await k._on_event(_ev(EventType.FILE_MISSING, EventSeverity.CRITICAL, a.agent_id))
    assert a.calls == 1 and k._heal_count == 1
    await k._on_event(_ev(EventType.FILE_MISSING, EventSeverity.CRITICAL, a.agent_id))
    assert a.calls == 1                                   # cool-down gate


async def test_kernel_managed_agent_does_not_self_heal():
    from watchdog.agents.base import WatchdogAgent

    class A(WatchdogAgent):
        heals = 0

        async def check(self):
            self._running = False
            return self._make_event(EventType.FILE_MISSING, EventSeverity.CRITICAL, "gone")

        async def heal(self, event):
            A.heals += 1
            return True

    a = A("t:1", "src", EventBus(), interval=0)
    a.self_heal = False
    a._running = True
    await a._poll_loop()
    assert A.heals == 0 and a._failures == 1


def test_service_agents_never_duplicate_host_api(monkeypatch):
    import importlib
    import sys
    import types

    wk = importlib.import_module("watchdog.kernel")   # the module, not the singleton

    monkeypatch.setitem(sys.modules, "main", types.SimpleNamespace(app=object()))
    monkeypatch.setenv("API_PORT", "8010")
    monkeypatch.setenv("AUREON_SERVER_PORT", "8010")
    k = wk.WatchdogKernel(bus=EventBus())
    k._register_service_agents()
    svcs = [a for a in k.registry if a.agent_id.startswith("service:")]
    assert [s.agent_id for s in svcs] == ["service:aureon-api"]
    assert svcs[0].port == 8010 and svcs[0].auto_restart is False


async def test_dashboard_metrics_is_plain_text():
    pytest.importorskip("fastapi")
    from watchdog.dashboard import prometheus_metrics

    resp = await prometheus_metrics()
    body = resp.body.decode()
    assert resp.media_type.startswith("text/plain")
    assert body.startswith("# HELP aureon_watchdog_agents_total")
    assert "aureon_watchdog_mind_agents_connected" in body


# ── hotswap ───────────────────────────────────────────────────────────────────


def test_hotswap_run_never_raises_on_missing_tool():
    from hotswap.controller import _run

    r = _run(["definitely-not-a-real-binary-xyz"])
    assert r.returncode == 127


async def test_hotswap_callback_errors_and_rebuild_errors_are_contained():
    from hotswap.controller import HotSwapController

    def bad_cb(name, ok):
        raise RuntimeError("callback bug")

    ctl = HotSwapController(poll_interval_s=0.01, on_rebuild=bad_cb)
    ctl._record("m", False)
    assert ctl.stats["failures"] == 1

    def boom():
        raise OSError("disk gone")

    assert await ctl._safe_rebuild(asyncio.get_running_loop(), boom) is False


def test_hotswap_extension_reload_requires_restart(monkeypatch, tmp_path):
    import sys
    import types
    from hotswap import controller as hc

    mod = types.ModuleType("fake_ext_mod")
    mod.__file__ = str(tmp_path / "fake_ext_mod.cpython-314.so")
    monkeypatch.setitem(sys.modules, "fake_ext_mod", mod)

    class _R:
        returncode = 0
        stderr = ""

    monkeypatch.setattr(hc, "_run", lambda *a, **k: _R())
    t = hc._WatchTarget(path=tmp_path / "x.pyx", kind="cython", module="fake_ext_mod")
    rb = hc._CythonRebuilder(t)
    assert rb.rebuild() is True and rb.restart_required is True
