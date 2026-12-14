"""
intelligence/trading_agent.py
==============================

Multi-strategy *paper-trading* agent with automatic wallet generation.

Each TradingAgent instance:
  - Generates (or accepts) its own Ethereum wallet on creation
  - Runs one of five strategies: arb, ppo, mean_reversion, flash_loan, adaptive
  - Uses the appropriate advanced algorithm for its strategy
  - Supports multiple chains: ethereum, arbitrum, polygon, bsc, base
  - Targets a configurable token: ETH, USDC, WBTC, ARB, MATIC
  - Exposes full async lifecycle: start / stop / cycle / performance
  - Is fully serialisable to dict for API responses

Execution model (read this)
---------------------------
TradingAgent never signs or broadcasts transactions.  Every fill is a
*paper* fill booked against an in-memory account, priced from REAL market
data:

  * Reference price  — CoinGecko simple-price (shared TTL cache across agents).
  * DEX quotes       — on-chain Uniswap V3 Quoter + SushiSwap Router
                       ``getAmountsOut`` (ETH on Ethereum mainnet only, needs
                       an RPC URL and web3).  Quotes are WETH→USDC sell
                       quotes that already include the pool fee.

If real data is unavailable the cycle is skipped and reported as such; the
agent never substitutes static or random prices, never invents spreads, and
never books profit it could not have observed.  Every cycle result carries
``"mode": "paper"``.  ``dry_run=False`` does NOT enable live trading here —
live execution lives in engine/execution (swap_executor / web3_executor).

Strategy → Algorithm mapping
-----------------------------
  arb            → BellmanFordArb  (negative-cycle search over live DEX quotes)
  ppo            → TradingPolicy   (PPO actor-critic, rollout-batched updates)
  mean_reversion → CMAES           (CMA-ES tunes window/threshold/size on a
                                    fee-aware backtest of observed prices)
  flash_loan     → ThompsonSampling (bandit over DEX venues; reward = whether
                                    the routed flash-arb cleared all costs)
  adaptive       → UKF + Thompson  (Kalman drift signal + execution-venue bandit)
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Any, Deque, Dict, List, Optional, Tuple

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:
    np = None  # type: ignore[assignment]
    _HAS_NUMPY = False

logger = logging.getLogger("aureon.trading_agent")

# ── Enumerations ──────────────────────────────────────────────────────────────


class Strategy(str, Enum):
    ARB             = "arb"             # Bellman-Ford multi-hop arbitrage
    PPO             = "ppo"             # PPO reinforcement-learning policy
    MEAN_REVERSION  = "mean_reversion"  # CMA-ES parameter-optimised mean-reversion
    FLASH_LOAN      = "flash_loan"      # Thompson Sampling DEX routing + flash borrow
    ADAPTIVE        = "adaptive"        # UKF price filter + bandit DEX selection


class Chain(str, Enum):
    ETHEREUM = "ethereum"
    ARBITRUM = "arbitrum"
    POLYGON  = "polygon"
    BSC      = "bsc"
    BASE     = "base"


class Token(str, Enum):
    ETH   = "ETH"
    USDC  = "USDC"
    WBTC  = "WBTC"
    ARB   = "ARB"
    MATIC = "MATIC"


class AgentStatus(str, Enum):
    IDLE     = "idle"
    RUNNING  = "running"
    STOPPED  = "stopped"
    ERROR    = "error"


# ── Chain meta ────────────────────────────────────────────────────────────────
# Keyed by the plain string value so JSON serialisation and lookups by either
# the enum member or its value behave identically.

CHAIN_META: Dict[str, Dict[str, Any]] = {
    Chain.ETHEREUM.value: {"chain_id": 1,     "native": "ETH",   "explorer": "https://etherscan.io"},
    Chain.ARBITRUM.value: {"chain_id": 42161, "native": "ETH",   "explorer": "https://arbiscan.io"},
    Chain.POLYGON.value:  {"chain_id": 137,   "native": "MATIC", "explorer": "https://polygonscan.com"},
    Chain.BSC.value:      {"chain_id": 56,    "native": "BNB",   "explorer": "https://bscscan.com"},
    Chain.BASE.value:     {"chain_id": 8453,  "native": "ETH",   "explorer": "https://basescan.org"},
}

AAVE_V3_POOLS: Dict[str, str] = {
    Chain.ETHEREUM.value: "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2",
    Chain.ARBITRUM.value: "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
    Chain.POLYGON.value:  "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
    Chain.BASE.value:     "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5",
}

# ── Cost model constants ──────────────────────────────────────────────────────

#: Fee + slippage charged on every paper fill priced from the CoinGecko
#: reference price (a 0.3 % DEX pool fee).
PAPER_FEE = 0.003

#: Pool fee assumed when converting a WETH→USDC *sell* quote into a USDC→WETH
#: *buy* cost.  The quotes already contain one fee; a buy costs roughly
#: ``quote / (1 - fee)**2``.  Using the 0.3 % tier is conservative for Uniswap
#: (its best tier may be 0.05 %), so opportunities are under-, never over-stated.
DEX_FEE: Dict[str, float] = {"uniswap_v3": 0.003, "sushiswap": 0.003}
_DEFAULT_DEX_FEE = 0.003

#: Flash-loan premium.  Aave V3 charges at most this (0.09 % was the V2 rate;
#: V3 pools charge ≤ 0.09 %), so using it is conservative.
FLASH_LOAN_PREMIUM = 0.0009

#: Gas units for a two-swap arbitrage and for a flash-loan wrapped arbitrage.
ARB_GAS_UNITS   = 300_000
FLASH_GAS_UNITS = 450_000

#: Relative per-cycle drift (UKF velocity × dt / price) that triggers ADAPTIVE trades.
ADAPTIVE_DRIFT_THRESHOLD = 0.001

#: Rollout length for PPO updates (single-step updates carry no advantage signal).
PPO_ROLLOUT = 16

#: Shared reference-price cache TTL (seconds).
PRICE_TTL = float(os.getenv("AGENT_PRICE_TTL", "15"))

_COINGECKO_IDS: Dict[str, str] = {
    Token.ETH.value:   "ethereum",
    Token.USDC.value:  "usd-coin",
    Token.WBTC.value:  "wrapped-bitcoin",
    Token.ARB.value:   "arbitrum",
    Token.MATIC.value: "matic-network",
}

_EPS = 1e-12


# ── Shared reference-price cache ──────────────────────────────────────────────


class _SharedPriceCache:
    """Thread-safe per-asset TTL cache so N agents make one HTTP call per TTL."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: Dict[str, Tuple[float, float]] = {}   # id -> (price, monotonic ts)

    def get_fresh(self, key: str, ttl: float) -> Optional[float]:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            price, ts = item
            if time.monotonic() - ts > ttl:
                return None
            return price

    def put(self, key: str, price: float) -> None:
        with self._lock:
            self._data[key] = (float(price), time.monotonic())

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


