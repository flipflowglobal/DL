"""Galxe integration — signs in with GALXE_EMAIL / GALXE_PASSWORD (see _session)."""

from __future__ import annotations

from typing import Any, Dict

from ..core.config_loader import Config
from ._session import run_login_session


def run_galxe_task(task: dict, agent_factory=None) -> Dict[str, Any]:
    return run_login_session(
        "galxe",
        "https://galxe.com",
        Config.GALXE_EMAIL,
        Config.GALXE_PASSWORD,
        after_login_url=(task or {}).get("url") or "https://galxe.com/quests",
        agent_factory=agent_factory,
    )
