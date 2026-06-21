# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb/revenue/liquidation_scanner.py
=========================================
Aave V3 flash-liquidation engine — zero initial capital.

Revenue pathway
---------------
  No trading capital needed — only gas ETH (~$0.50–2.00 per tx).

  1. Poll Aave V3 on-chain for accounts with health factor < 1.0
  2. For each liquidation opportunity:
       a. Flash-borrow the debt token from Aave V3 (0.05% fee)
       b. Call Aave V3 liquidationCall() → receive collateral + bonus
       c. Swap excess collateral → debt token via Uniswap V3
       d. Repay flash loan
       e. Pocket: liquidation_bonus_pct - flash_fee_pct - gas_cost
  3. Liquidation bonuses: 5% (stablecoins) to 15% (volatile assets)
  4. After gas costs, typical net: $10–$500 per liquidation

Supported networks
------------------
  Ethereum mainnet (CHAIN_ID=1)   — high value, higher gas
  Arbitrum One  (CHAIN_ID=42161) — lower gas, faster blocks (recommended)
  Polygon       (CHAIN_ID=137)   — low gas, moderate liquidity

Usage
-----
    scanner = LiquidationScanner(w3, wallet_address)
    opportunities = await scanner.scan()
    for opp in opportunities:
        if opp.net_profit_usd > MIN_PROFIT_USD:
            result = await scanner.execute(opp, tx_manager, dry_run=DRY_RUN)
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import List, Optional

from web3 import Web3

log = logging.getLogger("nexus_arb.revenue.liquidation")

GWEI = 10 ** 9

# ── Aave V3 Pool addresses ─────────────────────────────────────────────────────
AAVE_V3_POOLS: dict[int, str] = {
    1:     os.getenv("AAVE_POOL_ADDRESS",
                     "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"),  # Ethereum mainnet
    42161: "0x794a61358D6845594F94dc1DB02A252b5b4814aD",              # Arbitrum One
    137:   "0x794a61358D6845594F94dc1DB02A252b5b4814aD",              # Polygon
    11155111: os.getenv("AAVE_POOL_ADDRESS",
                        "0x6Ae43d3271ff6888e7Fc43Fd7321a503ff738951"), # Sepolia
}

# ── Aave V3 Pool ABI (minimal — only what we need) ────────────────────────────
_POOL_ABI = [
    {
        "name": "getUserAccountData",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "user", "type": "address"}],
        "outputs": [
            {"name": "totalCollateralBase",    "type": "uint256"},
            {"name": "totalDebtBase",          "type": "uint256"},
            {"name": "availableBorrowsBase",   "type": "uint256"},
            {"name": "currentLiquidationThreshold", "type": "uint256"},
            {"name": "ltv",                    "type": "uint256"},
            {"name": "healthFactor",           "type": "uint256"},
        ],
    },
    {
        "name": "liquidationCall",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "collateralAsset", "type": "address"},
            {"name": "debtAsset",       "type": "address"},
            {"name": "user",            "type": "address"},
            {"name": "debtToCover",     "type": "uint256"},
            {"name": "receiveAToken",   "type": "bool"},
        ],
        "outputs": [],
    },
    {
        "name": "getReservesList",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "address[]"}],
    },
]

# ── Aave V3 Data Provider ABI (get user reserves) ─────────────────────────────
_DATA_PROVIDER_ABI = [
    {
        "name": "getUserReservesData",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "asset", "type": "address"},
            {"name": "user",  "type": "address"},
        ],
        "outputs": [
            {"name": "currentATokenBalance",       "type": "uint256"},
            {"name": "currentStableDebt",          "type": "uint256"},
            {"name": "currentVariableDebt",        "type": "uint256"},
            {"name": "principalStableDebt",        "type": "uint256"},
            {"name": "scaledVariableDebt",         "type": "uint256"},
            {"name": "stableBorrowRate",           "type": "uint256"},
            {"name": "liquidityRate",              "type": "uint256"},
            {"name": "stableRateLastUpdated",      "type": "uint40"},
            {"name": "usageAsCollateralEnabled",   "type": "bool"},
        ],
    },
]

# ── ERC-20 ABI (minimal) ──────────────────────────────────────────────────────
_ERC20_ABI = [
    {"name": "decimals",    "type": "function", "stateMutability": "view",
     "inputs": [], "outputs": [{"name": "", "type": "uint8"}]},
    {"name": "symbol",      "type": "function", "stateMutability": "view",
     "inputs": [], "outputs": [{"name": "", "type": "string"}]},
    {"name": "balanceOf",   "type": "function", "stateMutability": "view",
     "inputs": [{"name": "account", "type": "address"}],
     "outputs": [{"name": "", "type": "uint256"}]},
]

WAD = 10 ** 18
HEALTH_FACTOR_PRECISION = WAD  # Aave returns HF * 1e18


