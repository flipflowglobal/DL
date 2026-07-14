# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
revenue_system/revenue_recording.py
Bot integration module — record flash-arb trades, withdrawals, and
chain health events into the local SQLite3 revenue database.

Functions
---------
record_flash_arbitrage(base_dir, data)   Record a flash-loan trade
record_withdrawal(base_dir, data)        Record a withdrawal
record_chain_health(base_dir, data)      Record an RPC health sample
record_rpc_diagnostic(base_dir, data)    Record an individual RPC call
find_database(base_dir)                  Locate or create the database
get_daily_summary(base_dir, date)        Return daily aggregated stats
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, date
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

log = logging.getLogger("revenue_system.recording")

SCHEMA_FILE = Path(__file__).parent.parent / "database" / "revenue_schema.sql"
DB_FILENAMES = ["revenue.db", "aureon_revenue.db", "dl_revenue.db", "data/revenue.db"]


def find_database(base_dir: Union[str, Path] = ".") -> Path:
    """
    Locate an existing revenue database or create a new one.

    Searches `base_dir` for any of the known DB filenames.
    If none found, creates `base_dir/data/revenue.db` and
    initialises it with the schema.

    Parameters
    ----------
    base_dir : directory to search (default: current directory)

    Returns
    -------
    Path to the database file (guaranteed to exist after this call).
    """
    base = Path(base_dir).resolve()
    for name in DB_FILENAMES:
        candidate = base / name
        if candidate.exists():
            log.debug("Found existing database: %s", candidate)
            return candidate

    db_path = base / "data" / "revenue.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _init_database(db_path)
    log.info("Created new database: %s", db_path)
    return db_path


def _init_database(db_path: Path) -> None:
    """Initialise database with revenue_schema.sql."""
    schema_sql = ""
    if SCHEMA_FILE.exists():
        schema_sql = SCHEMA_FILE.read_text(encoding="utf-8")
    else:
        schema_sql = _EMBEDDED_SCHEMA
    with sqlite3.connect(db_path) as conn:
        conn.executescript(schema_sql)


def _connect(base_dir: Union[str, Path]) -> sqlite3.Connection:
    db = find_database(base_dir)
    conn = sqlite3.connect(db, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def record_flash_arbitrage(
    base_dir: Union[str, Path],
    data: Dict[str, Any],
) -> Optional[int]:
    """
    Record a completed flash-arbitrage trade.

    Parameters
    ----------
    base_dir : project root (used to locate database)
    data     : dict with keys matching flash_trades columns:
               project, chain, asset_borrowed, amount_borrowed,
               fee_paid, gross_profit, gas_cost, tx_hash,
               contract_address, initiator, block_number, status, notes

    Returns
    -------
    Inserted row id, or None on failure.

    Example
    -------
    record_flash_arbitrage('.', {
        'project':          'AUREON',
        'chain':            'arbitrum',
        'asset_borrowed':   'USDC',
        'amount_borrowed':  1000.0,
        'fee_paid':         0.50,
        'gross_profit':     8.50,
        'gas_cost':         0.25,
        'tx_hash':          '0xabc...',
        'contract_address': '0x...',
        'initiator':        '0x...',
        'status':           'success',
    })
    """
    try:
        with _connect(base_dir) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO flash_trades
                    (project, chain, asset_borrowed, amount_borrowed,
                     fee_paid, gross_profit, gas_cost, tx_hash,
                     contract_address, initiator, block_number, status, notes)
                VALUES
                    (:project, :chain, :asset_borrowed, :amount_borrowed,
                     :fee_paid, :gross_profit, :gas_cost, :tx_hash,
                     :contract_address, :initiator, :block_number, :status, :notes)
                """,
                {
                    "project":          data.get("project", "unknown"),
                    "chain":            data.get("chain", "ethereum"),
                    "asset_borrowed":   data.get("asset_borrowed", "ETH"),
                    "amount_borrowed":  float(data.get("amount_borrowed", 0)),
                    "fee_paid":         float(data.get("fee_paid", 0)),
                    "gross_profit":     float(data.get("gross_profit", 0)),
                    "gas_cost":         float(data.get("gas_cost", 0)),
                    "tx_hash":          data.get("tx_hash"),
                    "contract_address": data.get("contract_address"),
                    "initiator":        data.get("initiator"),
                    "block_number":     data.get("block_number"),
                    "status":           data.get("status", "success"),
                    "notes":            data.get("notes"),
                },
            )
            row_id = cur.lastrowid
            net = (float(data.get("gross_profit", 0))
                   - float(data.get("fee_paid", 0))
                   - float(data.get("gas_cost", 0)))
            log.info(
                "Recorded trade | chain=%s | net=$%.4f | tx=%s",
                data.get("chain"), net, str(data.get("tx_hash", ""))[:18],
            )
            return row_id
    except Exception as exc:
        log.error("record_flash_arbitrage failed: %s", exc)
        return None


def record_withdrawal(
    base_dir: Union[str, Path],
    data: Dict[str, Any],
) -> Optional[int]:
    """
    Record a withdrawal transaction.

    data keys: chain, asset, amount, amount_usd, to_address,
               from_address, tx_hash, block_number, status, notes
    """
    try:
        with _connect(base_dir) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO withdrawals
                    (chain, asset, amount, amount_usd, to_address,
                     from_address, tx_hash, block_number, status, notes)
                VALUES
                    (:chain, :asset, :amount, :amount_usd, :to_address,
                     :from_address, :tx_hash, :block_number, :status, :notes)
                """,
                {
                    "chain":        data.get("chain", "ethereum"),
                    "asset":        data.get("asset", "ETH"),
                    "amount":       float(data.get("amount", 0)),
                    "amount_usd":   data.get("amount_usd"),
                    "to_address":   data.get("to_address", ""),
                    "from_address": data.get("from_address", ""),
                    "tx_hash":      data.get("tx_hash"),
                    "block_number": data.get("block_number"),
                    "status":       data.get("status", "pending"),
                    "notes":        data.get("notes"),
                },
            )
            log.info(
                "Recorded withdrawal | chain=%s | %s %s → %s",
                data.get("chain"), data.get("amount"),
                data.get("asset"), str(data.get("to_address", ""))[:12],
            )
            return cur.lastrowid
    except Exception as exc:
        log.error("record_withdrawal failed: %s", exc)
        return None


