# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
revenue_system/revenue_reconciliation.py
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
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

log = logging.getLogger("revenue_system.reconciliation")

# ── Chain RPC endpoints ───────────────────────────────────────────────────────
# (env var, public fallback). Resolved at call time so .env changes loaded
# after import are honoured.
_RPC_SOURCES: Dict[str, Tuple[str, str]] = {
    "ethereum": ("ETH_RPC_URL",     "https://eth.llamarpc.com"),
    "arbitrum": ("ARB_RPC_URL",     "https://arb1.arbitrum.io/rpc"),
    "optimism": ("OP_RPC_URL",      "https://mainnet.optimism.io"),
    "base":     ("BASE_RPC_URL",    "https://mainnet.base.org"),
    "polygon":  ("POLYGON_RPC_URL", "https://polygon-rpc.com"),
    "bsc":      ("BSC_RPC_URL",     "https://bsc-dataseed.binance.org/"),
}


def rpc_url_for(chain: str) -> Optional[str]:
    src = _RPC_SOURCES.get(chain)
    if src is None:
        return None
    env, fallback = src
    return os.getenv(env) or fallback


# Backwards-compatible snapshot of the resolved endpoints.
_RPC: Dict[str, str] = {c: rpc_url_for(c) or "" for c in _RPC_SOURCES}

# ── ERC-20 balanceOf selector ────────────────────────────────────────────────
_BALANCE_OF_SIG = "0x70a08231"  # keccak256("balanceOf(address)")[:4]

# Native gas token symbol per chain.
_NATIVE: Dict[str, str] = {
    "ethereum": "ETH", "arbitrum": "ETH", "optimism": "ETH",
    "base": "ETH", "polygon": "MATIC", "bsc": "BNB",
}

# Well-known token contracts per chain: symbol -> (address, decimals).
# Decimals are per-deployment: Binance-Peg USDC on BSC uses 18, not 6.
# "USDC" is Circle's native USDC; "USDC.e" is the older bridged token.
_TOKENS: Dict[str, Dict[str, Tuple[str, int]]] = {
    "ethereum": {
        "USDC":   ("0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", 6),
        "WETH":   ("0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2", 18),
    },
    "arbitrum": {
        "USDC":   ("0xaf88d065e77c8cC2239327C5EDb3A432268e5831", 6),
        "USDC.e": ("0xFF970A61A04b1cA14834A43f5dE4533eBDDB5CC8", 6),
        "WETH":   ("0x82aF49447D8a07e3bd95BD0d56f35241523fBab1", 18),
    },
    "optimism": {
        "USDC":   ("0x0b2C639c533813f4Aa9D7837CAf62653d097Ff85", 6),
        "USDC.e": ("0x7F5c764cBc14f9669B88837ca1490cCa17c31607", 6),
        "WETH":   ("0x4200000000000000000000000000000000000006", 18),
    },
    "base": {
        "USDC":   ("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", 6),
        "WETH":   ("0x4200000000000000000000000000000000000006", 18),
    },
    "polygon": {
        "USDC":   ("0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359", 6),
        "USDC.e": ("0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174", 6),
        "WETH":   ("0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619", 18),
    },
    "bsc": {
        "USDC":   ("0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d", 18),
        "WETH":   ("0x2170Ed0880ac9A755fd29B2688956BD959F933F8", 18),
    },
}

USDC_DECIMALS = 6
WETH_DECIMALS = 18
ETH_DECIMALS  = 18

# Balances closer than this (in token units) are considered equal.
TOLERANCE = 1e-6


@dataclass
class AssetBalance:
    chain:       str
    wallet:      str
    asset:       str
    on_chain:    Optional[float]   # None when the RPC read failed
    in_database: Optional[float]   # None when the DB read failed
    discrepancy: Optional[float]
    status:      str    # "ok" | "discrepancy" | "stuck" | "error"
    note:        Optional[str] = None


@dataclass
class ReconciliationReport:
    generated_at:  str
    wallet:        str
    chains:        List[str]
    balances:      List[AssetBalance]
    # USD totals require a price oracle, which reconciliation deliberately
    # does not depend on: they are reported as unavailable (None), never 0.
    total_on_chain_usd:  Optional[float]
    total_db_usd:        Optional[float]
    discrepancy_count:   int
    stuck_count:         int
    error_count:         int


def _is_address(addr: str) -> bool:
    if not isinstance(addr, str) or not addr.startswith("0x") or len(addr) != 42:
        return False
    try:
        int(addr[2:], 16)
        return True
    except ValueError:
        return False


