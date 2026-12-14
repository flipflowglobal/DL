"""
engine/market_data.py — Live ETH/USD price feed with async support.

  - Uses the shared PriceCache singleton to eliminate duplicate HTTP calls.
  - get_price_async() for use in async trading loops (httpx, no blocking).
  - Never invents a price: when CoinGecko is unreachable and no recent real
    price is cached, both get_price() and get_price_async() return None and
    callers (trade.py, autonomy.py, flashloan_terminal.py) skip the cycle.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

import requests

from engine.price_cache import price_cache

logger = logging.getLogger("aureon.market_data")


def _parse_coingecko(payload: dict) -> float:
    """Extract and validate ETH/USD from a CoinGecko simple/price response."""
    price = float(payload["ethereum"]["usd"])
    if not price > 0:
        raise ValueError(f"CoinGecko returned non-positive price: {price!r}")
    return price


class MarketData:
    """
    Fetches live ETH/USD price from CoinGecko.

    All instances share the same TTL cache so only one HTTP request is made
    per TTL window regardless of how many callers exist.
    """

    COINGECKO_URL = (
        os.getenv("COINGECKO_BASE_URL", "https://api.coingecko.com")
        + "/api/v3/simple/price?ids=ethereum&vs_currencies=usd"
    )

    def __init__(self, symbol: str = "ETH", currency: str = "USD"):
        if (symbol.upper(), currency.upper()) != ("ETH", "USD"):
            # The endpoint above is hard-wired to ethereum/usd; silently
            # returning an ETH price for another symbol would be wrong data.
            raise ValueError(f"MarketData only supports ETH/USD, got {symbol}/{currency}")
        self.symbol   = symbol
        self.currency = currency

    # ── synchronous (used by trade.py, run_in_executor) ───────────────────────

    def _fetch(self) -> float:
        """Raw HTTP fetch — called by the price cache on cache miss only."""
        r = requests.get(self.COINGECKO_URL, timeout=5)
        r.raise_for_status()
        return _parse_coingecko(r.json())

    def get_price(self) -> Optional[float]:
        """
        Return the current ETH/USD price, or None if no real price is available.

        Uses the process-global PriceCache: at most one HTTP request per TTL
        window (default 5 s).  On fetch failure a previously fetched price is
        reused only while younger than PRICE_MAX_STALE_SECS.
        """
        return price_cache.get_or_none(self._fetch)

    # ── async (used directly from asyncio loops) ──────────────────────────────

    async def get_price_async(self) -> Optional[float]:
        """
        Async version — uses httpx for non-blocking HTTP.

        Returns None when the fetch fails and no sufficiently fresh real price
        is cached.  Shares the PriceCache with the sync path.
        """
        cached = price_cache.peek_fresh()
        if cached is not None:
            return cached

        try:
            import httpx
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(self.COINGECKO_URL)
                r.raise_for_status()
                price = _parse_coingecko(r.json())
            price_cache.put(price)
            return price
        except Exception as exc:
            logger.warning("async ETH/USD fetch failed: %s", exc)
            # Re-use a recent real price if one exists (bounded staleness);
            # the fetch function here deliberately fails so no new HTTP call
            # is made from inside the event loop.
            def _no_fetch() -> Optional[float]:
                return None
            return price_cache.get_or_none(_no_fetch)
