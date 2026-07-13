import json
import logging
import os
from datetime import datetime, timezone
from typing import Optional

from engine.performance_metrics import performance_summary

logger = logging.getLogger("aureon.portfolio")

TRADE_LOG_FILE = os.path.join(
    os.path.dirname(__file__), "..", "vault", "trade_log.json"
)


class Portfolio:
    """
    Tracks USD and ETH balances, records every trade, and computes P&L.
    Works in both paper and live modes — swap_executor fills in tx_hash for live.
    """

    def __init__(self, initial_usd: float = 10_000.0):
        self.initial_usd = initial_usd
        self.balance_usd = initial_usd
        self.balance_eth = 0.0
        self.trades: list = []
        # (timestamp, total_value_usd) snapshots — the basis for every
        # risk-adjusted metric below (Sharpe/Sortino/drawdown/VaR all
        # operate on an equity curve, not on individual trade P&L).
        self.equity_curve: list = [(datetime.now(timezone.utc).isoformat(), initial_usd)]

    # ── internal balance methods ──────────────────────────────────────────────

    def buy(self, price: float, amount: float) -> bool:
        cost = price * amount
        if self.balance_usd < cost:
            return False
        self.balance_usd -= cost
        self.balance_eth += amount
        return True

    def sell(self, price: float, amount: float) -> bool:
        if self.balance_eth < amount:
            return False
        self.balance_eth -= amount
        self.balance_usd += price * amount
        return True

    # ── trade logging ─────────────────────────────────────────────────────────

    def log_trade(
        self,
        side: str,
        price: float,
        amount: float,
        tx_hash: Optional[str] = None,
    ) -> None:
        """Record a trade entry (called by both paper and live executors)."""
        # Apply balance change for paper trades (live trades are settled on-chain)
        if tx_hash is None:
            if side in ("BUY", "ARB_BUY"):
                self.buy(price, amount)
            elif side in ("SELL", "ARB_SELL"):
                self.sell(price, amount)

        self.trades.append({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "side":      side,
            "price_usd": round(price, 4),
            "amount_eth": round(amount, 6),
            "value_usd":  round(price * amount, 4),
            "tx_hash":    tx_hash,
        })
        self.record_equity_point()

    def record_equity_point(self) -> None:
        """
        Snapshot current total portfolio value onto the equity curve.

        Called automatically after every trade; callers may also call this
        on a timer (e.g. once per scan cycle) for a denser curve, which
        makes Sharpe/Sortino/drawdown estimates less sensitive to how often
        trades happen to fire.
        """
        total_value = self.balance_usd + self.balance_eth * self._last_price()
        self.equity_curve.append((datetime.now(timezone.utc).isoformat(), total_value))

    # ── summary & persistence ─────────────────────────────────────────────────

    def summary(self) -> dict:
        total_value = self.balance_usd + self.balance_eth * self._last_price()
        pnl = total_value - self.initial_usd
        return {
            "balance_usd":   round(self.balance_usd, 2),
            "balance_eth":   round(self.balance_eth, 6),
            "total_value":   round(total_value, 2),
            "pnl_usd":       round(pnl, 2),
            "pnl_pct":       round(pnl / self.initial_usd * 100, 3),
            "trade_count":   len(self.trades),
        }

    def performance_metrics(self, periods_per_year: float = 1.0) -> dict:
        """
        Risk-adjusted performance stats (Sharpe, Sortino, max drawdown, win
        rate, profit factor, Calmar, VaR/CVaR) computed from the equity
        curve. See nexus_arb.math.performance_metrics for the definitions.

        periods_per_year: annualization factor matching the cadence of
        record_equity_point() calls (e.g. 252 for once-daily, or
        86400/SCAN_INTERVAL for once-per-scan-cycle).
        """
        return performance_summary(self.equity_values(), periods_per_year=periods_per_year)

    def equity_values(self) -> list:
        """Equity curve values only (no timestamps) — convenience for RiskManager."""
        return [v for _, v in self.equity_curve]

    def _last_price(self) -> float:
        """Best-effort last known ETH price from trade history."""
        for t in reversed(self.trades):
            if t.get("price_usd") and t["price_usd"] > 0:
                return t["price_usd"]
        return 1.0  # non-zero: avoids wiping ETH value before first trade is recorded

    def save_trade_log(self, path: Optional[str] = None) -> None:
        target = path or TRADE_LOG_FILE
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            payload = {
                "saved_at":            datetime.now(timezone.utc).isoformat(),
                "initial_usd":         self.initial_usd,
                "summary":             self.summary(),
                "performance_metrics": self.performance_metrics(),
                "trades":              self.trades,
            }
            with open(target, "w") as f:
                json.dump(payload, f, indent=2)
        except OSError as exc:
            logger.error("Failed to save trade log to %s: %s", target, exc)
