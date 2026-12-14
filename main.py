"""
main.py — AUREON FastAPI entry-point.

Exposes HTTP endpoints for controlling the autonomous agent loop,
querying persisted memory, and health-checking the system.

Run:
    uvicorn main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, Dict, List as TypingList, Optional

# ── uvloop: 2-4x faster event loop (Linux/macOS only) ─────────────────────────
try:
    import uvloop
    asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
except (ImportError, AttributeError):
    pass  # uvloop not available (Windows / Android) — falls back to asyncio

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from intelligence.memory import memory
from intelligence.autonomy import loop
from intelligence.trading_agent import (
    TradingAgentConfig,
    Strategy,
    Chain,
    Token,
    registry,
)

# ── Hot-swap controller ───────────────────────────────────────────────────────
try:
    from hotswap import HotSwapController
    _hotswap_ctl = HotSwapController(poll_interval_s=2.0)
    _HOTSWAP_AVAILABLE = True
except Exception:
    _hotswap_ctl = None  # type: ignore[assignment]
    _HOTSWAP_AVAILABLE = False

# ── Watchdog legion ───────────────────────────────────────────────────────────
try:
    from watchdog.kernel    import kernel as _watchdog_kernel
    from watchdog.event_bus import event_bus as _watchdog_bus
    from watchdog.dashboard import router as _watchdog_router, _capture_event
    _WATCHDOG_AVAILABLE = True
except Exception:
    _WATCHDOG_AVAILABLE = False
    _watchdog_kernel = None  # type: ignore[assignment]
    _watchdog_bus    = None  # type: ignore[assignment]
    _watchdog_router = None  # type: ignore[assignment]

# ── Revenue system (RPC health monitor + on-chain revenue ledger) ─────────────
import os as _os_rev
from datetime import datetime as _dt_rev, timezone as _tz_rev

_REPO_DIR = _os_rev.path.dirname(_os_rev.path.abspath(__file__))

try:
    from revenue_system import (
        ChainMonitor        as _ChainMonitor,
        get_daily_summary   as _revenue_daily_summary,
        get_total_net_profit as _revenue_total_net,
    )
    _REVENUE_AVAILABLE = True
except Exception:
    _REVENUE_AVAILABLE = False
    _ChainMonitor = None  # type: ignore[assignment]

# ── DL_SYSTEM multi-agent orchestrator ────────────────────────────────────────
try:
    from DL_SYSTEM.core.orchestrator import Orchestrator as _DLOrchestrator
    _DLSYSTEM_AVAILABLE = True
except Exception:
    _DLSYSTEM_AVAILABLE = False
    _DLOrchestrator = None  # type: ignore[assignment]

logger = logging.getLogger("aureon.main")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

# ── Module-level task tracking ────────────────────────────────────────────────
_agent_task: asyncio.Task | None = None
_revenue_monitor_task: asyncio.Task | None = None
_dlsystem_task: asyncio.Task | None = None

# DL_SYSTEM orchestrator run state (surfaced at GET /dlsystem/status)
_dlsystem_state: dict = {"cycles": 0, "last_cycle_at": None, "last_error": None}


def _flag_enabled(name: str, default: str = "true") -> bool:
    return _os_rev.getenv(name, default).lower() in ("1", "true", "yes", "on")


async def _revenue_monitor_loop(interval: float) -> None:
    """Run the multi-chain RPC health monitor forever (records to revenue DB)."""
    try:
        monitor = _ChainMonitor(base_dir=_REPO_DIR, interval=interval)
        await monitor.run(interval=interval)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — daemon must never crash the app
        logger.warning("Revenue chain monitor stopped (non-fatal): %s", exc)


async def _dlsystem_loop(interval: float) -> None:
    """Run the DL_SYSTEM orchestrator cycle periodically in a worker thread."""
    orch = _DLOrchestrator()
    while True:
        try:
            await asyncio.to_thread(orch.run_cycle)
            _dlsystem_state["cycles"] += 1
            _dlsystem_state["last_cycle_at"] = _dt_rev.now(_tz_rev.utc).isoformat()
            _dlsystem_state["last_error"] = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — one bad cycle must not kill the loop
            _dlsystem_state["last_error"] = str(exc)
            logger.warning("DL_SYSTEM cycle error (non-fatal): %s", exc)
        await asyncio.sleep(interval)


# --------------------------------------------------
# REQUEST / RESPONSE MODELS
# --------------------------------------------------

class CreateAgentRequest(BaseModel):
    """Body for POST /agents — create a new multi-strategy trading agent."""
    name:            str     = Field("Agent",         description="Human-readable agent name")
    strategy:        Strategy = Field(Strategy.ARB,   description="Trading strategy")
    chain:           Chain    = Field(Chain.ETHEREUM,  description="Target blockchain")
    token:           Token    = Field(Token.ETH,       description="Primary token to trade")
    initial_capital: float   = Field(10_000.0,        ge=0, description="Starting capital in USD")
    trade_size_eth:  float   = Field(0.05,            gt=0, le=100, description="Max trade size (ETH per cycle)")
    min_profit_usd:  float   = Field(2.0,             ge=0, description="Min estimated profit to trade")
    scan_interval:   int     = Field(30,              gt=0, le=3600, description="Seconds between cycles")
    dry_run:         bool    = Field(True,             description="Dry run — no real transactions")
    private_key:     Optional[str] = Field(None,      description="Hex private key; auto-generated if omitted")
    rpc_url:         Optional[str] = Field(None,      description="Override RPC URL")


class BatchCreateRequest(BaseModel):
    """Body for POST /agents/batch — create multiple agents at once."""
    agents: TypingList[CreateAgentRequest] = Field(
        ..., description="List of agent configs to create (max 10 per batch)"
    )


class PatchAgentRequest(BaseModel):
    """Body for PATCH /agents/{id} — update mutable agent config fields."""
    min_profit_usd: Optional[float] = Field(None, ge=0, description="New min profit threshold")
    scan_interval:  Optional[int]   = Field(None, gt=0, le=3600, description="New scan interval in seconds")
    dry_run:        Optional[bool]  = Field(None, description="Toggle dry-run mode")


# --------------------------------------------------
# LIFESPAN — replaces deprecated @app.on_event
# --------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize DB, start watchdog legion, shut everything down cleanly."""
    # ── DB ──────────────────────────────────────────────────────────────────
    await memory.init_db()
    logger.info("Memory database initialized")

    # ── Watchdog legion ──────────────────────────────────────────────────────
    if _WATCHDOG_AVAILABLE:
        try:
            _watchdog_bus.subscribe(_capture_event)          # feed dashboard event buffer
            await _watchdog_kernel.start()                   # spawn all agents + mind
            logger.info("Watchdog legion online (%d agents)", len(_watchdog_kernel.registry))
        except Exception as exc:
            logger.error("Watchdog failed to start (non-fatal): %s", exc)
    else:
        logger.warning("Watchdog unavailable — system running without self-healing")

    # ── Hot-swap watcher ─────────────────────────────────────────────────────
    if _HOTSWAP_AVAILABLE and _hotswap_ctl:
        try:
            _hotswap_ctl.start()
            logger.info("Hot-swap controller online (%d targets)", len(_hotswap_ctl._targets))
        except Exception as exc:
            logger.warning("Hot-swap watcher failed to start (non-fatal): %s", exc)

    # ── Revenue chain monitor (RPC health across 6 chains → revenue DB) ──────
    global _revenue_monitor_task, _dlsystem_task
    if _REVENUE_AVAILABLE and _flag_enabled("REVENUE_MONITOR_ENABLED"):
        try:
            _rev_interval = float(_os_rev.getenv("REVENUE_MONITOR_INTERVAL", "60"))
            _revenue_monitor_task = asyncio.create_task(_revenue_monitor_loop(_rev_interval))
            logger.info("Revenue chain monitor online (interval=%.0fs)", _rev_interval)
        except Exception as exc:
            logger.warning("Revenue chain monitor failed to start (non-fatal): %s", exc)
    elif not _REVENUE_AVAILABLE:
        logger.info("revenue_system unavailable — chain monitor not started")

    # ── DL_SYSTEM multi-agent orchestrator (periodic cycles) ─────────────────
    if _DLSYSTEM_AVAILABLE and _flag_enabled("DLSYSTEM_ENABLED"):
        try:
            _dl_interval = float(_os_rev.getenv("DLSYSTEM_INTERVAL", "600"))
            _dlsystem_task = asyncio.create_task(_dlsystem_loop(_dl_interval))
            logger.info("DL_SYSTEM orchestrator online (interval=%.0fs)", _dl_interval)
        except Exception as exc:
            logger.warning("DL_SYSTEM failed to start (non-fatal): %s", exc)
    elif not _DLSYSTEM_AVAILABLE:
        logger.info("DL_SYSTEM unavailable — orchestrator not started")

    logger.info("Cognitive system online — multi-agent registry ready")
    yield

    # ── Teardown ─────────────────────────────────────────────────────────────
    loop.running = False
    for _bg_task in (_agent_task, _revenue_monitor_task, _dlsystem_task):
        if _bg_task is not None:
            _bg_task.cancel()
            try:
                await _bg_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    if _WATCHDOG_AVAILABLE and _watchdog_kernel:
        try:
            await _watchdog_kernel.stop()
            logger.info("Watchdog legion shut down")
        except Exception as exc:
            logger.warning("Watchdog shutdown error (non-fatal): %s", exc)

    if _HOTSWAP_AVAILABLE and _hotswap_ctl:
        _hotswap_ctl.stop()

    await memory.close()


