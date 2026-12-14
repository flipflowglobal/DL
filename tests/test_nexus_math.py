"""Offline tests for nexus_arb.math primitives."""
from __future__ import annotations

import math

import pytest

np = pytest.importorskip("numpy")

from nexus_arb.math.bonding_curve import BondingCurve, BondingCurveType as BT
from nexus_arb.math.black_scholes import BlackScholes
from nexus_arb.math.cost_model import GasCostModel, SlippageModel
from nexus_arb.math.garch import GARCHVolatility, _garch_nll
from nexus_arb.math.markov_chain import MarkovChain
from nexus_arb.math.position_sizing import KellyCriterion, RiskParity
from nexus_arb.math.queueing import MD1Queue, MM1Queue


def test_math_lazy_exports_fail_loudly_for_unknown_names():
    import nexus_arb.math as m
    assert m.BlackScholes is BlackScholes
    with pytest.raises(AttributeError):
        m.NotAThing


# ── bonding curves ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("x,y", [(1000.0, 1000.0), (1000.0, 3000.0), (5000.0, 200.0)])
def test_stableswap_marginal_price_matches_small_trade(x, y):
    c = BondingCurve(BT.STABLESWAP, amp=50, fee=0.0)
    h = 1e-4
    assert c.price(x, y) == pytest.approx(c.out_given_in(h, x, y) / h, rel=1e-5)


def test_stableswap_in_given_out_inverts_out_given_in():
    c = BondingCurve(BT.STABLESWAP, amp=100, fee=0.0004)
    dx = c.in_given_out(250.0, 1000.0, 1200.0)
    assert c.out_given_in(dx, 1000.0, 1200.0) == pytest.approx(250.0, rel=1e-8)


def test_constant_product_and_concentrated_virtual_reserves():
    for kind in (BT.CONSTANT_PRODUCT, BT.CONCENTRATED):
        c = BondingCurve(kind, fee=0.003)
        out = c.out_given_in(10.0, 1000.0, 2000.0)
        assert out == pytest.approx(2000 - 1000 * 2000 / (1000 + 10 * 0.997))
        assert c.in_given_out(out, 1000.0, 2000.0) == pytest.approx(10.0)
    with pytest.raises(ValueError):
        BondingCurve().price(0.0, 1.0)
    with pytest.raises(ValueError):
        BondingCurve().in_given_out(2000.0, 1000.0, 2000.0)


# ── cost model ────────────────────────────────────────────────────────────────

def test_gas_model_refuses_without_live_inputs():
    with pytest.raises(ValueError):
        GasCostModel().swap_cost_usd()
    g = GasCostModel(base_fee_gwei=20.0, priority_fee_gwei=1.0, eth_price_usd=2500.0)
    assert g.estimate(100_000).cost_usd == pytest.approx(100_000 * 21e-9 * 2500)


def test_gas_model_update_from_chain():
    class Eth:
        max_priority_fee = 2 * 10 ** 9
        def get_block(self, tag):
            return {"baseFeePerGas": 15 * 10 ** 9}
    class W3:
        eth = Eth()
    g = GasCostModel()
    g.update_from_chain(W3(), eth_price_usd=3000.0)
    assert (g.base_fee_gwei, g.priority_fee_gwei) == (15.0, 2.0)


def test_clmm_slippage_model_matches_swap_math():
    L, sp = 1e18, math.sqrt(4.0)
    sm = SlippageModel(liquidity=L, fee_bps=0)
    dy = 1e16
    # token1 in: execution/spot = √P/√P'
    assert sm.price_impact(dy, sp) == pytest.approx(1 - sp / (sp + dy / L))
    dx = 1e16
    sp_new = L * sp / (L + dx * sp)
    assert sm.price_impact(dx, sp, zero_for_one=True) == pytest.approx(1 - sp_new / sp)
    for zfo in (False, True):
        Lmin = sm.minimum_liquidity_for_impact(1e16, sp, 0.01, zero_for_one=zfo)
        assert SlippageModel(Lmin, 0).price_impact(1e16, sp, zfo) == pytest.approx(0.01, rel=1e-9)
    assert SlippageModel(L, fee_bps=5).fee_fraction == pytest.approx(0.0005)


# ── Markov / queueing ────────────────────────────────────────────────────────

def test_markov_periodic_chain_stationary_and_ergodicity():
    mc = MarkovChain([[0, 1], [1, 0]])
    assert mc.stationary_distribution() == pytest.approx([0.5, 0.5])
    assert mc.is_irreducible() and not mc.is_ergodic()
    mc2 = MarkovChain([[0.9, 0.1], [0.5, 0.5]])
    assert mc2.stationary_distribution() == pytest.approx([5 / 6, 1 / 6])
    assert mc2.is_ergodic()
    with pytest.raises(ValueError):
        MarkovChain([[0, 0], [1, 0]])


