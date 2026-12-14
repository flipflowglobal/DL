"""Offline correctness tests for nexus_arb learning / filtering / planning algorithms."""
from __future__ import annotations

import asyncio
import math

import pytest

np = pytest.importorskip("numpy")


# ── numpy-stub fallback must fail loudly ─────────────────────────────────────

def test_numpy_stub_raises_on_use():
    from nexus_arb.algorithms import _numpy_stub
    Stub = _numpy_stub("Thing", ModuleNotFoundError("No module named 'numpy'"))
    with pytest.raises(ImportError):
        Stub()
    with pytest.raises(ImportError):
        Stub.some_classmethod
    assert not hasattr(Stub, "__wrapped__")       # dunder probes stay AttributeError


def test_algorithms_load_real_classes_when_numpy_present():
    import nexus_arb.algorithms as alg
    for name in ("CMAES", "UnscentedKalmanFilter", "TradingPolicy", "DeepQNetwork",
                 "SoftActorCritic", "PairsTrader", "LSTMPredictor"):
        cls = getattr(alg, name)
        assert cls.__module__.startswith("nexus_arb.algorithms."), name


def test_load_reraises_non_optional_import_errors():
    from nexus_arb.algorithms import _load
    with pytest.raises(ModuleNotFoundError):
        _load("nexus_arb.algorithms.does_not_exist", "X")


# ── Thompson sampling ─────────────────────────────────────────────────────────

def test_bandit_fractional_update_and_credible_interval():
    from nexus_arb.algorithms.thompson_sampling import ThompsonSamplingBandit
    b = ThompsonSamplingBandit(["a", "b"], seed=1)
    b.update("a", 0.8)
    s = b.stats()["a"]
    assert s["alpha"] == pytest.approx(1.8) and s["beta"] == pytest.approx(1.2)
    b.update("a", 0.3)
    s = b.stats()["a"]
    assert s["alpha"] == pytest.approx(2.1) and s["beta"] == pytest.approx(1.9)
    lo, hi = b.confidence_interval("a", 0.95)
    lo99, hi99 = b.confidence_interval("a", 0.99)
    assert lo99 <= lo < hi <= hi99


def test_bandit_learns_better_arm():
    from nexus_arb.algorithms.thompson_sampling import ThompsonSamplingBandit
    rng = np.random.default_rng(0)
    b = ThompsonSamplingBandit(["good", "bad"], seed=2)
    for _ in range(400):
        arm = b.select()
        b.update(arm, float(rng.random() < (0.8 if arm == "good" else 0.3)))
    assert b.best_arm() == "good"
    assert b.stats()["good"]["n_selected"] > b.stats()["bad"]["n_selected"]


def test_hierarchical_sampler_separate_normalisers():
    from nexus_arb.thompson_sampling import HierarchicalThompsonSampler
    h = HierarchicalThompsonSampler(arms=["x"])
    h.update_chain("arbitrum", 1e6)
    assert h._norm["arm"] == [0.0, 1.0]             # chain reward did not touch arm stats
    h.update("x", 1.0)
    assert h._reward_mean == pytest.approx(0.05)


# ── CMA-ES ────────────────────────────────────────────────────────────────────

def test_cmaes_solves_ill_conditioned_quadratic():
    from nexus_arb.algorithms.cma_es import CMAES
    A = np.diag([1.0, 1e2, 1e4, 1e6])
    res = CMAES(4, sigma0=0.5, seed=0).minimize(lambda x: float(x @ A @ x), np.ones(4), 800)
    assert res.f_opt < 1e-10


def test_bipop_does_not_stop_on_negative_objective():
    from nexus_arb.cma_es import BIPOPCMAESOptimiser
    opt = BIPOPCMAESOptimiser(3, sigma0=0.5, max_evals=3000, use_surrogate=False, seed=3)
    res = opt.optimise(lambda x: float(np.sum((x - 2.0) ** 2)) - 7.0, np.zeros(3))
    assert res.f_opt == pytest.approx(-7.0, abs=1e-6)
    assert np.allclose(res.x_opt, 2.0, atol=1e-3)
    assert res.n_evals > 100                      # old `f < tol` check stopped after 1 gen


