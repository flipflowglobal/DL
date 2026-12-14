"""
AUREON Autonomous Agent Loop — with cross-language fault-tolerant supervisor.

Architecture:
  - Supervisor manages Rust sidecars (dex-oracle :9001, tx-engine :9002)
  - ResilientPriceEngine provides layered price sourcing:
      Rust → Python async RPC → CoinGecko → nothing (cycle skipped)
  - A Rust crash never crashes Python; Python exceptions never stop Rust

Execution model:
  The loop books PAPER fills through engine.execution.executor.Executor
  against an engine.portfolio.Portfolio, priced from real market data:
    * arbitrage: only from live on-chain quotes (ArbitrageScanner), net of
      pool fees, price impact AND current gas cost;
    * mean reversion: the live reference price ± a 0.3 % fee.
  When no real price is available the cycle reports ``no_price`` and does
  nothing.  Results are persisted as JSON in intelligence.memory.

Start via POST /aureon/start?agent_id=AUREON
Stop  via POST /aureon/stop
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from intelligence.memory import memory
from engine.price_cache  import price_cache

load_dotenv()

logger = logging.getLogger("aureon.agent")

from config import cfg

CYCLE_INTERVAL = int(os.getenv("SCAN_INTERVAL",   "30"))
TRADE_SIZE_ETH = cfg.TRADE_SIZE_ETH
MIN_PROFIT_USD = cfg.MIN_PROFIT_USD

#: Fee + slippage applied to paper fills priced from a reference price.
PAPER_FEE = 0.003
#: Gas units for a two-swap arbitrage.
ARB_GAS_UNITS = 300_000

#: Keys in a ResilientPriceEngine price map that are not venue prices.
_NON_VENUE_KEYS = {"kalman_filtered"}
#: Venue preference when picking the reference price from a price map.
_PRICE_PREFERENCE = ("uniswap_v3", "sushiswap", "coingecko")


def select_reference_price(prices: Dict[str, Any]) -> Optional[float]:
    """Pick the reference ETH/USD price from a price-engine map (None if empty)."""
    if not prices:
        return None
    for key in _PRICE_PREFERENCE:
        v = prices.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            return float(v)
    for key in sorted(prices):
        if key in _NON_VENUE_KEYS:
            continue
        v = prices[key]
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            return float(v)
    return None


class AgentLoop:
    """
    Autonomous trading loop that runs as a background asyncio Task.

    Fully async — never blocks the FastAPI event loop.  Only one instance of
    run() may be active at a time: starting a new run supersedes (and the
    watchdog cancels) any previous one, so two loops never trade at once.
    """

    def __init__(self):
        self.running     = False
        self.cycle_count = 0
        self.agent_id: Optional[str] = None
        self.last_cycle_at: Optional[str] = None
        self._task: Optional[asyncio.Task] = None
        self._generation  = 0
        self._supervisor  = None
        self._price_engine = None
        self._kalman      = None
        self._filtered_price: float = 0.0

    # ── engine init ───────────────────────────────────────────────────────────

    def _init_kalman(self) -> None:
        """Lazy-initialise the IMM Kalman filter (soft-fail)."""
        try:
            from nexus_arb.kalman_filter import KalmanFilter
            self._kalman = KalmanFilter()
        except Exception:
            self._kalman = None

    async def _kalman_smooth(self, price: float) -> float:
        """Run one IMM-UKF update and return the smoothed price estimate."""
        if self._kalman is None:
            return price
        try:
            state = await self._kalman.update(float(price))
            self._filtered_price = state.price_est
            return state.price_est
        except Exception:
            return price

    @property
    def filtered_price(self) -> float:
        """Last Kalman-filtered price (0.0 before first update)."""
        return self._filtered_price

    @property
    def task(self) -> Optional[asyncio.Task]:
        """The asyncio Task currently executing run(), if any."""
        return self._task

    def _build_engine(self) -> dict:
        """Build engine modules (called once; synchronous import is OK at startup)."""
        from engine.market_data                  import MarketData
        from engine.portfolio                    import Portfolio
        from engine.risk_manager                 import RiskManager
        from engine.strategies.mean_reversion    import MeanReversionStrategy
        from engine.arbitrage.arbitrage_scanner  import ArbitrageScanner
        from engine.dex.liquidity_monitor        import LiquidityMonitor
        from engine.execution.executor           import Executor

        rpc = os.getenv("RPC_URL") or os.getenv("ETH_RPC")
        self._init_kalman()
        return {
            "market":    MarketData(),
            "portfolio": Portfolio(initial_usd=float(os.getenv("INITIAL_USD", "10000"))),
            "risk":      RiskManager(),
            "strategy":  MeanReversionStrategy(window=12, threshold=0.015),
            "arb":       ArbitrageScanner(rpc_url=rpc),
            "liquidity": LiquidityMonitor(),
            "executor":  Executor(),
        }

    # ── price acquisition ─────────────────────────────────────────────────────

    async def _fetch_price(self, market) -> Optional[float]:
        """Return a live ETH/USD price or None — never a static fallback."""
        if self._price_engine is not None:
            before = dict(self._price_engine.stats()) if hasattr(self._price_engine, "stats") else {}
            prices = await self._price_engine.get_prices()
            after = self._price_engine.stats() if hasattr(self._price_engine, "stats") else {}
            # Older engines returned a static map on total failure and only
            # counted it in fallback_hits — treat that as "no price".
            if after.get("fallback_hits", 0) > before.get("fallback_hits", 0):
                return None
            filtered = prices.get("kalman_filtered") if prices else None
            if isinstance(filtered, (int, float)) and filtered > 0:
                self._filtered_price = float(filtered)
            return select_reference_price(prices or {})
        price = await market.get_price_async()
        if price is None or price <= 0:
            return None
        await self._kalman_smooth(price)
        return float(price)

    async def _gas_cost_usd(self, arb, eth_price: float) -> Optional[float]:
        """Current gas cost of a two-swap arbitrage in USD (None if unknown)."""
        uni = getattr(arb, "_uni", None) or getattr(arb, "_sushi", None)
        w3 = getattr(uni, "w3", None)
        if w3 is None:
            return None
        try:
            loop = asyncio.get_running_loop()
            gas_price = await loop.run_in_executor(None, lambda: int(w3.eth.gas_price))
        except Exception as exc:
            logger.debug("gas price unavailable: %s", exc)
            return None
        return gas_price * ARB_GAS_UNITS / 1e18 * eth_price

    # ── async cycle ───────────────────────────────────────────────────────────

    async def _run_cycle_async(self, eng: dict, agent_id: str) -> dict:
        """
        Execute one paper-trading cycle — fully async.

        Step 1: Fetch a live ETH price (no static fallback).
        Step 2: Feed the mean-reversion strategy (every cycle, so its
                window stays continuous).
        Step 3: Scan live DEX quotes for a fee+gas-positive round trip.
        Step 4: Execute the arbitrage if it clears MIN_PROFIT_USD, else the
                mean-reversion signal, subject to RiskManager limits.
        """
        market    = eng["market"]
        portfolio = eng["portfolio"]
        risk      = eng["risk"]
        strategy  = eng["strategy"]
        arb       = eng["arb"]
        executor  = eng["executor"]

        price_cache.invalidate()
        eth_price = await self._fetch_price(market)
        if not eth_price:
            return {"status": "no_price", "action": "HOLD (no live price)", "mode": "paper"}

        if hasattr(portfolio, "mark"):
            portfolio.mark(eth_price)

        sig = strategy.signal(eth_price)          # always consume the price
        action = "HOLD"
        size = float(TRADE_SIZE_ETH)

        if size <= 0:
            action = "HOLD (TRADE_SIZE_ETH=0 — trading disabled)"
        else:
            equity_curve = portfolio.equity_values() if hasattr(portfolio, "equity_values") else None
            notional = size * eth_price

            def _allowed() -> bool:
                return risk.can_trade(position_value_usd=notional, equity_curve=equity_curve)

            opps = await arb.scan_async(eth_price)
            arb_done = False
            if opps:
                opp = opps[0]
                gas_usd = await self._gas_cost_usd(arb, eth_price)
                gross = opp["est_profit_pct"] / 100.0 * size * float(opp["buy_price"])
                if gas_usd is None:
                    action = "HOLD (arb found but gas price unavailable)"
                else:
                    est = gross - gas_usd
                    if est >= MIN_PROFIT_USD and _allowed():
                        # Paper round trip: buy on the cheap venue (gas folded
                        # into the effective buy price), sell on the rich one.
                        buy_px = float(opp["buy_price"]) + gas_usd / size
                        if executor.execute_buy(portfolio, buy_px, size):
                            executor.execute_sell(portfolio, float(opp["sell_price"]), size)
                            risk.record_trade()
                            action = (
                                f"ARB buy@{opp['buy_on']} sell@{opp['sell_on']} "
                                f"est_net=${est:.2f}"
                            )
                            arb_done = True
                    elif est < MIN_PROFIT_USD:
                        action = f"HOLD (arb net ${est:.2f} < min ${MIN_PROFIT_USD:.2f})"

            if not arb_done:
                if sig == "BUY" and _allowed():
                    if executor.execute_buy(portfolio, eth_price * (1 + PAPER_FEE), size):
                        risk.record_trade()
                        action = "BUY"
                elif sig == "SELL" and _allowed():
                    if executor.execute_sell(portfolio, eth_price * (1 - PAPER_FEE), size):
                        risk.record_trade()
                        action = "SELL"

        pe_stats = self._price_engine.stats() if self._price_engine else {}
        try:
            summary = portfolio.summary(mark_price=eth_price)
        except TypeError:
            summary = portfolio.summary()

        return {
            "status":      "ok",
            "mode":        "paper",
            "eth_price":   eth_price,
            "filtered_price": self._filtered_price or None,
            "signal":      sig,
            "action":      action,
            "portfolio":   summary,
            "cache_stats": price_cache.stats(),
            "price_engine": pe_stats,
            "sidecars": {
                "dex_ok": self._supervisor.dex_ok() if self._supervisor else False,
                "tx_ok":  self._supervisor.tx_ok()  if self._supervisor else False,
            },
        }

    # ── async run loop ────────────────────────────────────────────────────────

    async def run(self, agent_id: str) -> None:
        self._generation += 1
        my_generation = self._generation
        self._task = asyncio.current_task()
        self.agent_id = agent_id
        logger.info("Agent %s starting …", agent_id)
        supervisor = None
        price_engine = None
        await memory.init_db()

        try:
            # ── Start cross-language supervisor ────────────────────────────────
            try:
                from supervisor import Supervisor
                from engine.resilient_price_engine import ResilientPriceEngine
                supervisor = Supervisor()
                await supervisor.start()
                price_engine = ResilientPriceEngine(supervisor=supervisor)
                logger.info("Supervisor started — Rust sidecars managed")
            except Exception as exc:
                logger.warning("Supervisor unavailable (%s) — Python-only mode", exc)
                supervisor = None
                try:
                    from engine.resilient_price_engine import ResilientPriceEngine
                    price_engine = ResilientPriceEngine(supervisor=None)
                except Exception as exc2:
                    logger.debug("Fallback ResilientPriceEngine init failed: %s", exc2)
                    price_engine = None
            self._supervisor, self._price_engine = supervisor, price_engine

            # Build engine in executor (one-time synchronous import + init)
            loop = asyncio.get_running_loop()
            eng  = await loop.run_in_executor(None, self._build_engine)

            self.cycle_count = 0
            await memory.store(agent_id, "status",     "running")
            await memory.store(agent_id, "started_at", datetime.now(timezone.utc).isoformat())

            while self.running and self._generation == my_generation:
                self.cycle_count += 1
                ts = datetime.now(timezone.utc).isoformat()

                try:
                    result = await self._run_cycle_async(eng, agent_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    result = {"status": "error", "error": str(exc)}
                    logger.error("Cycle %d error: %s", self.cycle_count, exc)

                self.last_cycle_at = ts
                await asyncio.gather(
                    memory.store(agent_id, "last_cycle",  str(self.cycle_count)),
                    memory.store(agent_id, "last_run",    ts),
                    memory.store(agent_id, "last_result", json.dumps(result, default=str)),
                )

                price = result.get("eth_price")
                logger.info(
                    "[AUREON] %s cycle=%d %s eth=%s",
                    agent_id, self.cycle_count, result.get("action", result.get("status")),
                    f"${price:,.2f}" if isinstance(price, (int, float)) else "n/a",
                )

                await asyncio.sleep(CYCLE_INTERVAL)
        finally:
            superseded = self._generation != my_generation
            if not superseded:
                try:
                    await memory.store(agent_id, "status", "stopped")
                except Exception as exc:
                    logger.debug("could not persist stop status: %s", exc)
            logger.info("Agent %s stopped after %d cycles", agent_id, self.cycle_count)

            # ── Graceful shutdown of the sidecars / clients THIS run created ───
            if supervisor is not None:
                try:
                    await supervisor.stop()
                except Exception as exc:
                    logger.warning("Supervisor stop failed: %s", exc)
            if price_engine is not None:
                try:
                    await price_engine.close()
                except Exception as exc:
                    logger.debug("Price engine close failed: %s", exc)
            if self._supervisor is supervisor:
                self._supervisor = None
            if self._price_engine is price_engine:
                self._price_engine = None
            if self._task is asyncio.current_task():
                self._task = None

    async def restart(self, agent_id: Optional[str] = None, timeout: float = 10.0) -> asyncio.Task:
        """
        Cancel any active run() and start a fresh one.

        Guarantees at most one run() is trading: the previous task is
        cancelled and awaited (bounded by *timeout*) before the new task is
        created, and the generation counter makes a straggler exit on its
        next loop check even if it ignored cancellation.
        """
        agent_id = agent_id or self.agent_id or "AUREON"
        old = self._task
        self._generation += 1           # supersede any straggler
        if old is not None and not old.done():
            old.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(old), timeout=timeout)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        self.running = True
        task = asyncio.create_task(self.run(agent_id), name="aureon-agent-loop")
        self._task = task
        return task


loop = AgentLoop()