def test_mm1_wait_and_sojourn_quantiles():
    q = MM1Queue(arrival_rate=2.0, service_rate=4.0)            # ρ = 0.5
    assert q.percentile_wait(0.4) == 0.0                         # P(W=0) = 0.5
    t = q.percentile_wait(0.9)
    assert 1 - q.rho * math.exp(-(q.mu - q.lam) * t) == pytest.approx(0.9)
    assert q.percentile_sojourn(0.5) == pytest.approx(math.log(2) / 2)
    m = MD1Queue(2.0, 4.0)
    assert m.metrics().mean_wait_time == pytest.approx(0.5 / (2 * 4 * 0.5))
    assert m.inclusion_probability(0.0) == 1.0
    assert m.inclusion_probability(1.0) == pytest.approx(0.5)


# ── GARCH ─────────────────────────────────────────────────────────────────────

def test_garch_forecast_one_step_equals_state_and_converges():
    g = GARCHVolatility(omega=1e-6, alpha=0.1, beta=0.85, min_obs=1)
    g.update(100.0)
    s = g.update(103.0)
    f = g.forecast(200)
    assert f[0] == pytest.approx(s)
    assert f[-1] == pytest.approx(math.sqrt(g.long_run_variance), rel=1e-3)


def test_garch_likelihood_has_no_lookahead():
    r = np.array([0.0, 0.0, 0.5])
    w, a, b = 1e-4, 0.1, 0.8
    s2 = float(np.var(r))
    expected = 0.0
    for x in r:
        expected += math.log(s2) + x * x / s2
        s2 = w + a * x * x + b * s2
    assert _garch_nll((w, a, b), r) == pytest.approx(expected / 3)


def test_garch_fit_recovers_persistence():
    rng = np.random.default_rng(0)
    w, a, b = 2e-6, 0.08, 0.9
    s2 = w / (1 - a - b); rets = []
    for _ in range(1500):
        x = rng.normal() * math.sqrt(s2); rets.append(x); s2 = w + a * x * x + b * s2
    P = 100 * np.exp(np.cumsum(rets))
    g = GARCHVolatility()
    w_, a_, b_ = g.fit(P)
    assert a_ + b_ == pytest.approx(a + b, abs=0.05)
    with pytest.raises(ValueError):
        GARCHVolatility().fit(np.ones(10))


# ── Black-Scholes ─────────────────────────────────────────────────────────────

def test_black_scholes_parity_greeks_and_implied_vol():
    bs = BlackScholes(100, 105, 0.75, 0.04, 0.35)
    c, p = bs.call_price(), bs.put_price()
    assert BlackScholes.put_call_parity_check(c, p, 100, 105, 0.75, 0.04) == pytest.approx(0, abs=1e-10)
    h = 1e-4
    up = BlackScholes(100 + h, 105, 0.75, 0.04, 0.35).call_price()
    dn = BlackScholes(100 - h, 105, 0.75, 0.04, 0.35).call_price()
    assert bs.greeks("call").delta == pytest.approx((up - dn) / (2 * h), rel=1e-6)
    probe = BlackScholes(100, 105, 0.75, 0.04, 0.1)
    assert probe.implied_vol(c) == pytest.approx(0.35, rel=1e-7)
    assert probe.implied_vol(p, "put") == pytest.approx(0.35, rel=1e-7)
    assert probe.sigma == 0.1                       # not mutated
    assert probe.implied_vol(150.0) is None          # above no-arbitrage bound


# ── position sizing ───────────────────────────────────────────────────────────

def test_kelly_and_erc_risk_parity():
    k = KellyCriterion(max_fraction=1.0, kelly_fraction=1.0)
    assert k.fraction(0.6, 1.0) == pytest.approx(0.2)
    assert k.fraction(0.5, 2.0, loss_return=0.5) == pytest.approx(0.5 / 0.5 - 0.5 / 2.0)
    cov = np.array([[0.04, 0.006, 0.01], [0.006, 0.09, 0.02], [0.01, 0.02, 0.25]])
    w = RiskParity().risk_contribution_weights(cov)
    rc = w * (cov @ w)
    assert w.sum() == pytest.approx(1.0)
    assert rc / rc.sum() == pytest.approx([1 / 3] * 3, abs=1e-8)
    with pytest.raises(ValueError):
        RiskParity().inverse_vol_weights([0.1, 0.0])
