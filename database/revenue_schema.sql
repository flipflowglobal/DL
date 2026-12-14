-- ============================================================
-- revenue_schema.sql — AUREON Revenue Tracking Database Schema
-- ============================================================
-- SQLite3 schema for on-chain revenue logging, RPC diagnostics,
-- reconciliation, and withdrawal tracking.
--
-- Usage:
--   sqlite3 revenue.db < revenue_schema.sql
-- ============================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ── 1. flash_trades ──────────────────────────────────────────
CREATE TABLE IF NOT EXISTS flash_trades (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at          DATETIME DEFAULT (datetime('now')),
    project             TEXT    NOT NULL,
    chain               TEXT    NOT NULL,
    asset_borrowed      TEXT    NOT NULL,
    amount_borrowed     REAL    NOT NULL,
    fee_paid            REAL    NOT NULL DEFAULT 0,
    gross_profit        REAL    NOT NULL DEFAULT 0,
    gas_cost            REAL    NOT NULL DEFAULT 0,
    net_profit          REAL    GENERATED ALWAYS AS (gross_profit - fee_paid - gas_cost) VIRTUAL,
    tx_hash             TEXT    UNIQUE,
    contract_address    TEXT,
    initiator           TEXT,
    block_number        INTEGER,
    status              TEXT    NOT NULL DEFAULT 'pending'
                                CHECK (status IN ('pending','success','reverted','dry_run')),
    notes               TEXT
);

CREATE INDEX IF NOT EXISTS idx_flash_trades_chain     ON flash_trades(chain);
CREATE INDEX IF NOT EXISTS idx_flash_trades_created   ON flash_trades(created_at);
CREATE INDEX IF NOT EXISTS idx_flash_trades_project   ON flash_trades(project);

-- ── 2. withdrawals ───────────────────────────────────────────
CREATE TABLE IF NOT EXISTS withdrawals (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at      DATETIME DEFAULT (datetime('now')),
    chain           TEXT    NOT NULL,
    asset           TEXT    NOT NULL,
    amount          REAL    NOT NULL,
    amount_usd      REAL,
    to_address      TEXT    NOT NULL,
    from_address    TEXT    NOT NULL,
    tx_hash         TEXT    UNIQUE,
    block_number    INTEGER,
    status          TEXT    NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending','confirmed','failed')),
    notes           TEXT
);

CREATE INDEX IF NOT EXISTS idx_withdrawals_chain   ON withdrawals(chain);
CREATE INDEX IF NOT EXISTS idx_withdrawals_created ON withdrawals(created_at);

-- ── 3. revenue_summary ───────────────────────────────────────
CREATE TABLE IF NOT EXISTS revenue_summary (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    period_date     DATE    NOT NULL,
    chain           TEXT    NOT NULL,
    project         TEXT    NOT NULL,
    trade_count     INTEGER NOT NULL DEFAULT 0,
    total_borrowed  REAL    NOT NULL DEFAULT 0,
    total_fees      REAL    NOT NULL DEFAULT 0,
    total_gross     REAL    NOT NULL DEFAULT 0,
    total_gas       REAL    NOT NULL DEFAULT 0,
    total_net       REAL    NOT NULL DEFAULT 0,
    UNIQUE (period_date, chain, project)
);

-- ── 4. chain_health ──────────────────────────────────────────
CREATE TABLE IF NOT EXISTS chain_health (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at      DATETIME DEFAULT (datetime('now')),
    chain           TEXT    NOT NULL,
    rpc_url         TEXT    NOT NULL,
    block_number    INTEGER,
    latency_ms      REAL,
    status          TEXT    NOT NULL DEFAULT 'ok'
                            CHECK (status IN ('ok','slow','error','timeout')),
    error_message   TEXT
);

CREATE INDEX IF NOT EXISTS idx_chain_health_chain   ON chain_health(chain);
CREATE INDEX IF NOT EXISTS idx_chain_health_checked ON chain_health(checked_at);

-- ── 5. rpc_diagnostics ───────────────────────────────────────
CREATE TABLE IF NOT EXISTS rpc_diagnostics (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at     DATETIME DEFAULT (datetime('now')),
    chain           TEXT    NOT NULL,
    rpc_url         TEXT    NOT NULL,
    method          TEXT    NOT NULL,
    success         INTEGER NOT NULL DEFAULT 1,
    latency_ms      REAL,
    response_size   INTEGER,
    error_code      TEXT,
    error_message   TEXT
);

-- ── 6. reconciliation_log ────────────────────────────────────
CREATE TABLE IF NOT EXISTS reconciliation_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at          DATETIME DEFAULT (datetime('now')),
    chain           TEXT    NOT NULL,
    wallet_address  TEXT    NOT NULL,
    asset           TEXT    NOT NULL,
    on_chain_balance REAL,
    db_balance      REAL,
    discrepancy     REAL    GENERATED ALWAYS AS (
                        ROUND(COALESCE(on_chain_balance,0) - COALESCE(db_balance,0), 8)
                    ) VIRTUAL,
    status          TEXT    NOT NULL DEFAULT 'ok'
                            CHECK (status IN ('ok','discrepancy','stuck','error')),
    notes           TEXT
);

-- ── 7. Views ─────────────────────────────────────────────────
CREATE VIEW IF NOT EXISTS v_daily_revenue AS
SELECT
    date(created_at)     AS day,
    chain,
    project,
    COUNT(*)             AS trades,
    SUM(gross_profit)    AS gross_usd,
    SUM(fee_paid)        AS fees_usd,
    SUM(gas_cost)        AS gas_usd,
    SUM(net_profit)      AS net_usd
FROM flash_trades
WHERE status = 'success'
GROUP BY day, chain, project
ORDER BY day DESC;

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
    -- latest sample per chain; id is monotonic, checked_at only has
    -- 1-second resolution and can tie
    SELECT MAX(id) FROM chain_health ch2
    WHERE ch2.chain = chain_health.chain
)
ORDER BY chain;

-- ── Triggers: auto-upsert revenue_summary on trade insert ────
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

-- A trade that was counted as 'success' and later changes status (e.g. a
-- reorg turns it into 'reverted') must be removed from the summary again.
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