def record_chain_health(
    base_dir: Union[str, Path],
    data: Dict[str, Any],
) -> Optional[int]:
    """
    Record an RPC health check result.

    data keys: chain, rpc_url, block_number, latency_ms, status, error_message
    """
    try:
        with _connect(base_dir) as conn:
            cur = conn.execute(
                """
                INSERT INTO chain_health
                    (chain, rpc_url, block_number, latency_ms, status, error_message)
                VALUES (:chain, :rpc_url, :block_number, :latency_ms, :status, :error_message)
                """,
                {
                    "chain":         data.get("chain", "unknown"),
                    "rpc_url":       data.get("rpc_url", ""),
                    "block_number":  data.get("block_number"),
                    "latency_ms":    data.get("latency_ms"),
                    "status":        data.get("status", "ok"),
                    "error_message": data.get("error_message"),
                },
            )
            return cur.lastrowid
    except Exception as exc:
        log.error("record_chain_health failed: %s", exc)
        return None


def record_rpc_diagnostic(
    base_dir: Union[str, Path],
    data: Dict[str, Any],
) -> Optional[int]:
    """
    Record a granular RPC call result.

    data keys: chain, rpc_url, method, success, latency_ms,
               response_size, error_code, error_message
    """
    try:
        with _connect(base_dir) as conn:
            cur = conn.execute(
                """
                INSERT INTO rpc_diagnostics
                    (chain, rpc_url, method, success, latency_ms,
                     response_size, error_code, error_message)
                VALUES
                    (:chain, :rpc_url, :method, :success, :latency_ms,
                     :response_size, :error_code, :error_message)
                """,
                {
                    "chain":         data.get("chain", "unknown"),
                    "rpc_url":       data.get("rpc_url", ""),
                    "method":        data.get("method", ""),
                    "success":       int(bool(data.get("success", True))),
                    "latency_ms":    data.get("latency_ms"),
                    "response_size": data.get("response_size"),
                    "error_code":    data.get("error_code"),
                    "error_message": data.get("error_message"),
                },
            )
            return cur.lastrowid
    except Exception as exc:
        log.error("record_rpc_diagnostic failed: %s", exc)
        return None


