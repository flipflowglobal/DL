# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
revenue_system/revenue_recording.py
Bot integration module — record flash-arb trades, withdrawals, and
chain health events into the local SQLite3 revenue database.

Functions
---------
record_flash_arbitrage(base_dir, data)   Record a flash-loan trade
update_trade_status(base_dir, tx, st)    Confirm / revert a recorded trade
record_withdrawal(base_dir, data)        Record a withdrawal
record_chain_health(base_dir, data)      Record an RPC health sample
record_rpc_diagnostic(base_dir, data)    Record an individual RPC call
find_database(base_dir)                  Locate or create the database
get_daily_summary(base_dir, date)        Return daily aggregated stats
get_total_net_profit(base_dir, ...)      Return all-time net profit

Read helpers return ``None`` when the database cannot be read, so callers
can distinguish "no revenue recorded" (``[]`` / ``0.0``) from "unknown".
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union

log = logging.getLogger("revenue_system.recording")

SCHEMA_FILE = Path(__file__).parent.parent / "database" / "revenue_schema.sql"
DB_FILENAMES = ["revenue.db", "aureon_revenue.db", "dl_revenue.db", "data/revenue.db"]

TRADE_STATUSES = frozenset({"pending", "success", "reverted", "dry_run"})
WITHDRAWAL_STATUSES = frozenset({"pending", "confirmed", "failed"})
HEALTH_STATUSES = frozenset({"ok", "slow", "error", "timeout"})

# Databases whose schema has been ensured in this process.
_initialised: set[Path] = set()
_init_lock = threading.Lock()


def _schema_sql() -> str:
    if SCHEMA_FILE.exists():
        return SCHEMA_FILE.read_text(encoding="utf-8")
    return _EMBEDDED_SCHEMA


