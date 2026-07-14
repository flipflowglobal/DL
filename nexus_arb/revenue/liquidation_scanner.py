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
  2. For each candidate, read REAL per-reserve collateral/debt balances via
     the Aave Protocol Data Provider (no assumed asset pair) and the REAL
     on-chain liquidation bonus for the collateral reserve
  3. Flash-borrow the debt token from Aave V3 (0.05% fee), call
     LiquidationExecutor.flashLiquidate() which atomically:
       a. Calls Aave V3 liquidationCall() → receives underlying collateral
       b. Swaps excess collateral → debt token via Uniswap V3
       c. Repays the flash loan
       d. Reverts (no funds lost) if the swap can't cover repayment + minProfit
  4. Liquidation bonuses are read on-chain per reserve (typically 5–15%)

Supported networks
------------------
  Ethereum mainnet (CHAIN_ID=1)
  Arbitrum One     (CHAIN_ID=42161) — lower gas, recommended
  Polygon          (CHAIN_ID=137)
  Sepolia testnet  (CHAIN_ID=11155111)

Requires
--------
  A deployed contracts/LiquidationExecutor.sol — see that file's docstring
  for the flashLiquidate() ABI this module encodes calldata for.

  A source of candidate borrower addresses. This module does NOT invent or
  guess account addresses — the caller must supply `candidate_accounts`
  (e.g. from an Aave subgraph query, a block-range Borrow/Supply event
  index, or a third-party liquidation-opportunity feed). Health factor and
  all position data ARE read live from chain for whatever addresses you
  provide.

Usage
-----
    scanner = LiquidationScanner(w3, executor_addr=os.getenv("LIQUIDATION_EXECUTOR_ADDRESS"))
    opportunities = await scanner.scan(candidate_accounts)
    for opp in opportunities:
        if opp.est_profit_usd > MIN_PROFIT_USD:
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
WAD  = 10 ** 18
HEALTH_FACTOR_PRECISION = WAD           # Aave returns HF * 1e18
BPS_DENOMINATOR = 10_000                # Aave liquidationBonus is in bps (10500 = 5% bonus)
CLOSE_FACTOR = 0.5                      # Aave V3: max 50% of debt liquidatable per call

# ── Aave V3 Pool addresses (verified: github.com/bgd-labs/aave-address-book) ──
AAVE_V3_POOLS: dict[int, str] = {
    1:        os.getenv("AAVE_POOL_ADDRESS",       "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"),
    42161:    os.getenv("AAVE_POOL_ADDRESS_ARB",   "0x794a61358D6845594F94dc1DB02A252b5b4814aD"),
    137:      os.getenv("AAVE_POOL_ADDRESS_POLY",  "0x794a61358D6845594F94dc1DB02A252b5b4814aD"),
    11155111: os.getenv("AAVE_POOL_ADDRESS_SEPOLIA","0x6Ae43d3271ff6888e7Fc43Fd7321a503ff738951"),
}

# ── Aave V3 Protocol Data Provider addresses (same source) ────────────────────
AAVE_DATA_PROVIDERS: dict[int, str] = {
    1:        os.getenv("AAVE_PROTOCOL_DATA_PROVIDER",         "0x0a16f2FCC0D44FaE41cc54e079281D84A363bECD"),
    42161:    os.getenv("AAVE_PROTOCOL_DATA_PROVIDER_ARB",     "0x243Aa95cAC2a25651eda86e80bEe66114413c43b"),
    137:      os.getenv("AAVE_PROTOCOL_DATA_PROVIDER_POLY",    "0x243Aa95cAC2a25651eda86e80bEe66114413c43b"),
    11155111: os.getenv("AAVE_PROTOCOL_DATA_PROVIDER_SEPOLIA", "0x3e9708d80f7B3e43118013075F7e95CE3AB31F31"),
}

# Uniswap V3 SwapRouter (deadline-based ABI) — same address across Ethereum
# mainnet, Polygon, Optimism, Arbitrum, and public testnets.
UNISWAP_V3_ROUTER = "0xE592427A0AEce92De3Edee1F18E0157C05861564"