_price_cache = _SharedPriceCache()


# ── Wallet generation ─────────────────────────────────────────────────────────


def generate_wallet() -> Dict[str, str]:
    """
    Generate a fresh Ethereum wallet.

    Returns
    -------
    dict with keys: address, private_key (0x-prefixed hex), public_key
    """
    from eth_account import Account
    acct = Account.create()
    key_hex = acct.key.hex()
    # Ensure 0x prefix for consistent format
    if not key_hex.startswith("0x"):
        key_hex = "0x" + key_hex
    return {
        "address":     acct.address,
        "private_key": key_hex,
        "public_key":  acct.address,     # Ethereum uses address as public identifier
    }


_REDACTED = "***REDACTED***"


# ── Config dataclass ──────────────────────────────────────────────────────────


@dataclass
class TradingAgentConfig:
    """
    Full configuration for a TradingAgent.

    Fields
    ------
    name            : human-readable agent name
    strategy        : trading strategy (arb / ppo / mean_reversion / flash_loan / adaptive)
    chain           : target blockchain
    token           : primary token to trade
    initial_capital : starting paper capital in USD
    trade_size_eth  : trade size per fill, in units of ``token``
    min_profit_usd  : minimum estimated net profit (after fees + gas) for
                      arb / flash-loan fills
    scan_interval   : seconds between trading cycles
    dry_run         : kept for API compatibility; TradingAgent is always paper
    private_key     : hex private key; if None a fresh wallet is generated
    rpc_url         : RPC URL for on-chain DEX quotes (falls back to RPC_URL env)
    """
    name:            str     = "Agent"
    strategy:        Strategy = Strategy.ARB
    chain:           Chain    = Chain.ETHEREUM
    token:           Token    = Token.ETH
    initial_capital: float   = 10_000.0
    trade_size_eth:  float   = 0.05
    min_profit_usd:  float   = 2.0
    scan_interval:   int     = 30
    dry_run:         bool    = True
    private_key:     Optional[str] = None
    rpc_url:         Optional[str] = None


# ── Helpers ───────────────────────────────────────────────────────────────────


def buy_cost_from_sell_quote(sell_quote: float, fee: float) -> float:
    """
    USD cost to buy 1 ETH on a pool whose WETH→USDC sell quote (fee included)
    is ``sell_quote``.  sell ≈ mid·(1−f)  and  buy ≈ mid/(1−f)  ⇒  buy = sell/(1−f)².
    """
    return sell_quote / ((1.0 - fee) ** 2)


def realized_volatility(prices: List[float], window: int = 20) -> float:
    """Sample std-dev of log returns over the last ``window`` prices (0 if < 3)."""
    pts = [p for p in prices[-(window + 1):] if p > 0]
    if len(pts) < 3:
        return 0.0
    rets = [math.log(b / a) for a, b in zip(pts[:-1], pts[1:])]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(max(var, 0.0))


def classify_regime(prices: List[float], window: int = 30) -> str:
    """
    Classify the market regime from observed prices.

    Uses the t-statistic of the mean log return over the window:
      |t| ≥ 2 and drift > 0 → BULL_TREND;  ≤ −2 → BEAR_TREND;
      per-step volatility ≥ 1 % → HIGH_VOLATILITY;  otherwise MEAN_REVERTING.
    Returns "unknown" with fewer than 10 observations.
    """
    pts = [p for p in prices[-(window + 1):] if p > 0]
    if len(pts) < 10:
        return "unknown"
    rets = [math.log(b / a) for a, b in zip(pts[:-1], pts[1:])]
    n = len(rets)
    mean = sum(rets) / n
    var = sum((r - mean) ** 2 for r in rets) / (n - 1)
    sd = math.sqrt(max(var, 0.0))
    if sd < _EPS:
        return "MEAN_REVERTING" if abs(mean) < _EPS else ("BULL_TREND" if mean > 0 else "BEAR_TREND")
    t_stat = mean / (sd / math.sqrt(n))
    if t_stat >= 2.0:
        return "BULL_TREND"
    if t_stat <= -2.0:
        return "BEAR_TREND"
    if sd >= 0.01:
        return "HIGH_VOLATILITY"
    return "MEAN_REVERTING"


def mean_reversion_backtest(
    prices: List[float],
    window: int,
    threshold: float,
    size: float,
    fee: float = PAPER_FEE,
) -> float:
    """
    Long-only mean-reversion backtest over ``prices`` (fee-aware).

    Buys ``size`` when price < MA·(1−threshold), sells the whole position when
    price > MA·(1+threshold).  Returns final mark-to-market PnL in USD.
    """
    if window < 2 or len(prices) <= window:
        return 0.0
    cash = 0.0
    pos = 0.0
    for i in range(window, len(prices)):
        p = prices[i]
        ma = sum(prices[i - window:i]) / window
        if ma <= 0:
            continue
        dev = (p - ma) / ma
        if dev < -threshold and pos == 0.0:
            cash -= p * (1 + fee) * size
            pos = size
        elif dev > threshold and pos > 0.0:
            cash += p * (1 - fee) * pos
            pos = 0.0
    if pos > 0.0:
        cash += prices[-1] * (1 - fee) * pos
    return cash