def _parse_quantity(raw: Any) -> int:
    """Parse a JSON-RPC hex quantity / eth_call word; '0x' means zero."""
    if not isinstance(raw, str) or not raw.startswith("0x"):
        raise ValueError(f"malformed RPC hex value: {raw!r}")
    return int(raw, 16) if len(raw) > 2 else 0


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
    if "result" not in data:
        raise ValueError("RPC response has no result")
    return data["result"]


async def _get_eth_balance(
    client: httpx.AsyncClient,
    rpc: str,
    wallet: str,
) -> float:
    raw = await _jsonrpc(client, rpc, "eth_getBalance", [wallet, "latest"])
    return _parse_quantity(raw) / (10 ** ETH_DECIMALS)


def encode_balance_of(wallet: str) -> str:
    """ABI-encode balanceOf(wallet) calldata."""
    if not _is_address(wallet):
        raise ValueError(f"invalid address: {wallet!r}")
    return _BALANCE_OF_SIG + wallet[2:].lower().zfill(64)


async def _get_token_balance(
    client: httpx.AsyncClient,
    rpc: str,
    token_addr: str,
    wallet: str,
    decimals: int,
) -> float:
    raw = await _jsonrpc(
        client, rpc, "eth_call",
        [{"to": token_addr, "data": encode_balance_of(wallet)}, "latest"],
    )
    if raw == "0x":
        # empty return data: the address has no contract code
        raise ValueError(f"no contract at {token_addr}")
    return _parse_quantity(raw) / (10 ** decimals)


async def fetch_on_chain_balances(
    wallet: str,
    chains: Optional[List[str]] = None,
    errors: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, Dict[str, float]]:
    """
    Return {chain: {asset: balance}} for all configured chains.

    Reads that fail are logged and omitted from the result; when *errors*
    is given it is filled with {chain: {asset: error message}} so callers
    can report them instead of silently dropping them.
    """
    if not _is_address(wallet):
        raise ValueError(f"invalid wallet address: {wallet!r}")
    target_chains = chains or list(_RPC_SOURCES.keys())
    result: Dict[str, Dict[str, float]] = {}
    errs = errors if errors is not None else {}

    async with httpx.AsyncClient() as client:
        for chain in target_chains:
            rpc = rpc_url_for(chain)
            if not rpc:
                log.warning("No RPC configured for chain: %s", chain)
                errs.setdefault(chain, {})["*"] = "unsupported chain"
                continue

            chain_balances: Dict[str, float] = {}
            native = _NATIVE.get(chain, "ETH")
            try:
                bal = await _get_eth_balance(client, rpc, wallet)
                chain_balances[native] = bal
                log.debug("[%s] %s: %.6f", chain, native, bal)
            except Exception as exc:
                log.error("[%s] Failed to fetch %s balance: %s", chain, native, exc)
                errs.setdefault(chain, {})[native] = str(exc)

            for symbol, (addr, decimals) in _TOKENS.get(chain, {}).items():
                try:
                    bal = await _get_token_balance(client, rpc, addr, wallet, decimals)
                    chain_balances[symbol] = bal
                    log.debug("[%s] %s: %.6f", chain, symbol, bal)
                except Exception as exc:
                    log.error("[%s] Failed to fetch %s balance: %s", chain, symbol, exc)
                    errs.setdefault(chain, {})[symbol] = str(exc)

            result[chain] = chain_balances

    return result


def _get_db_net_withdrawals(
    base_dir: str,
    wallet: str,
    chain: str,
    asset: str,
) -> Optional[float]:
    """
    Net amount the database says *wallet* should hold for chain+asset:
    confirmed transfers into the wallet minus confirmed transfers out of it.
    Address comparison is case-insensitive (checksummed vs lower-case).

    Returns None if the database could not be read.
    """
    try:
        from revenue_system.revenue_recording import find_database
        import sqlite3
        from contextlib import closing
        db = find_database(base_dir)
        w = wallet.lower()
        with closing(sqlite3.connect(db)) as conn:
            row = conn.execute(
                """
                SELECT
                  COALESCE(SUM(CASE WHEN lower(to_address)   = ? THEN amount ELSE 0 END), 0)
                - COALESCE(SUM(CASE WHEN lower(from_address) = ? THEN amount ELSE 0 END), 0)
                FROM withdrawals
                WHERE chain = ? AND asset = ? AND status = 'confirmed'
                  AND (lower(to_address) = ? OR lower(from_address) = ?)
                """,
                (w, w, chain, asset, w, w),
            ).fetchone()
            return float(row[0]) if row else 0.0
    except Exception as exc:
        log.warning("DB query for %s/%s/%s failed: %s", chain, wallet, asset, exc)
        return None


