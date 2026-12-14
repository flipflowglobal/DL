"""
agents/watchdog_agent.py — Micro-level Agent Monitoring
========================================================

Watches individual trading agents for:
  - Stuck / unresponsive agents (no cycle progress for several check rounds
    AND for several of the agent's own scan intervals)
  - Error-state agents (status == ERROR, or RUNNING with a run of
    consecutive failed cycles)
  - Zombie agents (marked RUNNING but their loop task is dead — only
    observable when the registry lives in this process)

Self-healing actions:
  - Restart stuck / error / zombie agents (stop + start)
  - Cap restarts per agent per hour so a permanently failing agent is
    reported as an error instead of being restarted forever
  - Log and report all interventions

Agent sources
-------------
The watchdog reads agents through a small source interface so it works both
in-process and against the API server running in a separate process (which
is how ``kernel.watchdog_kernel`` runs it — the kernel process does not own
the trading-agent registry):

  LocalAgentSource  — the in-process ``intelligence.trading_agent.registry``
  HttpAgentSource   — the API: GET /agents, POST /agents/{id}/stop|start

The watchdog must be a *long-lived* object: stuck detection compares cycle
counts across check rounds.

Usage:
  from agents.watchdog_agent import AgentWatchdog
  watchdog = AgentWatchdog()
  report = await watchdog.check_all()
"""

from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional

logger = logging.getLogger("aureon.watchdog_agent")

# ── Configuration ─────────────────────────────────────────────────────────────

# An agent is "stuck" if cycle_count hasn't changed for this many consecutive
# check rounds (and for STUCK_SCAN_MULTIPLE × its scan interval).
STUCK_THRESHOLD_ROUNDS = 3

# Minimum wall-clock stall, expressed in multiples of the agent's own
# scan_interval, before it can be considered stuck (a 5-minute-interval agent
# is not stuck after 45 s of no new cycles).
STUCK_SCAN_MULTIPLE = 3.0
# Extra allowance for one slow cycle (RPC timeouts, CMA-ES re-fit, …).
STUCK_GRACE_SECONDS = 30.0

# Consecutive failed cycles on a RUNNING agent that count as an error state.
MAX_CONSECUTIVE_ERRORS = 5

# Restart budget per agent within RESTART_WINDOW_SECONDS.
MAX_RESTARTS_PER_WINDOW = 5
RESTART_WINDOW_SECONDS = 3600.0


# ── Agent sources ─────────────────────────────────────────────────────────────


class LocalAgentSource:
    """Agents from the in-process trading-agent registry."""

    def __init__(self, registry: Any = None) -> None:
        self._registry = registry

    def _reg(self):
        if self._registry is None:
            from intelligence.trading_agent import registry
            self._registry = registry
        return self._registry

    async def list_agents(self) -> List[Dict[str, Any]]:
        reg = self._reg()
        out: List[Dict[str, Any]] = []
        for info in reg.list_all():
            agent = reg.get(info.get("agent_id", ""))
            if agent is None:
                continue
            status = getattr(agent.status, "value", agent.status)
            task = getattr(agent, "_task", None)
            out.append({
                "agent_id":           info["agent_id"],
                "status":             str(status),
                "cycle_count":        int(agent.cycle_count),
                "scan_interval":      float(getattr(agent.config, "scan_interval", 30) or 30),
                "consecutive_errors": int(getattr(agent, "consecutive_errors", 0) or 0),
                # None = unknown; True/False only when the task is observable.
                "task_alive":         (task is not None and not task.done()) if task is not None
                                      else (False if str(status) == "running" else None),
            })
        return out

    async def restart(self, agent_id: str) -> bool:
        agent = self._reg().get(agent_id)
        if agent is None:
            return False
        await agent.stop()
        await agent.start()
        return True


class HttpAgentSource:
    """Agents served by the AUREON API (``main.py``) in another process."""

    def __init__(self, base_url: str, client: Any) -> None:
        self._base = base_url.rstrip("/")
        self._client = client          # httpx.AsyncClient-compatible

    async def list_agents(self) -> List[Dict[str, Any]]:
        resp = await self._client.get(f"{self._base}/agents")
        resp.raise_for_status()
        payload = resp.json()
        out: List[Dict[str, Any]] = []
        for info in payload.get("agents", []):
            agent_id = info.get("agent_id")
            if not agent_id:
                continue
            out.append({
                "agent_id":           agent_id,
                "status":             str(info.get("status", "")),
                "cycle_count":        int(info.get("cycle_count", 0) or 0),
                "scan_interval":      float(info.get("scan_interval", 30) or 30),
                "consecutive_errors": int(info.get("consecutive_errors", 0) or 0),
                "task_alive":         None,   # not observable over HTTP
            })
        return out

    async def restart(self, agent_id: str) -> bool:
        stop = await self._client.post(f"{self._base}/agents/{agent_id}/stop")
        if stop.status_code >= 400:
            logger.warning("Remote stop of %s failed: HTTP %d", agent_id, stop.status_code)
            return False
        start = await self._client.post(f"{self._base}/agents/{agent_id}/start")
        if start.status_code >= 400:
            logger.warning("Remote start of %s failed: HTTP %d", agent_id, start.status_code)
            return False
        return True


# ── Watchdog ──────────────────────────────────────────────────────────────────


