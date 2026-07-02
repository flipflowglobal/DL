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
WHERE checked_at = (
    SELECT MAX(checked_at) FROM chain_health ch2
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
-- ════════════════════════════════════════════════════════════════════════════
-- REVENUE SCHEMA & TRIGGERS
-- Projects: D.L, Aureon, FlipFlow, NEXUS-ARB
-- Deploy to: ~/dl.2/data/aureon.db, ~/flipflow/data/flipflow.db, etc.
-- ════════════════════════════════════════════════════════════════════════════

-- ─────────────────────────────────────────────────────────────────────────
-- 1. FLASH TRADES TABLE (Core arbitrage execution log)
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS flash_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    project TEXT NOT NULL,                     -- 'D.L', 'Aureon', 'FlipFlow', 'NEXUS-ARB'
    chain TEXT NOT NULL,                       -- 'ethereum', 'arbitrum', 'optimism', 'base', 'polygon', 'bsc'
    asset_borrowed TEXT NOT NULL,              -- 'USDC', 'USDT', 'ETH', 'DAI'
    amount_borrowed REAL NOT NULL,             -- Amount in token units (NOT wei)
    fee_paid REAL NOT NULL,                    -- Aave flash loan fee
    intermediate_token TEXT,                   -- Token used in arbitrage leg
    buy_dex TEXT,                              -- 'uniswap_v3', 'curve', 'balancer'
    sell_dex TEXT,                             -- 'uniswap_v3', 'curve', 'balancer'
    gross_profit REAL NOT NULL,                -- Profit before gas
    gas_cost REAL NOT NULL,                    -- Gas spent in USD
    net_profit REAL NOT NULL,                  -- profit - gas_cost
    tx_hash TEXT UNIQUE NOT NULL,              -- On-chain transaction hash
    initiator_address TEXT,                    -- Owner/bot address that called it
    contract_address TEXT,                     -- AureonPayProcessor deployment address
    status TEXT DEFAULT 'success',             -- 'success', 'failed', 'pending', 'reverted'
    error_msg TEXT,                            -- Error message if failed
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_flash_trades_chain ON flash_trades(chain);
CREATE INDEX IF NOT EXISTS idx_flash_trades_project ON flash_trades(project);
CREATE INDEX IF NOT EXISTS idx_flash_trades_status ON flash_trades(status);
CREATE INDEX IF NOT EXISTS idx_flash_trades_tx_hash ON flash_trades(tx_hash);

-- ─────────────────────────────────────────────────────────────────────────
-- 2. WITHDRAWALS TABLE (Profit extraction from contract to wallet)
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    project TEXT NOT NULL,
    chain TEXT NOT NULL,
    token TEXT NOT NULL,                       -- Token withdrawn
    amount REAL NOT NULL,                      -- Amount in token units
    from_contract TEXT NOT NULL,               -- AureonPayProcessor address
    to_address TEXT NOT NULL,                  -- Owner wallet receiving funds
    tx_hash TEXT UNIQUE NOT NULL,
    gas_cost REAL,
    status TEXT DEFAULT 'success',             -- 'success', 'failed', 'pending'
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_withdrawals_chain ON withdrawals(chain);
CREATE INDEX IF NOT EXISTS idx_withdrawals_token ON withdrawals(token);

-- ─────────────────────────────────────────────────────────────────────────
-- 3. REVENUE SUMMARY TABLE (Aggregated per chain/project)
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS revenue_summary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    chain TEXT NOT NULL,
    total_trades INTEGER DEFAULT 0,            -- Count of flash trades
    total_borrowed REAL DEFAULT 0,
    total_fees_paid REAL DEFAULT 0,
    total_gross_profit REAL DEFAULT 0,
    total_gas_spent REAL DEFAULT 0,
    total_net_profit REAL DEFAULT 0,           -- gross_profit - gas_spent
    successful_trades INTEGER DEFAULT 0,
    failed_trades INTEGER DEFAULT 0,
    total_withdrawn REAL DEFAULT 0,            -- Total amount withdrawn to wallet
    last_trade_timestamp DATETIME,
    last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(project, chain)
);

CREATE INDEX IF NOT EXISTS idx_revenue_summary_project ON revenue_summary(project);
CREATE INDEX IF NOT EXISTS idx_revenue_summary_chain ON revenue_summary(chain);

-- ─────────────────────────────────────────────────────────────────────────
-- 4. RECONCILIATION LOG (Track on-chain vs .db mismatches)
-- ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS reconciliation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
    project TEXT NOT NULL,
    chain TEXT NOT NULL,
    contract_address TEXT NOT NULL,
    token TEXT NOT NULL,
    on_chain_balance REAL NOT NULL,            -- From etherscan/contract call
    db_recorded_amount REAL NOT NULL,          -- Sum from withdrawals table
    discrepancy REAL NOT NULL,                 -- on_chain_balance - db_recorded_amount
    reconciliation_status TEXT,                -- 'balanced', 'discrepancy', 'needs_review'
    notes TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_reconciliation_chain ON reconciliation_log(chain);

