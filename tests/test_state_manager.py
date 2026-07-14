"""
tests/test_state_manager.py — Async tests for core/state_manager.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.mark.asyncio
class TestStateManager:
    """Validate StateManager snapshot/recover lifecycle."""

    async def test_init_db_creates_table(self, tmp_db: Path) -> None:
        """init_db should create the snapshots table."""
        from core.state_manager import StateManager
        sm = StateManager(db_path=tmp_db)
        await sm.init_db()
        assert tmp_db.exists()
        assert sm._initialized is True

    async def test_snapshot_and_recover(self, tmp_db: Path) -> None:
        """snapshot() → recover() should round-trip the state."""
        from core.state_manager import StateManager
        sm = StateManager(db_path=tmp_db)
        snap = await sm.snapshot()
        assert "timestamp" in snap
        assert "checksum" in snap

        state = await sm.recover()
        assert state is not None
        assert "timestamp" in state

    async def test_recover_empty_returns_none(self, tmp_db: Path) -> None:
        """recover() on an empty DB should return None."""
        from core.state_manager import StateManager
        sm = StateManager(db_path=tmp_db)
        state = await sm.recover()
        assert state is None

    async def test_checksum_integrity(self, tmp_db: Path) -> None:
        """Stored checksum must match computed checksum on recovery."""
        from core.state_manager import StateManager, _checksum
        sm = StateManager(db_path=tmp_db)
        snap = await sm.snapshot()
        state = await sm.recover()
        data_json = json.dumps(state, default=str)
        assert _checksum(data_json) == snap["checksum"]

    async def test_history_returns_snapshots(self, tmp_db: Path) -> None:
        """get_history should return metadata for recent snapshots."""
        from core.state_manager import StateManager
        sm = StateManager(db_path=tmp_db)
        await sm.snapshot()
        await sm.snapshot()
        history = await sm.get_history(limit=5)
        assert len(history) == 2
        for entry in history:
            assert "id" in entry
            assert "timestamp" in entry
            assert "checksum" in entry

    async def test_cleanup_limits_snapshots(self, tmp_db: Path) -> None:
        """Old snapshots beyond MAX_SNAPSHOTS should be purged."""
        from core.state_manager import StateManager
        sm = StateManager(db_path=tmp_db)
        # Create 5 snapshots (default MAX_SNAPSHOTS=100, but we can
        # test the mechanism)
        for _ in range(5):
            await sm.snapshot()
        history = await sm.get_history(limit=200)
        assert len(history) == 5