# ── Application ────────────────────────────────────────────────────────────────

app = FastAPI(
    title="AUREON Cognitive System",
    description=(
        "Autonomous multi-strategy trading agent platform with self-healing "
        "watchdog legion and shared-mind cross-agent synchronization. "
        "Algorithms: Bellman-Ford, PPO, CMA-ES, Thompson Sampling, UKF."
    ),
    version="3.0",
    lifespan=lifespan,
)

# ── Mount watchdog dashboard at /watchdog ─────────────────────────────────────
if _WATCHDOG_AVAILABLE and _watchdog_router is not None:
    app.include_router(_watchdog_router)
    logger.info("Watchdog dashboard mounted at /watchdog")



# ── Watchdog helpers ──────────────────────────────────────────────────────────

def _notify_trade_watchdog(expected_running: bool) -> None:
    """Tell the TradeLoopAgent whether the loop is *supposed* to be running."""
    if not _WATCHDOG_AVAILABLE or not _watchdog_kernel:
        return
    agent = _watchdog_kernel.registry.get("trade:aureon-loop")
    if agent and hasattr(agent, "set_expected_running"):
        try:
            agent.set_expected_running(expected_running)
        except Exception:
            pass


# ── Endpoints ──────────────────────────────────────────────────────────────────

@app.get("/", summary="System identity")
async def root() -> dict:
    """Return system name and current run-state."""
    return {
        "system": "AUREON",
        "status": "running",
        "version": "3.0",
        "agents_active": registry.count(),
    }


