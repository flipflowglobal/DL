"""
tests/test_price_cache.py — Unit tests for engine/price_cache.py.
"""

from __future__ import annotations

import time

import pytest


class TestPriceCache:
    """Validate PriceCache TTL, invalidation, and fallback behavior."""

    def test_singleton_instance(self) -> None:
        """price_cache should be a singleton — same instance on import."""
        from engine.price_cache import price_cache, _PriceCache
        assert isinstance(price_cache, _PriceCache)
        # Second import should yield the same object
        from engine.price_cache import price_cache as pc2
        assert pc2 is price_cache

    def test_get_caches_value(self) -> None:
        """get() should call fetch_fn and cache the result."""
        from engine.price_cache import price_cache
        price_cache.invalidate()
        call_count = [0]

        def fetch():
            call_count[0] += 1
            return 3200.50

        result = price_cache.get(fetch)
        assert result == 3200.50
        assert call_count[0] == 1

        # Second call should use cache
        result2 = price_cache.get(fetch)
        assert result2 == 3200.50
        assert call_count[0] == 1  # Not called again

    def test_invalidate_forces_refetch(self) -> None:
        """invalidate() should force the next get() to call fetch_fn."""
        from engine.price_cache import price_cache
        price_cache.invalidate()
        call_count = [0]

        def fetch():
            call_count[0] += 1
            return 3200.0

        price_cache.get(fetch)
        assert call_count[0] == 1

        price_cache.invalidate()
        price_cache.get(fetch)
        assert call_count[0] == 2

    def test_peek_returns_cached_without_fetch(self) -> None:
        """peek() should return the cached value without triggering a fetch."""
        from engine.price_cache import price_cache
        price_cache.invalidate()

        assert price_cache.peek() is None

        price_cache.get(lambda: 3200.0)
        assert price_cache.peek() == 3200.0

    def test_fetch_failure_uses_stale(self) -> None:
        """On fetch failure, get() should return the stale cached value."""
        from engine.price_cache import price_cache
        price_cache.invalidate()

        # Seed with a value
        price_cache.get(lambda: 3200.0)
        assert price_cache.peek() == 3200.0

        # Fetch now fails
        def bad_fetch():
            raise ConnectionError("network down")

        result = price_cache.get(bad_fetch)
        assert result == 3200.0  # stale value

    def test_fetch_failure_first_time_uses_fallback(self) -> None:
        """First fetch failure should return the fallback price."""
        from engine.price_cache import price_cache
        price_cache.invalidate()

        def bad_fetch():
            raise ConnectionError("down")

        result = price_cache.get(bad_fetch)
        assert result > 0  # should be fallback (default 2000.0)

    def test_fetch_returning_none_uses_stale(self) -> None:
        """If fetch_fn returns None, stale price should be used."""
        from engine.price_cache import price_cache
        price_cache.invalidate()

        price_cache.get(lambda: 3200.0)
        result = price_cache.get(lambda: None)
        assert result == 3200.0

    def test_fetch_returning_zero_uses_stale(self) -> None:
        """If fetch_fn returns 0.0, stale price should be used."""
        from engine.price_cache import price_cache
        price_cache.invalidate()

        price_cache.get(lambda: 3200.0)
        result = price_cache.get(lambda: 0.0)
        assert result == 3200.0

    def test_stats_tracking(self) -> None:
        """stats() should track hits and misses correctly."""
        from engine.price_cache import price_cache
        price_cache.invalidate()

        price_cache.get(lambda: 3200.0)  # miss
        price_cache.get(lambda: 3200.0)  # hit (cached)
        price_cache.get(lambda: 3200.0)  # hit

        stats = price_cache.stats()
        assert stats["misses"] >= 1
        assert stats["hits"] >= 2
        assert stats["cached_price"] == 3200.0

    def test_set_ttl(self) -> None:
        """set_ttl() should change the TTL window."""
        from engine.price_cache import price_cache
        price_cache.set_ttl(0.1)  # 100ms
        price_cache.invalidate()
        price_cache.get(lambda: 3200.0)
        time.sleep(0.15)
        # After TTL expires, get should fetch again
        call_count = [0]
        def fetch():
            call_count[0] += 1
            return 3300.0
        price_cache.get(fetch)
        assert call_count[0] == 1
        price_cache.set_ttl(5.0)  # restore default
