"""
tests/test_engine_trade.py — trade.py cycle helpers (paper arb, live swaps,
flash gating).  The live executor is an in-memory fake: nothing is sent.
"""

from __future__ import annotations

import pytest

pytest.importorskip("dotenv")
import trade  # noqa: E402
from engine.execution.executor import Executor  # noqa: E402
from engine.portfolio import Portfolio  # noqa: E402

ZERO = "0x" + "0" * 64
OPP = {
    "sell_on": "sushiswap", "buy_on": "uniswap_v3",
    "sell_price": 3030.0, "buy_price": 3000.0, "est_profit_pct": 1.0,
}


def test_gas_and_gross_profit_math():
    assert trade.gas_cost_usd(20 * 10 ** 9, 300_000, 3000.0) == pytest.approx(18.0)
    # 1 % of 0.5 ETH valued at the 3000 buy-back price
    assert trade.arb_gross_profit_usd(OPP, 0.5) == pytest.approx(15.0)


def test_paper_arb_round_trip_books_net_profit():
    p = Portfolio(initial_usd=10_000)
    assert trade.execute_paper_arb(Executor(), p, OPP, 1.0, gas_usd=10.0) is True
    # bought at 3000 + 10 gas, sold at 3030 → +20 USD, flat ETH
    assert p.balance_eth == pytest.approx(0.0)
    assert p.balance_usd == pytest.approx(10_020.0)
    assert [t["side"] for t in p.trades] == ["BUY", "SELL"]


def test_paper_arb_without_funds_changes_nothing():
    p = Portfolio(initial_usd=100)
    assert trade.execute_paper_arb(Executor(), p, OPP, 1.0, gas_usd=1.0) is False
    assert p.trades == [] and p.balance_usd == 100


def test_paper_signal_applies_fee():
    p = Portfolio(initial_usd=10_000)
    assert trade.paper_signal_trade(Executor(), p, "BUY", 2000.0, 1.0)
    assert p.balance_usd == pytest.approx(10_000 - 2000 * (1 + trade.PAPER_FEE))
    assert trade.paper_signal_trade(Executor(), p, "SELL", 2000.0, 1.0)
    assert p.balance_eth == pytest.approx(0.0)
    assert not trade.paper_signal_trade(Executor(), p, "HOLD", 2000.0, 1.0)


def test_flash_gating_and_profit_floor():
    assert trade.flash_route_supported(OPP) is False          # needs a SushiSwap leg
    assert trade.flash_route_supported({"sell_on": "uniswap_v3", "buy_on": "uniswap_v3"})
    # 1 % of 2 ETH = 0.02 ETH gross → floor = max(0.01 ETH, gas)
    assert trade.flash_min_profit_wei(1.01, 2.0, 0) == pytest.approx(10 ** 16, rel=1e-9)
    assert trade.flash_min_profit_wei(1.01, 2.0, 3 * 10 ** 16) == 3 * 10 ** 16
    # The contract measures profit after the Aave premium: 1 % edge − 5 bps
    # premium = 0.95 % of 2 ETH = 0.019 ETH → half = 0.0095 ETH.
    assert trade.flash_min_profit_wei(1.01, 2.0, 0, premium_bps=5) == pytest.approx(
        95 * 10 ** 14, rel=1e-9)


class _FakeSwapExecutor:
    def __init__(self, eth=1.0, usdc=10_000.0, gas_usd=2.0, tx="0x" + "ab" * 32):
        self.eth, self.usdc, self.gas_usd, self.tx = eth, usdc, gas_usd, tx
        self.calls = []

    def estimate_gas_usd(self):
        return self.gas_usd

    def get_eth_balance(self):
        return self.eth

    def get_usdc_balance(self):
        return self.usdc

    def swap_usdc_to_eth(self, amount_usdc, slippage, expected_eth, dry_run):
        self.calls.append(("usdc->eth", amount_usdc, expected_eth, dry_run))
        return ZERO if dry_run else self.tx

    def swap_eth_to_usdc(self, amount_eth, slippage, expected_usdc, dry_run):
        self.calls.append(("eth->usdc", amount_eth, expected_usdc, dry_run))
        return ZERO if dry_run else self.tx