@app.get("/health", summary="Health check")
async def health() -> dict:
    """
    Liveness probe — 200 if the server is up.
    Reports dependency health: database, watchdog, hotswap, price feed.
    """
    result: dict = {"status": "ok", "version": "3.0"}

    # Database health
    try:
        await memory.init_db()
        result["database"] = "ok"
    except Exception as exc:
        result["database"] = f"error: {exc}"
        result["status"] = "degraded"

    # Watchdog state
    if _WATCHDOG_AVAILABLE and _watchdog_kernel and _watchdog_kernel._started:
        snap = _watchdog_kernel.health_snapshot()
        mind = snap.get("mind", {})
        result["watchdog"] = {
            "state":          mind.get("overall_state", "unknown"),
            "agents":         snap.get("total_agents", 0),
            "criticals":      snap.get("critical_events", 0),
            "heals":          snap.get("heals_performed", 0),
        }
    else:
        result["watchdog"] = {"state": "unavailable"}

    # Hotswap state
    result["hotswap"] = "online" if (_HOTSWAP_AVAILABLE and _hotswap_ctl) else "unavailable"

    # Price feed health (quick check)
    try:
        from engine.price_cache import price_cache
        cached_price = price_cache.peek()
        result["price_feed"] = "cached" if cached_price is not None else "cold_start"
    except Exception:
        result["price_feed"] = "unavailable"

    return result