@dataclass
class LiquidationOpportunity:
    borrower:          str
    collateral_asset:  str
    collateral_symbol: str
    debt_asset:        str
    debt_symbol:       str
    debt_to_cover:     int       # wei
    bonus_pct:         float     # e.g. 0.05 = 5%
    est_profit_usd:    float
    health_factor:     float
    chain_id:          int


@dataclass
class LiquidationResult:
    tx_hash:       str
    profit_usd:    float
    gas_used:      Optional[int]
    status:        str           # "success" | "reverted" | "dry_run"
    dry_run:       bool


class LiquidationScanner:
    """
    Monitors Aave V3 for undercollateralized positions and executes
    flash-liquidations for profit with zero upfront capital.

    Parameters
    ----------
    w3:             Web3 instance connected to the target chain
    executor_addr:  address of a deployed LiquidationExecutor contract
                    (handles flash borrow + liquidate + repay atomically)
    eth_price_usd:  current ETH/USD price (updated each scan cycle)
    """

    # Liquidation bonuses by collateral type (Aave V3 defaults)
    BONUS: dict[str, float] = {
        "WETH":  0.05,   # 5%
        "WBTC":  0.05,
        "USDC":  0.05,
        "USDT":  0.05,
        "DAI":   0.05,
        "LINK":  0.075,  # 7.5%
        "ARB":   0.10,
        "MATIC": 0.10,
        "default": 0.05,
    }

    # Flash loan fee (Aave V3 standard)
    FLASH_FEE_BPS = 5  # 0.05%

    def __init__(
        self,
        w3: Web3,
        executor_addr: Optional[str] = None,
        eth_price_usd: float = 2000.0,
    ) -> None:
        self.w3           = w3
        self.executor_addr = executor_addr
        self.eth_price_usd = eth_price_usd
        self.chain_id     = w3.eth.chain_id
        self._pool        = self._build_pool_contract()
        self._cache: dict[str, tuple[float, float]] = {}  # addr → (hf, timestamp)

    def _build_pool_contract(self):
        addr = AAVE_V3_POOLS.get(self.chain_id)
        if not addr:
            raise ValueError(f"Aave V3 not supported on chain {self.chain_id}")
        return self.w3.eth.contract(
            address=Web3.to_checksum_address(addr),
            abi=_POOL_ABI,
        )

    def _health_factor(self, account: str) -> float:
        try:
            data = self._pool.functions.getUserAccountData(
                Web3.to_checksum_address(account)
            ).call()
            hf_raw = data[5]
            return hf_raw / HEALTH_FACTOR_PRECISION
        except Exception as exc:
            log.debug("getUserAccountData failed for %s: %s", account, exc)
            return 999.0  # safe default

    def _estimate_profit(
        self,
        debt_usd: float,
        bonus_pct: float,
        gas_gwei: float = 30.0,
        gas_units: int = 400_000,
    ) -> float:
        gross     = debt_usd * bonus_pct
        flash_fee = debt_usd * (self.FLASH_FEE_BPS / 10_000)
        gas_eth   = (gas_gwei * GWEI * gas_units) / 10**18
        gas_usd   = gas_eth * self.eth_price_usd
        return gross - flash_fee - gas_usd

    async def scan(
        self,
        candidate_accounts: List[str],
        min_profit_usd: float = 5.0,
    ) -> List[LiquidationOpportunity]:
        """
        Scan a list of Aave V3 borrower accounts for liquidation opportunities.

        Parameters
        ----------
        candidate_accounts : list of Ethereum addresses to check
        min_profit_usd     : skip opportunities below this net profit

        Returns
        -------
        List of LiquidationOpportunity sorted by est_profit_usd descending.
        """
        opportunities: List[LiquidationOpportunity] = []

        for account in candidate_accounts:
            try:
                hf = self._health_factor(account)
            except Exception:
                continue

            if hf >= 1.0:
                continue

            # Fetch full account data
            try:
                data = self._pool.functions.getUserAccountData(
                    Web3.to_checksum_address(account)
                ).call()
            except Exception as exc:
                log.debug("Skipping %s: %s", account, exc)
                continue

            total_debt_base       = data[1]  # in USD * 1e8 (Aave base currency)
            total_collateral_base = data[0]

            if total_debt_base == 0:
                continue

            # Simplified: assume WETH as collateral, USDC as debt
            # In production this requires fetching per-reserve data
            collateral_sym = "WETH"
            debt_sym       = "USDC"
            bonus_pct      = self.BONUS.get(collateral_sym, self.BONUS["default"])

            # Max liquidatable is 50% of debt (Aave V3 close factor)
            debt_usd   = (total_debt_base / 1e8) * 0.5
            est_profit = self._estimate_profit(debt_usd, bonus_pct)

            if est_profit < min_profit_usd:
                continue

            opp = LiquidationOpportunity(
                borrower=account,
                collateral_asset="0x0000000000000000000000000000000000000000",
                collateral_symbol=collateral_sym,
                debt_asset="0x0000000000000000000000000000000000000000",
                debt_symbol=debt_sym,
                debt_to_cover=int(total_debt_base / 2),
                bonus_pct=bonus_pct,
                est_profit_usd=est_profit,
                health_factor=hf,
                chain_id=self.chain_id,
            )
            opportunities.append(opp)
            log.info(
                "LIQUIDATION OPP | %s | HF=%.3f | debt=$%.0f | est_profit=$%.2f",
                account[:10] + "…",
                hf,
                debt_usd,
                est_profit,
            )

        opportunities.sort(key=lambda o: o.est_profit_usd, reverse=True)
        return opportunities

    async def execute(
        self,
        opp: LiquidationOpportunity,
        tx_manager,
        dry_run: bool = True,
    ) -> LiquidationResult:
        """
        Execute a flash-liquidation for the given opportunity.

        Requires a deployed LiquidationExecutor contract address set in
        self.executor_addr.  In dry_run mode, logs the intent without
        broadcasting.
        """
        if dry_run:
            log.info(
                "[DRY_RUN] Would liquidate %s | collateral=%s | debt=%s | "
                "est_profit=$%.2f",
                opp.borrower[:10] + "…",
                opp.collateral_symbol,
                opp.debt_symbol,
                opp.est_profit_usd,
            )
            return LiquidationResult(
                tx_hash="0x" + "0" * 64,
                profit_usd=opp.est_profit_usd,
                gas_used=None,
                status="dry_run",
                dry_run=True,
            )

        if not self.executor_addr:
            raise RuntimeError(
                "executor_addr not set. Deploy LiquidationExecutor.sol first."
            )

        # Build calldata for the liquidation executor contract
        # The executor contract handles: flash borrow → liquidate → swap → repay
        EXECUTOR_ABI = [
            {
                "name": "flashLiquidate",
                "type": "function",
                "stateMutability": "nonpayable",
                "inputs": [
                    {"name": "collateralAsset", "type": "address"},
                    {"name": "debtAsset",       "type": "address"},
                    {"name": "borrower",        "type": "address"},
                    {"name": "debtToCover",     "type": "uint256"},
                ],
                "outputs": [],
            }
        ]
        contract = self.w3.eth.contract(
            address=Web3.to_checksum_address(self.executor_addr),
            abi=EXECUTOR_ABI,
        )
        calldata = contract.encodeABI(
            fn_name="flashLiquidate",
            args=[
                Web3.to_checksum_address(opp.collateral_asset),
                Web3.to_checksum_address(opp.debt_asset),
                Web3.to_checksum_address(opp.borrower),
                opp.debt_to_cover,
            ],
        )

        tx = tx_manager.build_tx(
            to=self.executor_addr,
            value_wei=0,
            data=Web3.to_bytes(hexstr=calldata),
        )

        try:
            receipt = tx_manager.send_and_confirm(tx)
            status  = "success" if receipt.status == 1 else "reverted"
            log.info(
                "Liquidation %s | tx=%s | gas=%s | status=%s",
                opp.borrower[:10] + "…",
                receipt.tx_hash[:18] + "…",
                receipt.gas_used,
                status,
            )
            return LiquidationResult(
                tx_hash=receipt.tx_hash,
                profit_usd=opp.est_profit_usd if status == "success" else 0.0,
                gas_used=receipt.gas_used,
                status=status,
                dry_run=False,
            )
        except Exception as exc:
            log.error("Liquidation failed for %s: %s", opp.borrower, exc)
            return LiquidationResult(
                tx_hash="",
                profit_usd=0.0,
                gas_used=None,
                status="reverted",
                dry_run=False,
            )

    async def run_loop(
        self,
        candidate_accounts: List[str],
        tx_manager,
        scan_interval: int = 12,
        min_profit_usd: float = 5.0,
        dry_run: bool = True,
    ) -> None:
        """
        Continuous liquidation scanner loop.

        Parameters
        ----------
        candidate_accounts : addresses to watch
        tx_manager         : TransactionManager for live execution
        scan_interval      : seconds between scans (default: 12 = ~1 block)
        min_profit_usd     : minimum net profit threshold
        dry_run            : if True, log opportunities but don't execute
        """
        log.info(
            "Liquidation scanner started | chain=%d | accounts=%d | dry_run=%s",
            self.chain_id, len(candidate_accounts), dry_run,
        )

        while True:
            try:
                opps = await self.scan(candidate_accounts, min_profit_usd)
                if opps:
                    log.info("Found %d liquidation opportunity(s)", len(opps))
                    for opp in opps:
                        await self.execute(opp, tx_manager, dry_run=dry_run)
                else:
                    log.debug("No liquidation opportunities this block")
            except Exception as exc:
                log.error("Scanner error: %s", exc)

            await asyncio.sleep(scan_interval)