def get_daily_summary(
    base_dir: Union[str, Path],
    target_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Return daily revenue aggregates.

    Parameters
    ----------
    base_dir    : project root
    target_date : 'YYYY-MM-DD' string (default: today)

    Returns
    -------
    List of dicts: day, chain, project, trades, gross_usd, fees_usd,
                   gas_usd, net_usd
    """
    if target_date is None:
        target_date = date.today().isoformat()
    try:
        with _connect(base_dir) as conn:
            rows = conn.execute(
                "SELECT * FROM v_daily_revenue WHERE day = ?", (target_date,)
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as exc:
        log.error("get_daily_summary failed: %s", exc)
        return []


def get_total_net_profit(
    base_dir: Union[str, Path],
    chain: Optional[str] = None,
    project: Optional[str] = None,
) -> float:
    """Return total net profit across all time, optionally filtered."""
    try:
        with _connect(base_dir) as conn:
            where, params = [], []
            if chain:
                where.append("chain = ?"); params.append(chain)
            if project:
                where.append("project = ?"); params.append(project)
            clause = ("WHERE " + " AND ".join(where) + " AND status='success'") if where else "WHERE status='success'"
            row = conn.execute(
                f"SELECT COALESCE(SUM(net_profit),0) FROM flash_trades {clause}", params
            ).fetchone()
            return float(row[0]) if row else 0.0
    except Exception as exc:
        log.error("get_total_net_profit failed: %s", exc)
        return 0.0


# ── Minimal embedded schema (fallback if revenue_schema.sql not found) ────────
_EMBEDDED_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS flash_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME DEFAULT (datetime('now')),
    project TEXT NOT NULL, chain TEXT NOT NULL,
    asset_borrowed TEXT NOT NULL, amount_borrowed REAL NOT NULL,
    fee_paid REAL DEFAULT 0, gross_profit REAL DEFAULT 0,
    gas_cost REAL DEFAULT 0, tx_hash TEXT UNIQUE,
    contract_address TEXT, initiator TEXT, block_number INTEGER,
    status TEXT NOT NULL DEFAULT 'success', notes TEXT
);
CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME DEFAULT (datetime('now')),
    chain TEXT NOT NULL, asset TEXT NOT NULL, amount REAL NOT NULL,
    amount_usd REAL, to_address TEXT NOT NULL, from_address TEXT NOT NULL,
    tx_hash TEXT UNIQUE, block_number INTEGER, status TEXT DEFAULT 'pending', notes TEXT
);
CREATE TABLE IF NOT EXISTS chain_health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at DATETIME DEFAULT (datetime('now')),
    chain TEXT NOT NULL, rpc_url TEXT NOT NULL,
    block_number INTEGER, latency_ms REAL,
    status TEXT DEFAULT 'ok', error_message TEXT
);
CREATE TABLE IF NOT EXISTS rpc_diagnostics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at DATETIME DEFAULT (datetime('now')),
    chain TEXT NOT NULL, rpc_url TEXT NOT NULL, method TEXT NOT NULL,
    success INTEGER DEFAULT 1, latency_ms REAL, response_size INTEGER,
    error_code TEXT, error_message TEXT
);
CREATE TABLE IF NOT EXISTS reconciliation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at DATETIME DEFAULT (datetime('now')),
    chain TEXT NOT NULL, wallet_address TEXT NOT NULL, asset TEXT NOT NULL,
    on_chain_balance REAL, db_balance REAL, status TEXT DEFAULT 'ok', notes TEXT
);
CREATE TABLE IF NOT EXISTS revenue_summary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    period_date DATE NOT NULL, chain TEXT NOT NULL, project TEXT NOT NULL,
    trade_count INTEGER DEFAULT 0, total_borrowed REAL DEFAULT 0,
    total_fees REAL DEFAULT 0, total_gross REAL DEFAULT 0,
    total_gas REAL DEFAULT 0, total_net REAL DEFAULT 0,
    UNIQUE(period_date, chain, project)
);
"""
#!/usr/bin/env python3
# ════════════════════════════════════════════════════════════════════════════
# REVENUE RECORDING MODULE (Project-Agnostic)
# Works with any project directory or database path
# Import and use: from revenue_recording import record_flash_arbitrage
# ════════════════════════════════════════════════════════════════════════════

import sqlite3
import os
from datetime import datetime
from typing import Dict, Optional
import logging

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s | %(levelname)-8s | %(message)s'
)
logger = logging.getLogger('RevenueRecording')