# ── PPO / recurrent PPO / DQN / SAC exact gradients ──────────────────────────

def _fd(fn, vec, eps=1e-6):
    g = np.zeros_like(vec)
    for i in range(len(vec)):
        e = np.zeros_like(vec); e[i] = eps
        g[i] = (fn(vec + e) - fn(vec - e)) / (2 * eps)
    return g


def test_ppo_actor_gradient_matches_finite_difference():
    from nexus_arb.algorithms.ppo import TradingPolicy
    pol = TradingPolicy(hidden_dim=6, seed=0, lr=1.0, max_grad_norm=1e9)
    rng = np.random.default_rng(1)
    S = rng.normal(size=(7, 6)); A = rng.integers(0, 3, 7)
    old = np.log(np.full(7, 0.33)); adv = rng.normal(size=7); R = rng.normal(size=7)
    v0 = pol._get_actor_params().copy(); c0 = pol._get_critic_params().copy()

    def loss(vec):
        pol._set_actor_params(vec); pol._set_critic_params(c0)
        lr = pol.lr; pol.lr = 0.0
        pl, _, _ = pol._ppo_step(S, A, old, adv, R)
        pol.lr = lr
        return pl

    num = _fd(loss, v0)
    pol._set_actor_params(v0.copy()); pol._set_critic_params(c0)
    pol._ppo_step(S, A, old, adv, R)
    analytic = v0 - pol._get_actor_params()          # lr = 1
    assert np.max(np.abs(num - analytic)) < 1e-6


def test_ppo_update_reduces_value_loss():
    from nexus_arb.algorithms.ppo import TradingPolicy, Transition
    pol = TradingPolicy(hidden_dim=16, seed=0, lr=1e-2, n_epochs=1)
    s = np.array([0.1, 0.0, 0.2, 0.0, 0.0, 1.0])
    tr = [Transition(s, 0, 1.0, math.log(1 / 3), 0.0, True) for _ in range(16)]
    first = pol.update(tr).value_loss
    for _ in range(60):
        last = pol.update([Transition(s, 0, 1.0, math.log(1 / 3), pol.value(s), True) for _ in range(16)]).value_loss
    assert last < first


def test_gru_backward_matches_finite_difference():
    from nexus_arb.ppo_agent import GRUCell
    g = GRUCell(3, 4, seed=1)
    rng = np.random.default_rng(0)
    x, h, c = rng.normal(size=3), rng.normal(size=4), rng.normal(size=4)
    _, cache = g.forward_cache(x, h)
    grads = g.backward(cache, c)
    for P, G in zip(g.params(), grads):
        idx = tuple(np.unravel_index(0, P.shape))
        o = P[idx]
        P[idx] = o + 1e-6; fp = c @ g.forward(x, h)
        P[idx] = o - 1e-6; fm = c @ g.forward(x, h)
        P[idx] = o
        assert (fp - fm) / 2e-6 == pytest.approx(G[idx], abs=1e-7)


def test_recurrent_ppo_agent_actually_trains():
    from nexus_arb.ppo_agent import RecurrentPPOAgent
    ag = RecurrentPPOAgent(4, 3, hidden_dim=8, seed=0)
    before = [p.copy() for p in ag._ac._gru.params() + ag._ac._actor.params() + ag._icm._fwd.params()]
    for i in range(12):
        a, intr = ag.act(np.full(4, i / 12))
        assert intr >= 0.0
        ag.observe(float(a == 1), i == 11)
    m = ag.update()
    after = ag._ac._gru.params() + ag._ac._actor.params() + ag._icm._fwd.params()
    assert any(not np.allclose(b, a) for b, a in zip(before, after))
    assert {"pg_loss", "v_loss", "entropy", "icm_loss"} <= set(m)


