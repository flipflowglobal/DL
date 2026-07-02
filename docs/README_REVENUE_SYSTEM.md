# AUREON Revenue Tracking & RPC Monitoring System

Zero-investment, zero-capital revenue infrastructure for all flipflowglobal DeFi projects.

---

## Overview

This system provides three core capabilities:

| Module | File | Purpose |
|---|---|---|
| Revenue Recording | `revenue_system/revenue_recording.py` | Log every flash-arb trade and withdrawal to SQLite |
| Chain Monitor | `revenue_system/chain_monitor_fixed.py` | RPC health daemon — 6 chains, no silent failures |
| Reconciliation | `revenue_system/revenue_reconciliation.py` | Compare on-chain balances vs database |

**No trading capital required.** Gas ETH only. Revenue comes from:
- Flash-loan arbitrage (borrow → trade → repay, pocket the spread)
- Aave V3 liquidation bonuses (5–15% of liquidated debt)

---

## Quick Start (Termux / Android)

```bash
# 1. Deploy (auto-detects project root)
bash scripts/deploy_termux.sh

# 2. Verify
bash scripts/deploy_termux.sh --check

# 3. View stats
bash scripts/revenue_stats.sh

# 4. Start RPC monitor
bash scripts/run_monitor.sh

# 5. Run reconciliation (set WALLET_ADDRESS in .env first)
bash scripts/run_reconciliation.sh
```

---

## Directory Structure

```
project_root/
├── scripts/
│   ├── deploy_termux.sh         # one-shot setup
│   ├── run_monitor.sh           # launch RPC health daemon
│   ├── run_reconciliation.sh    # on-chain balance check
│   └── revenue_stats.sh         # show DB stats
├── database/
│   └── revenue_schema.sql       # SQLite3 schema (7 tables, 2 triggers)
├── revenue_system/
│   ├── __init__.py
│   ├── revenue_recording.py
│   ├── chain_monitor_fixed.py
│   └── revenue_reconciliation.py
├── data/
│   └── revenue.db               # auto-created (gitignored)
├── docs/
│   ├── README_REVENUE_SYSTEM.md
│   └── INTEGRATION_GUIDE.txt
└── reports/                     # reconciliation JSON/TXT output
```

---

## Integration — Bot Trade Recording

Add one call in your trade execution path:

```python
from revenue_system.revenue_recording import record_flash_arbitrage

record_flash_arbitrage('.', {
    'project':          'AUREON',          # your project name
    'chain':            'arbitrum',        # ethereum|arbitrum|optimism|base|polygon|bsc
    'asset_borrowed':   'USDC',
    'amount_borrowed':  1000.0,            # USD value
    'fee_paid':         0.50,              # Aave flash fee (0.05%)
    'gross_profit':     8.50,
    'gas_cost':         0.25,
    # net_profit is computed: gross - fee - gas = 7.75
    'tx_hash':          '0xabc...',
    'contract_address': '0x...',
    'initiator':        '0x...',
    'status':           'success',         # success|reverted|dry_run
})
```

### Withdrawal Recording

```python
from revenue_system.revenue_recording import record_withdrawal

record_withdrawal('.', {
    'chain':        'arbitrum',
    'asset':        'USDC',
    'amount':       500.0,
    'amount_usd':   500.0,
    'to_address':   '0xYOUR_WALLET',
    'from_address': '0xCONTRACT',
    'tx_hash':      '0x...',
    'status':       'confirmed',
})
```

---

## Database Schema

Seven tables managed by `database/revenue_schema.sql`:

| Table | Purpose |
|---|---|
| `flash_trades` | Every flash-loan trade with net_profit computed column |
| `withdrawals` | All on-chain withdrawals |
| `revenue_summary` | Auto-aggregated daily totals (via trigger) |
| `chain_health` | RPC health snapshots (block, latency, status) |
| `rpc_diagnostics` | Per-call RPC metrics |
| `reconciliation_log` | On-chain vs DB balance comparison history |

Two views: `v_daily_revenue`, `v_chain_health_latest`

```bash
# Quick stats
sqlite3 data/revenue.db "SELECT * FROM v_daily_revenue LIMIT 10;"
sqlite3 data/revenue.db "SELECT * FROM v_chain_health_latest;"
```

---

## Chain Monitor

Monitors 6 chains on a configurable interval. All exceptions logged — zero silent failures.

```python
import asyncio
from revenue_system.chain_monitor_fixed import ChainMonitor

monitor = ChainMonitor(base_dir='.', interval=30)
asyncio.run(monitor.run())           # continuous loop
asyncio.run(monitor.run(once=True))  # single cycle
```

**Supported chains:** Ethereum, Arbitrum, Optimism, Base, Polygon, BSC

Configure RPC URLs via environment variables:
```
ETH_RPC_URL=https://eth-mainnet.g.alchemy.com/v2/YOUR_KEY
ARB_RPC_URL=https://arb-mainnet.g.alchemy.com/v2/YOUR_KEY
OP_RPC_URL=https://opt-mainnet.g.alchemy.com/v2/YOUR_KEY
BASE_RPC_URL=https://base-mainnet.g.alchemy.com/v2/YOUR_KEY
POLYGON_RPC_URL=https://polygon-mainnet.g.alchemy.com/v2/YOUR_KEY
BSC_RPC_URL=https://bsc-dataseed.binance.org/
```

---

## Reconciliation

Compares on-chain balances (ETH, USDC, WETH) against the local database:

```python
import asyncio
from revenue_system.revenue_reconciliation import reconcile

report = asyncio.run(reconcile(
    wallet='0xYOUR_WALLET',
    base_dir='.',
    chains=['arbitrum', 'ethereum'],
    report_dir='./reports',
    output_format='both',     # json | txt | both
))
print(f"Discrepancies: {report.discrepancy_count}")
print(f"Stuck funds:   {report.stuck_count}")
```

Reports written to `./reports/reconciliation_*.json` and `.txt`.

---

## .env Variables

Add to your `.env`:

```bash
# Existing
RPC_URL=
WALLET_ADDRESS=
PRIVATE_KEY=
CHAIN_ID=1

# Revenue system (optional — defaults provided)
ETH_RPC_URL=
ARB_RPC_URL=
OP_RPC_URL=
BASE_RPC_URL=
POLYGON_RPC_URL=
BSC_RPC_URL=
FALLBACK_ETH_PRICE=2000.0
```

---

## Requirements

Added to `requirements.txt`:
```
web3>=6.0.0
httpx>=0.24.0
requests>=2.28.0
aiosqlite>=0.19.0
```

All available on ARM64 Termux via pip.

---

## License

Copyright (c) 2026 Darcel King. All rights reserved.