def _init_database(db_path: Path) -> None:
    """Apply the (idempotent) revenue schema to *db_path*."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(_schema_sql())
        conn.commit()


def find_database(base_dir: Union[str, Path] = ".") -> Path:
    """
    Locate an existing revenue database or create a new one.

    Searches *base_dir* for any of the known DB filenames. If none is
    found, creates ``base_dir/data/revenue.db``. In both cases the schema
    (all ``CREATE ... IF NOT EXISTS``) is applied once per process so an
    empty or partially-initialised file is brought up to date.

    Returns
    -------
    Path to the database file (guaranteed to exist after this call).
    """
    base = Path(base_dir).expanduser().resolve()
    db_path: Optional[Path] = None
    for name in DB_FILENAMES:
        candidate = base / name
        if candidate.exists():
            db_path = candidate
            break

    created = False
    if db_path is None:
        db_path = base / "data" / "revenue.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        created = True

    with _init_lock:
        if db_path not in _initialised or not db_path.exists():
            _init_database(db_path)
            _initialised.add(db_path)
            if created:
                log.info("Created new revenue database: %s", db_path)
    return db_path


@contextmanager
def _connect(base_dir: Union[str, Path]) -> Iterator[sqlite3.Connection]:
    """Open a connection, commit on success, roll back on error, always close."""
    db = find_database(base_dir)
    conn = sqlite3.connect(db, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _opt_float(value: Any) -> Optional[float]:
    return None if value is None else float(value)


def _opt_int(value: Any) -> Optional[int]:
    return None if value is None else int(value)


def record_flash_arbitrage(
    base_dir: Union[str, Path],
    data: Dict[str, Any],
) -> Optional[int]:
    """
    Record a flash-arbitrage trade.

    Parameters
    ----------
    base_dir : project root (used to locate database)
    data     : dict with keys matching flash_trades columns:
               project, chain, asset_borrowed, amount_borrowed,
               fee_paid, gross_profit, gas_cost, tx_hash,
               contract_address, initiator, block_number, status, notes

    ``status`` defaults to ``"pending"``. A trade may only be recorded as
    ``"success"`` when it carries the on-chain ``tx_hash`` that proves it;
    profit for a trade is counted in the revenue views only when its status
    is ``"success"``. ``net_profit`` is computed by the database
    (gross_profit - fee_paid - gas_cost) and cannot be supplied.

    Returns
    -------
    Row id (the existing row's id if this tx_hash was already recorded),
    or None on validation / database failure.
    """
    try:
        status = str(data.get("status", "pending"))
        if status not in TRADE_STATUSES:
            raise ValueError(f"invalid trade status {status!r}; expected one of {sorted(TRADE_STATUSES)}")
        tx_hash = data.get("tx_hash") or None
        if status == "success" and not tx_hash:
            raise ValueError("a trade can only be recorded as 'success' with its on-chain tx_hash")
        if data.get("amount_borrowed") is None:
            raise ValueError("amount_borrowed is required")

        row = {
            "project":          str(data.get("project", "unknown")),
            "chain":            str(data.get("chain", "ethereum")),
            "asset_borrowed":   str(data.get("asset_borrowed", "ETH")),
            "amount_borrowed":  float(data["amount_borrowed"]),
            "fee_paid":         float(data.get("fee_paid", 0) or 0),
            "gross_profit":     float(data.get("gross_profit", 0) or 0),
            "gas_cost":         float(data.get("gas_cost", 0) or 0),
            "tx_hash":          tx_hash,
            "contract_address": data.get("contract_address"),
            "initiator":        data.get("initiator"),
            "block_number":     _opt_int(data.get("block_number")),
            "status":           status,
            "notes":            data.get("notes"),
        }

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
                row,
            )
            if cur.rowcount == 0:
                existing = conn.execute(
                    "SELECT id FROM flash_trades WHERE tx_hash = ?", (tx_hash,)
                ).fetchone()
                log.warning("Trade tx=%s already recorded — not duplicated", tx_hash)
                return int(existing[0]) if existing else None
            net = row["gross_profit"] - row["fee_paid"] - row["gas_cost"]
            log.info(
                "Recorded trade | chain=%s | status=%s | net=$%.4f | tx=%s",
                row["chain"], status, net, str(tx_hash or "")[:18],
            )
            return cur.lastrowid
    except Exception as exc:
        log.error("record_flash_arbitrage failed: %s", exc)
        return None


def update_trade_status(
    base_dir: Union[str, Path],
    tx_hash: str,
    status: str,
    block_number: Optional[int] = None,
) -> bool:
    """
    Move a recorded trade (identified by its on-chain *tx_hash*) to *status*,
    e.g. ``pending`` -> ``success`` once the receipt is mined with status 1,
    or ``success`` -> ``reverted`` after a reorg. The revenue_summary table is
    kept consistent by database triggers.

    Returns True if a row was updated, False if no trade has that tx_hash,
    the status is invalid, or the database write failed.
    """
    try:
        if status not in TRADE_STATUSES:
            raise ValueError(f"invalid trade status {status!r}; expected one of {sorted(TRADE_STATUSES)}")
        if not tx_hash:
            raise ValueError("tx_hash is required")
        with _connect(base_dir) as conn:
            cur = conn.execute(
                "UPDATE flash_trades SET status = ?, "
                "block_number = COALESCE(?, block_number) WHERE tx_hash = ?",
                (status, _opt_int(block_number), tx_hash),
            )
            if cur.rowcount == 0:
                log.warning("update_trade_status: no trade with tx=%s", tx_hash)
                return False
            log.info("Trade tx=%s -> %s", str(tx_hash)[:18], status)
            return True
    except Exception as exc:
        log.error("update_trade_status failed: %s", exc)
        return False


def record_withdrawal(
    base_dir: Union[str, Path],
    data: Dict[str, Any],
) -> Optional[int]:
    """
    Record a withdrawal transaction.

    data keys: chain, asset, amount, amount_usd, to_address,
               from_address, tx_hash, block_number, status, notes

    ``to_address`` and ``from_address`` are required; ``status`` must be
    one of pending / confirmed / failed (default pending).

    Returns the row id (existing id for a duplicate tx_hash) or None.
    """
    try:
        status = str(data.get("status", "pending"))
        if status not in WITHDRAWAL_STATUSES:
            raise ValueError(f"invalid withdrawal status {status!r}; expected one of {sorted(WITHDRAWAL_STATUSES)}")
        to_addr = data.get("to_address")
        from_addr = data.get("from_address")
        if not to_addr or not from_addr:
            raise ValueError("to_address and from_address are required")
        if data.get("amount") is None:
            raise ValueError("amount is required")
        tx_hash = data.get("tx_hash") or None
        if status == "confirmed" and not tx_hash:
            raise ValueError("a withdrawal can only be 'confirmed' with its on-chain tx_hash")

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
                    "chain":        str(data.get("chain", "ethereum")),
                    "asset":        str(data.get("asset", "ETH")),
                    "amount":       float(data["amount"]),
                    "amount_usd":   _opt_float(data.get("amount_usd")),
                    "to_address":   str(to_addr),
                    "from_address": str(from_addr),
                    "tx_hash":      tx_hash,
                    "block_number": _opt_int(data.get("block_number")),
                    "status":       status,
                    "notes":        data.get("notes"),
                },
            )
            if cur.rowcount == 0:
                existing = conn.execute(
                    "SELECT id FROM withdrawals WHERE tx_hash = ?", (tx_hash,)
                ).fetchone()
                log.warning("Withdrawal tx=%s already recorded — not duplicated", tx_hash)
                return int(existing[0]) if existing else None
            log.info(
                "Recorded withdrawal | chain=%s | %s %s -> %s | status=%s",
                data.get("chain"), data.get("amount"),
                data.get("asset"), str(to_addr)[:12], status,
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
        status = str(data.get("status", "error"))
        if status not in HEALTH_STATUSES:
            raise ValueError(f"invalid health status {status!r}")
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
                    "block_number":  _opt_int(data.get("block_number")),
                    "latency_ms":    _opt_float(data.get("latency_ms")),
                    "status":        status,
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

    ``success`` is required — a diagnostic with unknown outcome is not
    recorded as a success.
    """
    try:
        if "success" not in data:
            raise ValueError("success is required")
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
                    "success":       int(bool(data["success"])),
                    "latency_ms":    _opt_float(data.get("latency_ms")),
                    "response_size": _opt_int(data.get("response_size")),
                    "error_code":    None if data.get("error_code") is None else str(data["error_code"]),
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
) -> Optional[List[Dict[str, Any]]]:
    """
    Return daily revenue aggregates for successful trades.

    Parameters
    ----------
    base_dir    : project root
    target_date : 'YYYY-MM-DD' (UTC day; default: today in UTC — the DB
                  stores ``created_at`` in UTC via ``datetime('now')``)

    Returns
    -------
    List of dicts (day, chain, project, trades, gross_usd, fees_usd,
    gas_usd, net_usd) — empty when nothing was recorded — or None when the
    database could not be read.

    Raises
    ------
    ValueError if *target_date* is not a valid YYYY-MM-DD date.
    """
    if target_date is None:
        target_date = datetime.now(timezone.utc).date().isoformat()
    else:
        target_date = datetime.strptime(target_date, "%Y-%m-%d").date().isoformat()
    try:
        with _connect(base_dir) as conn:
            rows = conn.execute(
                "SELECT * FROM v_daily_revenue WHERE day = ?", (target_date,)
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as exc:
        log.error("get_daily_summary failed: %s", exc)
        return None


def get_total_net_profit(
    base_dir: Union[str, Path],
    chain: Optional[str] = None,
    project: Optional[str] = None,
) -> Optional[float]:
    """
    Return total net profit of successful trades across all time,
    optionally filtered by chain / project.

    Returns None when the database could not be read (never a fabricated 0).
    """
    where, params = ["status = 'success'"], []
    if chain:
        where.append("chain = ?")
        params.append(chain)
    if project:
        where.append("project = ?")
        params.append(project)
    try:
        with _connect(base_dir) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(net_profit), 0) FROM flash_trades WHERE "
                + " AND ".join(where),
                params,
            ).fetchone()
            return float(row[0])
    except Exception as exc:
        log.error("get_total_net_profit failed: %s", exc)
        return None


