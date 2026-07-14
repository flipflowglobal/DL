# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb.revenue — Zero-capital on-chain revenue modules.

All strategies require only gas ETH (no trading capital).
Capital is sourced from Aave V3 flash loans (0.05% fee per transaction).

Modules
-------
liquidation_scanner  : Aave V3 health-factor monitor + flash-liquidation
flash_arb_engine     : Multi-DEX Bellman-Ford arbitrage with pattern recognition
"""

from nexus_arb.revenue.liquidation_scanner import LiquidationScanner
from nexus_arb.revenue.flash_arb_engine import FlashArbEngine

__all__ = ["LiquidationScanner", "FlashArbEngine"]
