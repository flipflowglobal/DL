"""
revenue_system — AUREON Revenue Tracking & RPC Monitoring

Zero-capital on-chain revenue logging, RPC health monitoring,
and multi-chain balance reconciliation.

Modules
-------
revenue_recording      : record_flash_arbitrage(), record_withdrawal(),
                         find_database(), get_daily_summary()
chain_monitor_fixed    : ChainMonitor — async RPC health daemon (6 chains)
revenue_reconciliation : reconcile() — on-chain vs DB balance verification
"""

from .revenue_recording import (
    record_flash_arbitrage,
    record_withdrawal,
    record_chain_health,
    record_rpc_diagnostic,
    get_daily_summary,
    get_total_net_profit,
    find_database,
)
from .chain_monitor_fixed import ChainMonitor
from .revenue_reconciliation import reconcile

__all__ = [
    "record_flash_arbitrage",
    "record_withdrawal",
    "record_chain_health",
    "record_rpc_diagnostic",
    "get_daily_summary",
    "get_total_net_profit",
    "find_database",
    "ChainMonitor",
    "reconcile",
]
from .revenue_recording import record_flash_arbitrage, record_withdrawal
from .chain_monitor_fixed import ChainMonitor