# ── Embedded schema (fallback if database/revenue_schema.sql is missing) ──────
# Kept equivalent to database/revenue_schema.sql: the read helpers rely on the
# generated net_profit column and the v_daily_revenue view.
_EMBEDDED_SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS flash_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME DEFAULT (datetime('now')),
    project TEXT NOT NULL, chain TEXT NOT NULL,
    asset_borrowed TEXT NOT NULL, amount_borrowed REAL NOT NULL,
    fee_paid REAL NOT NULL DEFAULT 0, gross_profit REAL NOT NULL DEFAULT 0,
    gas_cost REAL NOT NULL DEFAULT 0,
    net_profit REAL GENERATED ALWAYS AS (gross_profit - fee_paid - gas_cost) VIRTUAL,
    tx_hash TEXT UNIQUE,
    contract_address TEXT, initiator TEXT, block_number INTEGER,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','success','reverted','dry_run')),
    notes TEXT
);
CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME DEFAULT (datetime('now')),
    chain TEXT NOT NULL, asset TEXT NOT NULL, amount REAL NOT NULL,
    amount_usd REAL, to_address TEXT NOT NULL, from_address TEXT NOT NULL,
    tx_hash TEXT UNIQUE, block_number INTEGER,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','confirmed','failed')),
    notes TEXT
);
CREATE TABLE IF NOT EXISTS revenue_summary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    period_date DATE NOT NULL, chain TEXT NOT NULL, project TEXT NOT NULL,
    trade_count INTEGER NOT NULL DEFAULT 0, total_borrowed REAL NOT NULL DEFAULT 0,
    total_fees REAL NOT NULL DEFAULT 0, total_gross REAL NOT NULL DEFAULT 0,
    total_gas REAL NOT NULL DEFAULT 0, total_net REAL NOT NULL DEFAULT 0,
    UNIQUE(period_date, chain, project)
);
CREATE TABLE IF NOT EXISTS chain_health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at DATETIME DEFAULT (datetime('now')),
    chain TEXT NOT NULL, rpc_url TEXT NOT NULL,
    block_number INTEGER, latency_ms REAL,
    status TEXT NOT NULL DEFAULT 'ok'
        CHECK (status IN ('ok','slow','error','timeout')),
    error_message TEXT
);
CREATE TABLE IF NOT EXISTS rpc_diagnostics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at DATETIME DEFAULT (datetime('now')),
    chain TEXT NOT NULL, rpc_url TEXT NOT NULL, method TEXT NOT NULL,
    success INTEGER NOT NULL DEFAULT 1, latency_ms REAL, response_size INTEGER,
    error_code TEXT, error_message TEXT
);
CREATE TABLE IF NOT EXISTS reconciliation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at DATETIME DEFAULT (datetime('now')),
    chain TEXT NOT NULL, wallet_address TEXT NOT NULL, asset TEXT NOT NULL,
    on_chain_balance REAL, db_balance REAL,
    discrepancy REAL GENERATED ALWAYS AS (
        ROUND(COALESCE(on_chain_balance,0) - COALESCE(db_balance,0), 8)
    ) VIRTUAL,
    status TEXT NOT NULL DEFAULT 'ok'
        CHECK (status IN ('ok','discrepancy','stuck','error')),
    notes TEXT
);
CREATE VIEW IF NOT EXISTS v_daily_revenue AS
SELECT date(created_at) AS day, chain, project, COUNT(*) AS trades,
       SUM(gross_profit) AS gross_usd, SUM(fee_paid) AS fees_usd,
       SUM(gas_cost) AS gas_usd, SUM(net_profit) AS net_usd