class AgentWatchdog:
    """
    Micro-level agent health monitor.

    Tracks per-agent cycle counts across check rounds.  If a RUNNING agent's
    cycle count doesn't advance for STUCK_THRESHOLD_ROUNDS rounds and for at
    least STUCK_SCAN_MULTIPLE scan intervals, it is restarted.
    """

    def __init__(self, source: Any = None, clock=time.monotonic) -> None:
        self._source = source or LocalAgentSource()
        self._clock = clock
        # agent_id → {"last_cycle": int, "stale_rounds": int, "progress_at": float}
        self._tracking: Dict[str, Dict[str, Any]] = {}
        self._restarts: Dict[str, Deque[float]] = {}
        self._last_report: Optional[Dict[str, Any]] = None

    async def check_all(self) -> Dict[str, Any]:
        """
        Scan all agents and take corrective action.

        Returns a report dict with keys:
          - checked:   number of agents inspected
          - healthy:   list of healthy agent IDs
          - restarted: list of agent IDs that were restarted
          - errors:    list of agent IDs left in an error state
          - timestamp: ISO timestamp of the check
        """
        agents = await self._source.list_agents()
        healthy: List[str] = []
        restarted: List[str] = []
        errors: List[str] = []

        for info in agents:
            action = await self._check_agent(info)
            if action == "healthy":
                healthy.append(info["agent_id"])
            elif action == "restarted":
                restarted.append(info["agent_id"])
            else:
                errors.append(info["agent_id"])

        # Clean up tracking for agents that no longer exist
        active_ids = {a["agent_id"] for a in agents}
        for sid in [k for k in self._tracking if k not in active_ids]:
            del self._tracking[sid]
        for sid in [k for k in self._restarts if k not in active_ids]:
            del self._restarts[sid]

        self._last_report = {
            "checked":   len(agents),
            "healthy":   healthy,
            "restarted": restarted,
            "errors":    errors,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        return self._last_report

    async def _check_agent(self, info: Dict[str, Any]) -> str:
        """
        Inspect a single agent's health.

        Returns: "healthy", "restarted", or "error"
        """
        agent_id = info["agent_id"]
        status = str(info.get("status", "")).lower()
        cycle_count = int(info.get("cycle_count", 0))
        now = self._clock()

        # ── Error state → attempt restart ─────────────────────────────────────
        if status == "error":
            logger.warning("Agent %s in ERROR state — attempting restart", agent_id)
            return await self._restart(agent_id, "error state")

        # ── Not running → skip (it's idle or stopped intentionally) ───────────
        if status != "running":
            self._tracking.pop(agent_id, None)
            return "healthy"

        # ── Zombie: RUNNING but its loop task has ended ───────────────────────
        if info.get("task_alive") is False:
            logger.warning("Agent %s marked RUNNING but its task is dead — restarting", agent_id)
            return await self._restart(agent_id, "zombie")

        # ── Run of failed cycles ──────────────────────────────────────────────
        if int(info.get("consecutive_errors", 0)) >= MAX_CONSECUTIVE_ERRORS:
            logger.warning(
                "Agent %s failed %d consecutive cycles — restarting",
                agent_id, info["consecutive_errors"],
            )
            return await self._restart(agent_id, "consecutive errors")

        # ── Stuck detection ───────────────────────────────────────────────────
        tracking = self._tracking.get(agent_id)
        if tracking is None:
            self._tracking[agent_id] = {
                "last_cycle": cycle_count, "stale_rounds": 0, "progress_at": now,
            }
            return "healthy"

        if cycle_count != tracking["last_cycle"]:
            tracking.update(last_cycle=cycle_count, stale_rounds=0, progress_at=now)
            return "healthy"

        tracking["stale_rounds"] += 1
        scan = max(1.0, float(info.get("scan_interval", 30) or 30))
        stalled_for = now - tracking["progress_at"]
        min_stall = STUCK_SCAN_MULTIPLE * scan + STUCK_GRACE_SECONDS
        if tracking["stale_rounds"] >= STUCK_THRESHOLD_ROUNDS and stalled_for >= min_stall:
            logger.warning(
                "Agent %s stuck at cycle %d for %d rounds (%.0fs) — restarting",
                agent_id, cycle_count, tracking["stale_rounds"], stalled_for,
            )
            # Restart the clock: the new loop gets a full grace period.
            tracking.update(stale_rounds=0, progress_at=now)
            return await self._restart(agent_id, "stuck")
        return "healthy"

    def _restart_budget_left(self, agent_id: str, now: float) -> bool:
        hist = self._restarts.setdefault(agent_id, deque())
        while hist and now - hist[0] > RESTART_WINDOW_SECONDS:
            hist.popleft()
        return len(hist) < MAX_RESTARTS_PER_WINDOW

    async def _restart(self, agent_id: str, reason: str) -> str:
        now = self._clock()
        if not self._restart_budget_left(agent_id, now):
            logger.error(
                "Agent %s (%s) exceeded %d restarts in %.0fs — leaving it for the operator",
                agent_id, reason, MAX_RESTARTS_PER_WINDOW, RESTART_WINDOW_SECONDS,
            )
            return "error"
        self._restarts[agent_id].append(now)
        ok = await self._restart_agent(agent_id)
        return "restarted" if ok else "error"

    async def _restart_agent(self, agent_id: str) -> bool:
        """Stop and restart an agent. Returns True on success."""
        try:
            ok = await self._source.restart(agent_id)
            if ok:
                logger.info("Agent %s restarted successfully", agent_id)
            return bool(ok)
        except Exception as exc:
            logger.error("Failed to restart agent %s: %s", agent_id, exc)
            return False

    def report(self) -> Optional[Dict[str, Any]]:
        """Return the last watchdog report, or None if no check has run."""
        return self._last_report