def test_live_buy_swaps_usdc_for_eth():
    ex = _FakeSwapExecutor()
    status, tx = trade.live_signal_trade(ex, "BUY", 3000.0, 0.1, dry_run=False, gas_budget_usd=5)
    assert status == "sent" and tx == ex.tx
    assert ex.calls == [("usdc->eth", pytest.approx(300.0), 0.1, False)]


def test_live_sell_swaps_eth_for_usdc():
    ex = _FakeSwapExecutor()
    status, _ = trade.live_signal_trade(ex, "SELL", 3000.0, 0.1, dry_run=False, gas_budget_usd=5)
    assert status == "sent"
    assert ex.calls == [("eth->usdc", 0.1, pytest.approx(300.0), False)]


def test_live_dry_run_is_not_reported_as_sent():
    ex = _FakeSwapExecutor()
    assert trade.live_signal_trade(ex, "BUY", 3000.0, 0.1, True, 5) == ("dry_run", None)


def test_live_skips_on_gas_or_balance():
    assert trade.live_signal_trade(_FakeSwapExecutor(gas_usd=50), "BUY", 3000.0, 0.1, False, 5)[0] == "skipped"
    assert trade.live_signal_trade(_FakeSwapExecutor(usdc=10), "BUY", 3000.0, 0.1, False, 5)[0] == "skipped"
    # 0.1 ETH balance cannot cover 0.1 ETH sold + gas
    ex = _FakeSwapExecutor(eth=0.1)
    assert trade.live_signal_trade(ex, "SELL", 3000.0, 0.1, False, 5)[0] == "skipped"
    assert ex.calls == []
    assert trade.live_signal_trade(_FakeSwapExecutor(), "HOLD", 3000.0, 0.1, False, 5)[0] == "skipped"


def test_live_gas_oracle_failure_propagates():
    from engine.execution.swap_executor import GasCostUnavailable

    class _NoGas(_FakeSwapExecutor):
        def estimate_gas_usd(self):
            raise GasCostUnavailable("fee oracle down")

    with pytest.raises(GasCostUnavailable):
        trade.live_signal_trade(_NoGas(), "BUY", 3000.0, 0.1, False, 5)


def test_paper_run_one_cycle_end_to_end(monkeypatch, tmp_path, capsys):
    """One full paper cycle with faked price/scanner: arb fills, loop exits cleanly."""
    import engine.portfolio as portfolio_mod

    handlers = {}
    monkeypatch.setattr(trade.signal, "signal", lambda sig, h: handlers.__setitem__(sig, h))
    monkeypatch.setattr(trade.time, "sleep", lambda s: handlers[trade.signal.SIGINT](None, None))
    monkeypatch.setattr(portfolio_mod, "TRADE_LOG_FILE", str(tmp_path / "trade_log.json"))
    monkeypatch.setattr(trade, "TRADE_SIZE_ETH", 0.5)
    monkeypatch.setattr(trade, "MIN_PROFIT_USD", 0.01)
    monkeypatch.setattr(trade.MarketData, "get_price", lambda self: 3000.0)
    monkeypatch.setattr(trade.LiquidityMonitor, "get_price", lambda self: None)

    class _Scanner:
        available = True

        def __init__(self, rpc_url=None, quote_size_eth=1.0):
            assert quote_size_eth == 0.5

        def scan(self, price=None):
            return [dict(OPP)]

        def gas_price_wei(self):
            return 10 * 10 ** 9

    monkeypatch.setattr(trade, "ArbitrageScanner", _Scanner)
    trade.run(live=False, flash=False)
    out = capsys.readouterr().out
    assert "arb round trip filled" in out
    assert (tmp_path / "trade_log.json").exists()


def test_run_refuses_zero_trade_size(monkeypatch):
    monkeypatch.setattr(trade, "TRADE_SIZE_ETH", 0.0)
    with pytest.raises(SystemExit):
        trade.run(live=False, flash=False)