-- ─────────────────────────────────────────────────────────────────────────
-- 5. TRIGGERS: Auto-update revenue_summary on flash_trades INSERT
-- ─────────────────────────────────────────────────────────────────────────

-- Insert trigger: Create summary row if doesn't exist
CREATE TRIGGER IF NOT EXISTS trg_flash_trade_insert
AFTER INSERT ON flash_trades
BEGIN
    INSERT OR IGNORE INTO revenue_summary (project, chain)
    VALUES (NEW.project, NEW.chain);
    
    UPDATE revenue_summary
    SET
        total_trades = (SELECT COUNT(*) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain),
        total_borrowed = (SELECT COALESCE(SUM(amount_borrowed), 0) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        total_fees_paid = (SELECT COALESCE(SUM(fee_paid), 0) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        total_gross_profit = (SELECT COALESCE(SUM(gross_profit), 0) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        total_gas_spent = (SELECT COALESCE(SUM(gas_cost), 0) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        total_net_profit = (SELECT COALESCE(SUM(net_profit), 0) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        successful_trades = (SELECT COUNT(*) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        failed_trades = (SELECT COUNT(*) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status IN ('failed', 'reverted')),
        last_trade_timestamp = NEW.timestamp,
        last_updated = CURRENT_TIMESTAMP
    WHERE project=NEW.project AND chain=NEW.chain;
END;

-- Update trigger: Recalc on status change
CREATE TRIGGER IF NOT EXISTS trg_flash_trade_update
AFTER UPDATE ON flash_trades
BEGIN
    UPDATE revenue_summary
    SET
        total_trades = (SELECT COUNT(*) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain),
        total_gross_profit = (SELECT COALESCE(SUM(gross_profit), 0) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        total_gas_spent = (SELECT COALESCE(SUM(gas_cost), 0) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        total_net_profit = (SELECT COALESCE(SUM(net_profit), 0) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        successful_trades = (SELECT COUNT(*) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        failed_trades = (SELECT COUNT(*) FROM flash_trades WHERE project=NEW.project AND chain=NEW.chain AND status IN ('failed', 'reverted')),
        last_updated = CURRENT_TIMESTAMP
    WHERE project=NEW.project AND chain=NEW.chain;
END;

-- Withdrawal insert trigger
CREATE TRIGGER IF NOT EXISTS trg_withdrawal_insert
AFTER INSERT ON withdrawals
BEGIN
    UPDATE revenue_summary
    SET
        total_withdrawn = (SELECT COALESCE(SUM(amount), 0) FROM withdrawals WHERE project=NEW.project AND chain=NEW.chain AND status='success'),
        last_updated = CURRENT_TIMESTAMP
    WHERE project=NEW.project AND chain=NEW.chain;
END;

-- ─────────────────────────────────────────────────────────────────────────
-- 6. HELPER VIEWS (For easy querying)
-- ─────────────────────────────────────────────────────────────────────────

CREATE VIEW IF NOT EXISTS vw_profit_by_chain AS
SELECT
    project,
    chain,
    total_trades,
    total_gross_profit,
    total_gas_spent,
    total_net_profit,
    ROUND(total_net_profit, 2) AS net_profit_usd,
    CASE WHEN total_trades > 0 THEN ROUND(total_net_profit / total_trades, 2) ELSE 0 END AS avg_profit_per_trade,
    successful_trades,
    failed_trades,
    ROUND(100.0 * successful_trades / NULLIF(total_trades, 0), 1) AS success_rate_pct
FROM revenue_summary
ORDER BY total_net_profit DESC;

CREATE VIEW IF NOT EXISTS vw_all_projects_total AS
SELECT
    project,
    SUM(total_trades) AS total_trades,
    SUM(total_borrowed) AS total_borrowed,
    SUM(total_fees_paid) AS total_fees_paid,
    SUM(total_gross_profit) AS total_gross_profit,
    SUM(total_gas_spent) AS total_gas_spent,
    SUM(total_net_profit) AS total_net_profit,
    SUM(successful_trades) AS successful_trades,
    SUM(failed_trades) AS failed_trades,
    SUM(total_withdrawn) AS total_withdrawn,
    MAX(last_updated) AS last_updated
FROM revenue_summary
GROUP BY project;

CREATE VIEW IF NOT EXISTS vw_pending_withdrawals AS
SELECT
    w.id,
    w.project,
    w.chain,
    w.token,
    w.amount,
    w.tx_hash,
    w.status,
    w.timestamp
FROM withdrawals w
WHERE w.status != 'success'
ORDER BY w.timestamp DESC;
