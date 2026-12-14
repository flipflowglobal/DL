#!/usr/bin/env python3
"""
AUREON Test Harness — Smoke / Soak / Stress
============================================
Tests the FastAPI server at localhost:8010.

Usage:
  python test_harness.py smoke
  python test_harness.py soak 60      # 1 min
  python test_harness.py soak 180     # 3 min
  python test_harness.py soak 360     # 6 min
  python test_harness.py soak 720     # 12 min
  python test_harness.py stress 60    # 1 min
  python test_harness.py stress 180   # 3 min
  python test_harness.py stress 360   # 6 min
  python test_harness.py stress 720   # 12 min
  python test_harness.py all          # full suite
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import tracemalloc
from dataclasses import dataclass, field
from typing import Any

import httpx

BASE = os.getenv("TEST_URL", "http://127.0.0.1:8010")
TIMEOUT = 10.0


# ── Metrics collector ─────────────────────────────────────────────────────────

@dataclass
class Metrics:
    total_requests: int = 0
    successes: int = 0
    failures: int = 0
    latencies: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=dict)
    status_codes: dict[int, int] = field(default_factory=dict)
    start_time: float = 0.0
    end_time: float = 0.0

    def record(self, status: int, latency: float, error: str | None = None):
        self.total_requests += 1
        self.latencies.append(latency)
        self.status_codes[status] = self.status_codes.get(status, 0) + 1
        if 200 <= status < 400:
            self.successes += 1
        else:
            self.failures += 1
            if error:
                self.errors[error] = self.errors.get(error, 0) + 1

    @property
    def duration(self) -> float:
        return self.end_time - self.start_time

    @property
    def rps(self) -> float:
        return self.total_requests / max(self.duration, 0.001)

    def percentile(self, p: float) -> float:
        """Nearest-rank percentile (p in [0, 100])."""
        if not self.latencies:
            return 0.0
        import math
        s = sorted(self.latencies)
        rank = max(1, math.ceil(len(s) * p / 100))
        return s[min(rank, len(s)) - 1]

    def summary(self) -> dict[str, Any]:
        return {
            "total_requests": self.total_requests,
            "successes": self.successes,
            "failures": self.failures,
            "success_rate": f"{self.successes / max(self.total_requests, 1) * 100:.1f}%",
            "duration_s": round(self.duration, 2),
            "rps": round(self.rps, 1),
            "latency_p50_ms": round(self.percentile(50) * 1000, 1),
            "latency_p95_ms": round(self.percentile(95) * 1000, 1),
            "latency_p99_ms": round(self.percentile(99) * 1000, 1),
            "latency_max_ms": round(max(self.latencies) * 1000, 1) if self.latencies else 0,
            "status_codes": self.status_codes,
            "errors": self.errors,
        }


# ── Single request helper ─────────────────────────────────────────────────────

async def hit(client: httpx.AsyncClient, method: str, url: str, m: Metrics, **kwargs) -> dict | None:
    """
    Issue one request and record exactly one metric sample for it.

    Returns the decoded JSON body for 2xx/3xx responses that carry one, else
    None (e.g. 204 No Content from DELETE is a success with no body).
    """
    t0 = time.monotonic()
    try:
        r = await client.request(method, url, **kwargs)
    except Exception as e:
        m.record(0, time.monotonic() - t0, error=f"{type(e).__name__}: {str(e)[:60]}")
        return None
    lat = time.monotonic() - t0
    if r.status_code >= 400:
        m.record(r.status_code, lat, error=f"HTTP {r.status_code} {method} {url.split('?')[0]}")
        return None
    m.record(r.status_code, lat)
    if r.status_code == 204 or not r.content:
        return None
    try:
        data = r.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else {"_body": data}


# ── Endpoint definitions ──────────────────────────────────────────────────────

ENDPOINTS_GET = [
    ("GET", "/"),
    ("GET", "/health"),
    ("GET", "/status"),
    ("GET", "/agents"),
    ("GET", "/strategies"),
    ("GET", "/chains"),
    ("GET", "/tokens"),
    ("GET", "/memory/test-agent"),
]

ENDPOINTS_POST = [
    ("POST", "/agents", {
        "name": "TestSmoke",
        "strategy": "arb",
        "chain": "ethereum",
        "token": "ETH",
        "initial_capital": 1000.0,
        "trade_size_eth": 0.01,
        "min_profit_usd": 0.5,
        "scan_interval": 60,
        "dry_run": True,
    }),
    ("POST", "/agents", {
        "name": "TestSmoke2",
        "strategy": "adaptive",
        "chain": "arbitrum",
        "token": "ETH",
        "initial_capital": 500.0,
        "trade_size_eth": 0.005,
        "min_profit_usd": 0.1,
        "scan_interval": 120,
        "dry_run": True,
    }),
]


# ── Smoke test ────────────────────────────────────────────────────────────────

async def smoke_test() -> dict:
    print("\n" + "=" * 60)
    print("  SMOKE TEST — Basic endpoint verification")
    print("=" * 60)
    m = Metrics(start_time=time.monotonic())
    agent_ids: list[str] = []

    async with httpx.AsyncClient(base_url=BASE, timeout=TIMEOUT) as c:
        # 1. Health check
        print("  [1/6] Health check...", end=" ", flush=True)
        data = await hit(c, "GET", "/health", m)
        if data and data.get("status") == "ok":
            print(f"OK (v{data.get('version', '?')})")
        else:
            print(f"FAIL — {data}")

        # 2. Root
        print("  [2/6] Root endpoint...", end=" ", flush=True)
        data = await hit(c, "GET", "/", m)
        if data and data.get("system") == "AUREON":
            print(f"OK (v{data.get('version', '?')})")
        else:
            print(f"FAIL — {data}")

        # 3. Discovery endpoints
        print("  [3/6] Discovery endpoints...", end=" ", flush=True)
        ok = 0
        for ep in ["/strategies", "/chains", "/tokens"]:
            before = m.successes
            await hit(c, "GET", ep, m)
            ok += m.successes - before
        print(f"{'OK' if ok == 3 else 'FAIL'} ({ok}/3 endpoints)")

        # 4. Create agents
        print("  [4/6] Create agents...", end=" ", flush=True)
        for _, url, body in ENDPOINTS_POST:
            data = await hit(c, "POST", url, m, json=body)
            if data and "agent_id" in data:
                agent_ids.append(data["agent_id"])
        n_post = len(ENDPOINTS_POST)
        print(f"{'OK' if len(agent_ids) == n_post else 'FAIL'} ({len(agent_ids)}/{n_post} agents)")

        # 5. List + Get agents
        print("  [5/6] List + Get agents...", end=" ", flush=True)
        before = m.successes
        await hit(c, "GET", "/agents", m)
        for aid in agent_ids:
            await hit(c, "GET", f"/agents/{aid}", m)
        ok = m.successes - before
        print(f"{'OK' if ok == len(agent_ids) + 1 else 'FAIL'} ({ok}/{len(agent_ids) + 1})")

        # 6. Delete agents (cleanup)
        print("  [6/6] Cleanup (delete agents)...", end=" ", flush=True)
        before = m.successes
        for aid in agent_ids:
            await hit(c, "DELETE", f"/agents/{aid}", m)
        ok = m.successes - before
        print(f"{'OK' if ok == len(agent_ids) else 'FAIL'} ({ok}/{len(agent_ids)} deleted)")

    m.end_time = time.monotonic()
    return m.summary()


# ── Soak test ─────────────────────────────────────────────────────────────────

async def soak_test(duration_s: int) -> dict:
    print("\n" + "=" * 60)
    print(f"  SOAK TEST — Sustained load for {duration_s}s")
    print("=" * 60)
    m = Metrics(start_time=time.monotonic())
    interval = 0.5  # request every 500ms
    created_ids: list[str] = []

    async with httpx.AsyncClient(base_url=BASE, timeout=TIMEOUT) as c:
        # Seed some agents
        for i in range(3):
            body = {
                "name": f"Soak{i}",
                "strategy": "arb",
                "chain": "ethereum",
                "token": "ETH",
                "initial_capital": 1000.0,
                "trade_size_eth": 0.01,
                "min_profit_usd": 0.1,
                "scan_interval": 30,
                "dry_run": True,
            }
            data = await hit(c, "POST", "/agents", m, json=body)
            if data and "agent_id" in data:
                created_ids.append(data["agent_id"])

        elapsed = 0.0
        cycle = 0
        while elapsed < duration_s:
            cycle += 1
            t0 = time.monotonic()

            # Rotate through endpoints
            for method, url, *_ in ENDPOINTS_GET:
                await hit(c, method, url, m)

            # Check agents list
            await hit(c, "GET", "/agents", m)

            # Memory endpoint
            await hit(c, "GET", "/memory/soak-test", m)

            # Periodically create/delete an agent
            if cycle % 20 == 0:
                body = {
                    "name": f"SoakCycle{cycle}",
                    "strategy": "adaptive",
                    "chain": "arbitrum",
                    "token": "ETH",
                    "initial_capital": 500.0,
                    "trade_size_eth": 0.005,
                    "min_profit_usd": 0.01,
                    "scan_interval": 60,
                    "dry_run": True,
                }
                data = await hit(c, "POST", "/agents", m, json=body)
                if data and "agent_id" in data:
                    created_ids.append(data["agent_id"])
                    if len(created_ids) > 10:
                        old = created_ids.pop(0)
                        await hit(c, "DELETE", f"/agents/{old}", m)

            elapsed = time.monotonic() - m.start_time
            if cycle % 10 == 0:
                print(f"  [{elapsed:.0f}s] {m.total_requests} reqs, "
                      f"{m.rps:.1f} rps, {m.successes}/{m.total_requests} ok")

            await asyncio.sleep(max(0, interval - (time.monotonic() - t0)))

        # Cleanup
        for aid in created_ids:
            await hit(c, "DELETE", f"/agents/{aid}", m)

    m.end_time = time.monotonic()
    return m.summary()


# ── Stress test ───────────────────────────────────────────────────────────────

async def stress_test(duration_s: int) -> dict:
    print("\n" + "=" * 60)
    print(f"  STRESS TEST — High concurrency for {duration_s}s")
    print("=" * 60)
    m = Metrics(start_time=time.monotonic())
    concurrency = 20  # 20 concurrent workers
    created_ids: list[str] = []
    id_lock = asyncio.Lock()

    async def worker(wid: int, client: httpx.AsyncClient):
        while time.monotonic() - m.start_time < duration_s:
            # Random endpoint selection
            import random
            endpoints = ENDPOINTS_GET + [("POST", "/agents", {
                "name": f"StressW{wid}T{m.total_requests}",
                "strategy": random.choice(["arb", "ppo", "adaptive"]),
                "chain": "ethereum",
                "token": "ETH",
                "initial_capital": 1000.0,
                "trade_size_eth": 0.01,
                "min_profit_usd": 0.01,
                "scan_interval": 60,
                "dry_run": True,
            })]
            method, url, *rest = random.choice(endpoints)
            body = rest[0] if rest else None
            kwargs = {"json": body} if body else {}

            data = await hit(client, method, url, m, **kwargs)
            if data and "agent_id" in data:
                async with id_lock:
                    created_ids.append(data["agent_id"])

            # Occasionally delete an agent
            if m.total_requests % 50 == 0:
                old = None
                async with id_lock:
                    if created_ids:
                        old = created_ids.pop(0)
                if old is not None:
                    await hit(client, "DELETE", f"/agents/{old}", m)

            await asyncio.sleep(random.uniform(0.01, 0.1))

    async with httpx.AsyncClient(base_url=BASE, timeout=TIMEOUT) as c:
        # Seed initial agents
        for i in range(5):
            body = {
                "name": f"StressSeed{i}",
                "strategy": "arb",
                "chain": "ethereum",
                "token": "ETH",
                "initial_capital": 1000.0,
                "trade_size_eth": 0.01,
                "min_profit_usd": 0.1,
                "scan_interval": 30,
                "dry_run": True,
            }
            data = await hit(c, "POST", "/agents", m, json=body)
            if data and "agent_id" in data:
                created_ids.append(data["agent_id"])

        print(f"  Launching {concurrency} concurrent workers...")
        tasks = [asyncio.create_task(worker(i, c)) for i in range(concurrency)]

        # Progress reporter
        while time.monotonic() - m.start_time < duration_s:
            await asyncio.sleep(5)
            elapsed = time.monotonic() - m.start_time
            mem = tracemalloc.get_traced_memory()
            print(f"  [{elapsed:.0f}s] {m.total_requests} reqs, "
                  f"{m.rps:.1f} rps, {m.successes}/{m.total_requests} ok, "
                  f"harness-mem={mem[0] / 1024 / 1024:.1f}MB")

        await asyncio.gather(*tasks, return_exceptions=True)

        # Cleanup
        for aid in created_ids:
            await hit(c, "DELETE", f"/agents/{aid}", m)

    m.end_time = time.monotonic()
    return m.summary()


# ── Main ──────────────────────────────────────────────────────────────────────

def print_report(name: str, result: dict):
    print(f"\n{'─' * 60}")
    print(f"  {name} REPORT")
    print(f"{'─' * 60}")
    for k, v in result.items():
        if isinstance(v, dict):
            print(f"  {k}:")
            for k2, v2 in v.items():
                print(f"    {k2}: {v2}")
        else:
            print(f"  {k}: {v}")
    print(f"{'─' * 60}\n")


async def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    mode = sys.argv[1].lower()
    duration = int(sys.argv[2]) if len(sys.argv) > 2 else 60

    tracemalloc.start()

    # Check server is up
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=5.0) as c:
            r = await c.get("/health")
            if r.status_code != 200:
                print(f"ERROR: Server at {BASE} returned {r.status_code}")
                sys.exit(1)
            print(f"  Server online at {BASE} — {r.json().get('status', '?')}")
    except Exception as e:
        print(f"ERROR: Cannot reach server at {BASE}: {e}")
        print("  Start the server first: uvicorn main:app --host 127.0.0.1 --port 8010")
        sys.exit(1)

    results = {}

    if mode in ("smoke", "all"):
        results["smoke"] = await smoke_test()
        print_report("SMOKE TEST", results["smoke"])
        if mode == "smoke":
            return

    durations_soak = [60, 180, 360, 720] if mode == "all" else [duration]
    durations_stress = [60, 180, 360, 720] if mode == "all" else [duration]

    for d in durations_soak:
        key = f"soak_{d}s"
        results[key] = await soak_test(d)
        print_report(f"SOAK {d}s", results[key])

    for d in durations_stress:
        key = f"stress_{d}s"
        results[key] = await stress_test(d)
        print_report(f"STRESS {d}s", results[key])

    # Final summary
    print("\n" + "=" * 60)
    print("  FINAL SUMMARY")
    print("=" * 60)
    for name, r in results.items():
        print(f"  {name:20s}  {r['total_requests']:>6d} reqs  "
              f"{r['rps']:>7.1f} rps  "
              f"{r['success_rate']:>6s}  "
              f"p99={r['latency_p99_ms']:>7.1f}ms  "
              f"max={r['latency_max_ms']:>7.1f}ms")
    print("=" * 60)

    # Memory
    current, peak = tracemalloc.get_traced_memory()
    print(f"\n  Peak memory: {peak / 1024 / 1024:.1f} MB")
    tracemalloc.stop()

    # Dump JSON report
    report_path = os.path.join(os.path.dirname(__file__), "test_report.json")
    with open(report_path, "w") as f:
        json.dump(results, f, indent=2)
    print(f"  Full report saved to {report_path}")


if __name__ == "__main__":
    asyncio.run(main())