# Default Uniswap V3 fee tier used for the collateral→debt swap leg. 500 =
# 0.05%, the most liquid tier for major pairs. A real value, not a
# placeholder — but LiquidationExecutor's on-chain profit floor reverts
# (no funds lost) rather than proceed if this tier lacks sufficient liquidity.
DEFAULT_SWAP_FEE_TIER = 500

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
        "name": "getReservesList",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "address[]"}],
    },
]

# ── Aave V3 Protocol Data Provider ABI ─────────────────────────────────────────
_DATA_PROVIDER_ABI = [
    {
        "name": "getUserReserveData",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "asset", "type": "address"},
            {"name": "user",  "type": "address"},
        ],
        "outputs": [
            {"name": "currentATokenBalance",     "type": "uint256"},
            {"name": "currentStableDebt",        "type": "uint256"},
            {"name": "currentVariableDebt",      "type": "uint256"},
            {"name": "principalStableDebt",      "type": "uint256"},
            {"name": "scaledVariableDebt",       "type": "uint256"},
            {"name": "stableBorrowRate",         "type": "uint256"},
            {"name": "liquidityRate",            "type": "uint256"},
            {"name": "stableRateLastUpdated",    "type": "uint40"},
            {"name": "usageAsCollateralEnabled", "type": "bool"},
        ],
    },
    {
        "name": "getReserveConfigurationData",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "asset", "type": "address"}],
        "outputs": [
            {"name": "decimals",                 "type": "uint256"},
            {"name": "ltv",                       "type": "uint256"},
            {"name": "liquidationThreshold",      "type": "uint256"},
            {"name": "liquidationBonus",          "type": "uint256"},
            {"name": "reserveFactor",             "type": "uint256"},
            {"name": "usageAsCollateralEnabled",  "type": "bool"},
            {"name": "borrowingEnabled",          "type": "bool"},
            {"name": "stableBorrowRateEnabled",   "type": "bool"},
            {"name": "isActive",                  "type": "bool"},
            {"name": "isFrozen",                  "type": "bool"},
        ],
    },
]

# ── ERC-20 ABI (minimal) ──────────────────────────────────────────────────────
_ERC20_ABI = [
    {"name": "decimals",    "type": "function", "stateMutability": "view",
     "inputs": [], "outputs": [{"name": "", "type": "uint8"}]},
    {"name": "symbol",      "type": "function", "stateMutability": "view",
     "inputs": [], "outputs": [{"name": "", "type": "string"}]},
]

# ── LiquidationExecutor ABI (flashLiquidate entry point only) ─────────────────
# Must match contracts/LiquidationExecutor.sol exactly (verified with
# solc 0.8.20 — see that file's header).
_EXECUTOR_ABI = [
    {
        "name": "flashLiquidate",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "collateralAsset", "type": "address"},
            {"name": "debtAsset",       "type": "address"},
            {"name": "borrower",        "type": "address"},
            {"name": "debtToCover",     "type": "uint256"},
            {"name": "swapFeeTier",     "type": "uint24"},
            {"name": "minProfit",       "type": "uint256"},
        ],
        "outputs": [],
    },
    {
        "name": "paused",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "bool"}],
    },
    {
        "anonymous": False,
        "name": "LiquidationExecuted",
        "type": "event",
        "inputs": [
            {"indexed": True,  "name": "borrower",         "type": "address"},
            {"indexed": True,  "name": "collateralAsset",  "type": "address"},
            {"indexed": True,  "name": "debtAsset",        "type": "address"},
            {"indexed": False, "name": "debtCovered",      "type": "uint256"},
            {"indexed": False, "name": "collateralSeized", "type": "uint256"},
            {"indexed": False, "name": "profit",           "type": "uint256"},
        ],
    },
]


