# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
revenue_system/revenue_reconciliation.py
==========================================
On-chain balance verification and discrepancy detection.

Compares the local SQLite revenue database against actual on-chain
balances for ETH and ERC-20 tokens, then writes JSON and TXT reports.

Supports: Ethereum, Arbitrum, Optimism, Base, Polygon, BSC

Usage
-----
    python revenue_reconciliation.py
    python revenue_reconciliation.py --chain arbitrum --wallet 0x...
    python revenue_reconciliation.py --report-dir ./reports --format both
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import httpx

log = logging.getLogger("revenue_system.reconciliation")

# ── Chain RPC endpoints ───────────────────────────────────────────────────────
_RPC: Dict[str, str] = {
    "ethereum": os.getenv("ETH_RPC_URL",     "https://eth.llamarpc.com"),
    "arbitrum": os.getenv("ARB_RPC_URL",     "https://arb1.arbitrum.io/rpc"),
    "optimism": os.getenv("OP_RPC_URL",      "https://mainnet.optimism.io"),
    "base":     os.getenv("BASE_RPC_URL",    "https://mainnet.base.org"),
    "polygon":  os.getenv("POLYGON_RPC_URL", "https://polygon-rpc.com"),
    "bsc":      os.getenv("BSC_RPC_URL",     "https://bsc-dataseed.binance.org/"),
}

# ── ERC-20 balanceOf ABI (minimal) ───────────────────────────────────────────
_BALANCE_OF_SIG = "0x70a08231"  # balanceOf(address)

# Well-known token addresses per chain (USDC, WETH)
_TOKENS: Dict[str, Dict[str, str]] = {
    "ethereum": {
        "USDC": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        "WETH": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
    },
    "arbitrum": {
        "USDC": "0xFF970A61A04b1cA14834A43f5dE4533eBDDB5CC8",
        "WETH": "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",
    },
    "optimism": {
        "USDC": "0x7F5c764cBc14f9669B88837ca1490cCa17c31607",
        "WETH": "0x4200000000000000000000000000000000000006",
    },
    "base": {
        "USDC": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
        "WETH": "0x4200000000000000000000000000000000000006",
    },
    "polygon": {
        "USDC": "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174",
        "WETH": "0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619",
    },
    "bsc": {
        "USDC": "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d",
        "WETH": "0x2170Ed0880ac9A755fd29B2688956BD959F933F8",
    },
}

USDC_DECIMALS = 6
WETH_DECIMALS = 18
ETH_DECIMALS  = 18


@dataclass
class AssetBalance:
    chain:       str
    wallet:      str
    asset:       str
    on_chain:    float
    in_database: float
    discrepancy: float
    status:      str    # "ok" | "discrepancy" | "stuck" | "error"
    note:        Optional[str] = None


@dataclass
class ReconciliationReport:
    generated_at:  str
    wallet:        str
    chains:        List[str]
    balances:      List[AssetBalance]
    total_on_chain_usd:  float
    total_db_usd:        float
    discrepancy_count:   int
    stuck_count:         int
    error_count:         int