def _decode_mr_params(x) -> Tuple[int, float, float]:
    """Map an unconstrained CMA-ES vector onto (window, threshold, size_scale)."""
    c = [min(1.0, max(0.0, float(v))) for v in x[:3]]
    window = 2 + int(round(c[0] * 38))          # 2 .. 40
    threshold = 0.001 + c[1] * 0.049            # 0.1 % .. 5 %
    scale = 0.25 + c[2] * 0.75                  # 25 % .. 100 % of trade size
    return window, threshold, scale


# ── TradingAgent ──────────────────────────────────────────────────────────────


class TradingAgent:
    """
    Autonomous multi-strategy paper-trading agent with an embedded wallet.

    Lifecycle
    ---------
    agent = TradingAgent(config)        # wallet generated if not provided
    await agent.start()                 # launches background cycle loop
    await agent.stop()                  # graceful shutdown
    agent.performance()                 # dict of metrics
    """

    MODE = "paper"

    def __init__(self, config: TradingAgentConfig) -> None:
        self.id      = str(uuid.uuid4())[:8]
        self.config  = config
        self.status  = AgentStatus.IDLE
        self.created = time.time()

        # ── Wallet ─────────────────────────────────────────────────────────────
        if config.private_key and config.private_key != _REDACTED:
            from eth_account import Account
            acct = Account.from_key(config.private_key)
            self.wallet = {
                "address":     acct.address,
                "private_key": config.private_key,
                "public_key":  acct.address,
            }
        else:
            self.wallet = generate_wallet()
            logger.info("Agent %s generated wallet %s", self.id, self.wallet["address"])

        # ── Algorithm ─────────────────────────────────────────────────────────
        self._algorithm = self._build_algorithm()
        self._shapley   = self._build_advanced_scorer()
        self._regime: str = "unknown"

        # ── Portfolio state (paper) ────────────────────────────────────────────
        self._capital      = float(config.initial_capital)
        self._position_eth = 0.0
        self._cost_basis   = 0.0          # average entry price of open position
        self._peak_capital = float(config.initial_capital)   # peak *equity*
        self._prev_price   = 0.0
        self._price_is_fallback = False   # True when the last price fetch failed
        self._price_history: Deque[float] = deque(maxlen=200)

        # ── Strategy-specific state ────────────────────────────────────────────
        self._mr_window    = 12
        self._mr_threshold = 0.015
        self._mr_scale     = 1.0
        self._ppo_buffer: List[Any] = []
        self._ppo_pending: Optional[Dict[str, Any]] = None
        self._ppo_price_scale: Optional[float] = None
        self._adaptive_bandit = None
        self._dex_clients: Optional[Dict[str, Any]] = None
        self._dex_init_failed_at: float = 0.0

        # ── Metrics ───────────────────────────────────────────────────────────
        self.cycle_count   = 0
        self.trades_made   = 0
        self.total_pnl     = 0.0          # realised PnL (USD)
        self.errors        = 0
        self.consecutive_errors = 0
        self._last_result: Dict[str, Any] = {}

        # ── Async task ────────────────────────────────────────────────────────
        self._task: Optional[asyncio.Task] = None

    # ── Algorithm factory ─────────────────────────────────────────────────────

    def _build_advanced_scorer(self):
        """Instantiate ShapleyScorer for multi-agent attribution (soft fail)."""
        try:
            from nexus_arb.shapley_scorer import ShapleyScorer
            return ShapleyScorer(n_players=5, n_samples=128)
        except Exception:
            return None

    @property
    def regime(self) -> str:
        """Current market regime classification (from observed prices)."""
        return self._regime

    @property
    def execution_mode(self) -> str:
        return self.MODE

    def _build_algorithm(self) -> Any:
        """Instantiate the algorithm appropriate for this agent's strategy."""
        s = self.config.strategy
        if s == Strategy.ARB:
            from nexus_arb.algorithms.bellman_ford import BellmanFordArb
            return BellmanFordArb()

        if s == Strategy.PPO:
            from nexus_arb.algorithms.ppo import TradingPolicy
            return TradingPolicy(hidden_dim=64, gamma=0.99, seed=42)

        if s == Strategy.MEAN_REVERSION:
            from nexus_arb.algorithms.cma_es import CMAES
            # 3 parameters: window, threshold, position_scale
            return CMAES(n_dim=3, sigma0=0.3, seed=42)

        if s == Strategy.FLASH_LOAN:
            from nexus_arb.algorithms.thompson_sampling import ThompsonSamplingBandit
            dexes = ["uniswap_v3", "sushiswap", "curve", "balancer", "camelot"]
            return ThompsonSamplingBandit(arms=dexes, seed=42)

        if s == Strategy.ADAPTIVE:
            from nexus_arb.algorithms.ukf import UnscentedKalmanFilter
            return UnscentedKalmanFilter(dt=float(max(1, self.config.scan_interval)))

        raise ValueError(f"Unknown strategy: {s}")

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Start the async trading loop as a background task."""
        if self.status == AgentStatus.RUNNING and self._task and not self._task.done():
            return
        # A previous loop task may still be alive (e.g. flagged ERROR but
        # sleeping).  Cancel it first so two loops never trade concurrently.
        await self._cancel_task()
        if not self.config.dry_run:
            logger.warning(
                "Agent %s has dry_run=False but TradingAgent has no live execution "
                "path — running in PAPER mode with real prices.", self.id,
            )
        self.status = AgentStatus.RUNNING
        self._task  = asyncio.create_task(self._run_loop(), name=f"agent-{self.id}")
        logger.info(
            "Agent %s (%s) started on %s trading %s [paper]",
            self.id, self.config.strategy.value,
            self.config.chain.value, self.config.token.value,
        )

    async def _cancel_task(self) -> None:
        task = self._task
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:   # pragma: no cover - defensive
                logger.debug("Agent %s task ended with %s", self.id, exc)
        self._task = None

    async def stop(self) -> None:
        """Gracefully stop the trading loop."""
        self.status = AgentStatus.STOPPED
        await self._cancel_task()
        logger.info("Agent %s stopped after %d cycles", self.id, self.cycle_count)

    async def reset(self) -> None:
        """Stop agent, reset all metrics, and return to IDLE status."""
        await self.stop()
        self._capital      = float(self.config.initial_capital)
        self._position_eth = 0.0
        self._cost_basis   = 0.0
        self._peak_capital = float(self.config.initial_capital)
        self._prev_price   = 0.0
        self._price_history.clear()
        self._ppo_buffer   = []
        self._ppo_pending  = None
        self._ppo_price_scale = None
        self._adaptive_bandit = None
        if self.config.strategy in (Strategy.ADAPTIVE, Strategy.MEAN_REVERSION):
            # Filter state / CMA-ES parameters were fitted on the old price
            # history; start them fresh with the reset account.
            self._algorithm = self._build_algorithm()
            self._mr_window, self._mr_threshold, self._mr_scale = 12, 0.015, 1.0
        self.cycle_count   = 0
        self.trades_made   = 0
        self.total_pnl     = 0.0
        self.errors        = 0
        self.consecutive_errors = 0
        self._last_result  = {}
        self._regime       = "unknown"
        self.status        = AgentStatus.IDLE
        logger.info("Agent %s reset to initial state", self.id)

    def snapshot(self) -> Dict[str, Any]:
        """Capture serialisable state for persistence (private key redacted)."""
        return {
            "id":            self.id,
            "config": {
                "name":            self.config.name,
                "strategy":        self.config.strategy.value,
                "chain":           self.config.chain.value,
                "token":           self.config.token.value,
                "initial_capital": self.config.initial_capital,
                "trade_size_eth":  self.config.trade_size_eth,
                "min_profit_usd":  self.config.min_profit_usd,
                "scan_interval":   self.config.scan_interval,
                "dry_run":         self.config.dry_run,
                "private_key":     _REDACTED,
                "rpc_url":         self.config.rpc_url,
            },
            "wallet":         {k: v for k, v in self.wallet.items() if k != "private_key"},
            "capital":        self._capital,
            "position_eth":   self._position_eth,
            "cost_basis":     self._cost_basis,
            "peak_capital":   self._peak_capital,
            "prev_price":     self._prev_price,
            "cycle_count":    self.cycle_count,
            "trades_made":    self.trades_made,
            "total_pnl":      self.total_pnl,
            "errors":         self.errors,
            "status":         self.status.value,
            "regime":         self._regime,
            "mode":           self.MODE,
        }

    # ── Main loop ─────────────────────────────────────────────────────────────

    async def _run_loop(self) -> None:
        """Background async cycle loop."""
        while self.status == AgentStatus.RUNNING:
            self.cycle_count += 1
            try:
                result = await self._run_cycle()
                self._last_result = result
                self.consecutive_errors = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.errors += 1
                self.consecutive_errors += 1
                self._last_result = {"status": "error", "error": str(exc), "mode": self.MODE}
                logger.warning("Agent %s cycle error: %s", self.id, exc)
            await asyncio.sleep(max(1, int(self.config.scan_interval)))

    def _equity(self, price: float) -> float:
        return self._capital + self._position_eth * price

    async def _run_cycle(self) -> Dict[str, Any]:
        """Execute one paper-trading cycle using the configured strategy."""
        price = await self._get_price()

        if price is None or price <= 0:
            self._price_is_fallback = True
            return {
                "status":   "no_price",
                "cycle":    self.cycle_count,
                "action":   "HOLD (no live price — cycle skipped)",
                "pnl_step": 0.0,
                "capital":  round(self._capital, 2),
                "mode":     self.MODE,
            }
        self._price_is_fallback = False
        self._price_history.append(price)
        self._regime = classify_regime(list(self._price_history))

        if self._prev_price == 0.0:
            self._prev_price = price
            self._peak_capital = max(self._peak_capital, self._equity(price))
            return {"status": "init", "price": price, "mode": self.MODE}

        strategy = self.config.strategy
        action   = "HOLD"
        pnl_step = 0.0

        if strategy == Strategy.ARB:
            action, pnl_step = await self._cycle_arb(price)
        elif strategy == Strategy.PPO:
            action, pnl_step = await self._cycle_ppo(price)
        elif strategy == Strategy.MEAN_REVERSION:
            action, pnl_step = self._cycle_mean_reversion(price)
        elif strategy == Strategy.FLASH_LOAN:
            action, pnl_step = await self._cycle_flash_loan(price)
        elif strategy == Strategy.ADAPTIVE:
            action, pnl_step = await self._cycle_adaptive(price)

        # Handlers book cash/position changes themselves; pnl_step is the
        # realised PnL of this cycle (reporting only — never added twice).
        self.total_pnl += pnl_step
        self._peak_capital = max(self._peak_capital, self._equity(price))
        self._prev_price   = price

        return {
            "status":   "ok",
            "cycle":    self.cycle_count,
            "price":    round(price, 6),
            "action":   action,
            "pnl_step": round(pnl_step, 4),
            "capital":  round(self._capital, 2),
            "equity":   round(self._equity(price), 2),
            "regime":   self._regime,
            "mode":     self.MODE,
        }

    # ── Paper fills ───────────────────────────────────────────────────────────

    def _paper_buy(self, fill_price: float, size: float) -> bool:
        """Buy ``size`` units at ``fill_price`` (all-in USD per unit)."""
        if size <= 0 or fill_price <= 0:
            return False
        cost = fill_price * size
        if self._capital + _EPS < cost:
            return False
        new_pos = self._position_eth + size
        self._cost_basis = (self._cost_basis * self._position_eth + cost) / new_pos
        self._capital -= cost
        self._position_eth = new_pos
        self.trades_made += 1
        return True

    def _paper_sell(self, fill_price: float, size: float) -> Optional[float]:
        """Sell ``size`` units at ``fill_price``; returns realised PnL or None."""
        if size <= 0 or fill_price <= 0 or self._position_eth + _EPS < size:
            return None
        size = min(size, self._position_eth)
        realised = (fill_price - self._cost_basis) * size
        self._capital += fill_price * size
        self._position_eth -= size
        if self._position_eth <= _EPS:
            self._position_eth = 0.0
            self._cost_basis = 0.0
        self.trades_made += 1
        return realised

    # ── Live market data ──────────────────────────────────────────────────────

    def _rpc_url(self) -> Optional[str]:
        return self.config.rpc_url or os.getenv("RPC_URL") or os.getenv("ETH_RPC")

    def _dex_quotes_supported(self) -> bool:
        return self.config.chain == Chain.ETHEREUM and self.config.token == Token.ETH

    def _init_dex_clients(self) -> Dict[str, Any]:
        """Blocking: construct on-chain quote clients (run in executor)."""
        rpc = self._rpc_url()
        if not rpc:
            return {}
        from engine.dex.uniswap_v3 import UniswapV3
        from engine.dex.sushiswap import SushiSwap
        uni = UniswapV3(rpc)
        if not uni.is_connected():
            raise ConnectionError("RPC not reachable")
        return {"uniswap_v3": uni, "sushiswap": SushiSwap(rpc)}

    async def _get_dex_quotes(self) -> Dict[str, float]:
        """
        Live WETH→USDC sell prices per DEX (USD per ETH, fee included).
        Empty dict when unsupported for this chain/token, no RPC is
        configured, or RPC fails.
        """
        book = await self._get_dex_book()
        return {dex: sell for dex, (sell, _buy) in book.items()}

    async def _ensure_dex_clients(self) -> Dict[str, Any]:
        if not self._dex_quotes_supported():
            return {}
        if self._dex_clients is None:
            # Retry client construction at most once a minute after failure.
            if self._dex_init_failed_at and time.monotonic() - self._dex_init_failed_at < 60.0:
                return {}
            try:
                loop = asyncio.get_running_loop()
                self._dex_clients = await loop.run_in_executor(None, self._init_dex_clients)
            except Exception as exc:
                logger.debug("Agent %s DEX client init failed: %s", self.id, exc)
                self._dex_init_failed_at = time.monotonic()
                self._dex_clients = None
                return {}
        return self._dex_clients or {}

    @staticmethod
    def _quote_venue(dex: str, client: Any) -> Optional[Tuple[float, float]]:
        """
        Blocking: (sell_px, buy_px) in USD per ETH for one venue.

        sell_px = USDC received for selling 1 WETH.  buy_px = USDC paid per
        WETH when buying back with that USDC (real reverse quote when the
        client supports it, else the fee-based approximation).
        """
        one_eth = 10 ** 18
        if dex == "uniswap_v3":
            if hasattr(client, "best_quote_weth_to_usdc"):
                sell = client.best_quote_weth_to_usdc(one_eth)
                if not sell:
                    return None
                usdc_raw = int(sell[0])
                back = client.best_quote_usdc_to_weth(usdc_raw)
                if not back or back[0] <= 0:
                    return None
                usdc = usdc_raw / 1e6
                return usdc, usdc / (back[0] / 1e18)
            px = client.get_best_eth_price()
        else:
            if hasattr(client, "quote_weth_to_usdc"):
                usdc_raw = client.quote_weth_to_usdc(one_eth)
                if not usdc_raw:
                    return None
                weth_back = client.quote_usdc_to_weth(int(usdc_raw))
                if not weth_back or weth_back <= 0:
                    return None
                usdc = int(usdc_raw) / 1e6
                return usdc, usdc / (weth_back / 1e18)
            px = client.get_eth_price_usdc()
        if not px or px <= 0:
            return None
        return float(px), buy_cost_from_sell_quote(float(px), DEX_FEE.get(dex, _DEFAULT_DEX_FEE))

    async def _get_dex_book(self) -> Dict[str, Tuple[float, float]]:
        """Live {dex: (sell_px, buy_px)} for ETH/USDC; empty when unavailable."""
        clients = await self._ensure_dex_clients()
        if not clients:
            return {}
        loop = asyncio.get_running_loop()
        labels = list(clients)
        results = await asyncio.gather(
            *(loop.run_in_executor(None, self._quote_venue, d, clients[d]) for d in labels),
            return_exceptions=True,
        )
        book: Dict[str, Tuple[float, float]] = {}
        for dex, res in zip(labels, results):
            if isinstance(res, tuple) and len(res) == 2 and res[0] > 0 and res[1] > 0:
                book[dex] = (float(res[0]), float(res[1]))
            elif isinstance(res, Exception):
                logger.debug("quote on %s failed: %s", dex, res)
        return book

    async def _get_gas_cost_usd(self, gas_units: int, eth_price: float) -> Optional[float]:
        """Current gas price × gas_units in USD, or None if unavailable."""
        clients = self._dex_clients or {}
        uni = clients.get("uniswap_v3")
        if uni is None:
            return None
        try:
            loop = asyncio.get_running_loop()
            gas_price_wei = await loop.run_in_executor(None, lambda: int(uni.w3.eth.gas_price))
        except Exception as exc:
            logger.debug("gas price fetch failed: %s", exc)
            return None
        return gas_price_wei * gas_units / 1e18 * eth_price

    async def _get_price(self) -> Optional[float]:
        """
        Fetch the live reference price for the configured token.

        Order: shared fresh cache (TTL) → CoinGecko.  Returns None when no
        live price is available; the caller skips the cycle.  No static or
        stale fallback is ever returned.
        """
        cg_id = _COINGECKO_IDS.get(self.config.token.value, "ethereum")
        cached = _price_cache.get_fresh(cg_id, PRICE_TTL)
        if cached is not None:
            return cached
        try:
            loop = asyncio.get_running_loop()
            price = await loop.run_in_executor(None, self._fetch_coingecko)
        except Exception as exc:
            logger.debug("CoinGecko price fetch failed: %s", exc)
            price = None
        if price is not None and price > 0:
            _price_cache.put(cg_id, price)
            return price
        logger.warning("Agent %s: no live %s price available", self.id, self.config.token.value)
        return None

    def _fetch_coingecko(self) -> Optional[float]:
        cg_id = _COINGECKO_IDS.get(self.config.token.value, "ethereum")
        base = os.getenv("COINGECKO_BASE_URL", "https://api.coingecko.com")
        try:
            import requests
            r = requests.get(
                f"{base}/api/v3/simple/price",
                params={"ids": cg_id, "vs_currencies": "usd"},
                timeout=4,
            )
            r.raise_for_status()
            value = r.json().get(cg_id, {}).get("usd")
            if value is None:
                return None
            value = float(value)
            return value if value > 0 else None
        except Exception as exc:
            logger.debug("CoinGecko direct fetch failed: %s", exc)
            return None

    # ── Strategy cycle handlers ───────────────────────────────────────────────

    async def _cycle_arb(self, price: float) -> Tuple[str, float]:
        """Bellman-Ford negative-cycle search over live DEX quotes."""
        book = await self._get_dex_book()
        if len(book) < 2:
            return "HOLD (no live multi-DEX quotes)", 0.0

        arb = self._algorithm
        arb.clear()
        for dex, (sell_px, buy_px) in book.items():
            arb.add_edge("ETH", "USDC", sell_px, dex)
            arb.add_edge("USDC", "ETH", 1.0 / buy_px, dex)

        result = arb.find_best_arbitrage()
        if not (result.has_cycle and result.profit_ratio > 1.0):
            return "HOLD (no profitable cycle)", 0.0

        size = self.config.trade_size_eth
        if size <= 0:
            return "HOLD (trade size is 0 — trading disabled)", 0.0
        gross = (result.profit_ratio - 1.0) * size * price
        gas = await self._get_gas_cost_usd(ARB_GAS_UNITS, price)
        if gas is None:
            return "HOLD (gas price unavailable — cannot cost the arb)", 0.0
        net = gross - gas
        if net < self.config.min_profit_usd:
            return f"HOLD (arb net ${net:.2f} < min ${self.config.min_profit_usd:.2f})", 0.0

        self._capital += net
        self.trades_made += 1
        path = "→".join(result.cycle)
        return f"ARB {path} ratio={result.profit_ratio:.5f} net=${net:.2f}", net

    async def _cycle_ppo(self, price: float) -> Tuple[str, float]:
        """PPO policy acts on encoded market state; learns from equity changes."""
        from nexus_arb.algorithms.ppo import TradingPolicy, Transition
        policy: TradingPolicy = self._algorithm

        if self._ppo_price_scale is None:
            self._ppo_price_scale = price
        equity     = self._equity(price)
        cash_ratio = max(0.0, min(1.0, self._capital / max(equity, _EPS)))
        drawdown   = max(0.0, 1.0 - equity / max(self._peak_capital, _EPS))
        volatility = realized_volatility(list(self._price_history))

        state = TradingPolicy.encode_state(
            price       = price,
            prev_price  = self._prev_price,
            volatility  = volatility,
            position    = self._position_eth,
            drawdown    = drawdown,
            cash_ratio  = cash_ratio,
            price_scale = self._ppo_price_scale,
        )

        # Close the previous step: reward = equity change since that action
        # (scaled to % of initial capital) minus a drawdown penalty.
        if self._ppo_pending is not None:
            p = self._ppo_pending
            reward = (equity - p["equity"]) / max(self.config.initial_capital, _EPS) * 100.0
            reward -= 0.5 * drawdown ** 2
            self._ppo_buffer.append(
                Transition(p["state"], p["action"], reward, p["log_prob"], p["value"], False)
            )
            if len(self._ppo_buffer) >= PPO_ROLLOUT:
                batch, self._ppo_buffer = self._ppo_buffer, []
                last_value = policy.value(state)
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, lambda: policy.update(batch, last_value=last_value))

        action_idx, log_prob, value = policy.select_action(state)
        action_name = policy.action_name(action_idx)
        self._ppo_pending = {
            "state": state, "action": action_idx, "log_prob": log_prob,
            "value": value, "equity": equity,
        }

        size = self.config.trade_size_eth
        pnl = 0.0
        if action_name == "BUY":
            if not self._paper_buy(price * (1 + PAPER_FEE), size):
                action_name = "HOLD (BUY rejected: insufficient capital)"
        elif action_name == "SELL":
            realised = self._paper_sell(price * (1 - PAPER_FEE), size)
            if realised is None:
                action_name = "HOLD (SELL rejected: no position)"
            else:
                pnl = realised
        return action_name, pnl

    def _cycle_mean_reversion(self, price: float) -> Tuple[str, float]:
        """Mean-reversion on observed prices; CMA-ES re-tunes every 10 cycles."""
        hist = list(self._price_history)

        if self.cycle_count % 10 == 0 and len(hist) >= 30:
            self._optimise_mean_reversion(hist)

        window    = self._mr_window
        threshold = self._mr_threshold
        if len(hist) < window + 1:
            return "HOLD (warming up)", 0.0

        ma  = sum(hist[-window - 1:-1]) / window   # MA of prior prices
        dev = (price - ma) / ma
        size = self.config.trade_size_eth * self._mr_scale

        if dev < -threshold:
            if self._paper_buy(price * (1 + PAPER_FEE), size):
                return f"BUY dev={dev:+.4f}", 0.0
            return "HOLD (BUY rejected: insufficient capital)", 0.0
        if dev > threshold and self._position_eth > 0:
            realised = self._paper_sell(price * (1 - PAPER_FEE), min(size, self._position_eth))
            if realised is not None:
                return f"SELL dev={dev:+.4f}", realised
        return "HOLD", 0.0

    def _optimise_mean_reversion(self, hist: List[float]) -> None:
        cmaes = self._algorithm
        unit = self.config.trade_size_eth

        def _objective(x) -> float:
            w, t, s = _decode_mr_params(x)
            pnl = mean_reversion_backtest(hist, w, t, unit * s)
            # Quadratic penalty keeps the search inside the unit box.
            penalty = sum(max(0.0, -float(v)) ** 2 + max(0.0, float(v) - 1.0) ** 2 for v in x[:3])
            return -pnl + penalty * 1e3

        x0 = np.array([0.25, 0.3, 0.5]) if _HAS_NUMPY else [0.25, 0.3, 0.5]
        result = cmaes.minimize(_objective, x0, n_generations=20)
        w, t, s = _decode_mr_params(result.x_opt)
        if -result.f_opt > 0:     # only adopt parameters that were profitable in-sample
            self._mr_window, self._mr_threshold, self._mr_scale = w, t, s

    async def _cycle_flash_loan(self, price: float) -> Tuple[str, float]:
        """Thompson Sampling picks the routing venue for a flash-loan arbitrage."""
        bandit = self._algorithm
        book = await self._get_dex_book()
        if len(book) < 2 or not any(a in book for a in bandit.arms):
            return "FLASH_SKIP (no live multi-DEX quotes)", 0.0

        size = self.config.trade_size_eth
        if size <= 0:
            return "FLASH_SKIP (trade size is 0 — trading disabled)", 0.0
        ranked = bandit.select_top_k(len(bandit.arms))
        chosen = next(a for a in ranked if a in book)

        best_net, best_desc = -math.inf, ""
        for other in book:
            if other == chosen:
                continue
            # Route A: buy on `other`, sell on `chosen`.  Route B: the reverse.
            for buy_dex, sell_dex in ((other, chosen), (chosen, other)):
                buy_px = book[buy_dex][1]
                sell_px = book[sell_dex][0]
                borrowed = buy_px * size                      # USDC flash-borrowed
                net = (sell_px - buy_px) * size - FLASH_LOAN_PREMIUM * borrowed
                if net > best_net:
                    best_net, best_desc = net, f"buy@{buy_dex} sell@{sell_dex}"

        gas = await self._get_gas_cost_usd(FLASH_GAS_UNITS, price)
        if gas is None:
            return f"FLASH_SKIP via {chosen} (gas price unavailable)", 0.0
        best_net -= gas

        success = best_net >= self.config.min_profit_usd
        bandit.update(chosen, 1.0 if success else 0.0)
        if not success:
            return f"FLASH_SKIP via {chosen} (best net ${best_net:.2f})", 0.0

        self._capital += best_net
        self.trades_made += 1
        return f"FLASH_LOAN via {chosen} {best_desc} net=${best_net:.2f}", best_net

    def _ensure_ukf(self, price: float):
        """(Re)build the UKF with noise scaled to the asset's price level."""
        ukf = self._algorithm
        if getattr(ukf, "state", None) is not None:
            return ukf
        from nexus_arb.algorithms.ukf import UnscentedKalmanFilter
        dt = float(max(1, self.config.scan_interval))
        ukf = UnscentedKalmanFilter(
            dt=dt,
            process_noise=(price * 5e-4, price * 1e-5),
            obs_noise_std=max(price * 1.5e-3, 1e-9),
        )
        ukf.initialize(price, 0.0)
        ukf._P = np.diag([(price * 2e-3) ** 2, (price * 1e-4) ** 2])
        self._algorithm = ukf
        return ukf

    async def _cycle_adaptive(self, price: float) -> Tuple[str, float]:
        """UKF drift signal; Thompson Sampling learns the best execution venue."""
        ukf = self._ensure_ukf(price)
        if self._adaptive_bandit is None:
            from nexus_arb.algorithms.thompson_sampling import ThompsonSamplingBandit
            self._adaptive_bandit = ThompsonSamplingBandit(
                ["uniswap_v3", "sushiswap", "curve", "balancer"], seed=1
            )
        bandit = self._adaptive_bandit

        ukf_state = ukf.update(price)
        velocity  = float(ukf_state.mean[1])
        drift     = velocity * ukf.dt / max(price, _EPS)

        if drift > ADAPTIVE_DRIFT_THRESHOLD:
            side = "BUY"
        elif drift < -ADAPTIVE_DRIFT_THRESHOLD and self._position_eth > 0:
            side = "SELL"
        else:
            return f"HOLD (drift={drift:+.5f})", 0.0

        size = self.config.trade_size_eth
        book = await self._get_dex_book()
        venue = next((a for a in bandit.select_top_k(len(bandit.arms)) if a in book), None)

        if venue is not None:
            if side == "BUY":
                fill = book[venue][1]
                reward = 1.0 if fill <= min(b for _s, b in book.values()) + _EPS else 0.0
            else:
                fill = book[venue][0]
                reward = 1.0 if fill >= max(sv for sv, _b in book.values()) - _EPS else 0.0
        else:
            fill = price * (1 + PAPER_FEE) if side == "BUY" else price * (1 - PAPER_FEE)
            reward = None

        pnl = 0.0
        if side == "BUY":
            if not self._paper_buy(fill, size):
                return "HOLD (BUY rejected: insufficient capital)", 0.0
        else:
            realised = self._paper_sell(fill, min(size, self._position_eth))
            if realised is None:
                return "HOLD (SELL rejected: no position)", 0.0
            pnl = realised

        if venue is not None and reward is not None:
            bandit.update(venue, reward)
        where = f"via {venue}" if venue else "at reference price"
        return f"{side} {where} (UKF drift={drift:+.5f})", pnl

    # ── Public API ────────────────────────────────────────────────────────────

    def performance(self) -> Dict[str, Any]:
        """Return a full performance summary dict."""
        mark = self._prev_price if self._prev_price > 0 else self._cost_basis
        equity   = self._equity(mark)
        drawdown = max(0.0, 1.0 - equity / max(self._peak_capital, _EPS))
        roi      = (equity - self.config.initial_capital) / max(self.config.initial_capital, _EPS)
        return {
            "agent_id":       self.id,
            "name":           self.config.name,
            "strategy":       self.config.strategy.value,
            "chain":          self.config.chain.value,
            "token":          self.config.token.value,
            "status":         self.status.value,
            "mode":           self.MODE,
            "wallet_address": self.wallet["address"],
            "cycle_count":    self.cycle_count,
            "trades_made":    self.trades_made,
            "errors":         self.errors,
            "capital_usd":    round(self._capital, 2),
            "position_eth":   round(self._position_eth, 6),
            "cost_basis":     round(self._cost_basis, 6),
            "equity_usd":     round(equity, 2),
            "total_pnl_usd":  round(self.total_pnl, 2),
            "roi_pct":        round(roi * 100, 4),
            "max_drawdown_pct": round(drawdown * 100, 4),
            "regime":         self._regime,
            "last_result":    self._last_result,
            "chain_meta":     CHAIN_META.get(self.config.chain.value, {}),
        }

    def to_dict(self) -> Dict[str, Any]:
        """Minimal serialisation for agent list endpoints."""
        return {
            "agent_id":       self.id,
            "name":           self.config.name,
            "strategy":       self.config.strategy.value,
            "chain":          self.config.chain.value,
            "token":          self.config.token.value,
            "status":         self.status.value,
            "wallet_address": self.wallet["address"],
            "cycle_count":    self.cycle_count,
            "trades_made":    self.trades_made,
            "total_pnl_usd":  round(self.total_pnl, 2),
            "errors":         self.errors,
            "consecutive_errors": self.consecutive_errors,
            "dry_run":        self.config.dry_run,
            "mode":           self.MODE,
            "scan_interval":  self.config.scan_interval,
        }


