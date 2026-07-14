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
#!/usr/bin/env python3
# ════════════════════════════════════════════════════════════════════════════
# REVENUE RECONCILIATION ENGINE
# Compares on-chain AureonPayProcessor balances vs SQLite .db records
# Projects: D.L, Aureon, FlipFlow, NEXUS-ARB
# ════════════════════════════════════════════════════════════════════════════

import sqlite3
import json
import sys
from datetime import datetime
from typing import Dict, List, Tuple, Optional
from dataclasses import dataclass, asdict
from web3 import Web3
import logging

# ─────────────────────────────────────────────────────────────────────────
# CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────

@dataclass
class ChainConfig:
    """RPC & contract config per chain"""
    name: str
    rpc_url: str
    contract_address: str
    usdc_address: str
    usdt_address: str
    dai_address: str

CHAINS = {
    'ethereum': ChainConfig(
        name='ethereum',
        rpc_url='https://eth.llamarpc.com',
        contract_address='0x',  # SET YOUR CONTRACT ADDRESS
        usdc_address='0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48',
        usdt_address='0xdAC17F958D2ee523a2206206994597C13D831ec7',
        dai_address='0x6B175474E89094C44Da98b954EedeAC495271d0F'
    ),
    'arbitrum': ChainConfig(
        name='arbitrum',
        rpc_url='https://arb1.arbitrum.io/rpc',
        contract_address='0x',  # SET YOUR CONTRACT ADDRESS
        usdc_address='0xFF970A61A04b1cA14834A43f5dE4533eBDDB5F86',
        usdt_address='0xFd086bC7CD5C481DCC9C85ebA8a04e8573d0db4e',
        dai_address='0xDA10009cbd5D07dd0CeCc66161FC93D7c9000da1'
    ),
    'optimism': ChainConfig(
        name='optimism',
        rpc_url='https://mainnet.optimism.io',
        contract_address='0x',  # SET YOUR CONTRACT ADDRESS
        usdc_address='0x7F5c764cBc14f9669B88837ca1490cCa17c31607',
        usdt_address='0x94b008aA00579c1307B0EF2c499aD98a8ce58e58',
        dai_address='0xDA10009cbd5D07dd0CeCc66161FC93D7c9000da1'
    ),
    'base': ChainConfig(
        name='base',
        rpc_url='https://mainnet.base.org',
        contract_address='0x',  # SET YOUR CONTRACT ADDRESS
        usdc_address='0x833589fCD6eDb6E08f4c7C32D4f71b1566469C3D',
        usdt_address='0xfDE4C96c8593536E31F26E3DafDA059b4d4F6C00',
        dai_address='0x50c5725949A6F0c72E6C4a641F14122319E23344'
    ),
    'polygon': ChainConfig(
        name='polygon',
        rpc_url='https://polygon-rpc.com',
        contract_address='0x',  # SET YOUR CONTRACT ADDRESS
        usdc_address='0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174',
        usdt_address='0xc2132D05D31c914a87C6611C10748AEb04B58e8F',
        dai_address='0x8f3Cf7ad23Cd3CaDbD9735AFF958023D60d965Da'
    ),
    'bsc': ChainConfig(
        name='bsc',
        rpc_url='https://bsc-dataseed.bnbchain.org',
        contract_address='0x',  # SET YOUR CONTRACT ADDRESS
        usdc_address='0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d',
        usdt_address='0x55d398326f99059fF775485246999027B3197955',
        dai_address='0x1AF3DBc2B77b9D2Ae9D8F98c6FBB7eD63a5e8b2d'
    )
}

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s | %(levelname)-8s | %(message)s'
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────
# ERC20 ABI (minimal for balanceOf)
# ─────────────────────────────────────────────────────────────────────────
ERC20_ABI = json.loads('''
[
    {
        "constant": true,
        "inputs": [{"name": "_owner", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "balance", "type": "uint256"}],
        "type": "function"
    },
    {
        "constant": true,
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "type": "function"
    }
]
''')

# ─────────────────────────────────────────────────────────────────────────
# RECONCILIATION ENGINE
# ─────────────────────────────────────────────────────────────────────────