# ─────────────────────────────────────────────────────────────────────────
# HELPER: Find database file
# ─────────────────────────────────────────────────────────────────────────

def find_database(project_root: str) -> Optional[str]:
    """
    Find the first .db file in project/data/
    
    Args:
        project_root: Root directory of project (can be absolute or relative)
    
    Returns:
        Path to .db file, or None if not found
    """
    
    project_root = os.path.expanduser(project_root)
    if not os.path.isdir(project_root):
        logger.error(f"Project directory not found: {project_root}")
        return None
    
    data_dir = os.path.join(project_root, "data")
    if not os.path.isdir(data_dir):
        logger.error(f"Data directory not found: {data_dir}")
        return None
    
    # Find first .db file
    for filename in os.listdir(data_dir):
        if filename.endswith('.db'):
            db_path = os.path.join(data_dir, filename)
            logger.debug(f"Found database: {db_path}")
            return db_path
    
    logger.error(f"No .db files found in {data_dir}")
    return None

# ─────────────────────────────────────────────────────────────────────────
# MAIN FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────

def record_flash_arbitrage(db_path: str, trade_data: Dict) -> bool:
    """
    Record a flash loan arbitrage execution to the database
    
    Args:
        db_path: Path to SQLite database (can be absolute or relative, or project root)
        trade_data: Dictionary with keys:
            - project (str): Project name (e.g., 'Aureon', 'FlipFlow')
            - chain (str): Chain name (e.g., 'arbitrum', 'ethereum')
            - asset_borrowed (str): Token symbol (e.g., 'USDC')
            - amount_borrowed (float): Amount in token units
            - fee_paid (float): Aave fee paid
            - gross_profit (float): Profit before gas
            - gas_cost (float): Gas cost in USD
            - net_profit (float): profit - gas_cost
            - tx_hash (str): Transaction hash
            - contract_address (str): Smart contract address
            - initiator (str): Wallet that initiated
            - intermediate_token (str, optional): Intermediate token in arbitrage
            - buy_dex (str, optional): DEX for buy leg
            - sell_dex (str, optional): DEX for sell leg
    
    Returns:
        True if successful, False otherwise
    """
    
    # Handle project root vs direct db path
    if db_path.endswith('.db'):
        actual_db_path = os.path.expanduser(db_path)
    else:
        actual_db_path = find_database(db_path)
        if not actual_db_path:
            return False
    
    if not os.path.isfile(actual_db_path):
        logger.error(f"Database file not found: {actual_db_path}")
        return False
    
    try:
        conn = sqlite3.connect(actual_db_path)
        c = conn.cursor()
        
        c.execute("""
            INSERT INTO flash_trades
            (project, chain, asset_borrowed, amount_borrowed, fee_paid,
             intermediate_token, buy_dex, sell_dex,
             gross_profit, gas_cost, net_profit, tx_hash,
             contract_address, initiator_address, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'success')
        """, (
            trade_data.get('project', 'Unknown'),
            trade_data.get('chain', 'unknown'),
            trade_data.get('asset_borrowed', 'USDC'),
            float(trade_data.get('amount_borrowed', 0)),
            float(trade_data.get('fee_paid', 0)),
            trade_data.get('intermediate_token'),
            trade_data.get('buy_dex'),
            trade_data.get('sell_dex'),
            float(trade_data.get('gross_profit', 0)),
            float(trade_data.get('gas_cost', 0)),
            float(trade_data.get('net_profit', 0)),
            trade_data['tx_hash'],
            trade_data['contract_address'],
            trade_data.get('initiator'),
        ))
        
        conn.commit()
        conn.close()
        
        logger.info(f"✓ Recorded: {trade_data['tx_hash'][:10]}... | "
                   f"Net: ${trade_data.get('net_profit', 0):.2f} | "
                   f"Chain: {trade_data.get('chain')}")
        return True
        
    except sqlite3.OperationalError as e:
        logger.error(f"Database error: {e}")
        logger.error("Make sure database schema is initialized: run deploy_revenue_system_v2.sh")
        return False
    except KeyError as e:
        logger.error(f"Missing required field: {e}")
        return False
    except Exception as e:
        logger.error(f"Failed to record trade: {e}")
        return False

