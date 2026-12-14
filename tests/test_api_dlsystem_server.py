"""
tests/test_api_dlsystem_server.py — DL_SYSTEM orchestrator / state / login
session (fake browser agents) and aureon_server helpers (offline).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from DL_SYSTEM.core import logger as dl_logger
from DL_SYSTEM.core.orchestrator import Orchestrator
from DL_SYSTEM.core.state_manager import StateManager
from DL_SYSTEM.agents.task_agent import TaskAgent
from DL_SYSTEM.integrations._session import run_login_session


# ── login session ────────────────────────────────────────────────────────────

class FakeAgent:
    def __init__(self, logged_in=True, fail_on=None, close_raises=False):
        self.visited, self.logins = [], []
        self.logged_in, self.fail_on, self.close_raises = logged_in, fail_on, close_raises
        self.closed = False

    def goto(self, url):
        if self.fail_on == "goto":
            raise RuntimeError("net down")
        self.visited.append(url)

    def login_generic(self, email, password):
        self.logins.append((email, password))

    def is_logged_in(self):
        return self.logged_in

    def close(self):
        self.closed = True
        if self.close_raises:
            raise RuntimeError("close failed")


class TestLoginSession:
    def test_skipped_without_credentials(self):
        r = run_login_session("galxe", "https://h", None, "pw",
                              agent_factory=lambda: pytest.fail("must not launch"))
        assert r["status"] == "skipped" and r["quests_completed"] == 0

    def test_logged_in(self):
        a = FakeAgent()
        r = run_login_session("galxe", "https://h", "e", "p", "https://after", lambda: a)
        assert r == {"platform": "galxe", "quests_completed": 0,
                     "status": "logged_in", "url": "https://after"}
        assert a.visited == ["https://h", "https://after"] and a.closed

    def test_rejected_login_reported_as_error(self):
        a = FakeAgent(logged_in=False)
        r = run_login_session("layer3", "https://h", "e", "p", agent_factory=lambda: a)
        assert r["status"] == "error" and a.closed

    def test_exception_and_close_failure_do_not_raise(self):
        a = FakeAgent(fail_on="goto", close_raises=True)
        r = run_login_session("layer3", "https://h", "e", "p", agent_factory=lambda: a)
        assert r["status"] == "error" and "net down" in r["error"]


# ── state / orchestrator / logger ────────────────────────────────────────────

class TestOrchestrator:
    def test_cycle_isolates_failures_and_persists(self, tmp_path, monkeypatch):
        state_file = tmp_path / "state.json"
        state_file.write_text(json.dumps({"tasks": [
            {"id": "t1", "name": "ok", "type": "good"},
            {"id": "t2", "name": "bad", "type": "boom"},
            {"id": "t3", "name": "unknown", "type": "nope"},
            "garbage",
        ]}), encoding="utf-8")
        log_file = tmp_path / "logs.json"
        monkeypatch.setattr(dl_logger, "LOG_FILE", str(log_file))

        def boom(task):
            raise RuntimeError("kaput")

        agent = TaskAgent(handlers={"good": lambda t: {"status": "logged_in"}, "boom": boom})
        orch = Orchestrator(state=StateManager(str(state_file)), task_agent=agent)
        out = orch.run_cycle()

        assert [o["result"]["status"] for o in out] == ["logged_in", "error", "error"]
        saved = {t["id"]: t["last_result"] for t in
                 json.loads(state_file.read_text())["tasks"] if isinstance(t, dict)}
        assert saved["t2"]["error"] == "kaput"
        assert "unsupported task type" in saved["t3"]["error"]
        assert len(json.loads(log_file.read_text())) == 3

    def test_corrupt_state_never_overwritten(self, tmp_path):
        f = tmp_path / "state.json"
        f.write_text("{broken", encoding="utf-8")
        sm = StateManager(str(f))
        assert sm.get_tasks() == []
        assert sm.update_task("t1", {"x": 1}) is False
        assert f.read_text() == "{broken"

    def test_logger_caps_and_recovers(self, tmp_path, monkeypatch):
        f = tmp_path / "logs.json"
        f.write_text("not json", encoding="utf-8")
        monkeypatch.setattr(dl_logger, "MAX_ENTRIES", 3)
        for i in range(5):
            assert dl_logger.log_event({"i": i}, str(f)) is True
        data = json.loads(f.read_text())
        assert [d["event"]["i"] for d in data] == [2, 3, 4]
        assert list(tmp_path.glob("logs.json.corrupt-*"))


# ── aureon_server (needs fastapi) ────────────────────────────────────────────

class TestAureonServer:
    @pytest.fixture
    def srv(self):
        pytest.importorskip("fastapi")
        pytest.importorskip("uvicorn")
        import aureon_server
        return aureon_server

    def test_file_manager_blocks_traversal(self, srv):
        req = srv.TaskRequest(agent_id="a", task_type="fm",
                              payload={"action": "list", "path": "../../"})
        assert "error" in srv.file_manager(req)

    def test_fetch_url_blocks_private(self, srv):
        r = asyncio.run(srv.fetch_url("http://127.0.0.1:9/"))
        assert r == {"error": "access to private/internal URLs denied"}
        assert "error" in asyncio.run(srv.fetch_url("file:///etc/passwd"))

    def test_task_error_recorded(self, srv):
        async def go():
            orch = srv.Orchestrator()
            agent = orch.create_agent(srv.AgentConfig(name="x", agent_type="analyzer"))
            tid = orch.submit(srv.TaskRequest(agent_id=agent.id, task_type="a", payload={}))
            _, task = orch.task_queue.get_nowait()
            await orch.execute_task(tid, task)
            return orch.tasks[tid], agent

        rec, agent = asyncio.run(go())
        assert rec["status"] == "error" and "payload.text" in rec["error"]
        assert agent.status.value == "error"