def classify(on_chain: Optional[float], in_db: Optional[float]) -> Tuple[str, Optional[float]]:
    """Return (status, discrepancy) for one asset."""
    if on_chain is None or in_db is None:
        return "error", None
    disc = round(on_chain - in_db, 8)
    if abs(disc) < TOLERANCE:
        return "ok", disc
    if abs(in_db) < TOLERANCE and on_chain > 0:
        return "stuck", disc        # funds on-chain that the DB never recorded
    return "discrepancy", disc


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
    output_format  : "json" | "txt" | "both" | "none"

    Returns
    -------
    ReconciliationReport dataclass. Assets whose on-chain or DB balance
    could not be read are reported with status "error".
    """
    log.info("Reconciliation started | wallet=%s", wallet[:12] + "…")
    errors: Dict[str, Dict[str, str]] = {}
    on_chain = await fetch_on_chain_balances(wallet, chains, errors=errors)

    balances: List[AssetBalance] = []
    for chain, assets in on_chain.items():
        for asset, oc_bal in assets.items():
            # sqlite I/O is blocking — keep it off the event loop
            db_bal = await asyncio.to_thread(_get_db_net_withdrawals, base_dir, wallet, chain, asset)
            status, disc = classify(oc_bal, db_bal)
            balances.append(AssetBalance(
                chain=chain, wallet=wallet, asset=asset,
                on_chain=oc_bal, in_database=db_bal,
                discrepancy=disc, status=status,
                note="database read failed" if db_bal is None else None,
            ))
    for chain, assets in errors.items():
        for asset, msg in assets.items():
            balances.append(AssetBalance(
                chain=chain, wallet=wallet, asset=asset,
                on_chain=None, in_database=None, discrepancy=None,
                status="error", note=f"on-chain read failed: {msg}"[:500],
            ))

    checked = list(dict.fromkeys(list(on_chain.keys()) + list(errors.keys())))
    report = ReconciliationReport(
        generated_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        wallet=wallet,
        chains=checked,
        balances=balances,
        total_on_chain_usd=None,
        total_db_usd=None,
        discrepancy_count=sum(1 for b in balances if b.status == "discrepancy"),
        stuck_count=sum(1 for b in balances if b.status == "stuck"),
        error_count=sum(1 for b in balances if b.status == "error"),
    )

    if output_format != "none":
        _write_reports(report, report_dir, output_format)

    # Persist to DB
    await asyncio.to_thread(_persist_report, base_dir, balances)

    log.info(
        "Reconciliation complete | %d ok | %d discrepancy | %d stuck | %d error",
        sum(1 for b in balances if b.status == "ok"),
        report.discrepancy_count, report.stuck_count, report.error_count,
    )
    return report


def _persist_report(base_dir: str, balances: List[AssetBalance]) -> None:
    """Append every reconciled balance to reconciliation_log (failures logged)."""
    try:
        from revenue_system.revenue_recording import find_database
        import sqlite3
        from contextlib import closing
        db = find_database(base_dir)
        with closing(sqlite3.connect(db, timeout=10)) as conn:
            conn.executemany(
                """INSERT INTO reconciliation_log
                   (chain, wallet_address, asset, on_chain_balance, db_balance, status, notes)
                   VALUES (?,?,?,?,?,?,?)""",
                [(b.chain, b.wallet, b.asset, b.on_chain, b.in_database, b.status, b.note)
                 for b in balances],
            )
            conn.commit()
    except Exception as exc:
        log.warning("Could not persist reconciliation to DB: %s", exc)


def _write_reports(
    report: ReconciliationReport,
    report_dir: str,
    fmt: str,
) -> None:
    Path(report_dir).mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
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
        def _fmt(v: Optional[float], signed: bool = False) -> str:
            if v is None:
                return "n/a"
            return f"{v:+.6f}" if signed else f"{v:.6f}"

        for b in report.balances:
            icon = "✓" if b.status == "ok" else ("⚠" if b.status == "stuck" else "✗")
            lines.append(
                f"  {icon} {b.chain:<10} {b.asset:<6}  "
                f"on-chain={_fmt(b.on_chain)}  db={_fmt(b.in_database)}  "
                f"diff={_fmt(b.discrepancy, True)}  [{b.status}]"
                + (f"  ({b.note})" if b.note else "")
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
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:  # python-dotenv is optional; env vars still apply
        pass

    p = argparse.ArgumentParser(description="AUREON on-chain reconciliation")
    p.add_argument("--wallet",     help="Wallet address (or set WALLET_ADDRESS)")
    p.add_argument("--chain",      help="Single chain to check (default: all 6)")
    p.add_argument("--base-dir",   default=".", help="Project root for DB lookup")
    p.add_argument("--report-dir", default="./reports", help="Output directory")
    p.add_argument("--format",     default="both", choices=["json", "txt", "both", "none"])
    asyncio.run(_main(p.parse_args()))
