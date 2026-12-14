"""
engine/dex/liquidity_monitor.py — DEX liquidity price monitor.

Priority:
  1. Rust dex-oracle sidecar (DEX_ORACLE_ADDR, default 127.0.0.1:9001) —
     on-chain Uniswap V3 / SushiSwap quotes.
  2. Shared PriceCache (CoinGecko aggregate, 5 s TTL) — the same price
     MarketData uses, so no duplicate HTTP request is made.

If neither source has a real price, get_price() returns None.  No static
fallback price is ever returned.
"""

from __future__ import annotations

import asyncio
import logging
import os
import statistics
from typing import Any, Optional

from engine.price_cache import price_cache

logger = logging.getLogger("aureon.liquidity_monitor")

# Keys in the sidecar's /prices payload that are metadata, not prices.
_NON_PRICE_KEYS = frozenset({
    "source", "cache_hit", "arbitrage", "timestamp", "ts", "block",
    "block_number", "latency_ms", "age_ms", "age", "spread", "spread_pct",
})


def extract_oracle_prices(data: Any) -> list[float]:
    """
    Pull the per-venue ETH/USD prices out of a dex-oracle /prices payload.

    Booleans (``cache_hit: true`` would otherwise count as a price of 1.0),
    metadata keys and non-positive values are ignored.
    """
    if not isinstance(data, dict):
        return []
    out: list[float] = []
    for key, value in data.items():
        if key in _NON_PRICE_KEYS or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and value > 0:
            out.append(float(value))
    return out


def aggregate_oracle_prices(prices: list[float]) -> Optional[float]:
    """Median of the venue prices — robust to a single bad/manipulated pool."""
    if not prices:
        return None
    return float(statistics.median(prices))


class LiquidityMonitor:
    """Monitors DEX liquidity price for ETH/USD."""

    COINGECKO_URL = (
        "https://api.coingecko.com/api/v3/simple/price"
        "?ids=ethereum&vs_currencies=usd"
    )

    def __init__(self) -> None:
        _addr = os.getenv("DEX_ORACLE_ADDR", "127.0.0.1:9001")
        self._dex_oracle_url: str = f"http://{_addr}"
        # Which source produced the most recent price: "dex_oracle",
        # "coingecko" or None (unavailable).  Lets callers avoid labelling a
        # CEX-aggregate price as an on-chain DEX quote.
        self.last_source: Optional[str] = None

    # ── synchronous ───────────────────────────────────────────────────────────

    def _fetch_coingecko(self) -> float:
        import requests
        r = requests.get(self.COINGECKO_URL, timeout=5)
        r.raise_for_status()
        price = float(r.json()["ethereum"]["usd"])
        if not price > 0:
            raise ValueError(f"non-positive CoinGecko price {price!r}")
        return price

    def get_price(self) -> Optional[float]:
        """Return the current ETH/USD price, or None if no real source answers."""
        oracle_price = self._query_dex_oracle()
        if oracle_price is not None:
            self.last_source = "dex_oracle"
            return oracle_price

        price = price_cache.get_or_none(self._fetch_coingecko)
        self.last_source = "coingecko" if price is not None else None
        return price

    def _query_dex_oracle(self) -> Optional[float]:
        """Query the Rust dex-oracle sidecar; None if it is not running."""
        try:
            import requests
            r = requests.get(f"{self._dex_oracle_url}/prices", timeout=0.5)
            if r.status_code == 200:
                return aggregate_oracle_prices(extract_oracle_prices(r.json()))
        except Exception as exc:
            logger.debug("dex-oracle sidecar unavailable: %s", exc)
        return None

    # ── async ─────────────────────────────────────────────────────────────────

    async def get_price_async(self) -> Optional[float]:
        """Async version: dex-oracle via httpx, then the shared cache."""
        try:
            import httpx
            async with httpx.AsyncClient(timeout=0.5) as client:
                r = await client.get(f"{self._dex_oracle_url}/prices")
                if r.status_code == 200:
                    price = aggregate_oracle_prices(extract_oracle_prices(r.json()))
                    if price is not None:
                        self.last_source = "dex_oracle"
                        return price
        except Exception as exc:
            logger.debug("dex-oracle async unavailable: %s", exc)

        loop = asyncio.get_running_loop()
        price = await loop.run_in_executor(
            None, price_cache.get_or_none, self._fetch_coingecko
        )
        self.last_source = "coingecko" if price is not None else None
        return price