# ── AgentRegistry ─────────────────────────────────────────────────────────────


class AgentRegistry:
    """
    Registry of all TradingAgent instances (single event loop).

    Usage
    -----
    registry = AgentRegistry()
    agent = registry.create(config)
    await registry.start(agent.id)
    registry.get(agent.id).performance()
    await registry.stop(agent.id)
    registry.list_all()
    """

    MAX_AGENTS = 20   # safety limit

    def __init__(self) -> None:
        self._agents: Dict[str, TradingAgent] = {}
        self._lock = asyncio.Lock()

    def create(self, config: TradingAgentConfig) -> TradingAgent:
        """Create, register, and return a new agent (not yet started)."""
        if len(self._agents) >= self.MAX_AGENTS:
            raise RuntimeError(f"Agent limit ({self.MAX_AGENTS}) reached")
        agent = TradingAgent(config)
        self._agents[agent.id] = agent
        logger.info(
            "Registry: created agent %s strategy=%s chain=%s token=%s wallet=%s",
            agent.id, config.strategy.value, config.chain.value,
            config.token.value, agent.wallet["address"],
        )
        return agent

    async def start(self, agent_id: str) -> TradingAgent:
        async with self._lock:
            agent = self._get_or_raise(agent_id)
            await agent.start()
        return agent

    async def stop(self, agent_id: str) -> TradingAgent:
        async with self._lock:
            agent = self._get_or_raise(agent_id)
            await agent.stop()
        return agent

    def get(self, agent_id: str) -> Optional[TradingAgent]:
        return self._agents.get(agent_id)

    def remove(self, agent_id: str) -> None:
        agent = self._agents.pop(agent_id, None)
        if agent is not None and agent._task and not agent._task.done():
            # Never leave an orphaned loop running for a removed agent.
            agent.status = AgentStatus.STOPPED
            agent._task.cancel()

    def list_all(self) -> List[Dict[str, Any]]:
        return [a.to_dict() for a in self._agents.values()]

    def count(self) -> int:
        return len(self._agents)

    def _get_or_raise(self, agent_id: str) -> TradingAgent:
        agent = self._agents.get(agent_id)
        if not agent:
            raise KeyError(f"Agent {agent_id!r} not found")
        return agent

    def save_registry(self, path: str) -> None:
        """Persist all agent snapshots to a JSON file (atomic write)."""
        snapshots = [a.snapshot() for a in self._agents.values()]
        resolved = os.path.realpath(path)
        dir_name = os.path.dirname(resolved)
        if dir_name:
            os.makedirs(dir_name, exist_ok=True)
        tmp = resolved + ".tmp"
        with open(tmp, "w") as f:
            json.dump(snapshots, f, indent=2)
        os.replace(tmp, resolved)
        logger.info("Registry saved %d agents to %s", len(snapshots), resolved)

    def restore_snapshot(self, snap: Dict[str, Any]) -> TradingAgent:
        """
        Recreate one agent from a ``TradingAgent.snapshot()`` dict.

        Private keys are never persisted.  If the snapshot's key is redacted
        a NEW wallet is generated and a warning names the old address, whose
        key must be re-imported by the operator to reach any funds there.
        """
        c = snap["config"]
        pk = c.get("private_key")
        if pk == _REDACTED:
            pk = None
        cfg = TradingAgentConfig(
            name            = c["name"],
            strategy        = Strategy(c["strategy"]),
            chain           = Chain(c["chain"]),
            token           = Token(c["token"]),
            initial_capital = float(c["initial_capital"]),
            trade_size_eth  = float(c["trade_size_eth"]),
            min_profit_usd  = float(c["min_profit_usd"]),
            scan_interval   = int(c["scan_interval"]),
            dry_run         = bool(c["dry_run"]),
            private_key     = pk,
            rpc_url         = c.get("rpc_url"),
        )
        agent = self.create(cfg)
        old_addr = (snap.get("wallet") or {}).get("address")
        if pk is None and old_addr and old_addr != agent.wallet["address"]:
            logger.warning(
                "Restored agent %r without its private key: previous wallet %s "
                "was NOT restored; new wallet is %s.",
                cfg.name, old_addr, agent.wallet["address"],
            )
        # Keep the original id so external references stay valid.
        old_id = snap.get("id")
        if old_id and old_id not in self._agents:
            self._agents.pop(agent.id, None)
            agent.id = old_id
            self._agents[old_id] = agent
        agent._capital      = float(snap.get("capital",      cfg.initial_capital))
        agent._position_eth = float(snap.get("position_eth", 0.0))
        agent._cost_basis   = float(snap.get("cost_basis",   0.0))
        agent._peak_capital = float(snap.get("peak_capital", cfg.initial_capital))
        agent._prev_price   = float(snap.get("prev_price",   0.0))
        agent.cycle_count   = int(snap.get("cycle_count",    0))
        agent.trades_made   = int(snap.get("trades_made",    0))
        agent.total_pnl     = float(snap.get("total_pnl",    0.0))
        agent.errors        = int(snap.get("errors",         0))
        return agent

    def load_registry(self, path: str) -> int:
        """Restore agents from a saved snapshot file. Returns count loaded."""
        resolved = os.path.realpath(path)
        if not os.path.exists(resolved):
            return 0
        with open(resolved) as f:
            snapshots = json.load(f)
        loaded = 0
        for snap in snapshots:
            try:
                self.restore_snapshot(snap)
                loaded += 1
            except Exception as exc:
                logger.warning("Failed to restore agent: %s", exc)
        logger.info("Registry loaded %d / %d agents from %s", loaded, len(snapshots), path)
        return loaded


# ── Module-level singleton ────────────────────────────────────────────────────

registry = AgentRegistry()
