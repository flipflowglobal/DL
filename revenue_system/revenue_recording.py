# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
revenue_system/revenue_recording.py
=====================================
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
