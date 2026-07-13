"""
tests/conftest.py — Shared fixtures for AUREON full system test suite.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from typing import AsyncGenerator, Generator

import pytest

# ── Ensure project root is on sys.path ────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# ── Force dry-run / test-safe env vars before any AUREON module is imported ────
os.environ.setdefault("KERNEL_INTEGRITY_CHECK", "false")
os.environ.setdefault("DEBUG", "true")
os.environ.setdefault("SCAN_INTERVAL", "1")
os.environ.setdefault("TRADE_SIZE_ETH", "0.01")


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Absolute path to the AUREON repository root."""
    return REPO_ROOT


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    """Return a temporary SQLite DB path for a single test."""
    return tmp_path / "test.db"


@pytest.fixture
def tmp_env(tmp_path: Path) -> Generator[None, None, None]:
    """Provide a clean .env environment for a single test."""
    old = os.environ.copy()
    os.environ["KERNEL_INTEGRITY_CHECK"] = "false"
    os.environ["DEBUG"] = "true"
    yield
    os.environ.clear()
    os.environ.update(old)


# ── Async fixtures ─────────────────────────────────────────────────────────────

@pytest.fixture
def event_loop():
    """Create a dedicated event loop for async tests."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()
