"""
tests/test_risk_manager.py — Unit tests for engine/risk_manager.py.
"""

from __future__ import annotations

import pytest


class TestRiskManager:
    """Validate RiskManager guardrails and trade counting."""

    def test_can_trade_initial(self) -> None:
        """Fresh RiskManager should allow trading."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)
        assert rm.can_trade() is True

    def test_can_trade_within_limits(self) -> None:
        """Trading should be allowed under both limits."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)
        assert rm.can_trade(position_value_usd=4999.0) is True

    def test_can_trade_exceeds_position_limit(self) -> None:
        """Trading should be blocked when position exceeds limit."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)
        assert rm.can_trade(position_value_usd=5001.0) is False

    def test_daily_trade_limit(self) -> None:
        """Trading should be blocked after max_daily_trades is reached."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=3, max_position_usd=5000.0)
        rm.record_trade()
        rm.record_trade()
        rm.record_trade()
        assert rm.can_trade() is False

    def test_trade_count_property(self) -> None:
        """trade_count property should reflect recorded trades."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)
        assert rm.trade_count == 0
        rm.record_trade()
        rm.record_trade()
        assert rm.trade_count == 2

    def test_reset_clears_counter(self) -> None:
        """reset() should zero the trade counter."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)
        rm.record_trade()
        rm.record_trade()
        rm.reset()
        assert rm.trade_count == 0

    def test_status_returns_dict(self) -> None:
        """status() should return a dict with expected keys."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)
        s = rm.status()
        assert "trade_count" in s
        assert "max_daily_trades" in s
        assert "max_position_usd" in s
        assert "reset_day" in s

    def test_kelly_position_size(self) -> None:
        """kelly_position_size should cap at max_position_usd."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)

        # 25% of 10000 = 2500 (under cap)
        pos = rm.kelly_position_size(0.25, 10000.0)
        assert pos == 2500.0

        # 50% of 10000 = 5000, but max_fraction=0.25, so 2500
        pos = rm.kelly_position_size(0.5, 10000.0, max_fraction=0.25)
        assert pos == 2500.0

    def test_kelly_position_capped_by_max_position(self) -> None:
        """Kelly position should be capped by max_position_usd."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=3000.0)
        pos = rm.kelly_position_size(0.5, 10000.0, max_fraction=0.5)
        assert pos == 3000.0  # capped

    def test_kelly_position_clamps_negative(self) -> None:
        """Negative Kelly fraction should clamp to 0."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)
        pos = rm.kelly_position_size(-0.1, 10000.0)
        assert pos == 0.0

    def test_manual_trade_count_assignment(self) -> None:
        """trade_count setter should allow direct assignment."""
        from engine.risk_manager import RiskManager
        rm = RiskManager(max_daily_trades=10, max_position_usd=5000.0)
        rm.trade_count = 5
        assert rm.trade_count == 5