def record_withdrawal(db_path: str, withdrawal_data: Dict) -> bool:
    """
    Record a profit withdrawal from contract to wallet
    
    Args:
        db_path: Path to SQLite database (can be absolute or relative, or project root)
        withdrawal_data: Dictionary with keys:
            - project (str): Project name
            - chain (str): Chain name
            - token (str): Token symbol (e.g., 'USDC')
            - amount (float): Amount withdrawn
            - from_contract (str): Contract address
            - to_address (str): Destination wallet
            - tx_hash (str): Withdrawal transaction hash
            - gas_cost (float, optional): Gas cost for withdrawal
    
    Returns:
        True if successful, False otherwise
    """
    
    # Handle project root vs direct db path
    if db_path.endswith('.db'):
        actual_db_path = os.path.expanduser(db_path)
    else:
        actual_db_path = find_database(db_path)
        if not actual_db_path:
            return False
    
    if not os.path.isfile(actual_db_path):
        logger.error(f"Database file not found: {actual_db_path}")
        return False
    
    try:
        conn = sqlite3.connect(actual_db_path)
        c = conn.cursor()
        
        c.execute("""
            INSERT INTO withdrawals
            (project, chain, token, amount, from_contract, to_address, tx_hash, gas_cost, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'success')
        """, (
            withdrawal_data.get('project', 'Unknown'),
            withdrawal_data.get('chain', 'unknown'),
            withdrawal_data.get('token', 'USDC'),
            float(withdrawal_data.get('amount', 0)),
            withdrawal_data['from_contract'],
            withdrawal_data['to_address'],
            withdrawal_data['tx_hash'],
            float(withdrawal_data.get('gas_cost', 0))
        ))
        
        conn.commit()
        conn.close()
        
        logger.info(f"✓ Recorded withdrawal: {withdrawal_data.get('amount', 0):.2f} "
                   f"{withdrawal_data.get('token')} from {withdrawal_data.get('chain')}")
        return True
        
    except sqlite3.OperationalError as e:
        logger.error(f"Database error: {e}")
        return False
    except KeyError as e:
        logger.error(f"Missing required field: {e}")
        return False
    except Exception as e:
        logger.error(f"Failed to record withdrawal: {e}")
        return False

def get_database_path(project_root: str) -> Optional[str]:
    """
    Utility function to get the database path for a project
    
    Args:
        project_root: Root directory of project
    
    Returns:
        Absolute path to .db file
    """
    return find_database(project_root)

# ─────────────────────────────────────────────────────────────────────────
# USAGE EXAMPLES
# ─────────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    
    # Example 1: Recording a trade (using project root)
    trade = {
        'project': 'Aureon',
        'chain': 'arbitrum',
        'asset_borrowed': 'USDC',
        'amount_borrowed': 1000.0,
        'fee_paid': 5.0,
        'intermediate_token': 'ETH',
        'buy_dex': 'uniswap_v3',
        'sell_dex': 'uniswap_v3',
        'gross_profit': 8.5,
        'gas_cost': 0.50,
        'net_profit': 8.0,
        'tx_hash': '0x1234567890abcdef',
        'contract_address': '0xAureonPayProcessor',
        'initiator': '0xYourWallet'
    }
    
    # Option A: Pass project root
    record_flash_arbitrage('~/my_projects/aureon', trade)
    
    # Option B: Pass database path directly
    record_flash_arbitrage('~/my_projects/aureon/data/aureon.db', trade)
    
    # Example 2: Recording a withdrawal
    withdrawal = {
        'project': 'Aureon',
        'chain': 'arbitrum',
        'token': 'USDC',
        'amount': 125.50,
        'from_contract': '0xAureonPayProcessor',
        'to_address': '0xYourWallet',
        'tx_hash': '0xwithdrawal_tx_hash',
        'gas_cost': 1.25
    }
    
    record_withdrawal('~/my_projects/aureon', withdrawal)