@dataclass
class LiquidationOpportunity:
    borrower:          str
    collateral_asset:  str
    collateral_symbol: str
    collateral_decimals: int
    debt_asset:        str
    debt_symbol:       str
    debt_decimals:     int
    debt_to_cover:     int       # wei (debt-asset decimals)
    bonus_pct:         float     # e.g. 0.05 = 5% — read on-chain from the reserve config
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
                    (see contracts/LiquidationExecutor.sol)
    eth_price_usd:  current ETH/USD price (updated each scan cycle) — used
                    only for gas-cost-in-USD estimation, not for valuing
                    the liquidation itself (that uses Aave's own base-currency
                    accounting, which is USD-denominated on all four
                    supported chains)
    """

    # Flash loan fee (Aave V3 standard, protocol-wide constant)
    FLASH_FEE_BPS = 5  # 0.05%

    def __init__(
        self,
        w3: Web3,
        executor_addr: Optional[str] = None,
        eth_price_usd: float = 2000.0,
    ) -> None:
        self.w3             = w3
        self.executor_addr  = executor_addr
        self.eth_price_usd  = eth_price_usd
        self.chain_id       = w3.eth.chain_id
        self._pool          = self._build_pool_contract()
        self._data_provider = self._build_data_provider_contract()
        self._reserves_cache: Optional[List[str]] = None
        self._token_meta_cache: dict[str, tuple] = {}   # addr -> (symbol, decimals)

    def _build_pool_contract(self):
        addr = AAVE_V3_POOLS.get(self.chain_id)
        if not addr:
            raise ValueError(f"Aave V3 Pool not configured for chain {self.chain_id}")
        return self.w3.eth.contract(address=Web3.to_checksum_address(addr), abi=_POOL_ABI)

    def _build_data_provider_contract(self):
        addr = AAVE_DATA_PROVIDERS.get(self.chain_id)
        if not addr:
            raise ValueError(f"Aave V3 Data Provider not configured for chain {self.chain_id}")
        return self.w3.eth.contract(address=Web3.to_checksum_address(addr), abi=_DATA_PROVIDER_ABI)

    def _get_reserves_list(self) -> List[str]:
        """Fetch and cache the full list of Aave-listed reserve addresses for this chain."""
        if self._reserves_cache is None:
            self._reserves_cache = list(self._pool.functions.getReservesList().call())
        return self._reserves_cache

    def _token_meta(self, asset: str) -> tuple:
        """Return (symbol, decimals) for an ERC-20, cached per instance."""
        if asset not in self._token_meta_cache:
            try:
                token = self.w3.eth.contract(address=Web3.to_checksum_address(asset), abi=_ERC20_ABI)
                symbol   = token.functions.symbol().call()
                decimals = token.functions.decimals().call()
                self._token_meta_cache[asset] = (symbol, decimals)
            except Exception as exc:
                log.debug("Token metadata fetch failed for %s: %s", asset, exc)
                self._token_meta_cache[asset] = (asset[:8], 18)
        return self._token_meta_cache[asset]

    def _health_factor(self, account: str) -> float:
        try:
            data = self._pool.functions.getUserAccountData(
                Web3.to_checksum_address(account)
            ).call()
            return data[5] / HEALTH_FACTOR_PRECISION
        except Exception as exc:
            log.debug("getUserAccountData failed for %s: %s", account, exc)
            return 999.0  # safe default — treat as healthy, skip

    def _liquidation_bonus(self, collateral_asset: str) -> float:
        """Read the REAL on-chain liquidation bonus for a reserve (fraction, e.g. 0.05 = 5%)."""
        try:
            cfg = self._data_provider.functions.getReserveConfigurationData(
                Web3.to_checksum_address(collateral_asset)
            ).call()
            liquidation_bonus_bps = cfg[3]   # e.g. 10500 = 105% = 5% bonus
            return max(0.0, (liquidation_bonus_bps - BPS_DENOMINATOR) / BPS_DENOMINATOR)
        except Exception as exc:
            log.debug("getReserveConfigurationData failed for %s: %s", collateral_asset, exc)
            return 0.0

    def _estimate_gas_usd(self, gas_gwei: float = 30.0, gas_units: int = 450_000) -> float:
        gas_eth = (gas_gwei * GWEI * gas_units) / WAD
        return gas_eth * self.eth_price_usd

    async def scan(
        self,
        candidate_accounts: List[str],
        min_profit_usd: float = 5.0,
    ) -> List[LiquidationOpportunity]:
        """
        Scan Aave V3 borrower accounts for liquidation opportunities.

        For each account with health factor < 1.0, reads REAL per-reserve
        collateral (aToken balance) and debt (stable + variable) across
        every Aave-listed reserve on this chain, picks the largest
        collateral position and largest debt position (the standard
        liquidator heuristic — maximises seized value per liquidationCall),
        and reads the REAL on-chain liquidation bonus for that collateral
        reserve. No asset pair or bonus percentage is assumed.

        Parameters
        ----------
        candidate_accounts : Ethereum addresses to check. This scanner does
                              not discover candidates itself — supply them
                              from a subgraph query, event index, or feed.
        min_profit_usd      : skip opportunities below this net profit

        Returns
        -------
        List of LiquidationOpportunity sorted by est_profit_usd descending.
        """
        opportunities: List[LiquidationOpportunity] = []
        reserves = self._get_reserves_list()
        gas_usd = self._estimate_gas_usd()

        for account in candidate_accounts:
            try:
                hf = self._health_factor(account)
            except Exception:
                continue
            if hf >= 1.0:
                continue

            try:
                account_data = self._pool.functions.getUserAccountData(
                    Web3.to_checksum_address(account)
                ).call()
            except Exception as exc:
                log.debug("Skipping %s: %s", account, exc)
                continue
            total_debt_base = account_data[1]
            if total_debt_base == 0:
                continue

            # ── Real per-reserve position discovery (no assumed pair) ──────────
            collateral_positions = []   # (asset, aTokenBalance)
            debt_positions = []         # (asset, totalDebt)

            for reserve in reserves:
                try:
                    r = self._data_provider.functions.getUserReserveData(
                        Web3.to_checksum_address(reserve),
                        Web3.to_checksum_address(account),
                    ).call()
                except Exception as exc:
                    log.debug("getUserReserveData(%s,%s) failed: %s", reserve, account, exc)
                    continue

                atoken_balance, stable_debt, variable_debt = r[0], r[1], r[2]
                collateral_enabled = r[8]

                if atoken_balance > 0 and collateral_enabled:
                    collateral_positions.append((reserve, atoken_balance))
                total_debt = stable_debt + variable_debt
                if total_debt > 0:
                    debt_positions.append((reserve, total_debt))

            if not collateral_positions or not debt_positions:
                log.debug("No liquidatable positions found for %s despite HF<1", account)
                continue

            collateral_asset, collateral_bal = max(collateral_positions, key=lambda x: x[1])
            debt_asset, debt_bal = max(debt_positions, key=lambda x: x[1])

            collateral_symbol, collateral_decimals = self._token_meta(collateral_asset)
            debt_symbol, debt_decimals = self._token_meta(debt_asset)

            bonus_pct = self._liquidation_bonus(collateral_asset)
            if bonus_pct <= 0:
                log.debug("No liquidation bonus configured for %s — skipping", collateral_symbol)
                continue

            debt_to_cover = int(debt_bal * CLOSE_FACTOR)
            if debt_to_cover <= 0:
                continue

            debt_to_cover_units = debt_to_cover / (10 ** debt_decimals)
            gross_usd = debt_to_cover_units * bonus_pct   # Aave base currency is USD-denominated
            flash_fee_usd = debt_to_cover_units * (self.FLASH_FEE_BPS / BPS_DENOMINATOR)
            est_profit = gross_usd - flash_fee_usd - gas_usd

            if est_profit < min_profit_usd:
                log.debug(
                    "%s liquidation: est_profit $%.2f < min $%.2f — skipping",
                    account[:10], est_profit, min_profit_usd,
                )
                continue

            opp = LiquidationOpportunity(
                borrower=account,
                collateral_asset=collateral_asset,
                collateral_symbol=collateral_symbol,
                collateral_decimals=collateral_decimals,
                debt_asset=debt_asset,
                debt_symbol=debt_symbol,
                debt_decimals=debt_decimals,
                debt_to_cover=debt_to_cover,
                bonus_pct=bonus_pct,
                est_profit_usd=est_profit,
                health_factor=hf,
                chain_id=self.chain_id,
            )
            opportunities.append(opp)
            log.info(
                "LIQUIDATION OPP | %s | HF=%.3f | collateral=%s | debt=%s ($%.0f) | "
                "bonus=%.1f%% | est_profit=$%.2f",
                account[:10] + "…", hf, collateral_symbol, debt_symbol,
                debt_to_cover_units, bonus_pct * 100, est_profit,
            )

        opportunities.sort(key=lambda o: o.est_profit_usd, reverse=True)
        return opportunities

    async def execute(
        self,
        opp: LiquidationOpportunity,
        tx_manager,
        dry_run: bool = True,
        min_profit_wei: int = 0,
    ) -> LiquidationResult:
        """
        Execute a flash-liquidation for the given opportunity via a deployed
        LiquidationExecutor contract (contracts/LiquidationExecutor.sol).

        In dry_run mode, logs the intent without broadcasting.
        """
        if dry_run:
            log.info(
                "[DRY_RUN] Would liquidate %s | collateral=%s | debt=%s | "
                "est_profit=$%.2f",
                opp.borrower[:10] + "…", opp.collateral_symbol, opp.debt_symbol,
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
                "executor_addr not set. Deploy contracts/LiquidationExecutor.sol "
                "and set LIQUIDATION_EXECUTOR_ADDRESS first."
            )

        contract = self.w3.eth.contract(
            address=Web3.to_checksum_address(self.executor_addr),
            abi=_EXECUTOR_ABI,
        )

        try:
            if bool(contract.functions.paused().call()):
                log.warning("[LiquidationExecutor] Contract is paused — skipping")
                return LiquidationResult(
                    tx_hash="", profit_usd=0.0, gas_used=None, status="reverted", dry_run=False,
                )
        except Exception:
            pass  # non-fatal — proceed and let the chain enforce the pause guard

        calldata = contract.encode_abi(
            "flashLiquidate",
            args=[
                Web3.to_checksum_address(opp.collateral_asset),
                Web3.to_checksum_address(opp.debt_asset),
                Web3.to_checksum_address(opp.borrower),
                opp.debt_to_cover,
                DEFAULT_SWAP_FEE_TIER,
                min_profit_wei,
            ],
        )

        tx = tx_manager.build_tx(
            to=self.executor_addr,
            value_wei=0,
            data=Web3.to_bytes(hexstr=calldata),
            gas_limit=600_000,
        )

        try:
            receipt = tx_manager.send_and_confirm(tx)
            status  = "success" if receipt.status == 1 else "reverted"
            log.info(
                "Liquidation %s | tx=%s | gas=%s | status=%s",
                opp.borrower[:10] + "…", receipt.tx_hash[:18] + "…", receipt.gas_used, status,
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
                tx_hash="", profit_usd=0.0, gas_used=None, status="reverted", dry_run=False,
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
        candidate_accounts : addresses to watch (caller-supplied — see module docstring)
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
                        # Enforce a non-zero ON-CHAIN profit floor so a
                        # break-even liquidation (one where MEV extraction has
                        # eroded the estimated edge down to ~0 between scan and
                        # execution) reverts on-chain instead of burning gas
                        # for no gain. Expressed in the debt asset's base units;
                        # the scanner values profit in USD assuming the debt
                        # asset is ~$1 (true for the stablecoin debt that
                        # dominates Aave liquidations), so we use the same basis
                        # here. Require the realised profit to be at least half
                        # the USD threshold.
                        min_profit_wei = int(
                            min_profit_usd * 0.5 * (10 ** opp.debt_decimals)
                        )
                        await self.execute(
                            opp, tx_manager, dry_run=dry_run,
                            min_profit_wei=min_profit_wei,
                        )
                else:
                    log.debug("No liquidation opportunities this cycle")
            except Exception as exc:
                log.error("Scanner error: %s", exc)

            await asyncio.sleep(scan_interval)