@app.get("/status", summary="Agent loop status")
async def status() -> dict:
    """Return whether the autonomous agent loop is currently active."""
    result: dict = {
        "agent_loop_running": loop.running,
        "multi_agent_count":  registry.count(),
        "strategies":         [s.value for s in Strategy],
        "chains":             [c.value for c in Chain],
        "tokens":             [t.value for t in Token],
    }
    if _WATCHDOG_AVAILABLE and _watchdog_kernel and _watchdog_kernel._started:
        result["watchdog_online"]  = True
        result["watchdog_agents"]  = len(_watchdog_kernel.registry)
        result["mind_state"]       = _watchdog_kernel.mind.global_snapshot().get("overall_state")
    else:
        result["watchdog_online"] = False
    return result


# --------------------------------------------------
# LEGACY AGENT START / STOP (backward compat)
# --------------------------------------------------

@app.post("/aureon/start", summary="Start the agent loop")
async def start_aureon_agent(agent_id: str) -> JSONResponse:
    """
    Launch the autonomous trading/reasoning loop for *agent_id*.

    Returns 409 if the loop is already running.
    """
    global _agent_task

    if not agent_id or not agent_id.strip():
        raise HTTPException(status_code=422, detail="agent_id must be a non-empty string")

    if loop.running:
        raise HTTPException(
            status_code=409,
            detail="Agent loop is already running. POST /aureon/stop first.",
        )
    if _agent_task is not None and not _agent_task.done():
        # stop was requested but the previous loop has not finished its
        # current cycle yet — starting now would run two loops concurrently
        raise HTTPException(
            status_code=409,
            detail="Previous agent loop is still shutting down. Retry shortly.",
        )

    loop.running = True
    _agent_task = asyncio.create_task(loop.run(agent_id))
    logger.info("Agent loop started for agent_id=%s", agent_id)

    # Inform the watchdog that the loop is now intentionally running
    _notify_trade_watchdog(expected_running=True)

    return JSONResponse(
        status_code=200,
        content={"status": "agent started", "agent_id": agent_id},
    )


@app.post("/aureon/stop", summary="Stop the agent loop")
async def stop_aureon_agent() -> JSONResponse:
    """Signal the autonomous loop to halt after its current iteration."""
    if not loop.running:
        return JSONResponse(
            status_code=200,
            content={"status": "agent was not running"},
        )

    loop.running = False
    logger.info("Agent loop stop requested")

    # Inform the watchdog the loop is now intentionally stopped
    _notify_trade_watchdog(expected_running=False)

    return JSONResponse(
        status_code=200,
        content={"status": "agent stopped"},
    )


# --------------------------------------------------
# MULTI-AGENT API
# --------------------------------------------------

@app.post("/agents", status_code=201)
async def create_agent(req: CreateAgentRequest) -> Dict[str, Any]:
    """
    Create a new trading agent.

    - Automatically generates an Ethereum wallet unless `private_key` is supplied.
    - Returns wallet address, agent ID, and full config.
    - Agent is NOT started automatically — call POST /agents/{id}/start to run it.
    """
    config = TradingAgentConfig(
        name            = req.name,
        strategy        = req.strategy,
        chain           = req.chain,
        token           = req.token,
        initial_capital = req.initial_capital,
        trade_size_eth  = req.trade_size_eth,
        min_profit_usd  = req.min_profit_usd,
        scan_interval   = req.scan_interval,
        dry_run         = req.dry_run,
        private_key     = req.private_key,
        rpc_url         = req.rpc_url,
    )
    try:
        agent = registry.create(config)
    except RuntimeError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except ValueError as exc:  # e.g. malformed private_key
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        "agent_id":       agent.id,
        "name":           agent.config.name,
        "strategy":       agent.config.strategy.value,
        "chain":          agent.config.chain.value,
        "token":          agent.config.token.value,
        "wallet_address": agent.wallet["address"],
        "dry_run":        agent.config.dry_run,
        "status":         agent.status.value,
        "message":        "Agent created. Call POST /agents/{id}/start to begin trading.",
    }


@app.get("/agents")
async def list_agents() -> Dict[str, Any]:
    """List all registered agents with summary metrics."""
    return {
        "count":  registry.count(),
        "agents": registry.list_all(),
    }


