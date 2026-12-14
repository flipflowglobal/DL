"""
tests/test_engine_portfolio.py — paper accounting, executor and risk limits.
"""

from __future__ import annotations

import json

import pytest

from engine.execution.executor import Executor
from engine.portfolio import Portfolio
from engine.risk_manager import RiskManager
from engine.strategies.mean_reversion import MeanReversionStrategy
from engine import performance_metrics as pm


def test_portfolio_rejects_non_positive_capital():
    with pytest.raises(ValueError):
        Portfolio(initial_usd=0)


def test_paper_buy_sell_updates_balances_and_log():
    p = Portfolio(initial_usd=10_000)
    ex = Executor()
    assert ex.execute_buy(p, 2000.0, 1.0) is True
    assert p.balance_usd == pytest.approx(8000.0)
    assert p.balance_eth == pytest.approx(1.0)
    assert ex.execute_sell(p, 2100.0, 1.0) is True
    assert p.balance_usd == pytest.approx(10_100.0)
    assert p.balance_eth == pytest.approx(0.0)
    assert [t["side"] for t in p.trades] == ["BUY", "SELL"]
    assert all(t["tx_hash"] is None for t in p.trades)
    assert p.summary()["pnl_usd"] == pytest.approx(100.0)


def test_impossible_paper_fill_records_nothing():
    p = Portfolio(initial_usd=100)
    ex = Executor()
    assert ex.execute_buy(p, 2000.0, 1.0) is False        # cannot afford
    assert ex.execute_sell(p, 2000.0, 1.0) is False       # holds no ETH
    assert p.trades == []
    assert p.balance_usd == 100 and p.balance_eth == 0
    assert p.log_trade("BUY", 0.0, 1.0) is False           # zero price rejected
    assert p.log_trade("BUY", 10.0, -1.0) is False         # negative size rejected


def test_live_trade_log_does_not_touch_paper_balances_but_marks_price():
    p = Portfolio(initial_usd=1000)
    assert p.log_trade("BUY", 3000.0, 0.1, tx_hash="0x" + "ab" * 32) is True
    assert p.balance_usd == 1000 and p.balance_eth == 0
    assert p._last_price() == 3000.0


def test_mark_to_market_uses_latest_observed_price():
    p = Portfolio(initial_usd=10_000)
    Executor().execute_buy(p, 2000.0, 2.0)
    p.record_equity_point(mark_price=2500.0)
    assert p.equity_values()[-1] == pytest.approx(6000 + 2 * 2500)
    assert p.summary(1500.0)["total_value"] == pytest.approx(6000 + 2 * 1500)
    # invalid marks are ignored rather than zeroing the position
    p.record_equity_point(mark_price=None)
    p.record_equity_point(mark_price=-1)
    assert p.equity_values()[-1] == pytest.approx(9000.0)


def test_no_price_seen_means_zero_eth_value_only_when_flat():
    p = Portfolio(initial_usd=500)
    assert p._last_price() == 0.0
    assert p.total_value() == 500


def test_save_trade_log_writes_json(tmp_path):
    p = Portfolio(initial_usd=10_000)
    Executor().execute_buy(p, 2000.0, 1.0)
    p.record_equity_point(2200.0)
    target = tmp_path / "log.json"
    p.save_trade_log(str(target))
    data = json.loads(target.read_text())
    assert data["summary"]["trade_count"] == 1
    assert data["trades"][0]["side"] == "BUY"
    assert data["summary"]["total_value"] == pytest.approx(8000 + 2200)


def test_risk_manager_enforces_position_and_drawdown():
    rm = RiskManager(max_daily_trades=5, max_position_usd=1000, max_drawdown_pct=0.10)
    assert rm.can_trade(position_value_usd=999)
    assert not rm.can_trade(position_value_usd=1001)
    assert rm.status()["halted_reason"] == "position_size_limit"
    assert not rm.can_trade(equity_curve=[100, 120, 100])        # 16.7 % drawdown
    assert rm.status()["halted_reason"] == "max_drawdown_breached"
    assert rm.can_trade(equity_curve=[100, 105, 100])            # 4.8 %


def test_performance_metrics_math():
    eq = [100.0, 110.0, 99.0, 108.9]
    r = pm.returns_from_equity(eq)
    assert r == pytest.approx([0.1, -0.1, 0.1])
    assert pm.max_drawdown(eq) == pytest.approx(0.1)
    assert pm.win_rate(r) == pytest.approx(2 / 3)
    assert pm.profit_factor(r) == pytest.approx(2.0)
    assert pm.historical_var([-0.05, 0.01, 0.02, 0.03], 0.75) == pytest.approx(0.0)
    assert pm.historical_cvar([-0.05, -0.01, 0.02, 0.03], 0.5) == pytest.approx(0.03)


def test_mean_reversion_waits_for_full_window_and_signals():
    s = MeanReversionStrategy(window=4, threshold=0.01, require_mean_reversion=False)
    assert [s.signal(p) for p in (100, 100, 100)] == ["HOLD"] * 3
    assert s.signal(90) == "BUY"
    s2 = MeanReversionStrategy(window=4, threshold=0.01, require_mean_reversion=False)
    for p in (100, 100, 100):
        s2.signal(p)
    assert s2.signal(110) == "SELL"