async def _jsonrpc(
    client: httpx.AsyncClient,
    url: str,
    method: str,
    params: list,
    timeout: float = 8.0,
) -> Any:
    resp = await client.post(
        url,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        raise ValueError(f"RPC error: {data['error']}")
    return data["result"]


async def _get_eth_balance(
    client: httpx.AsyncClient,
    rpc: str,
    wallet: str,
) -> float:
    raw = await _jsonrpc(client, rpc, "eth_getBalance", [wallet, "latest"])
    return int(raw, 16) / (10 ** ETH_DECIMALS)


async def _get_token_balance(
    client: httpx.AsyncClient,
    rpc: str,
    token_addr: str,
    wallet: str,
    decimals: int,
) -> float:
    # Encode balanceOf(wallet) call data
    padded = wallet.lower().replace("0x", "").zfill(64)
    data = _BALANCE_OF_SIG + padded
    raw = await _jsonrpc(
        client, rpc, "eth_call",
        [{"to": token_addr, "data": data}, "latest"],
    )
    return int(raw, 16) / (10 ** decimals)


async def fetch_on_chain_balances(
    wallet: str,
    chains: Optional[List[str]] = None,
) -> Dict[str, Dict[str, float]]:
    """
    Return {chain: {asset: balance}} for all configured chains.

    All exceptions are caught and logged — no silent failures.
    """
    target_chains = chains or list(_RPC.keys())
    result: Dict[str, Dict[str, float]] = {}

    async with httpx.AsyncClient() as client:
        for chain in target_chains:
            rpc = _RPC.get(chain)
            if not rpc:
                log.warning("No RPC configured for chain: %s", chain)
                continue

            chain_balances: Dict[str, float] = {}
            try:
                eth_bal = await _get_eth_balance(client, rpc, wallet)
                native = "MATIC" if chain == "polygon" else ("BNB" if chain == "bsc" else "ETH")
                chain_balances[native] = eth_bal
                log.debug("[%s] %s: %.6f", chain, native, eth_bal)
            except Exception as exc:
                log.error("[%s] Failed to fetch ETH balance: %s", chain, exc)

            tokens = _TOKENS.get(chain, {})
            for symbol, addr in tokens.items():
                decimals = USDC_DECIMALS if symbol == "USDC" else WETH_DECIMALS
                try:
                    bal = await _get_token_balance(client, rpc, addr, wallet, decimals)
                    chain_balances[symbol] = bal
                    log.debug("[%s] %s: %.6f", chain, symbol, bal)
                except Exception as exc:
                    log.error("[%s] Failed to fetch %s balance: %s", chain, symbol, exc)

            result[chain] = chain_balances

    return result


def _get_db_net_withdrawals(
    base_dir: str,
    wallet: str,
    chain: str,
    asset: str,
) -> float:
    """Sum of net amounts recorded in the database for a given wallet+chain+asset."""
    try:
        from revenue_system.revenue_recording import find_database
        import sqlite3
        db = find_database(base_dir)
        with sqlite3.connect(db) as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(amount), 0)
                FROM withdrawals
                WHERE chain=? AND asset=?
                  AND (to_address=? OR from_address=?)
                  AND status='confirmed'
                """,
                (chain, asset, wallet, wallet),
            ).fetchone()
            return float(row[0]) if row else 0.0
    except Exception as exc:
        log.warning("DB query for %s/%s/%s failed: %s", chain, wallet, asset, exc)
        return 0.0


async def reconcile(
    wallet: str,
    base_dir: str = ".",
    chains: Optional[List[str]] = None,
    report_dir: str = "./reports",
    output_format: str = "both",
) -> ReconciliationReport:
    """
    Run a full reconciliation: on-chain vs database.

    Parameters
    ----------
    wallet         : Ethereum address to check
    base_dir       : project root (for DB lookup)
    chains         : subset of chains to check (default: all 6)
    report_dir     : directory to write reports
    output_format  : "json" | "txt" | "both"

    Returns
    -------
    ReconciliationReport dataclass
    """
    log.info("Reconciliation started | wallet=%s", wallet[:12] + "…")
    on_chain = await fetch_on_chain_balances(wallet, chains)

    balances: List[AssetBalance] = []
    for chain, assets in on_chain.items():
        for asset, oc_bal in assets.items():
            db_bal = _get_db_net_withdrawals(base_dir, wallet, chain, asset)
            disc   = round(oc_bal - db_bal, 8)

            if abs(disc) < 1e-6:
                status = "ok"
            elif db_bal == 0 and oc_bal > 0:
                status = "stuck"  # funds on-chain not recorded
            else:
                status = "discrepancy"

            balances.append(AssetBalance(
                chain=chain, wallet=wallet, asset=asset,
                on_chain=oc_bal, in_database=db_bal,
                discrepancy=disc, status=status,
            ))

    report = ReconciliationReport(
        generated_at=datetime.utcnow().isoformat() + "Z",
        wallet=wallet,
        chains=list(on_chain.keys()),
        balances=balances,
        total_on_chain_usd=0.0,  # USD conversion omitted (no price oracle dependency)
        total_db_usd=0.0,
        discrepancy_count=sum(1 for b in balances if b.status == "discrepancy"),
        stuck_count=sum(1 for b in balances if b.status == "stuck"),
        error_count=sum(1 for b in balances if b.status == "error"),
    )

    _write_reports(report, report_dir, output_format)

    # Persist to DB
    try:
        from revenue_system.revenue_recording import find_database
        import sqlite3
        db = find_database(base_dir)
        with sqlite3.connect(db) as conn:
            for b in balances:
                conn.execute(
                    """INSERT INTO reconciliation_log
                       (chain, wallet_address, asset, on_chain_balance, db_balance, status, notes)
                       VALUES (?,?,?,?,?,?,?)""",
                    (b.chain, b.wallet, b.asset, b.on_chain, b.in_database, b.status, b.note),
                )
    except Exception as exc:
        log.warning("Could not persist reconciliation to DB: %s", exc)

    log.info(
        "Reconciliation complete | %d ok | %d discrepancy | %d stuck | %d error",
        sum(1 for b in balances if b.status == "ok"),
        report.discrepancy_count, report.stuck_count, report.error_count,
    )
    return report


def _write_reports(
    report: ReconciliationReport,
    report_dir: str,
    fmt: str,
) -> None:
    Path(report_dir).mkdir(parents=True, exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    wallet_short = report.wallet[:8]

    if fmt in ("json", "both"):
        path = Path(report_dir) / f"reconciliation_{wallet_short}_{ts}.json"
        path.write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
        log.info("JSON report: %s", path)

    if fmt in ("txt", "both"):
        path = Path(report_dir) / f"reconciliation_{wallet_short}_{ts}.txt"
        lines = [
            "AUREON Revenue Reconciliation Report",
            "=" * 60,
            f"Generated : {report.generated_at}",
            f"Wallet    : {report.wallet}",
            f"Chains    : {', '.join(report.chains)}",
            "",
            f"Summary   : {report.discrepancy_count} discrepancies | "
            f"{report.stuck_count} stuck | {report.error_count} errors",
            "",
            "Balances",
            "-" * 60,
        ]
        for b in report.balances:
            icon = "✓" if b.status == "ok" else ("⚠" if b.status == "stuck" else "✗")
            lines.append(
                f"  {icon} {b.chain:<10} {b.asset:<6}  "
                f"on-chain={b.on_chain:.6f}  db={b.in_database:.6f}  "
                f"diff={b.discrepancy:+.6f}  [{b.status}]"
            )
        lines += ["", ""]
        path.write_text("\n".join(lines), encoding="utf-8")
        log.info("TXT report: %s", path)


async def _main(args) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
    )
    wallet = args.wallet or os.getenv("WALLET_ADDRESS", "")
    if not wallet:
        print("ERROR: provide --wallet 0x... or set WALLET_ADDRESS in .env", file=sys.stderr)
        sys.exit(1)

    chains = [args.chain] if args.chain else None
    await reconcile(
        wallet=wallet,
        base_dir=args.base_dir,
        chains=chains,
        report_dir=args.report_dir,
        output_format=args.format,
    )


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    from dotenv import load_dotenv
    load_dotenv()

    p = argparse.ArgumentParser(description="AUREON on-chain reconciliation")
    p.add_argument("--wallet",     help="Wallet address (or set WALLET_ADDRESS)")
    p.add_argument("--chain",      help="Single chain to check (default: all 6)")
    p.add_argument("--base-dir",   default=".", help="Project root for DB lookup")
    p.add_argument("--report-dir", default="./reports", help="Output directory")
    p.add_argument("--format",     default="both", choices=["json", "txt", "both"])
    asyncio.run(_main(p.parse_args()))