def test_dqn_gradient_matches_finite_difference():
    from nexus_arb.algorithms.dqn import DeepQNetwork
    d = DeepQNetwork(state_dim=3, n_actions=3, seed=0, gamma=0.0)
    rng = np.random.default_rng(2)
    S = rng.normal(size=(5, 3)); A = rng.integers(0, 3, 5); R = rng.normal(size=5)
    layer = d._val1                                  # value stream must receive gradient
    W0 = layer.W.copy()
    d.lr = 0.0
    d.train_step(S, A, R, S, np.ones(5))
    analytic = layer._dW.copy()

    def loss(flat):
        layer.W = flat.reshape(W0.shape)
        q = d._forward(S)[np.arange(5), A]
        return float(np.mean((q - R) ** 2))
    num = _fd(loss, W0.ravel().copy()).reshape(W0.shape)
    layer.W = W0
    assert np.max(np.abs(num - analytic)) < 1e-5


def test_dqn_fits_simple_targets():
    from nexus_arb.algorithms.dqn import DeepQNetwork
    d = DeepQNetwork(state_dim=4, n_actions=3, seed=0, lr=1e-3)
    rng = np.random.default_rng(0)
    S = rng.normal(size=(32, 4)); A = rng.integers(0, 3, 32); R = S[:, 0] * (A == 1)
    first = d.train_step(S, A, R, S, np.ones(32))
    for _ in range(200):
        last = d.train_step(S, A, R, S, np.ones(32))
    assert last < first * 0.05


def test_sac_temperature_moves_toward_target_entropy():
    from nexus_arb.algorithms.sac import SoftActorCritic
    sac = SoftActorCritic(state_dim=2, n_actions=3, seed=0, lr=1e-2)
    S = np.zeros((8, 2)); A = np.zeros(8, dtype=int); R = np.zeros(8)
    a0 = sac.alpha
    sac.train_step(S, A, R, S, np.ones(8))
    # near-uniform initial policy: entropy (≈ln 3) > target (0.98·ln 3) ⇒ α must shrink
    assert sac.alpha < a0


# ── Filters ──────────────────────────────────────────────────────────────────

def test_imm_kalman_tracks_trend_and_flags_jump():
    from nexus_arb.kalman_filter import KalmanFilter
    kf = KalmanFilter()
    rng = np.random.default_rng(0)

    async def run():
        p = 2000.0
        st = None
        for _ in range(200):
            p *= 1.0005
            st = await kf.update(p + rng.normal(0, 0.5))
        assert st.filter_healthy
        assert st.price_est == pytest.approx(p, rel=1e-3)
        assert st.dominant_regime == "trending"
        assert sum(st.regime_probs) == pytest.approx(1.0)
        for _ in range(2):
            st = await kf.update(p * 1.1)
        assert st.regime_probs[2] > 0.1               # jump mode gains mass
        return st

    asyncio.run(run())


def test_imm_kalman_refuses_invalid_first_price():
    from nexus_arb.kalman_filter import KalmanFilter
    kf = KalmanFilter()
    with pytest.raises(ValueError):
        asyncio.run(kf.update(float("nan")))
    assert kf.price_estimate is None and kf.predict() is None


def test_ukf_converges_on_constant_velocity():
    from nexus_arb.algorithms.ukf import UnscentedKalmanFilter
    ukf = UnscentedKalmanFilter(dt=1.0, process_noise=(0.1, 0.01), obs_noise_std=1.0)
    rng = np.random.default_rng(0)
    for t in range(300):
        st = ukf.update(1000.0 + 2.0 * t + rng.normal(0, 1.0))
    assert st.mean[1] == pytest.approx(2.0, abs=0.1)
    assert ukf.covariance[0, 0] < 1.0


def test_particle_filter_works_at_realistic_price_scale():
    from nexus_arb.algorithms.particle_filter import ParticleFilter
    pf = ParticleFilter(seed=0, R_obs=0.002)
    rng = np.random.default_rng(1)
    for t in range(80):
        st = pf.update(2000.0 + rng.normal(0, 2.0))
    assert st.price_mean == pytest.approx(2000.0, rel=0.01)
    assert st.ess > 1.0
    with pytest.raises(RuntimeError):
        ParticleFilter().predict(3)


