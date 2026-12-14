"""
intelligence/swarm_orchestrator.py
====================================

SwarmOrchestrator — coordinates multiple TradingAgent instances.

Responsibilities
----------------
- Aggregate trading signals from all running agents (majority vote / weighted ensemble)
- Detect conflicting strategies and emit warnings
- Provide swarm-wide metrics: total PnL, active agents, ensemble consensus
- Run a background health-checker that marks agents ERROR if they exceed error thresholds
- Allow broadcasting a command (start/stop) to all agents matching a filter
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("aureon.swarm")

_MAX_ERRORS_BEFORE_FLAG = 5
_HEALTH_CHECK_INTERVAL  = 60  # seconds


class SwarmOrchestrator:
    """
    Coordinates a collection of TradingAgent instances.

    Usage
    -----
    swarm = SwarmOrchestrator(registry)
    await swarm.start()           # starts background health-checker
    consensus = swarm.consensus() # aggregated signal
    await swarm.stop()            # stops health-checker
    """

    def __init__(self, registry) -> None:
        self._registry  = registry
        self._task: Optional[asyncio.Task] = None
        self._running   = False
        self._started   = time.time()
        self._shapley_scores: Dict[str, float] = {}
        self._dominant_regime: str = "unknown"

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Start background health-checking loop."""
        self._running = True
        self._task    = asyncio.create_task(
            self._health_loop(), name="swarm-health"
        )
        logger.info("SwarmOrchestrator started — monitoring %d agents", self._registry.count())

    async def stop(self) -> None:
        """Stop the orchestrator."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("SwarmOrchestrator stopped")

    # ── Health checker ────────────────────────────────────────────────────────

    async def _health_loop(self) -> None:
        while self._running:
            await asyncio.sleep(_HEALTH_CHECK_INTERVAL)
            self.flag_failing_agents()

    def flag_failing_agents(self) -> List[str]:
        """
        Mark RUNNING agents whose last N cycles all failed as ERROR.

        Uses *consecutive* errors so an agent that recovered from a few
        transient failures long ago is not flagged forever.  Setting the
        status makes the agent's own loop exit after its current sleep.
        """
        from intelligence.trading_agent import AgentStatus
        flagged: List[str] = []
        for agent in list(self._registry._agents.values()):
            consecutive = getattr(agent, "consecutive_errors", agent.errors)
            if consecutive >= _MAX_ERRORS_BEFORE_FLAG and agent.status == AgentStatus.RUNNING:
                logger.warning(
                    "Agent %s failed %d consecutive cycles — flagging ERROR",
                    agent.id, consecutive,
                )
                agent.status = AgentStatus.ERROR
                flagged.append(agent.id)
        return flagged

    # ── Consensus signal ──────────────────────────────────────────────────────

    def consensus(self) -> Dict[str, Any]:
        """
        Aggregate last-cycle actions from all RUNNING agents.

        Returns a majority-vote signal: BUY / SELL / HOLD along with
        vote counts and total swarm PnL.
        """
        from intelligence.trading_agent import AgentStatus
        running = [
            a for a in self._registry._agents.values()
            if a.status == AgentStatus.RUNNING
        ]

        votes: Dict[str, int] = {"BUY": 0, "SELL": 0, "HOLD": 0}
        total_pnl   = 0.0
        total_trades = 0

        for agent in running:
            votes[self._classify_action(agent._last_result)] += 1
            total_pnl    += agent.total_pnl
            total_trades += agent.trades_made

        top = max(votes.values()) if running else 0
        leaders = [k for k, v in votes.items() if v == top]
        if not running:
            majority = "NO_CONSENSUS"
        elif len(leaders) > 1:
            # A tie is not a consensus — never break it arbitrarily into a trade.
            majority = "HOLD"
        else:
            majority = leaders[0]
        return {
            "signal":        majority,
            "votes":         votes,
            "running_agents": len(running),
            "total_pnl_usd": round(total_pnl, 2),
            "total_trades":  total_trades,
            "uptime_s":      round(time.time() - self._started, 1),
        }

    @staticmethod
    def _classify_action(last_result: Dict[str, Any]) -> str:
        """
        Map an agent's last cycle result to BUY / SELL / HOLD.

        Only the leading verb counts: "HOLD (BUY rejected …)" is a HOLD, and
        ARB / FLASH_LOAN round-trips are market-neutral, so they vote HOLD.
        """
        if not last_result or last_result.get("status") not in ("ok",):
            return "HOLD"
        action = str(last_result.get("action") or "HOLD").strip().upper()
        verb = action.split(" ", 1)[0] if action else "HOLD"
        if verb == "BUY":
            return "BUY"
        if verb == "SELL":
            return "SELL"
        return "HOLD"

    # ── Broadcast commands ────────────────────────────────────────────────────

    def shapley_consensus(self) -> Dict[str, float]:
        """
        Compute Monte-Carlo Shapley attribution across all agents.
        Maps agent_id → Shapley contribution score.
        Falls back to empty dict if ShapleyScorer unavailable.
        """
        agents = list(self._registry._agents.values())
        if not agents:
            return {}
        try:
            from nexus_arb.shapley_scorer import ShapleyScorer
            pnls = {a.id: max(a.total_pnl, 0.0) for a in agents}
            agent_ids = list(pnls.keys())
            vals = [pnls[aid] for aid in agent_ids]
            n = len(agent_ids)
            scorer = ShapleyScorer(n_players=n, n_samples=min(64, 2 ** n))
            def v(S):
                return sum(vals[i] for i in S)
            phi = scorer.shapley_values(v)
            result = {agent_ids[i]: round(float(phi[i]), 6) for i in range(n)}
            self._shapley_scores = result
            return result
        except Exception as exc:
            logger.debug("shapley_consensus failed: %s", exc)
            return {}

    def dominant_regime(self) -> str:
        """Return the most-common regime label across all agents."""
        agents = list(self._registry._agents.values())
        regimes = [getattr(a, "regime", "unknown") for a in agents]
        if not regimes:
            return "unknown"
        from collections import Counter
        self._dominant_regime = Counter(regimes).most_common(1)[0][0]
        return self._dominant_regime

    async def broadcast_start(
        self,
        strategy_filter: Optional[str] = None,
    ) -> List[str]:
        """Start all (optionally filtered) idle agents. Returns list of started IDs."""
        from intelligence.trading_agent import AgentStatus
        started = []
        for agent in list(self._registry._agents.values()):
            if agent.status != AgentStatus.IDLE:
                continue
            if strategy_filter and agent.config.strategy.value != strategy_filter:
                continue
            await agent.start()
            started.append(agent.id)
        return started

    async def broadcast_stop(
        self,
        strategy_filter: Optional[str] = None,
    ) -> List[str]:
        """Stop all (optionally filtered) running agents. Returns list of stopped IDs."""
        from intelligence.trading_agent import AgentStatus
        stopped = []
        for agent in list(self._registry._agents.values()):
            if agent.status != AgentStatus.RUNNING:
                continue
            if strategy_filter and agent.config.strategy.value != strategy_filter:
                continue
            await agent.stop()
            stopped.append(agent.id)
        return stopped

    # ── Swarm metrics ─────────────────────────────────────────────────────────

    def metrics(self) -> Dict[str, Any]:
        """Return swarm-wide metrics."""
        agents = list(self._registry._agents.values())
        by_status = {}
        by_strategy = {}
        total_capital = 0.0
        total_equity  = 0.0
        total_pnl     = 0.0
        total_errors  = 0

        for a in agents:
            s = a.status.value
            by_status[s]   = by_status.get(s, 0) + 1
            st = a.config.strategy.value
            by_strategy[st] = by_strategy.get(st, 0) + 1
            total_capital   += a._capital
            mark = a._prev_price if a._prev_price > 0 else getattr(a, "_cost_basis", 0.0)
            total_equity    += a._capital + a._position_eth * mark
            total_pnl       += a.total_pnl
            total_errors    += a.errors

        return {
            "total_agents":    len(agents),
            "by_status":       by_status,
            "by_strategy":     by_strategy,
            "total_capital_usd": round(total_capital, 2),
            "total_equity_usd":  round(total_equity, 2),
            "total_pnl_usd":     round(total_pnl, 2),
            "total_errors":      total_errors,
            "uptime_s":          round(time.time() - self._started, 1),
            "max_agents":        self._registry.MAX_AGENTS,
        }


# ── Module-level singleton ────────────────────────────────────────────────────
# Imported lazily by main.py after registry is available

def build_orchestrator(registry) -> SwarmOrchestrator:
    """Factory — called once during app startup."""
    return SwarmOrchestrator(registry)
