"""
tests/test_runtime_trading_agent.py — offline tests for intelligence/trading_agent.py
and intelligence/swarm_orchestrator.py (no network: prices/quotes are faked).
"""

from __future__ import annotations

import math

import pytest

pytest.importorskip("numpy")
pytest.importorskip("eth_account")

import intelligence.trading_agent as ta
from intelligence.trading_agent import (
    AgentRegistry,
    AgentStatus,
    Strategy,
    TradingAgent,
    TradingAgentConfig,
    buy_cost_from_sell_quote,
    classify_regime,
    mean_reversion_backtest,
    realized_volatility,
)


def _agent(strategy=Strategy.ARB, **kw) -> TradingAgent:
    cfg = TradingAgentConfig(strategy=strategy, **kw)
    return TradingAgent(cfg)


@pytest.fixture(autouse=True)
def _clear_price_cache():
    ta._price_cache.clear()
    yield
    ta._price_cache.clear()


# ── pure helpers ──────────────────────────────────────────────────────────────


def test_buy_cost_from_sell_quote_inverts_two_fees():
    mid = 2000.0
    fee = 0.003
    sell = mid * (1 - fee)
    buy = buy_cost_from_sell_quote(sell, fee)
    assert buy == pytest.approx(mid / (1 - fee))
    assert buy > mid > sell


def test_classify_regime_and_volatility():
    assert classify_regime([100.0] * 5) == "unknown"
    assert classify_regime([100.0] * 30) == "MEAN_REVERTING"
    up = [100.0 * (1.001 ** i) for i in range(31)]
    assert classify_regime(up) == "BULL_TREND"
    down = [100.0 * (0.999 ** i) for i in range(31)]
    assert classify_regime(down) == "BEAR_TREND"
    assert realized_volatility(up) == pytest.approx(0.0, abs=1e-12)


def test_mean_reversion_backtest_is_fee_aware():
    prices = [100.0] * 5 + [90.0, 110.0]
    # buy at 90 (+fee), sell at 110 (-fee)
    pnl = mean_reversion_backtest(prices, window=5, threshold=0.05, size=1.0, fee=0.01)
    assert pnl == pytest.approx(110 * 0.99 - 90 * 1.01)
    assert mean_reversion_backtest(prices, window=50, threshold=0.05, size=1.0) == 0.0


# ── paper account ─────────────────────────────────────────────────────────────


def test_paper_fills_track_cost_basis_and_realised_pnl():
    a = _agent(initial_capital=1000.0)
    assert a._paper_buy(100.0, 2.0)
    assert a._paper_buy(200.0, 2.0)
    assert a._cost_basis == pytest.approx(150.0)
    assert a._capital == pytest.approx(400.0)
    assert not a._paper_buy(1000.0, 1.0)            # insufficient capital
    realised = a._paper_sell(180.0, 1.0)
    assert realised == pytest.approx(30.0)
    assert a._paper_sell(180.0, 10.0) is None        # more than held
    assert a._paper_sell(180.0, 3.0) == pytest.approx(90.0)
    assert a._position_eth == 0.0 and a._cost_basis == 0.0


# ── cycles never fabricate data ───────────────────────────────────────────────


async def test_cycle_without_price_is_skipped(monkeypatch):
    a = _agent()

    async def no_price():
        return None

    monkeypatch.setattr(a, "_get_price", no_price)
    res = await a._run_cycle()
    assert res["status"] == "no_price"
    assert a.trades_made == 0 and a.total_pnl == 0.0
    assert a._capital == a.config.initial_capital


async def test_get_price_returns_none_when_source_fails(monkeypatch):
    a = _agent()
    monkeypatch.setattr(a, "_fetch_coingecko", lambda: None)
    assert await a._get_price() is None