@app.get("/agents/{agent_id}")
async def get_agent(agent_id: str) -> Dict[str, Any]:
    """Get full details for a specific agent."""
    agent = registry.get(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent {agent_id!r} not found")
    return agent.to_dict()


@app.post("/agents/{agent_id}/start")
async def start_agent(agent_id: str) -> Dict[str, Any]:
    """Start a trading agent's autonomous loop."""
    try:
        agent = await registry.start(agent_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {
        "agent_id": agent.id,
        "status":   agent.status.value,
        "message":  "Agent started",
    }


@app.post("/agents/{agent_id}/stop")
async def stop_agent(agent_id: str) -> Dict[str, Any]:
    """Stop a running agent gracefully."""
    try:
        agent = await registry.stop(agent_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {
        "agent_id":    agent.id,
        "status":      agent.status.value,
        "cycle_count": agent.cycle_count,
        "message":     "Agent stopped",
    }


@app.post("/agents/{agent_id}/reset")
async def reset_agent(agent_id: str) -> Dict[str, Any]:
    """Reset a stopped/error agent back to idle with zeroed metrics."""
    agent = registry.get(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent {agent_id!r} not found")
    await agent.reset()
    return {
        "agent_id": agent.id,
        "status":   agent.status.value,
        "message":  "Agent reset to initial state",
    }


@app.get("/agents/{agent_id}/performance")
async def agent_performance(agent_id: str) -> Dict[str, Any]:
    """
    Get detailed performance metrics for an agent:
    PnL, ROI, drawdown, trade count, current position, and last cycle result.
    """
    agent = registry.get(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent {agent_id!r} not found")
    return agent.performance()


@app.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(agent_id: str) -> None:
    """Stop and remove an agent from the registry."""
    agent = registry.get(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent {agent_id!r} not found")
    await registry.stop(agent_id)
    registry.remove(agent_id)


# --------------------------------------------------
# PATCH AGENT — update mutable config fields
# --------------------------------------------------

@app.patch("/agents/{agent_id}")
async def patch_agent(agent_id: str, req: PatchAgentRequest) -> Dict[str, Any]:
    """Update mutable fields on an existing agent (no restart required)."""
    agent = registry.get(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent {agent_id!r} not found")
    if req.min_profit_usd is not None:
        agent.config.min_profit_usd = req.min_profit_usd
    if req.scan_interval is not None:
        agent.config.scan_interval = req.scan_interval
    if req.dry_run is not None:
        agent.config.dry_run = req.dry_run
    return agent.to_dict()


# --------------------------------------------------
# BATCH CREATE
# --------------------------------------------------

@app.post("/agents/batch", status_code=201)
async def batch_create_agents(req: BatchCreateRequest) -> Dict[str, Any]:
    """
    Create up to 10 agents in a single request.

    Returns a list of created agent summaries and any errors.
    """
    if len(req.agents) > 10:
        raise HTTPException(status_code=400, detail="Max 10 agents per batch")

    created = []
    errors  = []
    for agent_req in req.agents:
        try:
            config = TradingAgentConfig(
                name            = agent_req.name,
                strategy        = agent_req.strategy,
                chain           = agent_req.chain,
                token           = agent_req.token,
                initial_capital = agent_req.initial_capital,
                trade_size_eth  = agent_req.trade_size_eth,
                min_profit_usd  = agent_req.min_profit_usd,
                scan_interval   = agent_req.scan_interval,
                dry_run         = agent_req.dry_run,
                private_key     = agent_req.private_key,
                rpc_url         = agent_req.rpc_url,
            )
            agent = registry.create(config)
            created.append({
                "agent_id":       agent.id,
                "name":           agent.config.name,
                "strategy":       agent.config.strategy.value,
                "wallet_address": agent.wallet["address"],
            })
        except (RuntimeError, ValueError) as exc:
            errors.append({"name": agent_req.name, "error": str(exc) or type(exc).__name__})

    return {"created": created, "errors": errors, "count": len(created)}


# --------------------------------------------------
# SWARM ENDPOINTS
# --------------------------------------------------

@app.get("/swarm/consensus")
async def swarm_consensus() -> Dict[str, Any]:
    """Aggregate consensus signal from all running agents."""
    from intelligence.swarm_orchestrator import build_orchestrator
    orch = build_orchestrator(registry)
    return orch.consensus()


@app.get("/swarm/metrics")
async def swarm_metrics() -> Dict[str, Any]:
    """Return swarm-wide metrics: agent counts, PnL, status breakdown."""
    from intelligence.swarm_orchestrator import build_orchestrator
    orch = build_orchestrator(registry)
    return orch.metrics()


@app.post("/swarm/start")
async def swarm_start(strategy: Optional[str] = None) -> Dict[str, Any]:
    """Start all idle agents (optionally filtered by strategy)."""
    from intelligence.swarm_orchestrator import build_orchestrator
    orch = build_orchestrator(registry)
    started = await orch.broadcast_start(strategy_filter=strategy)
    return {"started": started, "count": len(started)}


@app.post("/swarm/stop")
async def swarm_stop(strategy: Optional[str] = None) -> Dict[str, Any]:
    """Stop all running agents (optionally filtered by strategy)."""
    from intelligence.swarm_orchestrator import build_orchestrator
    orch = build_orchestrator(registry)
    stopped = await orch.broadcast_stop(strategy_filter=strategy)
    return {"stopped": stopped, "count": len(stopped)}


# --------------------------------------------------
# REGISTRY PERSISTENCE
# --------------------------------------------------

@app.post("/registry/save")
async def save_registry(path: str = "vault/registry.json") -> Dict[str, Any]:
    """Persist all agent snapshots to disk."""
    import os
    base_dir  = os.path.abspath(os.path.join(os.path.dirname(__file__), "vault"))
    full_path = os.path.abspath(os.path.join(os.path.dirname(__file__), path))
    if not full_path.startswith(base_dir + os.sep) and full_path != base_dir:
        raise HTTPException(status_code=400, detail="Path must be inside the vault directory")
    registry.save_registry(full_path)
    return {"saved": registry.count(), "path": path}


@app.post("/registry/load")
async def load_registry_endpoint(path: str = "vault/registry.json") -> Dict[str, Any]:
    """Restore agents from a saved snapshot file."""
    import os
    base_dir  = os.path.abspath(os.path.join(os.path.dirname(__file__), "vault"))
    full_path = os.path.abspath(os.path.join(os.path.dirname(__file__), path))
    if not full_path.startswith(base_dir + os.sep) and full_path != base_dir:
        raise HTTPException(status_code=400, detail="Path must be inside the vault directory")
    count = registry.load_registry(full_path)
    return {"loaded": count, "total_agents": registry.count()}


# --------------------------------------------------
# WALLET GENERATION ENDPOINT
# --------------------------------------------------

@app.post("/wallet/generate")
async def generate_wallet_endpoint() -> Dict[str, str]:
    """
    Generate a fresh Ethereum wallet (address + private key).

    ⚠️  The private key is returned once — store it securely.
    """
    from intelligence.trading_agent import generate_wallet
    wallet = generate_wallet()
    return {
        "address":     wallet["address"],
        "private_key": wallet["private_key"],
        "warning":     "Store the private key securely. It is never stored server-side.",
    }


# --------------------------------------------------
# STRATEGIES / CHAINS / TOKENS DISCOVERY ENDPOINTS
# --------------------------------------------------

@app.get("/strategies")
async def list_strategies() -> Dict[str, Any]:
    """List all available trading strategies with descriptions."""
    return {
        "strategies": {
            "arb":            "Bellman-Ford multi-hop DEX arbitrage",
            "ppo":            "PPO reinforcement-learning actor-critic policy",
            "mean_reversion": "CMA-ES optimised mean-reversion signal",
            "flash_loan":     "Thompson Sampling DEX routing with Aave V3 flash loans",
            "adaptive":       "UKF Kalman price filter + Thompson Sampling bandit routing",
        }
    }


@app.get("/chains")
async def list_chains() -> Dict[str, Any]:
    """List all supported blockchains with chain IDs."""
    from intelligence.trading_agent import CHAIN_META
    return {"chains": CHAIN_META}


@app.get("/tokens")
async def list_tokens() -> Dict[str, Any]:
    """List all supported tokens."""
    return {
        "tokens": [t.value for t in Token],
        "descriptions": {
            "ETH":   "Ethereum (native)",
            "USDC":  "USD Coin (stablecoin)",
            "WBTC":  "Wrapped Bitcoin",
            "ARB":   "Arbitrum governance token",
            "MATIC": "Polygon native token",
        },
    }


# ── Memory endpoints ────────────────────────────────────────────────────────────

@app.get("/memory/{agent_id}", summary="List all memory keys for an agent")
async def list_memory(agent_id: str) -> dict:
    """Return all key→value pairs stored for *agent_id*."""
    if not agent_id or not agent_id.strip():
        raise HTTPException(status_code=422, detail="agent_id must be a non-empty string")

    data = await memory.all(agent_id)
    return {"agent_id": agent_id, "entries": data}


@app.get("/memory/{agent_id}/{key}", summary="Read a single memory value")
async def get_memory(agent_id: str, key: str) -> dict:
    """
    Return the stored value for (agent_id, key).

    Returns ``{"value": null}`` when the key does not exist.
    """
    value = await memory.retrieve(agent_id, key)
    return {"agent_id": agent_id, "key": key, "value": value}


@app.delete("/memory/{agent_id}/{key}", summary="Delete a memory entry")
async def delete_memory(agent_id: str, key: str) -> dict:
    """Delete a single persisted key for *agent_id*."""
    await memory.delete(agent_id, key)
    return {"agent_id": agent_id, "key": key, "deleted": True}


@app.delete("/memory/{agent_id}", summary="Clear all memory for an agent")
async def clear_memory(agent_id: str) -> dict:
    """Remove every persisted key for *agent_id*."""
    await memory.clear(agent_id)
    return {"agent_id": agent_id, "cleared": True}


# --------------------------------------------------
# REVENUE SYSTEM  (on-chain revenue ledger + RPC health)
# --------------------------------------------------

@app.get("/revenue/summary", summary="Daily on-chain revenue aggregates")
async def revenue_summary(date: Optional[str] = None) -> dict:
    """Aggregated revenue for a day (default today) from the revenue DB."""
    if not _REVENUE_AVAILABLE:
        raise HTTPException(status_code=503, detail="revenue_system unavailable")
    try:
        rows = await asyncio.to_thread(_revenue_daily_summary, _REPO_DIR, date)
    except ValueError:
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")
    if rows is None:
        raise HTTPException(status_code=503, detail="revenue database unreadable")
    return {"date": date or _dt_rev.now(_tz_rev.utc).date().isoformat(), "rows": rows}


@app.get("/revenue/total", summary="Total net profit (all time)")
async def revenue_total(chain: Optional[str] = None, project: Optional[str] = None) -> dict:
    """Total net profit across all recorded trades, optionally filtered."""
    if not _REVENUE_AVAILABLE:
        raise HTTPException(status_code=503, detail="revenue_system unavailable")
    total = await asyncio.to_thread(_revenue_total_net, _REPO_DIR, chain, project)
    if total is None:
        raise HTTPException(status_code=503, detail="revenue database unreadable")
    return {"chain": chain, "project": project, "net_profit_usd": total}


@app.get("/revenue/chains", summary="Live RPC health across monitored chains")
async def revenue_chains() -> dict:
    """On-demand health probe of all monitored chains (also records a sample)."""
    if not _REVENUE_AVAILABLE or _ChainMonitor is None:
        raise HTTPException(status_code=503, detail="revenue_system unavailable")
    monitor = _ChainMonitor(base_dir=_REPO_DIR)
    results = await monitor.check_all()
    return {
        "monitor_running": _revenue_monitor_task is not None and not _revenue_monitor_task.done(),
        "chains": [
            {
                "chain":        r.chain,
                "status":       r.status,
                "block_number": r.block_number,
                "latency_ms":   r.latency_ms,
                "error":        r.error,
            }
            for r in results
        ],
    }


# --------------------------------------------------
# DL_SYSTEM  (multi-agent orchestrator)
# --------------------------------------------------

@app.get("/dlsystem/status", summary="DL_SYSTEM orchestrator status")
async def dlsystem_status() -> dict:
    """Report whether the DL_SYSTEM orchestrator loop is running and its cadence."""
    return {
        "available": _DLSYSTEM_AVAILABLE,
        "running":   _dlsystem_task is not None and not _dlsystem_task.done(),
        **_dlsystem_state,
    }


# ── Serve compiled React frontend (mounted at the end to prevent shadowing API routes) ──
import os as _os
_FRONTEND_DIST = _os.path.join(_os.path.dirname(__file__), "frontend", "dist")
if _os.path.isdir(_FRONTEND_DIST):
    app.mount("/", StaticFiles(directory=_FRONTEND_DIST, html=True), name="frontend")
    logger.info("Frontend SPA mounted from %s", _FRONTEND_DIST)

