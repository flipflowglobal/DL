"""
engine/risk_manager.py — Trading guardrails.

Enforces:
  * max_daily_trades  — hard cap on executions per calendar day (UTC).
  * max_position_usd  — maximum value of a single open position.

The daily trade counter auto-resets at UTC midnight.  Call record_trade()
after every executed trade and pass the position value so the position
limit can also be enforced.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional, Sequence

from engine.performance_metrics import historical_cvar, max_drawdown, returns_from_equity

logger = logging.getLogger("aureon.risk_manager")


class RiskManager:
    """
    Simple guard against over-trading and over-sizing positions.

    Attributes:
        max_daily_trades: maximum executed trades per UTC calendar day.
        max_position_usd: maximum USD value allowed for a single position.
    """

    def __init__(
        self,
        max_daily_trades: int = 20,
        max_position_usd: float = 2_000.0,
        max_drawdown_pct: float = 0.20,
        max_cvar_pct: Optional[float] = None,
        cvar_confidence: float = 0.95,
    ) -> None:
        self.max_daily_trades = max_daily_trades
        self.max_position_usd = max_position_usd
        # Circuit breaker: halt new trades once the equity curve's peak-to-
        # trough decline exceeds this fraction (0.20 == 20%).
        self.max_drawdown_pct = max_drawdown_pct
        # Optional: halt new trades once historical CVaR (expected shortfall
        # of the equity return series) exceeds this fraction of capital.
        # None disables the check (drawdown alone still applies).
        self.max_cvar_pct = max_cvar_pct
        self.cvar_confidence = cvar_confidence

        self._trade_count: int = 0
        self._reset_day: int   = self._today()
        self._halted_reason: Optional[str] = None

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _today() -> int:
        """Return today's UTC date as an integer YYYYMMDD."""
        now = datetime.now(timezone.utc)
        return now.year * 10000 + now.month * 100 + now.day

    def _maybe_reset(self) -> None:
        """Auto-reset counter when the UTC calendar day rolls over."""
        today = self._today()
        if today != self._reset_day:
            logger.info(
                "Daily trade counter reset (was %d, day %d → %d)",
                self._trade_count, self._reset_day, today,
            )
            self._trade_count = 0
            self._reset_day   = today

    # ── Public API ────────────────────────────────────────────────────────────

    def can_trade(
        self,
        position_value_usd: float = 0.0,
        equity_curve: Optional[Sequence[float]] = None,
    ) -> bool:
        """
        Return True if trading is permitted under current risk limits.

        Args:
            position_value_usd: estimated USD value of the prospective trade.
                                Pass 0.0 to skip the position-size check.
            equity_curve: portfolio total-value history (e.g.
                          Portfolio.equity_values()). Pass None to skip the
                          drawdown/CVaR circuit breakers — used by callers
                          that don't yet track an equity curve.

        Returns:
            True if the daily trade count, position size, drawdown, and CVaR
            limits all allow a new trade to be executed.
        """
        self._maybe_reset()
        self._halted_reason = None

        if self._trade_count >= self.max_daily_trades:
            self._halted_reason = "daily_trade_limit"
            logger.info(
                "Daily trade limit reached (%d/%d)", self._trade_count, self.max_daily_trades
            )
            return False

        if position_value_usd > self.max_position_usd:
            self._halted_reason = "position_size_limit"
            logger.info(
                "Position size $%.2f exceeds limit $%.2f",
                position_value_usd, self.max_position_usd,
            )
            return False

        if equity_curve is not None and len(equity_curve) >= 2:
            dd = max_drawdown(equity_curve)
            if dd > self.max_drawdown_pct:
                self._halted_reason = "max_drawdown_breached"
                logger.warning(
                    "Drawdown circuit breaker tripped: %.2f%% > %.2f%% limit",
                    dd * 100, self.max_drawdown_pct * 100,
                )
                return False

            if self.max_cvar_pct is not None:
                returns = returns_from_equity(equity_curve)
                cvar = historical_cvar(returns, self.cvar_confidence)
                if cvar > self.max_cvar_pct:
                    self._halted_reason = "cvar_breached"
                    logger.warning(
                        "CVaR circuit breaker tripped: %.2f%% > %.2f%% limit "
                        "(confidence=%.0f%%)",
                        cvar * 100, self.max_cvar_pct * 100, self.cvar_confidence * 100,
                    )
                    return False

        return True

    def record_trade(self) -> None:
        """Increment the daily trade counter (call after every executed trade)."""
        self._maybe_reset()
        self._trade_count += 1
        logger.debug(
            "Trade recorded (%d/%d today)", self._trade_count, self.max_daily_trades
        )

    def reset(self) -> None:
        """Manually reset the daily trade counter (e.g. for testing)."""
        self._trade_count = 0
        self._reset_day   = self._today()
        logger.info("Trade counter manually reset")

    @property
    def trade_count(self) -> int:
        """Current daily trade count (auto-resets at UTC midnight)."""
        self._maybe_reset()
        return self._trade_count

    @trade_count.setter
    def trade_count(self, value: int) -> None:
        """Allow direct assignment for testing and external integrations."""
        self._trade_count = value

    def status(self) -> dict:
        """Return a snapshot of current risk state."""
        self._maybe_reset()
        return {
            "trade_count":      self._trade_count,
            "max_daily_trades": self.max_daily_trades,
            "max_position_usd": self.max_position_usd,
            "max_drawdown_pct": self.max_drawdown_pct,
            "max_cvar_pct":     self.max_cvar_pct,
            "reset_day":        self._reset_day,
            "halted_reason":    self._halted_reason,
        }

    def kelly_position_size(
        self,
        kelly_fraction: float,
        capital_usd: float,
        max_fraction: float = 0.25,
    ) -> float:
        """
        Compute Kelly-sized position from a pre-computed Kelly fraction.

        kelly_fraction: f* from BellmanFord MC (0–1), already quarter-Kelly
        capital_usd:    available capital in USD
        max_fraction:   hard cap as fraction of capital (default 25 %)
        Returns:        position size in USD, capped at max_position_usd
        """
        f   = float(max(min(kelly_fraction, max_fraction), 0.0))
        pos = f * float(capital_usd)
        capped = min(pos, float(self.max_position_usd))
        logger.debug(
            "Kelly position: f=%.4f raw=%.2f capped=%.2f", f, pos, capped
        )
        return capped