def test_gpr_1d_inputs_and_interpolation():
    from nexus_arb.algorithms.gpr import GaussianProcessRegressor
    gp = GaussianProcessRegressor(length_scale=0.5, noise_var=1e-6)
    X = np.linspace(0, 3, 15)
    gp.fit(X, np.sin(X))                              # 1-D = 15 scalar samples
    mu, sd = gp.predict(np.array([1.1, 2.2]))
    assert mu == pytest.approx(np.sin([1.1, 2.2]), abs=1e-3)
    assert np.all(sd < 0.05)
    with pytest.raises(ValueError):
        gp.fit(np.zeros(3), np.zeros(4))


def test_lstm_online_prediction_is_on_price_scale():
    from nexus_arb.algorithms.lstm import LSTMPredictor
    m = LSTMPredictor(seq_len=8, seed=0, lr=5e-3)
    pred = None
    for t in range(300):
        pred = m.update(100.0 + 0.1 * t)
    assert pred == pytest.approx(100.0 + 0.1 * 300, rel=0.02)
    assert len(m._price_buf) == 9                     # bounded buffer


# ── Statistical arbitrage / execution / planning ─────────────────────────────

def test_pairs_trader_warmup_is_nan_and_detects_cointegration():
    from nexus_arb.algorithms.pairs_trading import PairsTrader, Signal
    pt = PairsTrader()
    st = pt.update(100.0, 200.0)
    assert math.isnan(st.spread) and st.signal == Signal.HOLD
    rng = np.random.default_rng(0)
    x = 100 + np.cumsum(rng.normal(0, 1, 200))
    s = 0.0
    for i in range(200):
        s = 0.6 * s + rng.normal(0, 0.5)
        st = pt.update(x[i], 2.0 * x[i] + s)
    assert st.beta == pytest.approx(2.0, abs=0.1)
    assert st.kappa > 0.1 and math.isfinite(st.half_life)
    assert pt.adf_statistic() < -3.0


def test_pca_uses_z_entry_threshold():
    from nexus_arb.algorithms.pca_arb import PCAArbitrage
    rng = np.random.default_rng(0)
    f = np.cumsum(rng.normal(0, 0.01, 200))
    P = np.exp(np.stack([f + rng.normal(0, 0.002, 200) for _ in range(5)], axis=1)) * 100
    sig_hi = PCAArbitrage(n_factors=1, z_entry=50.0).fit_batch(P)
    assert np.all(sig_hi.weights == 0)
    sig = PCAArbitrage(n_factors=1, z_entry=0.0).fit_batch(P)
    assert sig.weights[sig.weights > 0].sum() == pytest.approx(1.0)
    assert 0 < sig.explained <= 1


def test_avellaneda_stoikov_quotes_symmetric_around_reservation():
    from nexus_arb.algorithms.market_making import AvellanedaStoikov
    mm = AvellanedaStoikov(gamma=0.1, sigma=2.0, kappa=1.5, T=1.0, q_max=2, tick_size=0.0)
    mm.on_fill("bid", 100.0, 2.0)
    q = mm.quote(100.0, t=0.0)
    assert (q.bid + q.ask) / 2 == pytest.approx(q.reservation_price)
    assert q.reservation_price == pytest.approx(100.0 - 2 * 0.1 * 4.0 * 1.0)
    assert q.spread == pytest.approx(mm.optimal_spread(0.0))
    assert not q.bid_active and q.ask_active
    mm.on_fill("bid", 99.0, 1.0)                     # beyond q_max: recorded, not clamped
    assert mm.inventory == 3.0
    assert mm.mark_to_market(100.0) == pytest.approx(-200.0 - 99.0 + 300.0)


