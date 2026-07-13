"""
tests/test_database.py — Async CRUD tests for database.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database import Database


@pytest.mark.asyncio
class TestDatabase:
    """Validate the Database async SQLite store."""

    async def test_initialize_creates_tables(self, tmp_db: Path) -> None:
        """initialize() should create agents and tasks tables."""
        db = Database(db_path=tmp_db)
        await db.initialize()
        assert tmp_db.exists()

    async def test_add_and_get_agent(self, tmp_db: Path) -> None:
        """add_agent + get_agent round-trip."""
        db = Database(db_path=tmp_db)
        await db.initialize()
        await db.add_agent("TEST-01", "TestAgent", "trader")
        agent = await db.get_agent("TEST-01")
        assert agent is not None
        assert agent["id"] == "TEST-01"
        assert agent["name"] == "TestAgent"
        assert agent["type"] == "trader"

    async def test_get_agents_returns_all(self, tmp_db: Path) -> None:
        """get_agents should return all registered agents."""
        db = Database(db_path=tmp_db)
        await db.initialize()
        await db.add_agent("A", "AgentA", "trader")
        await db.add_agent("B", "AgentB", "monitor")
        agents = await db.get_agents()
        assert len(agents) == 2

    async def test_add_task_and_update(self, tmp_db: Path) -> None:
        """add_task + update_task round-trip."""
        db = Database(db_path=tmp_db)
        await db.initialize()
        await db.add_agent("TEST-01", "TestAgent", "trader")
        task_id = await db.add_task("TEST-01", "arb_scan", '{"pair":"ETH/USDC"}')
        assert task_id is not None

        # Update the task
        await db.update_task(task_id, status="done", result='{"profit": 5.2}')
        task = await db.get_task(task_id)
        assert task is not None
        assert task["status"] == "done"
        assert "profit" in task["result"]

    async def test_get_tasks_ordered(self, tmp_db: Path) -> None:
        """get_tasks should return tasks newest-first."""
        db = Database(db_path=tmp_db)
        await db.initialize()
        await db.add_agent("TEST-01", "TestAgent", "trader")
        t1 = await db.add_task("TEST-01", "scan")
        t2 = await db.add_task("TEST-01", "trade")
        tasks = await db.get_tasks("TEST-01")
        assert len(tasks) == 2
        # Newest first (t2 before t1)
        assert tasks[0]["id"] == t2

    async def test_duplicate_agent_ignored(self, tmp_db: Path) -> None:
        """Duplicate agent_id inserts should be silently ignored."""
        db = Database(db_path=tmp_db)
        await db.initialize()
        await db.add_agent("DUP", "Agent1", "trader")
        await db.add_agent("DUP", "Agent2", "monitor")
        agents = await db.get_agents()
        assert len(agents) == 1

    async def test_get_nonexistent_returns_none(self, tmp_db: Path) -> None:
        """get_agent/get_task for unknown IDs should return None."""
        db = Database(db_path=tmp_db)
        await db.initialize()
        assert await db.get_agent("NOPE") is None
        assert await db.get_task("nope-id") is None

    async def test_get_tasks_empty_agent(self, tmp_db: Path) -> None:
        """get_tasks for an agent with no tasks should return empty list."""
        db = Database(db_path=tmp_db)
        await db.initialize()
        tasks = await db.get_tasks("NOBODY")
        assert tasks == []
