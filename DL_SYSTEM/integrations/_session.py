"""
Shared login flow for quest-platform integrations.

These integrations only automate *signing in* to the platform with the
configured credentials. They do not complete quests: quest steps are
platform- and campaign-specific. Results therefore report exactly what
happened ("logged_in", "skipped", "error") and ``quests_completed`` is
always 0 — never a fabricated success.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional


def run_login_session(
    platform: str,
    home_url: str,
    email: Optional[str],
    password: Optional[str],
    after_login_url: Optional[str] = None,
    agent_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """
    Sign in to *platform* and optionally open *after_login_url*.

    Returns a dict with ``status`` one of ``skipped`` (no credentials),
    ``logged_in`` or ``error`` (with an ``error`` message). Never raises.
    """
    base: Dict[str, Any] = {"platform": platform, "quests_completed": 0}
    if not email or not password:
        return {**base, "status": "skipped",
                "reason": f"{platform.upper()}_EMAIL / {platform.upper()}_PASSWORD not configured"}

    agent = None
    try:
        if agent_factory is None:
            from ..agents.web_agent_v2 import WebAgent
            agent_factory = WebAgent
        agent = agent_factory()
        agent.goto(home_url)
        agent.login_generic(email, password)
        if not agent.is_logged_in():
            return {**base, "status": "error",
                    "error": "login form still present after submit — credentials rejected or extra verification required"}
        final_url = None
        if after_login_url:
            agent.goto(after_login_url)
            final_url = after_login_url
        return {**base, "status": "logged_in", "url": final_url or home_url}
    except Exception as exc:  # noqa: BLE001 — report, never raise into the orchestrator
        return {**base, "status": "error", "error": str(exc)}
    finally:
        if agent is not None:
            try:
                agent.close()
            except Exception:  # noqa: BLE001 — cleanup must not mask the result
                pass
