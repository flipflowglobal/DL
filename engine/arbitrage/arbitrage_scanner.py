"""
engine/arbitrage/arbitrage_scanner.py — Cross-DEX WETH/USDC arbitrage scanner.

Every number this scanner reports comes from an on-chain read-only quote:

  * Sell leg  — WETH → USDC on each venue (Uniswap V3 Quoter, best of the
                0.05 / 0.3 / 1 % fee tiers; SushiSwap V2 getAmountsOut).
  * Buy leg   — the USDC received is quoted back USDC → WETH on every
                *other* venue.

Both quotes already include the pool fee and the price impact of the quoted
size, so the round-trip result

    net = weth_back / weth_in − 1

is the real fee-inclusive edge (before gas and MEV).  An opportunity is
reported only when ``net >= spread_threshold``.

When no RPC is configured, the RPC is unreachable, or fewer than two venues
answer, the scanner returns ``None`` (sync/async scan) or ``[]``
(scan_with_timeout) and ``get_prices()`` returns ``{}``.  It never
substitutes CoinGecko or random noise for a DEX quote.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Callable, Dict, Optional, Tuple

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("aureon.arbitrage_scanner")

_WEI_PER_ETH = 10 ** 18
_USDC_UNIT   = 10 ** 6


def evaluate_round_trip(
    amount_in_wei: int,
    sell_quotes: Dict[str, int],
    buy_back: Callable[[str, int], Optional[int]],
    spread_threshold: float,
) -> Optional[dict]:
    """
    Find the most profitable sell-on-A / buy-back-on-B round trip.

    Parameters
    ----------
    amount_in_wei   : WETH sold on the sell venue (wei).
    sell_quotes     : {venue: usdc_out_raw} for selling ``amount_in_wei`` WETH.
    buy_back        : fn(venue, usdc_raw) -> weth_out_wei (or None) quoting the
                      USDC → WETH leg on ``venue``.
    spread_threshold: minimum fee-inclusive net return (0.003 == 0.3 %).

    Returns the opportunity dict for the best pair if its net return clears
    the threshold, else None.
    """
    if amount_in_wei <= 0:
        return None
    venues = [v for v, q in sell_quotes.items() if q and q > 0]
    if len(venues) < 2:
        return None

    best: Optional[Tuple[float, str, str, int, int]] = None
    for sell_on in venues:
        usdc_raw = int(sell_quotes[sell_on])
        for buy_on in venues:
            if buy_on == sell_on:
                continue
            try:
                weth_back = buy_back(buy_on, usdc_raw)
            except Exception as exc:  # a failing venue must not kill the scan
                logger.warning("buy-back quote on %s failed: %s", buy_on, exc)
                weth_back = None
            if not weth_back or weth_back <= 0:
                continue
            net = weth_back / amount_in_wei - 1.0
            if best is None or net > best[0]:
                best = (net, sell_on, buy_on, usdc_raw, int(weth_back))

    if best is None:
        return None

    net, sell_on, buy_on, usdc_raw, weth_back = best
    if net < spread_threshold:
        logger.debug(
            "Best round trip sell %s / buy %s nets %.4f%% < threshold %.4f%%",
            sell_on, buy_on, net * 100, spread_threshold * 100,
        )
        return None

    amount_eth = amount_in_wei / _WEI_PER_ETH
    usdc       = usdc_raw / _USDC_UNIT
    weth_out   = weth_back / _WEI_PER_ETH
    sell_price = usdc / amount_eth          # USDC received per WETH sold
    buy_price  = usdc / weth_out            # USDC paid per WETH bought back
    return {
        "buy_on":         buy_on,
        "buy_price":      round(buy_price, 4),
        "sell_on":        sell_on,
        "sell_price":     round(sell_price, 4),
        # sell_price / buy_price − 1 == weth_back / weth_in − 1 == net
        "spread_pct":     round(net * 100, 4),
        "est_profit_pct": round(net * 100, 4),
        "amount_in_eth":  amount_eth,
        "weth_out_eth":   weth_out,
        "usdc_mid_leg":   usdc,
        "all_prices":     {
            v: round(sell_quotes[v] / _USDC_UNIT / amount_eth, 4) for v in venues
        },
        "fees_included":  True,     # pool fees + price impact are in the quotes
        "gas_included":   False,    # caller must subtract gas before trading
        "source":         "on_chain_quotes",
    }


class ArbitrageScanner:
    """
    Live cross-DEX arbitrage scanner (Uniswap V3 vs SushiSwap V2, WETH/USDC).

    Pass ``rpc_url`` (or set RPC_URL / ETH_RPC) to enable on-chain quoting.
    Without a reachable RPC the scanner is *unavailable* and reports no
    prices and no opportunities.
    """

    _UNSET = object()   # sentinel: "caller did not pass rpc_url"

    def __init__(
        self,
        rpc_url=_UNSET,
        spread_threshold: float = 0.003,    # 0.3 % minimum fee-inclusive edge
        quote_size_eth: float = 1.0,
    ):
        if spread_threshold <= 0:
            raise ValueError(f"spread_threshold must be > 0, got {spread_threshold}")
        if quote_size_eth <= 0:
            raise ValueError(f"quote_size_eth must be > 0, got {quote_size_eth}")
        self.spread_threshold = spread_threshold
        self.quote_size_wei   = int(round(quote_size_eth * _WEI_PER_ETH))
        self._uni   = None
        self._sushi = None

        if rpc_url is ArbitrageScanner._UNSET:
            rpc = os.getenv("RPC_URL") or os.getenv("ETH_RPC")
        else:
            rpc = rpc_url

        if rpc:
            try:
                from engine.dex.uniswap_v3 import UniswapV3
                from engine.dex.sushiswap  import SushiSwap
                self._uni   = UniswapV3(rpc)
                self._sushi = SushiSwap(rpc)
                if not self._uni.is_connected():
                    raise ConnectionError("RPC not reachable")
                logger.info("On-chain mode (Uniswap V3 + SushiSwap)")
            except Exception as exc:
                logger.warning(
                    "On-chain init failed (%s) — arbitrage scanner UNAVAILABLE "
                    "(no prices or opportunities will be reported)", exc,
                )
                self._uni   = None
                self._sushi = None
        else:
            logger.warning(
                "No RPC_URL — arbitrage scanner UNAVAILABLE "
                "(no DEX quotes without an Ethereum RPC)"
            )

    @property
    def available(self) -> bool:
        """True when at least one on-chain venue client is configured."""
        return self._uni is not None or self._sushi is not None

    def gas_price_wei(self) -> Optional[int]:
        """
        Current gas price (wei) from the same RPC the quotes come from, or
        None when no venue client is configured or the call fails.  Callers
        use it to net gas out of an opportunity — never a guessed value.
        """
        client = self._uni if self._uni is not None else self._sushi
        w3 = getattr(client, "w3", None)
        if w3 is None:
            return None
        try:
            price = int(w3.eth.gas_price)
        except Exception as exc:
            logger.warning("gas price unavailable: %s", exc)
            return None
        return price if price > 0 else None

    # ── raw venue quotes ──────────────────────────────────────────────────────

    def _sell_quote(self, venue: str) -> Optional[int]:
        """Raw USDC out for selling ``quote_size_wei`` WETH on ``venue``."""
        if venue == "uniswap_v3" and self._uni is not None:
            best = self._uni.best_quote_weth_to_usdc(self.quote_size_wei)
            return best[0] if best else None
        if venue == "sushiswap" and self._sushi is not None:
            return self._sushi.quote_weth_to_usdc(self.quote_size_wei)
        return None

    def _buy_back(self, venue: str, usdc_raw: int) -> Optional[int]:
        """WETH wei out for selling ``usdc_raw`` USDC on ``venue``."""
        if venue == "uniswap_v3" and self._uni is not None:
            best = self._uni.best_quote_usdc_to_weth(usdc_raw)
            return best[0] if best else None
        if venue == "sushiswap" and self._sushi is not None:
            return self._sushi.quote_usdc_to_weth(usdc_raw)
        return None

    def _venues(self) -> list:
        out = []
        if self._uni is not None:
            out.append("uniswap_v3")
        if self._sushi is not None:
            out.append("sushiswap")
        return out

    def _sell_quotes(self) -> Dict[str, int]:
        quotes: Dict[str, int] = {}
        for venue in self._venues():
            try:
                q = self._sell_quote(venue)
            except Exception as exc:
                logger.warning("sell quote on %s failed: %s", venue, exc)
                q = None
            if q and q > 0:
                quotes[venue] = int(q)
        return quotes

    async def _sell_quotes_async(self) -> Dict[str, int]:
        venues = self._venues()
        if not venues:
            return {}
        loop = asyncio.get_running_loop()
        results = await asyncio.gather(
            *(loop.run_in_executor(None, self._sell_quote, v) for v in venues),
            return_exceptions=True,
        )
        quotes: Dict[str, int] = {}
        for venue, res in zip(venues, results):
            if isinstance(res, int) and not isinstance(res, bool) and res > 0:
                quotes[venue] = res
            elif isinstance(res, Exception):
                logger.warning("sell quote on %s failed: %s", venue, res)
        return quotes

    def _quotes_to_prices(self, quotes: Dict[str, int]) -> dict:
        amount_eth = self.quote_size_wei / _WEI_PER_ETH
        return {v: q / _USDC_UNIT / amount_eth for v, q in quotes.items()}

    # ── public synchronous interface ──────────────────────────────────────────

    def get_prices(self) -> dict:
        """
        Return {venue: USDC received per WETH sold} from live on-chain quotes.
        Empty dict when no venue could be quoted.
        """
        return self._quotes_to_prices(self._sell_quotes())

    def scan(self, price: Optional[float] = None) -> Optional[list]:
        """
        Synchronous scan.  Returns ``[opportunity]`` or None.

        ``price`` is accepted for API compatibility and ignored: profitability
        is measured in WETH directly from on-chain quotes.
        """
        if not self.available:
            return None
        quotes = self._sell_quotes()
        if len(quotes) < 2:
            logger.info("Arbitrage scan: %d venue quote(s) available — need 2", len(quotes))
            return None
        opp = evaluate_round_trip(
            self.quote_size_wei, quotes, self._buy_back, self.spread_threshold
        )
        return [opp] if opp else None

    # ── async interface ───────────────────────────────────────────────────────

    async def get_prices_async(self) -> dict:
        """Async get_prices(): venue sell quotes run concurrently."""
        return self._quotes_to_prices(await self._sell_quotes_async())

    async def scan_async(self, price: Optional[float] = None) -> Optional[list]:
        """Async scan: sell quotes concurrently, buy-back quotes in a worker thread."""
        if not self.available:
            return None
        quotes = await self._sell_quotes_async()
        if len(quotes) < 2:
            return None
        loop = asyncio.get_running_loop()
        opp = await loop.run_in_executor(
            None,
            evaluate_round_trip,
            self.quote_size_wei, quotes, self._buy_back, self.spread_threshold,
        )
        return [opp] if opp else None

    async def scan_with_timeout(self, eth_price: float, timeout: float = 5.0) -> list:
        """Scan with a hard timeout — returns [] on timeout to prevent cycle stalls."""
        try:
            return await asyncio.wait_for(self.scan_async(eth_price), timeout=timeout) or []
        except asyncio.TimeoutError:
            logger.warning("ArbitrageScanner.scan_async timed out after %.1fs", timeout)
            return []

    async def scan_bellman(self, w3=None) -> list:
        """
        Run the SPFA Bellman-Ford scanner with CLMM slippage + Monte Carlo.

        Delegates to nexus_arb.bellman_ford.BellmanFordScanner.
        Returns a list of ArbRoute objects sorted by net_profit_usd desc, or
        an empty list if nexus_arb is unavailable or the scan fails.
        """
        try:
            from nexus_arb.bellman_ford import BellmanFordScanner
            scanner = BellmanFordScanner(w3=w3)
            routes  = await scanner.scan()
            logger.info("BellmanFord scan: %d profitable route(s) found", len(routes))
            return routes
        except Exception as exc:
            logger.warning("scan_bellman failed: %s", exc)
            return []
