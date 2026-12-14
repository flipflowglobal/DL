# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
revenue_system/chain_monitor_fixed.py
RPC health monitoring daemon — zero silent failures.

Supports 6 chains: Ethereum, Arbitrum, Optimism, Base, Polygon, BSC.
All exceptions are caught, logged, and recorded to the database.

Usage
-----
Standalone:
    python chain_monitor_fixed.py
    python chain_monitor_fixed.py --daemon
    python chain_monitor_fixed.py --once

In-process:
    monitor = ChainMonitor(base_dir='.')
    await monitor.run(interval=30)
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import httpx

log = logging.getLogger("revenue_system.chain_monitor")

# ── Chain configurations ──────────────────────────────────────────────────────
@dataclass
class ChainConfig:
    name:       str
    chain_id:   int
    rpc_env:    str               # env var name for RPC URL
    rpc_url:    str               # fallback public endpoint
    timeout_s:  float = 5.0
    warn_ms:    float = 500.0     # latency above which status = "slow"


CHAINS: List[ChainConfig] = [
    ChainConfig(
        name="ethereum",  chain_id=1,
        rpc_env="ETH_RPC_URL",
        rpc_url=os.getenv("ETH_RPC_URL",
                          "https://eth.llamarpc.com"),
    ),
    ChainConfig(
        name="arbitrum",  chain_id=42161,
        rpc_env="ARB_RPC_URL",
        rpc_url=os.getenv("ARB_RPC_URL",
                          "https://arb1.arbitrum.io/rpc"),
    ),
    ChainConfig(
        name="optimism",  chain_id=10,
        rpc_env="OP_RPC_URL",
        rpc_url=os.getenv("OP_RPC_URL",
                          "https://mainnet.optimism.io"),
    ),
    ChainConfig(
        name="base",      chain_id=8453,
        rpc_env="BASE_RPC_URL",
        rpc_url=os.getenv("BASE_RPC_URL",
                          "https://mainnet.base.org"),
    ),
    ChainConfig(
        name="polygon",   chain_id=137,
        rpc_env="POLYGON_RPC_URL",
        rpc_url=os.getenv("POLYGON_RPC_URL",
                          "https://polygon-rpc.com"),
    ),
    ChainConfig(
        name="bsc",       chain_id=56,
        rpc_env="BSC_RPC_URL",
        rpc_url=os.getenv("BSC_RPC_URL",
                          "https://bsc-dataseed.binance.org/"),
    ),
]


def redact_rpc_url(url: str) -> str:
    """
    Strip path / query / credentials from an RPC URL before it is logged or
    stored — hosted RPC URLs embed the API key in the path
    (e.g. https://eth-mainnet.g.alchemy.com/v2/<KEY>).
    """
    try:
        from urllib.parse import urlsplit
        parts = urlsplit(url)
        if not parts.scheme or not parts.hostname:
            return "<invalid-url>"
        host = parts.hostname + (f":{parts.port}" if parts.port else "")
        redacted = f"{parts.scheme}://{host}"
        if parts.path not in ("", "/") or parts.query:
            redacted += "/…"
        return redacted
    except Exception:
        return "<invalid-url>"


@dataclass
class HealthResult:
    chain:        str
    rpc_url:      str
    block_number: Optional[int]
    latency_ms:   Optional[float]
    status:       str             # "ok" | "slow" | "error" | "timeout"
    error:        Optional[str]
    checked_at:   float = field(default_factory=time.time)