FROM flash_trades WHERE status = 'success'
GROUP BY day, chain, project ORDER BY day DESC;
CREATE VIEW IF NOT EXISTS v_chain_health_latest AS
SELECT
    chain,
    rpc_url,
    status,
    latency_ms,
    block_number,
    checked_at
FROM chain_health
WHERE id = (
    SELECT MAX(id) FROM chain_health ch2
    WHERE ch2.chain = chain_health.chain
)
ORDER BY chain;

CREATE TRIGGER IF NOT EXISTS trg_flash_trade_summary
AFTER INSERT ON flash_trades
WHEN NEW.status = 'success'
BEGIN
    INSERT INTO revenue_summary (period_date, chain, project,
        trade_count, total_borrowed, total_fees, total_gross, total_gas, total_net)
    VALUES (date(NEW.created_at), NEW.chain, NEW.project,
        1, NEW.amount_borrowed, NEW.fee_paid, NEW.gross_profit, NEW.gas_cost,
        NEW.gross_profit - NEW.fee_paid - NEW.gas_cost)
    ON CONFLICT(period_date, chain, project) DO UPDATE SET
        trade_count    = trade_count    + 1,
        total_borrowed = total_borrowed + NEW.amount_borrowed,
        total_fees     = total_fees     + NEW.fee_paid,
        total_gross    = total_gross    + NEW.gross_profit,
        total_gas      = total_gas      + NEW.gas_cost,
        total_net      = total_net      + (NEW.gross_profit - NEW.fee_paid - NEW.gas_cost);
END;

CREATE TRIGGER IF NOT EXISTS trg_flash_trade_summary_update
AFTER UPDATE OF status ON flash_trades
WHEN NEW.status = 'success' AND OLD.status != 'success'
BEGIN
    INSERT INTO revenue_summary (period_date, chain, project,
        trade_count, total_borrowed, total_fees, total_gross, total_gas, total_net)
    VALUES (date(NEW.created_at), NEW.chain, NEW.project,
        1, NEW.amount_borrowed, NEW.fee_paid, NEW.gross_profit, NEW.gas_cost,
        NEW.gross_profit - NEW.fee_paid - NEW.gas_cost)
    ON CONFLICT(period_date, chain, project) DO UPDATE SET
        trade_count    = trade_count    + 1,
        total_borrowed = total_borrowed + NEW.amount_borrowed,
        total_fees     = total_fees     + NEW.fee_paid,
        total_gross    = total_gross    + NEW.gross_profit,
        total_gas      = total_gas      + NEW.gas_cost,
        total_net      = total_net      + (NEW.gross_profit - NEW.fee_paid - NEW.gas_cost);
END;

CREATE TRIGGER IF NOT EXISTS trg_flash_trade_summary_revert
AFTER UPDATE OF status ON flash_trades
WHEN OLD.status = 'success' AND NEW.status != 'success'
BEGIN
    UPDATE revenue_summary SET
        trade_count    = trade_count    - 1,
        total_borrowed = total_borrowed - OLD.amount_borrowed,
        total_fees     = total_fees     - OLD.fee_paid,
        total_gross    = total_gross    - OLD.gross_profit,
        total_gas      = total_gas      - OLD.gas_cost,
        total_net      = total_net      - (OLD.gross_profit - OLD.fee_paid - OLD.gas_cost)
    WHERE period_date = date(OLD.created_at)
      AND chain = OLD.chain AND project = OLD.project;
END;
"""
