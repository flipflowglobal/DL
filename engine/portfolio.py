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
        if initial_usd <= 0:
            raise ValueError(f"initial_usd must be > 0, got {initial_usd}")
        self.initial_usd = initial_usd
        self.balance_usd = initial_usd
        self.balance_eth = 0.0
        self.trades: list = []
        # (timestamp, total_value_usd) snapshots — the basis for every
        # risk-adjusted metric below (Sharpe/Sortino/drawdown/VaR all
        # operate on an equity curve, not on individual trade P&L).
        self.equity_curve: list = [(datetime.now(timezone.utc).isoformat(), initial_usd)]
        # Most recent real ETH/USD mark (from a fill or a market observation).
        # None until the first price is seen — ETH holdings cannot exist
        # before then because every fill sets it.
        self._mark_price: Optional[float] = None

    # ── internal balance methods ──────────────────────────────────────────────

    def buy(self, price: float, amount: float) -> bool:
        if price <= 0 or amount <= 0:
            return False
        cost = price * amount
        if self.balance_usd < cost:
            return False
        self.balance_usd -= cost
        self.balance_eth += amount
        self._mark_price = price
        return True

    def sell(self, price: float, amount: float) -> bool:
        if price <= 0 or amount <= 0:
            return False
        if self.balance_eth < amount:
            return False
        self.balance_eth -= amount
        self.balance_usd += price * amount
        self._mark_price = price
        return True

    def mark(self, price: Optional[float]) -> None:
        """Record the latest observed ETH/USD price for valuing ETH holdings."""
        if price is not None and price > 0:
            self._mark_price = float(price)

    # ── trade logging ─────────────────────────────────────────────────────────

    def log_trade(
        self,
        side: str,
        price: float,
        amount: float,
        tx_hash: Optional[str] = None,
    ) -> bool:
        """
        Record a trade entry (called by both paper and live executors).

        Paper trades (tx_hash None) are applied to the balances first; if the
        paper fill is impossible (insufficient balance) nothing is recorded
        and False is returned.  Live trades settle on-chain, so only the log
        entry is added.
        """
        if tx_hash is None:
            if side in ("BUY", "ARB_BUY"):
                if not self.buy(price, amount):
                    return False
            elif side in ("SELL", "ARB_SELL"):
                if not self.sell(price, amount):
                    return False
        else:
            self.mark(price)

        self.trades.append({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "side":      side,
            "price_usd": round(price, 4),
            "amount_eth": round(amount, 6),
            "value_usd":  round(price * amount, 4),
            "tx_hash":    tx_hash,
        })
        self.record_equity_point()
        return True

    def record_equity_point(self, mark_price: Optional[float] = None) -> None:
        """
        Snapshot current total portfolio value onto the equity curve.

        Called automatically after every trade; callers may also call this
        on a timer (e.g. once per scan cycle) for a denser curve, which
        makes Sharpe/Sortino/drawdown estimates less sensitive to how often
        trades happen to fire.

        mark_price: current ETH/USD to value ETH holdings at (marks to
        market).  Omit to reuse the last known real price.
        """
        self.mark(mark_price)
        total_value = self.total_value()
        self.equity_curve.append((datetime.now(timezone.utc).isoformat(), total_value))

    def total_value(self) -> float:
        """USD + ETH marked at the latest real price."""
        return self.balance_usd + self.balance_eth * self._last_price()

    # ── summary & persistence ─────────────────────────────────────────────────

    def summary(self, mark_price: Optional[float] = None) -> dict:
        self.mark(mark_price)
        total_value = self.total_value()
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
        """
        Latest real ETH/USD mark: the most recent market observation or fill.

        Returns 0.0 only when no price has ever been seen, which can only
        happen while balance_eth == 0 (every fill sets the mark), so the
        product balance_eth * price is exact in every reachable state.
        """
        if self._mark_price is not None:
            return self._mark_price
        for t in reversed(self.trades):
            if t.get("price_usd") and t["price_usd"] > 0:
                return t["price_usd"]
        return 0.0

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