async def test_arb_books_net_of_gas_only_on_real_quotes(monkeypatch):
    a = _agent(trade_size_eth=1.0, min_profit_usd=1.0)

    async def price():
        return 2000.0

    async def book():
        # sell 1 ETH on A for 2020, buy 1 ETH on B for 2000 → 1 % cycle
        return {"uniswap_v3": (2020.0, 2030.0), "sushiswap": (1990.0, 2000.0)}

    async def gas(units, eth_price):
        return 5.0

    monkeypatch.setattr(a, "_get_price", price)
    monkeypatch.setattr(a, "_get_dex_book", book)
    monkeypatch.setattr(a, "_get_gas_cost_usd", gas)

    assert (await a._run_cycle())["status"] == "init"
    res = await a._run_cycle()
    assert res["status"] == "ok" and res["action"].startswith("ARB")
    gross = (2020.0 / 2000.0 - 1.0) * 1.0 * 2000.0
    assert a.total_pnl == pytest.approx(gross - 5.0)
    assert a._capital == pytest.approx(a.config.initial_capital + gross - 5.0)


async def test_arb_refuses_when_gas_unknown(monkeypatch):
    a = _agent(trade_size_eth=1.0)

    async def book():
        return {"uniswap_v3": (2020.0, 2030.0), "sushiswap": (1990.0, 2000.0)}

    async def gas(units, eth_price):
        return None

    monkeypatch.setattr(a, "_get_dex_book", book)
    monkeypatch.setattr(a, "_get_gas_cost_usd", gas)
    action, pnl = await a._cycle_arb(2000.0)
    assert "gas price unavailable" in action and pnl == 0.0
    assert a.trades_made == 0


async def test_arb_without_quotes_holds(monkeypatch):
    a = _agent()

    async def book():
        return {}

    monkeypatch.setattr(a, "_get_dex_book", book)
    action, pnl = await a._cycle_arb(2000.0)
    assert action.startswith("HOLD") and pnl == 0.0


async def test_flash_loan_zero_size_disabled(monkeypatch):
    a = _agent(strategy=Strategy.FLASH_LOAN, trade_size_eth=0.0)

    async def book():
        return {"uniswap_v3": (2020.0, 2030.0), "sushiswap": (1990.0, 2000.0)}

    monkeypatch.setattr(a, "_get_dex_book", book)
    action, pnl = await a._cycle_flash_loan(2000.0)
    assert "disabled" in action and pnl == 0.0


async def test_flash_loan_costs_premium_and_gas(monkeypatch):
    a = _agent(strategy=Strategy.FLASH_LOAN, trade_size_eth=1.0, min_profit_usd=0.0)

    async def book():
        return {"uniswap_v3": (2020.0, 2030.0), "sushiswap": (1990.0, 2000.0)}

    async def gas(units, eth_price):
        assert units == ta.FLASH_GAS_UNITS
        return 3.0

    monkeypatch.setattr(a, "_get_dex_book", book)
    monkeypatch.setattr(a, "_get_gas_cost_usd", gas)
    action, pnl = await a._cycle_flash_loan(2000.0)
    expected = (2020.0 - 2000.0) - ta.FLASH_LOAN_PREMIUM * 2000.0 - 3.0
    assert action.startswith("FLASH_LOAN")
    assert pnl == pytest.approx(expected)


async def test_quote_venue_uses_real_reverse_quotes():
    class FakeUni:
        def best_quote_weth_to_usdc(self, amt):
            return (2_000_000_000, 500)          # 2000 USDC

        def best_quote_usdc_to_weth(self, usdc):
            return (990_000_000_000_000_000, 500)  # 0.99 WETH back

    sell, buy = TradingAgent._quote_venue("uniswap_v3", FakeUni())
    assert sell == pytest.approx(2000.0)
    assert buy == pytest.approx(2000.0 / 0.99)


# ── lifecycle / persistence ───────────────────────────────────────────────────


async def test_snapshot_redacts_key_and_restore_keeps_state(tmp_path):
    reg = AgentRegistry()
    a = reg.create(TradingAgentConfig(name="x", initial_capital=500.0))
    a._capital = 123.0
    a._position_eth = 0.5
    a._cost_basis = 1800.0
    a.total_pnl = 7.5
    snap = a.snapshot()
    assert snap["config"]["private_key"] == ta._REDACTED
    assert "private_key" not in snap["wallet"]

    path = tmp_path / "reg.json"
    reg.save_registry(str(path))
    assert a.wallet["private_key"] not in path.read_text()

    reg2 = AgentRegistry()
    assert reg2.load_registry(str(path)) == 1
    b = reg2.get(a.id)
    assert b is not None
    assert b._capital == 123.0 and b._position_eth == 0.5 and b._cost_basis == 1800.0
    assert b.total_pnl == 7.5


