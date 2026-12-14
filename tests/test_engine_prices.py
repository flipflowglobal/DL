"""
tests/test_engine_prices.py — price sources never fabricate a price.

Covers engine/price_cache.py (get_or_none / put / peek_fresh staleness),
engine/market_data.py, engine/dex/liquidity_monitor.py and
engine/resilient_price_engine.py.  All network access is faked.
"""

from __future__ import annotations

import asyncio

import pytest

import importlib

from engine.price_cache import price_cache

# engine/__init__ re-exports the singleton as ``engine.price_cache``, which
# shadows the submodule attribute — fetch the module object explicitly.
pc_mod = importlib.import_module("engine.price_cache")


@pytest.fixture(autouse=True)
def _clean_cache():
    price_cache.invalidate()
    yield
    price_cache.invalidate()


class _Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(pc_mod.time, "monotonic", c)
    return c


# ── price_cache ──────────────────────────────────────────────────────────────

def test_get_or_none_returns_none_without_any_real_price(clock):
    def boom():
        raise ConnectionError("offline")
    assert price_cache.get_or_none(boom) is None
    assert price_cache.get_or_none(lambda: None) is None
    assert price_cache.get_or_none(lambda: 0.0) is None
    assert price_cache.get_or_none(lambda: -5.0) is None


def test_get_or_none_serves_fresh_then_bounded_stale(clock):
    calls = []

    def fetch():
        calls.append(1)
        return 3000.0

    assert price_cache.get_or_none(fetch) == 3000.0
    clock.t += 1.0                              # within TTL → cache hit
    assert price_cache.get_or_none(fetch) == 3000.0
    assert len(calls) == 1

    def fail():
        raise TimeoutError

    clock.t += 10.0                             # TTL expired, fetch fails, age 11 s < 60 s
    assert price_cache.get_or_none(fail, max_stale=60) == 3000.0
    clock.t += 100.0                            # far too old → honest None
    assert price_cache.get_or_none(fail, max_stale=60) is None


def test_put_and_peek_fresh(clock):
    with pytest.raises(ValueError):
        price_cache.put(0)
    price_cache.put(2500.5)
    assert price_cache.peek_fresh() == 2500.5
    clock.t += price_cache._ttl + 0.1
    assert price_cache.peek_fresh() is None
    assert price_cache.peek() == 2500.5         # still known, just not fresh
    assert price_cache.age() == pytest.approx(price_cache._ttl + 0.1)


# ── MarketData ───────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_market_data_parses_real_payload(monkeypatch):
    import engine.market_data as md
    monkeypatch.setattr(md.requests, "get", lambda *a, **k: _Resp({"ethereum": {"usd": 3123.45}}))
    assert md.MarketData().get_price() == 3123.45


def test_market_data_returns_none_when_offline(monkeypatch):
    import engine.market_data as md

    def boom(*a, **k):
        raise ConnectionError("no network")
    monkeypatch.setattr(md.requests, "get", boom)
    assert md.MarketData().get_price() is None


def test_market_data_rejects_bad_payloads(monkeypatch):
    import engine.market_data as md
    with pytest.raises(ValueError):
        md._parse_coingecko({"ethereum": {"usd": 0}})
    with pytest.raises(KeyError):
        md._parse_coingecko({})
    monkeypatch.setattr(md.requests, "get", lambda *a, **k: _Resp({"ethereum": {"usd": -1}}))
    assert md.MarketData().get_price() is None


def test_market_data_refuses_unsupported_pair():
    from engine.market_data import MarketData
    with pytest.raises(ValueError):
        MarketData(symbol="BTC")


def test_market_data_async_uses_fresh_cache_without_http(monkeypatch):
    from engine.market_data import MarketData
    price_cache.put(2999.0)
    import httpx

    def _no_client(*a, **k):
        raise AssertionError("must not hit the network while the cache is fresh")
    monkeypatch.setattr(httpx, "AsyncClient", _no_client)
    assert asyncio.run(MarketData().get_price_async()) == 2999.0


def test_market_data_async_failure_is_none(monkeypatch):
    from engine.market_data import MarketData
    import httpx

    class _FailingClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "AsyncClient", _FailingClient)
    assert asyncio.run(MarketData().get_price_async()) is None


# ── LiquidityMonitor ─────────────────────────────────────────────────────────