def test_almgren_chriss_matches_closed_form_cost():
    from nexus_arb.algorithms.optimal_execution import AlmgrenChriss
    ac = AlmgrenChriss(X0=1e6, N=5, sigma=0.0095, eta=2.5e-6, gamma=2.5e-7, lam=1e-6)
    s = ac.optimal_schedule(50.0)
    assert sum(s.trades) == pytest.approx(1e6)
    assert all(a >= b for a, b in zip(s.trades, s.trades[1:]))          # front-loaded
    expected = 0.5 * ac.gamma * 1e12 + ac.eta_tilde * sum(n * n for n in s.trades)
    assert s.total_cost == pytest.approx(expected)
    twap = ac.twap_schedule(50.0)
    assert s.variance < twap.variance
    assert s.total_cost + ac.lam * s.variance <= twap.total_cost + ac.lam * twap.variance
    ac0 = AlmgrenChriss(X0=100, N=4, lam=0.0)
    assert ac0.optimal_schedule(10.0).is_twap


def test_mcts_counts_immediate_rewards_and_terminals():
    from nexus_arb.algorithms.mcts import MCTSPlanner

    def transition(state, action):
        return state + 1, (1.0 if action == 1 else 0.0), True   # one-step game

    planner = MCTSPlanner([0, 1, 2], transition, n_simulations=60, seed=0)
    assert planner.search(0) == 1
    assert planner.action_values[1] == pytest.approx(1.0)
    assert planner.action_values[0] == pytest.approx(0.0)


def test_mcts_does_not_reseed_global_random():
    import random
    from nexus_arb.algorithms.mcts import MCTSPlanner
    random.seed(123); expected = random.random()
    random.seed(123)
    MCTSPlanner([0, 1], lambda s, a: (s, 0.0, True), seed=0)
    assert random.random() == expected


def test_differential_evolution_minimises_sphere():
    from nexus_arb.algorithms.genetic import DifferentialEvolution
    de = DifferentialEvolution([(-5, 5)] * 3, max_iter=200, seed=0)
    x, f = de.minimize(lambda v: float(np.sum((v - 1.0) ** 2)))
    assert f < 1e-6 and np.allclose(x, 1.0, atol=1e-3)


# ── Shapley / HMM / PER ──────────────────────────────────────────────────────

def test_shapley_cache_not_shared_between_games_and_errors_propagate():
    from nexus_arb.shapley_scorer import ShapleyScorer
    sc = ShapleyScorer(3, n_samples=50, seed=0)
    phi1 = sc.exact_shapley(lambda S: float(len(S)))
    phi2 = sc.exact_shapley(lambda S: 10.0 * len(S))
    assert phi1 == pytest.approx([1, 1, 1]) and phi2 == pytest.approx([10, 10, 10])
    with pytest.raises(ZeroDivisionError):
        sc.shapley_values(lambda S: 1 / 0)


def test_regime_classifier_rejects_padded_observations():
    from nexus_arb.regime_classifier import RegimeClassifier
    rc = RegimeClassifier()
    with pytest.raises(ValueError):
        rc.classify_full([0.5, 0.5])
    r = rc.classify_full([0.9, 0.85, 0.8])
    assert r.regime == "CRISIS"
    states, _ = rc.viterbi_decode([[0.25, 0.2, 0.15]] * 5)
    assert states == ["BULL_TREND"] * 5


def test_per_sumtree_samples_proportionally_and_never_zero_leaves():
    from nexus_arb.per_replay import PERBuffer
    buf = PERBuffer(capacity=5, alpha=1.0, eps=0.0, seed=0)   # 8 leaves, 5 slots
    for i, td in enumerate([1.0, 1.0, 1.0, 1.0, 6.0]):
        buf.push({"i": i}, td_error=td)
    counts = np.zeros(5)
    for _ in range(400):
        trans, idxs, w = buf.sample(4)
        for t in trans:
            counts[t["i"]] += 1
        assert np.all(np.isfinite(w)) and w.max() == pytest.approx(1.0)
    assert counts[4] / counts.sum() == pytest.approx(0.6, abs=0.07)
    buf.push({"i": 5})                                # wraps at requested capacity
    assert len(buf) == 5
