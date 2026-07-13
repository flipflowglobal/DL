"""
tests/test_memory.py — Async K/V tests for intelligence/memory.py.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest


@pytest.mark.asyncio
class TestMemory:
    """Validate Memory async key-value store."""

    async def test_init_db(self) -> None:
        """init_db should create the DB file."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            assert Path(mem.db_path).exists()

    async def test_store_and_retrieve(self) -> None:
        """store() → retrieve() round-trip."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            await mem.store("agent-1", "last_price", "3200.50")
            val = await mem.retrieve("agent-1", "last_price")
            assert val == "3200.50"

    async def test_upsert_overwrites(self) -> None:
        """store() should overwrite existing key."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            await mem.store("a", "k", "v1")
            await mem.store("a", "k", "v2")
            val = await mem.retrieve("a", "k")
            assert val == "v2"

    async def test_delete(self) -> None:
        """delete() should remove a single key."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            await mem.store("a", "k", "v")
            await mem.delete("a", "k")
            val = await mem.retrieve("a", "k")
            assert val is None

    async def test_clear(self) -> None:
        """clear() should remove all keys for an agent."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            await mem.store("a", "k1", "v1")
            await mem.store("a", "k2", "v2")
            await mem.clear("a")
            all_data = await mem.all("a")
            assert all_data == {}

    async def test_list_keys(self) -> None:
        """list_keys() should return all keys sorted."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            await mem.store("a", "z", "1")
            await mem.store("a", "a", "2")
            await mem.store("a", "m", "3")
            keys = await mem.list_keys("a")
            assert keys == ["a", "m", "z"]

    async def test_all_returns_dict(self) -> None:
        """all() should return all key-value pairs as a dict."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            await mem.store("a", "k1", "v1")
            await mem.store("a", "k2", "v2")
            result = await mem.all("a")
            assert result == {"k1": "v1", "k2": "v2"}

    async def test_retrieve_nonexistent_returns_none(self) -> None:
        """retrieve() for unknown key returns None."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            val = await mem.retrieve("nobody", "nokey")
            assert val is None

    async def test_agent_isolation(self) -> None:
        """Different agents should have isolated namespaces."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            await mem.store("agent-1", "k", "v1")
            await mem.store("agent-2", "k", "v2")
            assert await mem.retrieve("agent-1", "k") == "v1"
            assert await mem.retrieve("agent-2", "k") == "v2"

    async def test_close_and_reopen(self) -> None:
        """close() + re-init should reconnect cleanly."""
        with tempfile.TemporaryDirectory() as td:
            from intelligence.memory import Memory
            mem = Memory()
            mem.db_path = str(Path(td) / "mem.db")
            await mem.init_db()
            await mem.store("a", "k", "v")
            await mem.close()
            # Re-init
            mem2 = Memory()
            mem2.db_path = mem.db_path
            await mem2.init_db()
            val = await mem2.retrieve("a", "k")
            assert val == "v"