def test_extract_oracle_prices_skips_metadata_and_bools():
    from engine.dex.liquidity_monitor import aggregate_oracle_prices, extract_oracle_prices
    payload = {
        "uniswap_v3": 3000.0, "sushiswap": 3010.0, "curve": 2990,
        "cache_hit": True, "timestamp": 1_700_000_000, "block": 19_000_000,
        "bad": -1, "label": "x",
    }
    prices = extract_oracle_prices(payload)
    assert sorted(prices) == [2990.0, 3000.0, 3010.0]
    assert aggregate_oracle_prices(prices) == 3000.0
    assert aggregate_oracle_prices([]) is None
    assert extract_oracle_prices(["not", "a", "dict"]) == []


def test_liquidity_monitor_none_when_all_sources_fail(monkeypatch):
    import requests
    from engine.dex.liquidity_monitor import LiquidityMonitor

    def boom(*a, **k):
        raise requests.ConnectionError("offline")
    monkeypatch.setattr(requests, "get", boom)
    lm = LiquidityMonitor()
    assert lm.get_price() is None
    assert lm.last_source is None


def test_liquidity_monitor_labels_coingecko_source(monkeypatch):
    import requests
    from engine.dex.liquidity_monitor import LiquidityMonitor

    def fake_get(url, timeout=None):
        if "/prices" in url and "coingecko" not in url:
            raise requests.ConnectionError("no sidecar")
        return _Resp({"ethereum": {"usd": 3050.0}})
    monkeypatch.setattr(requests, "get", fake_get)
    lm = LiquidityMonitor()
    assert lm.get_price() == 3050.0
    assert lm.last_source == "coingecko"


# ── ResilientPriceEngine ─────────────────────────────────────────────────────

def test_resilient_engine_returns_empty_when_everything_fails(monkeypatch):
    pytest.importorskip("httpx")
    import requests
    from engine.resilient_price_engine import ResilientPriceEngine

    monkeypatch.delenv("RPC_URL", raising=False)
    monkeypatch.delenv("ETH_RPC", raising=False)

    def boom(*a, **k):
        raise requests.ConnectionError("offline")
    monkeypatch.setattr(requests, "get", boom)

    async def go():
        eng = ResilientPriceEngine(supervisor=None)
        try:
            return await eng.get_prices(), eng.stats()
        finally:
            await eng.close()

    prices, stats = asyncio.run(go())
    assert prices == {}
    assert stats["fallback_hits"] == 1


def test_resilient_engine_labels_coingecko(monkeypatch):
    import requests
    from engine.resilient_price_engine import ResilientPriceEngine

    monkeypatch.delenv("RPC_URL", raising=False)
    monkeypatch.delenv("ETH_RPC", raising=False)
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp({"ethereum": {"usd": 3111.0}}))

    async def go():
        eng = ResilientPriceEngine(supervisor=None)
        eng._attach_kalman = _passthrough          # keep the test independent of nexus_arb
        try:
            return await eng.get_prices()
        finally:
            await eng.close()

    async def _passthrough(prices):
        return prices

    assert asyncio.run(go()) == {"coingecko": 3111.0}


def test_resilient_engine_kalman_failure_keeps_prices():
    from engine.resilient_price_engine import ResilientPriceEngine

    class _BrokenKalman:
        async def update(self, z):
            raise ArithmeticError("covariance not positive definite")

    async def go():
        eng = ResilientPriceEngine(supervisor=None)
        eng._kalman = _BrokenKalman()
        try:
            return await eng._attach_kalman({"uniswap_v3": 3000.0})
        finally:
            await eng.close()

    assert asyncio.run(go()) == {"uniswap_v3": 3000.0}


def test_resilient_engine_rust_layer_filters_and_trips_breaker():
    from engine.resilient_price_engine import ResilientPriceEngine

    class _Sup:
        def __init__(self, data):
            self.data = data

        def dex_ok(self):
            return True

        async def fetch_prices(self):
            return self.data

    async def go(data):
        eng = ResilientPriceEngine(supervisor=_Sup(data))
        try:
            return await eng._try_rust(), eng._cb_rust._open
        finally:
            await eng.close()

    prices, opened = asyncio.run(go({"uniswap_v3": 3000.0, "cache_hit": True, "timestamp": 5}))
    assert prices == {"uniswap_v3": 3000.0} and opened is False
    prices, opened = asyncio.run(go({"cache_hit": True}))
    assert prices is None and opened is True
