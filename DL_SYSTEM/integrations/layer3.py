"""Layer3 integration — signs in with LAYER3_EMAIL / LAYER3_PASSWORD (see _session)."""

from __future__ import annotations

from typing import Any, Dict

from ..core.config_loader import Config
from ._session import run_login_session


def run_layer3_task(task: dict, agent_factory=None) -> Dict[str, Any]:
    return run_login_session(
        "layer3",
        "https://layer3.xyz",
        Config.LAYER3_EMAIL,
        Config.LAYER3_PASSWORD,
        after_login_url=(task or {}).get("url"),
        agent_factory=agent_factory,
    )