class ChainMonitor:
    """
    Async RPC health monitor. Records every check to the revenue database.

    Parameters
    ----------
    base_dir    : project root (used to find/create revenue.db)
    chains      : list of ChainConfig to monitor (default: all 6)
    interval    : seconds between check cycles (default: 30)
    """

    def __init__(
        self,
        base_dir: str = ".",
        chains: Optional[List[ChainConfig]] = None,
        interval: float = 30.0,
    ) -> None:
        self.base_dir = base_dir
        self.chains   = chains or CHAINS
        self.interval = interval
        self._stop    = False

        # Lazily import to avoid hard dependency
        self._recorder = None

    def _get_recorder(self):
        if self._recorder is None:
            try:
                from revenue_system.revenue_recording import record_chain_health
                self._recorder = record_chain_health
            except ImportError:
                try:
                    sys.path.insert(0, str(Path(__file__).parent.parent))
                    from revenue_system.revenue_recording import record_chain_health
                    self._recorder = record_chain_health
                except ImportError:
                    log.warning("revenue_recording not available — DB logging disabled")
                    self._recorder = lambda *a, **kw: None
        return self._recorder

    async def _check_chain(self, chain: ChainConfig, client: httpx.AsyncClient) -> HealthResult:
        """Ping `eth_blockNumber` and measure latency."""
        real_url = os.getenv(chain.rpc_env) or chain.rpc_url
        rpc_url = redact_rpc_url(real_url)   # what gets logged / stored

        def _scrub(exc: BaseException) -> str:
            return str(exc).replace(real_url, rpc_url)

        t0 = time.monotonic()
        try:
            resp = await client.post(
                real_url,
                json={"jsonrpc": "2.0", "method": "eth_blockNumber", "params": [], "id": 1},
                timeout=chain.timeout_s,
            )
            latency_ms = (time.monotonic() - t0) * 1000
            resp.raise_for_status()
            payload = resp.json()

            if "error" in payload:
                return HealthResult(
                    chain=chain.name, rpc_url=rpc_url,
                    block_number=None, latency_ms=round(latency_ms, 2),
                    status="error", error=str(payload["error"]),
                )
            result = payload.get("result")
            if not isinstance(result, str) or not result.startswith("0x"):
                return HealthResult(
                    chain=chain.name, rpc_url=rpc_url,
                    block_number=None, latency_ms=round(latency_ms, 2),
                    status="error", error=f"malformed eth_blockNumber result: {result!r}",
                )

            block = int(result, 16)
            status = "slow" if latency_ms > chain.warn_ms else "ok"
            return HealthResult(
                chain=chain.name, rpc_url=rpc_url,
                block_number=block, latency_ms=round(latency_ms, 2),
                status=status, error=None,
            )

        except httpx.TimeoutException as exc:
            latency_ms = (time.monotonic() - t0) * 1000
            log.warning("[%s] Timeout after %.0fms: %s", chain.name, latency_ms, _scrub(exc))
            return HealthResult(
                chain=chain.name, rpc_url=rpc_url,
                block_number=None, latency_ms=round(latency_ms, 2),
                status="timeout", error=f"Timeout: {_scrub(exc)}",
            )
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            # Expected transient network / endpoint errors (rate limits, 5xx,
            # DNS blips). Log a single line, not a full traceback — this runs
            # every cycle and would otherwise flood the logs.
            latency_ms = (time.monotonic() - t0) * 1000
            log.warning("[%s] RPC unreachable: %s", chain.name, _scrub(exc))
            return HealthResult(
                chain=chain.name, rpc_url=rpc_url,
                block_number=None, latency_ms=round(latency_ms, 2),
                status="error", error=_scrub(exc),
            )
        except Exception as exc:
            latency_ms = (time.monotonic() - t0) * 1000
            log.error("[%s] Check failed: %s", chain.name, _scrub(exc))
            return HealthResult(
                chain=chain.name, rpc_url=rpc_url,
                block_number=None, latency_ms=round(latency_ms, 2),
                status="error", error=_scrub(exc),
            )

    async def check_all(self) -> List[HealthResult]:
        """Run one check cycle across all configured chains."""
        async with httpx.AsyncClient() as client:
            tasks = [self._check_chain(c, client) for c in self.chains]
            results = await asyncio.gather(*tasks, return_exceptions=True)

        record = self._get_recorder()
        out: List[HealthResult] = []
        for res in results:
            if isinstance(res, Exception):
                log.error("Unexpected gather exception: %s", res, exc_info=True)
                continue
            out.append(res)
            try:
                # sqlite I/O is blocking — keep it off the event loop
                await asyncio.to_thread(record, self.base_dir, {
                    "chain":         res.chain,
                    "rpc_url":       res.rpc_url,
                    "block_number":  res.block_number,
                    "latency_ms":    res.latency_ms,
                    "status":        res.status,
                    "error_message": res.error,
                })
            except Exception as exc:
                log.error("DB record failed for %s: %s", res.chain, exc)

            icon = "✓" if res.status == "ok" else ("⚠" if res.status == "slow" else "✗")
            log.info(
                "%s %-10s  block=%-10s  latency=%-8s  %s",
                icon, res.chain,
                res.block_number if res.block_number is not None else "–",
                f"{res.latency_ms:.0f}ms" if res.latency_ms is not None else "–",
                res.error or "",
            )
        return out

    async def run(self, interval: Optional[float] = None, once: bool = False) -> None:
        """
        Run the monitor loop.

        Parameters
        ----------
        interval : override default interval (seconds)
        once     : if True, run a single cycle and return
        """
        self._stop = False
        cycle_interval = interval or self.interval
        log.info(
            "Chain monitor started | chains=%d | interval=%.0fs",
            len(self.chains), cycle_interval,
        )
        while not self._stop:
            try:
                results = await self.check_all()
                ok  = sum(1 for r in results if r.status == "ok")
                bad = sum(1 for r in results if r.status in ("error", "timeout"))
                log.info("Cycle complete | %d/%d ok | %d errors", ok, len(results), bad)
            except Exception as exc:
                log.error("Monitor cycle exception: %s", exc, exc_info=True)

            if once:
                break
            await asyncio.sleep(cycle_interval)

    def stop(self) -> None:
        """Signal the run loop to exit after the current cycle."""
        self._stop = True
        log.info("Chain monitor stop requested")


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


async def _main(args) -> None:
    monitor = ChainMonitor(
        base_dir=args.base_dir,
        interval=args.interval,
    )

    if args.daemon:
        def _sig(*_):
            monitor.stop()
        signal.signal(signal.SIGTERM, _sig)
        signal.signal(signal.SIGINT, _sig)

    await monitor.run(once=args.once)


if __name__ == "__main__":
    import argparse

    _setup_logging()
    p = argparse.ArgumentParser(description="AUREON chain RPC monitor")
    p.add_argument("--daemon",    action="store_true", help="Run until SIGTERM")
    p.add_argument("--once",      action="store_true", help="Single scan then exit")
    p.add_argument("--interval",  type=float, default=30.0, metavar="SEC")
    p.add_argument("--base-dir",  default=".", help="Project root for DB lookup")
    ns = p.parse_args()

    try:
        asyncio.run(_main(ns))
    except KeyboardInterrupt:
        pass
