"""
tests/test_engine_arbitrage.py — cross-DEX round-trip evaluation from quotes.

Venue clients are replaced with in-memory fakes; no RPC is contacted.
"""

from __future__ import annotations

import asyncio

import pytest

from engine.arbitrage.arbitrage_scanner import ArbitrageScanner, evaluate_round_trip

ONE_ETH = 10 ** 18


def test_evaluate_round_trip_finds_best_pair_and_reports_real_edge():
    # Sell 1 WETH: uni gives 3000 USDC, sushi 3030 USDC.
    sell = {"uniswap_v3": 3000 * 10 ** 6, "sushiswap": 3030 * 10 ** 6}

    def buy_back(venue, usdc_raw):
        # USDC → WETH at 3000 on uni, 3030 on sushi (fees already "in" the quote)
        px = 3000 if venue == "uniswap_v3" else 3030
        return usdc_raw * ONE_ETH // (px * 10 ** 6)

    opp = evaluate_round_trip(ONE_ETH, sell, buy_back, spread_threshold=0.003)
    assert opp is not None
    assert opp["sell_on"] == "sushiswap" and opp["buy_on"] == "uniswap_v3"
    assert opp["est_profit_pct"] == pytest.approx(1.0, abs=1e-3)       # 3030/3000 − 1
    assert opp["sell_price"] == pytest.approx(3030.0)
    assert opp["buy_price"] == pytest.approx(3000.0)
    assert opp["fees_included"] is True and opp["gas_included"] is False


def test_evaluate_round_trip_respects_threshold_and_bad_quotes():
    sell = {"uniswap_v3": 3000 * 10 ** 6, "sushiswap": 3001 * 10 ** 6}

    def buy_back(venue, usdc_raw):
        return usdc_raw * ONE_ETH // (3000 * 10 ** 6)

    assert evaluate_round_trip(ONE_ETH, sell, buy_back, 0.003) is None   # 0.033 % < 0.3 %
    assert evaluate_round_trip(ONE_ETH, {"uniswap_v3": 1}, buy_back, 0.003) is None  # one venue
    assert evaluate_round_trip(0, sell, buy_back, 0.003) is None

    def failing(venue, usdc_raw):
        raise ConnectionError("rpc down")
    assert evaluate_round_trip(ONE_ETH, sell, failing, 0.0001) is None


class _FakeUni:
    def __init__(self, sell_out, back_px, gas_price=20 * 10 ** 9):
        self.sell_out, self.back_px = sell_out, back_px
        self.w3 = type("W3", (), {"eth": type("E", (), {"gas_price": gas_price})()})()

    def best_quote_weth_to_usdc(self, amount_wei):
        return (self.sell_out * amount_wei // ONE_ETH, 500)

    def best_quote_usdc_to_weth(self, usdc_raw):
        return (usdc_raw * ONE_ETH // (self.back_px * 10 ** 6), 500)


class _FakeSushi:
    def __init__(self, sell_out, back_px):
        self.sell_out, self.back_px = sell_out, back_px

    def quote_weth_to_usdc(self, amount_wei):
        return self.sell_out * amount_wei // ONE_ETH

    def quote_usdc_to_weth(self, usdc_raw):
        return usdc_raw * ONE_ETH // (self.back_px * 10 ** 6)


def _scanner(uni, sushi, size=1.0):
    s = ArbitrageScanner(rpc_url=None, quote_size_eth=size)
    s._uni, s._sushi = uni, sushi
    return s


def test_scanner_unavailable_without_rpc():
    s = ArbitrageScanner(rpc_url=None)
    assert s.available is False
    assert s.scan(3000.0) is None
    assert s.get_prices() == {}
    assert s.gas_price_wei() is None
    assert asyncio.run(s.scan_with_timeout(3000.0)) == []


def test_scanner_reports_opportunity_from_venue_quotes():
    s = _scanner(_FakeUni(3000 * 10 ** 6, 3000), _FakeSushi(3030 * 10 ** 6, 3030), size=0.5)
    prices = s.get_prices()
    assert prices == {"uniswap_v3": pytest.approx(3000.0), "sushiswap": pytest.approx(3030.0)}
    opps = s.scan()
    assert opps and opps[0]["sell_on"] == "sushiswap" and opps[0]["amount_in_eth"] == 0.5
    async_opps = asyncio.run(s.scan_async())
    assert async_opps[0]["est_profit_pct"] == opps[0]["est_profit_pct"]
    assert s.gas_price_wei() == 20 * 10 ** 9


def test_scanner_no_opportunity_when_prices_agree():
    s = _scanner(_FakeUni(3000 * 10 ** 6, 3000), _FakeSushi(3000 * 10 ** 6, 3000))
    assert s.scan() is None


def test_scanner_needs_two_venues():
    s = _scanner(_FakeUni(3000 * 10 ** 6, 3000), None)
    assert s.scan() is None


def test_scanner_rejects_bad_parameters():
    with pytest.raises(ValueError):
        ArbitrageScanner(rpc_url=None, spread_threshold=0)
    with pytest.raises(ValueError):
        ArbitrageScanner(rpc_url=None, quote_size_eth=0)


def test_dex_quoters_return_none_on_rpc_failure(monkeypatch):
    """UniswapV3 / SushiSwap swallow failures as None (no invented quote)."""
    from engine.dex import sushiswap as sushi_mod
    from engine.dex import uniswap_v3 as uni_mod

    # Unroutable local endpoint; retries are disabled to keep the test fast.
    monkeypatch.setattr(uni_mod, "rpc_retry", lambda *a, **k: (lambda f: f))
    monkeypatch.setattr(sushi_mod, "rpc_retry", lambda *a, **k: (lambda f: f))
    uni = uni_mod.UniswapV3("http://127.0.0.1:9")
    sushi = sushi_mod.SushiSwap("http://127.0.0.1:9")
    assert uni.get_eth_price_usdc() is None
    assert uni.best_quote_weth_to_usdc(ONE_ETH) is None
    assert uni.best_quote_usdc_to_weth(0) is None
    assert sushi.quote_weth_to_usdc(ONE_ETH) is None
    assert sushi.quote_usdc_to_weth(0) is None
    assert sushi.get_eth_price_usdc() is None