async def test_reset_restores_initial_state():
    a = _agent(strategy=Strategy.ADAPTIVE, initial_capital=1000.0)
    a._capital = 1.0
    a._ppo_price_scale = 5.0
    a._ensure_ukf(2000.0)
    assert a._algorithm.state is not None
    await a.reset()
    assert a._capital == 1000.0 and a.status == AgentStatus.IDLE
    assert a._algorithm.state is None            # filter refit from scratch
    assert a._ppo_price_scale is None


def test_to_dict_exposes_error_counters():
    a = _agent()
    a.consecutive_errors = 3
    d = a.to_dict()
    assert d["consecutive_errors"] == 3 and d["mode"] == "paper"


# ── swarm orchestrator ────────────────────────────────────────────────────────


class _FakeAgent:
    def __init__(self, aid, action, status=AgentStatus.RUNNING, cerr=0):
        self.id = aid
        self.status = status
        self._last_result = {"status": "ok", "action": action}
        self.total_pnl = 1.0
        self.trades_made = 1
        self.consecutive_errors = cerr
        self.errors = cerr


class _FakeReg:
    MAX_AGENTS = 20

    def __init__(self, agents):
        self._agents = {a.id: a for a in agents}

    def count(self):
        return len(self._agents)


def test_consensus_tie_is_hold_and_rejections_vote_hold():
    from intelligence.swarm_orchestrator import SwarmOrchestrator

    reg = _FakeReg([_FakeAgent("a", "BUY dev=-0.02"), _FakeAgent("b", "SELL dev=+0.03")])
    assert SwarmOrchestrator(reg).consensus()["signal"] == "HOLD"

    reg = _FakeReg([
        _FakeAgent("a", "HOLD (BUY rejected: insufficient capital)"),
        _FakeAgent("b", "HOLD (BUY rejected: insufficient capital)"),
        _FakeAgent("c", "BUY"),
    ])
    out = SwarmOrchestrator(reg).consensus()
    assert out["votes"] == {"BUY": 1, "SELL": 0, "HOLD": 2}
    assert out["signal"] == "HOLD"

    assert SwarmOrchestrator(_FakeReg([])).consensus()["signal"] == "NO_CONSENSUS"


def test_flag_failing_agents_uses_consecutive_errors():
    from intelligence.swarm_orchestrator import SwarmOrchestrator

    bad = _FakeAgent("bad", "HOLD", cerr=5)
    ok = _FakeAgent("ok", "HOLD", cerr=1)
    ok.errors = 50                                 # old, recovered errors
    orch = SwarmOrchestrator(_FakeReg([bad, ok]))
    assert orch.flag_failing_agents() == ["bad"]
    assert bad.status == AgentStatus.ERROR and ok.status == AgentStatus.RUNNING
    assert not math.isnan(orch.consensus()["total_pnl_usd"])


# ── autonomy loop (engine faked) ──────────────────────────────────────────────


def test_select_reference_price_prefers_venues_and_skips_filtered():
    autonomy = pytest.importorskip("intelligence.autonomy")
    sel = autonomy.select_reference_price
    assert sel({}) is None
    assert sel({"kalman_filtered": 2000.0}) is None
    assert sel({"coingecko": 1990.0, "uniswap_v3": 2001.0}) == 2001.0
    assert sel({"zzz": 1.5, "kalman_filtered": 9.0}) == 1.5
    assert sel({"uniswap_v3": True, "sushiswap": 1999.0}) == 1999.0


async def test_autonomy_cycle_reports_no_price_and_books_nothing():
    autonomy = pytest.importorskip("intelligence.autonomy")

    class Market:
        async def get_price_async(self):
            return None

    class Boom:
        def __getattr__(self, name):
            raise AssertionError(f"must not touch {name} without a price")

    loop = autonomy.AgentLoop()
    eng = {"market": Market(), "portfolio": Boom(), "risk": Boom(), "strategy": Boom(),
           "arb": Boom(), "executor": Boom()}
    res = await loop._run_cycle_async(eng, "T")
    assert res["status"] == "no_price"