class RevenueReconciler:
    """Reconcile on-chain balances with .db records"""
    
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.results = []
    
    def get_on_chain_balance(self, chain: str, token_address: str) -> Tuple[float, int]:
        """
        Fetch token balance from contract on given chain
        Returns: (balance_in_units, decimals)
        """
        cfg = CHAINS.get(chain)
        if not cfg or not cfg.contract_address or cfg.contract_address == '0x':
            logger.warning(f"[{chain}] Contract address not set, skipping on-chain check")
            return 0.0, 0
        
        try:
            w3 = Web3(Web3.HTTPProvider(cfg.rpc_url, request_kwargs={'timeout': 10}))
            if not w3.is_connected():
                logger.error(f"[{chain}] Failed to connect to RPC: {cfg.rpc_url}")
                return 0.0, 0
            
            token_contract = w3.eth.contract(
                address=Web3.to_checksum_address(token_address),
                abi=ERC20_ABI
            )
            
            # Get decimals
            try:
                decimals = token_contract.functions.decimals().call()
            except:
                decimals = 18  # Default
            
            # Get balance
            balance_wei = token_contract.functions.balanceOf(
                Web3.to_checksum_address(cfg.contract_address)
            ).call()
            
            balance_units = balance_wei / (10 ** decimals)
            logger.info(f"[{chain}] On-chain balance: {balance_units} ({token_address[:8]}...)")
            
            return balance_units, decimals
            
        except Exception as e:
            logger.error(f"[{chain}] Failed to fetch on-chain balance: {e}")
            return 0.0, 0
    
    def get_db_recorded_amount(self, project: str, chain: str, token: str) -> float:
        """
        Sum of successful withdrawals for token from .db
        """
        try:
            c = self.conn.cursor()
            c.execute("""
                SELECT COALESCE(SUM(amount), 0) as total
                FROM withdrawals
                WHERE project=? AND chain=? AND token=? AND status='success'
            """, (project, chain, token))
            
            row = c.fetchone()
            total = float(row['total']) if row else 0.0
            logger.info(f"[{project}/{chain}] DB recorded withdrawals: {total} {token}")
            return total
            
        except Exception as e:
            logger.error(f"Failed to query .db: {e}")
            return 0.0
    
    def reconcile_chain(self, project: str, chain: str, contract_addr: str) -> Dict:
        """
        Reconcile a single chain
        Returns: {token: {on_chain, db_recorded, discrepancy, status}}
        """
        logger.info(f"\n{'='*70}")
        logger.info(f"Reconciling [{project}] on [{chain}]")
        logger.info(f"Contract: {contract_addr}")
        logger.info(f"{'='*70}")
        
        cfg = CHAINS.get(chain)
        if not cfg:
            logger.error(f"Chain {chain} not configured")
            return {}
        
        results_by_token = {}
        
        # Check USDC, USDT, DAI
        for token_name, token_addr in [
            ('USDC', cfg.usdc_address),
            ('USDT', cfg.usdt_address),
            ('DAI', cfg.dai_address)
        ]:
            on_chain_balance, decimals = self.get_on_chain_balance(chain, token_addr)
            db_recorded = self.get_db_recorded_amount(project, chain, token_name)
            discrepancy = on_chain_balance - db_recorded
            
            status = 'balanced' if abs(discrepancy) < 0.01 else 'discrepancy'
            
            results_by_token[token_name] = {
                'on_chain_balance': on_chain_balance,
                'db_recorded': db_recorded,
                'discrepancy': discrepancy,
                'status': status,
                'token_address': token_addr
            }
            
            # Log to reconciliation_log table
            try:
                c = self.conn.cursor()
                c.execute("""
                    INSERT INTO reconciliation_log
                    (project, chain, contract_address, token, on_chain_balance, 
                     db_recorded_amount, discrepancy, reconciliation_status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    project, chain, contract_addr, token_name,
                    on_chain_balance, db_recorded, discrepancy, status
                ))
                self.conn.commit()
            except Exception as e:
                logger.error(f"Failed to insert reconciliation log: {e}")
            
            # Print result
            logger.info(f"\n  {token_name}:")
            logger.info(f"    On-chain:     ${on_chain_balance:.4f}")
            logger.info(f"    DB Recorded:  ${db_recorded:.4f}")
            logger.info(f"    Discrepancy:  ${discrepancy:+.4f}  [{status.upper()}]")
            
            if status == 'discrepancy':
                logger.warning(f"    ⚠️  MISMATCH DETECTED")
        
        return results_by_token
    
    def generate_summary_report(self) -> str:
        """Generate human-readable summary"""
        try:
            c = self.conn.cursor()
            c.execute("SELECT * FROM vw_profit_by_chain ORDER BY total_net_profit DESC")
            rows = c.fetchall()
            
            report = "\n" + "="*80 + "\n"
            report += "REVENUE SUMMARY BY CHAIN\n"
            report += "="*80 + "\n"
            report += f"{'Project':<15} {'Chain':<12} {'Trades':<8} {'Gross':<12} {'Gas':<10} {'Net':<12} {'SR%':<6}\n"
            report += "-"*80 + "\n"
            
            for row in rows:
                report += f"{row['project']:<15} {row['chain']:<12} {row['total_trades']:<8} "
                report += f"${row['total_gross_profit']:<11.2f} ${row['total_gas_spent']:<9.2f} "
                report += f"${row['total_net_profit']:<11.2f} {row['success_rate_pct']:<5.1f}%\n"
            
            report += "="*80 + "\n"
            
            # Global totals
            c.execute("SELECT * FROM vw_all_projects_total")
            totals = c.fetchall()
            
            report += "\nGLOBAL TOTALS (All Projects)\n"
            report += "-"*80 + "\n"
            
            for row in totals:
                report += f"Project: {row['project']}\n"
                report += f"  Total Trades:        {row['total_trades']}\n"
                report += f"  Total Gross Profit:  ${row['total_gross_profit']:.2f}\n"
                report += f"  Total Gas Spent:     ${row['total_gas_spent']:.2f}\n"
                report += f"  Total Net Profit:    ${row['total_net_profit']:.2f}\n"
                report += f"  Total Withdrawn:     ${row['total_withdrawn']:.2f}\n"
                report += f"  Success Rate:        {row['successful_trades']}/{row['total_trades']}\n\n"
            
            return report
            
        except Exception as e:
            logger.error(f"Failed to generate report: {e}")
            return ""
    
    def export_reconciliation_json(self, output_file: str):
        """Export reconciliation results as JSON"""
        try:
            c = self.conn.cursor()
            c.execute("SELECT * FROM reconciliation_log ORDER BY created_at DESC LIMIT 100")
            rows = c.fetchall()
            
            data = []
            for row in rows:
                data.append({
                    'project': row['project'],
                    'chain': row['chain'],
                    'contract': row['contract_address'],
                    'token': row['token'],
                    'on_chain_balance': row['on_chain_balance'],
                    'db_recorded': row['db_recorded_amount'],
                    'discrepancy': row['discrepancy'],
                    'status': row['reconciliation_status'],
                    'timestamp': row['created_at']
                })
            
            with open(output_file, 'w') as f:
                json.dump(data, f, indent=2)
            
            logger.info(f"\nReconciliation exported to: {output_file}")
            
        except Exception as e:
            logger.error(f"Failed to export reconciliation: {e}")
    
    def close(self):
        """Close database connection"""
        self.conn.close()

# ─────────────────────────────────────────────────────────────────────────
# MAIN EXECUTION
# ─────────────────────────────────────────────────────────────────────────

def main(db_path: str, chains: List[str] = None, projects: List[str] = None):
    """
    Run reconciliation for all projects/chains
    
    Usage:
        python3 revenue_reconciliation.py ~/dl.2/data/aureon.db
        python3 revenue_reconciliation.py ~/dl.2/data/aureon.db --chains arbitrum optimism
        python3 revenue_reconciliation.py ~/dl.2/data/aureon.db --projects Aureon FlipFlow
    """
    
    logger.info(f"Starting revenue reconciliation from: {db_path}")
    
    reconciler = RevenueReconciler(db_path)
    
    try:
        # Determine which projects to check
        if not projects:
            c = reconciler.conn.cursor()
            c.execute("SELECT DISTINCT project FROM flash_trades")
            projects = [row[0] for row in c.fetchall()]
        
        if not projects:
            logger.warning("No projects found in database")
            return
        
        # Determine which chains to check
        if not chains:
            chains = list(CHAINS.keys())
        
        logger.info(f"Projects to reconcile: {projects}")
        logger.info(f"Chains to reconcile: {chains}")
        
        # Run reconciliation per project/chain
        for project in projects:
            for chain in chains:
                cfg = CHAINS.get(chain)
                if not cfg or cfg.contract_address == '0x':
                    logger.warning(f"[{project}/{chain}] Contract address not configured, skipping")
                    continue
                
                reconciler.reconcile_chain(project, chain, cfg.contract_address)
        
        # Generate reports
        report = reconciler.generate_summary_report()
        logger.info(report)
        
        # Save reports
        report_file = db_path.replace('.db', '_reconciliation_report.txt')
        json_file = db_path.replace('.db', '_reconciliation.json')
        
        with open(report_file, 'w') as f:
            f.write(report)
        logger.info(f"Report saved to: {report_file}")
        
        reconciler.export_reconciliation_json(json_file)
        
    finally:
        reconciler.close()

if __name__ == '__main__':
    import argparse
    
    parser = argparse.ArgumentParser(description='Revenue Reconciliation Engine')
    parser.add_argument('db_path', help='Path to SQLite database (.db file)')
    parser.add_argument('--chains', nargs='+', help='Chains to reconcile (default: all)')
    parser.add_argument('--projects', nargs='+', help='Projects to reconcile (default: all in .db)')
    
    args = parser.parse_args()
    main(args.db_path, args.chains, args.projects)
