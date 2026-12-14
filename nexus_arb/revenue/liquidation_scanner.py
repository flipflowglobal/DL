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
  4. Liquidation bonuses, liquidation-protocol fees and asset prices
     (AaveOracle) are read on-chain; gas is priced at the live gas price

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
from dataclasses import dataclass
from typing import List, Optional

from web3 import Web3

log = logging.getLogger("nexus_arb.revenue.liquidation")

GWEI = 10 ** 9
WAD  = 10 ** 18
HEALTH_FACTOR_PRECISION = WAD           # Aave returns HF * 1e18
BPS_DENOMINATOR = 10_000                # Aave liquidationBonus is in bps (10500 = 5% bonus)
CLOSE_FACTOR = 0.5                      # Aave V3 default close factor (HF ≥ 0.95)
MAX_CLOSE_FACTOR = 1.0                  # Aave V3: 100% when HF < CLOSE_FACTOR_HF_THRESHOLD
CLOSE_FACTOR_HF_THRESHOLD = 0.95
LIQUIDATION_GAS_ESTIMATE = 450_000      # typical flashLiquidate gas (estimate; limit is 600k)
LIQUIDATION_GAS_LIMIT = 600_000

# Wrapped native gas token per chain — its Aave-oracle price values gas in USD.
# Sepolia has no meaningful oracle price for ETH; pass native_price_usd.
WRAPPED_NATIVE: dict[int, str] = {
    1:     "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",   # WETH
    42161: "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",   # WETH (Arbitrum)
    137:   "0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270",   # WMATIC/WPOL (Polygon)
}

# keccak256("LiquidationExecuted(address,address,address,uint256,uint256,uint256)")
LIQUIDATION_EXECUTED_TOPIC = "0x77dabbf924a6f11f55b1042aa168a422b93d6d1b6db5d812f2c479c16a512da7"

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
    {
        "name": "ADDRESSES_PROVIDER",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "address"}],
    },
]

_ADDRESSES_PROVIDER_ABI = [{
    "name": "getPriceOracle", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"name": "", "type": "address"}],
}]

# AaveOracle: prices in the market's base currency (USD, 8 decimals on V3 markets)
_ORACLE_ABI = [
    {"name": "getAssetPrice", "type": "function", "stateMutability": "view",
     "inputs": [{"name": "asset", "type": "address"}],
     "outputs": [{"name": "", "type": "uint256"}]},
    {"name": "BASE_CURRENCY_UNIT", "type": "function", "stateMutability": "view",
     "inputs": [], "outputs": [{"name": "", "type": "uint256"}]},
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
    {
        "name": "getLiquidationProtocolFee",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "asset", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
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
    debt_price_usd:    float = 0.0   # Aave-oracle price of the debt asset (USD per whole token)


@dataclass
class LiquidationResult:
    tx_hash:       str
    profit_usd:    float
    gas_used:      Optional[int]
    status:        str           # "success" | "reverted" | "skipped" | "dry_run"
    dry_run:       bool


class LiquidationScanner:
    """
    Monitors Aave V3 for undercollateralized positions and executes
    flash-liquidations for profit with zero upfront capital.

    Valuation uses only live on-chain data: per-reserve balances from the
    Protocol Data Provider, asset prices from the market's AaveOracle (the
    same prices Aave liquidates against), the reserve's liquidation bonus
    and liquidation-protocol fee, and the node's current gas price.

    Parameters
    ----------
    w3:               Web3 instance connected to the target chain
    executor_addr:    address of a deployed LiquidationExecutor contract
                      (see contracts/LiquidationExecutor.sol)
    eth_price_usd:    optional live USD price of the chain's native gas token.
                      When omitted it is read from the AaveOracle for the
                      wrapped native token (WRAPPED_NATIVE).  There is no
                      default price.
    """

    # Flash loan fee (Aave V3 standard, protocol-wide constant)
    FLASH_FEE_BPS = 5  # 0.05%
    # Uniswap V3 fee of the collateral→debt swap leg (DEFAULT_SWAP_FEE_TIER, 1e-6 units)
    SWAP_FEE_FRACTION = DEFAULT_SWAP_FEE_TIER / 1_000_000

    def __init__(
        self,
        w3: Web3,
        executor_addr: Optional[str] = None,
        eth_price_usd: Optional[float] = None,
    ) -> None:
        self.w3             = w3
        self.executor_addr  = executor_addr
        self.eth_price_usd  = eth_price_usd
        self.chain_id       = int(w3.eth.chain_id)
        self._pool          = self._build_pool_contract()
        self._data_provider = self._build_data_provider_contract()
        self._oracle        = None
        self._base_unit: Optional[int] = None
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

    def _get_oracle(self):
        """AaveOracle resolved on-chain: Pool.ADDRESSES_PROVIDER().getPriceOracle()."""
        if self._oracle is None:
            provider_addr = self._pool.functions.ADDRESSES_PROVIDER().call()
            provider = self.w3.eth.contract(address=Web3.to_checksum_address(provider_addr),
                                            abi=_ADDRESSES_PROVIDER_ABI)
            oracle_addr = provider.functions.getPriceOracle().call()
            self._oracle = self.w3.eth.contract(address=Web3.to_checksum_address(oracle_addr),
                                                abi=_ORACLE_ABI)
            self._base_unit = int(self._oracle.functions.BASE_CURRENCY_UNIT().call())
            if self._base_unit <= 0:
                raise RuntimeError("AaveOracle BASE_CURRENCY_UNIT is zero")
        return self._oracle

    def _asset_price_usd(self, asset: str) -> float:
        """USD (Aave base currency) price per whole token, from the AaveOracle."""
        oracle = self._get_oracle()
        raw = int(oracle.functions.getAssetPrice(Web3.to_checksum_address(asset)).call())
        if raw <= 0:
            raise RuntimeError(f"AaveOracle returned no price for {asset}")
        return raw / self._base_unit

    def _native_price_usd(self) -> float:
        if self.eth_price_usd is not None and self.eth_price_usd > 0:
            return float(self.eth_price_usd)
        wrapped = WRAPPED_NATIVE.get(self.chain_id)
        if wrapped is None:
            raise RuntimeError(
                f"No native-token price source for chain {self.chain_id}; pass eth_price_usd")
        return self._asset_price_usd(wrapped)

    def _get_reserves_list(self) -> List[str]:
        """Fetch and cache the full list of Aave-listed reserve addresses for this chain."""
        if self._reserves_cache is None:
            self._reserves_cache = list(self._pool.functions.getReservesList().call())
        return self._reserves_cache

    def _token_meta(self, asset: str) -> tuple:
        """
        Return (symbol, decimals) for an ERC-20, cached per instance.
        Raises if the token cannot be read — decimals are never guessed.
        """
        if asset not in self._token_meta_cache:
            token = self.w3.eth.contract(address=Web3.to_checksum_address(asset), abi=_ERC20_ABI)
            decimals = int(token.functions.decimals().call())
            try:
                symbol = str(token.functions.symbol().call())
            except Exception:          # some tokens return bytes32; the symbol is cosmetic
                symbol = asset[:10]
            self._token_meta_cache[asset] = (symbol, decimals)
        return self._token_meta_cache[asset]

    def _account_data(self, account: str) -> Optional[tuple]:
        try:
            return tuple(self._pool.functions.getUserAccountData(
                Web3.to_checksum_address(account)
            ).call())
        except Exception as exc:
            log.debug("getUserAccountData failed for %s: %s", account, exc)
            return None

    def _health_factor(self, account: str) -> Optional[float]:
        """Live health factor, or None if it cannot be read (account is skipped)."""
        data = self._account_data(account)
        if data is None:
            return None
        return data[5] / HEALTH_FACTOR_PRECISION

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

    def _liquidation_protocol_fee(self, collateral_asset: str) -> float:
        """Share of the liquidation bonus Aave keeps (fraction, e.g. 0.10).  Raises if unreadable."""
        bps = int(self._data_provider.functions.getLiquidationProtocolFee(
            Web3.to_checksum_address(collateral_asset)).call())
        return bps / BPS_DENOMINATOR

    def _estimate_gas_usd(self, gas_units: int = LIQUIDATION_GAS_ESTIMATE) -> float:
        """Gas cost in USD at the node's current gas price and the live native-token price."""
        gas_price_wei = int(self.w3.eth.gas_price)
        return gas_price_wei * gas_units / WAD * self._native_price_usd()

    @staticmethod
    def close_factor(health_factor: float) -> float:
        """Aave V3: 50 % of the debt per call, 100 % once HF < 0.95."""
        return MAX_CLOSE_FACTOR if health_factor < CLOSE_FACTOR_HF_THRESHOLD else CLOSE_FACTOR

    @classmethod
    def profit_model(
        cls,
        debt_to_cover_units: float,
        debt_price_usd: float,
        bonus_pct: float,
        protocol_fee_pct: float,
        gas_usd: float,
    ) -> float:
        """
        Estimated net USD profit of a flash-liquidation:
          collateral seized (USD)  = D·(1 + b)
          protocol fee             = D·b·f_p          (Aave's share of the bonus)
          swap fee                 = D·(1 + b)·(1 − f_p·b/(1+b))·fee_swap
          flash premium            = D·0.05 %
          net = D·b·(1 − f_p) − swap fee − flash premium − gas
        with D = debt covered in USD.
        """
        D = debt_to_cover_units * debt_price_usd
        seized_to_liquidator = D * (1.0 + bonus_pct) - D * bonus_pct * protocol_fee_pct
        swap_fee = seized_to_liquidator * cls.SWAP_FEE_FRACTION
        flash_fee = D * cls.FLASH_FEE_BPS / BPS_DENOMINATOR
        return D * bonus_pct * (1.0 - protocol_fee_pct) - swap_fee - flash_fee - gas_usd

    async def scan(
        self,
        candidate_accounts: List[str],
        min_profit_usd: float = 5.0,
    ) -> List[LiquidationOpportunity]:
        """
        Scan Aave V3 borrower accounts for liquidation opportunities.

        For each account with health factor < 1.0, reads REAL per-reserve
        collateral (aToken balance) and debt (stable + variable) across
        every Aave-listed reserve on this chain, values them with the
        AaveOracle, picks the largest collateral and largest debt position
        BY USD VALUE (raw balances of tokens with different decimals are not
        comparable), applies the Aave close factor, caps the debt covered so
        the seized collateral (incl. bonus) fits in the collateral position,
        and estimates net profit after protocol fee, swap fee, flash premium
        and live gas.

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
        try:
            gas_usd = self._estimate_gas_usd()
        except Exception as exc:
            log.warning("LiquidationScanner: cannot price gas (%s) — scan skipped", exc)
            return []

        for account in candidate_accounts:
            account_data = self._account_data(account)
            if account_data is None:
                continue
            hf = account_data[5] / HEALTH_FACTOR_PRECISION
            if hf >= 1.0:
                continue
            if account_data[1] == 0:          # totalDebtBase
                continue

            try:
                opp = self._evaluate_account(account, hf, reserves, gas_usd)
            except Exception as exc:
                log.debug("Skipping %s: %s", account, exc)
                continue
            if opp is None:
                continue
            if opp.est_profit_usd < min_profit_usd:
                log.debug(
                    "%s liquidation: est_profit $%.2f < min $%.2f — skipping",
                    account[:10], opp.est_profit_usd, min_profit_usd,
                )
                continue
            opportunities.append(opp)
            log.info(
                "LIQUIDATION OPP | %s | HF=%.3f | collateral=%s | debt=%s | "
                "bonus=%.1f%% | est_profit=$%.2f",
                account[:10] + "…", hf, opp.collateral_symbol, opp.debt_symbol,
                opp.bonus_pct * 100, opp.est_profit_usd,
            )

        opportunities.sort(key=lambda o: o.est_profit_usd, reverse=True)
        return opportunities

    def _evaluate_account(self, account: str, hf: float, reserves: List[str],
                          gas_usd: float) -> Optional[LiquidationOpportunity]:
        collateral_positions = []   # (asset, raw balance, usd value, price, decimals)
        debt_positions = []

        for reserve in reserves:
            try:
                r = self._data_provider.functions.getUserReserveData(
                    Web3.to_checksum_address(reserve),
                    Web3.to_checksum_address(account),
                ).call()
            except Exception as exc:
                log.debug("getUserReserveData(%s,%s) failed: %s", reserve, account, exc)
                continue
            atoken_balance, stable_debt, variable_debt = int(r[0]), int(r[1]), int(r[2])
            collateral_enabled = bool(r[8])
            total_debt = stable_debt + variable_debt
            if not ((atoken_balance > 0 and collateral_enabled) or total_debt > 0):
                continue
            _sym, dec = self._token_meta(reserve)
            price = self._asset_price_usd(reserve)
            if atoken_balance > 0 and collateral_enabled:
                collateral_positions.append(
                    (reserve, atoken_balance, atoken_balance / 10 ** dec * price, price, dec))
            if total_debt > 0:
                debt_positions.append(
                    (reserve, total_debt, total_debt / 10 ** dec * price, price, dec))

        if not collateral_positions or not debt_positions:
            log.debug("No liquidatable positions found for %s despite HF<1", account)
            return None

        c_asset, _c_bal, c_usd, _c_price, c_dec = max(collateral_positions, key=lambda x: x[2])
        d_asset, d_bal, _d_usd, d_price, d_dec = max(debt_positions, key=lambda x: x[2])
        c_sym, _ = self._token_meta(c_asset)
        d_sym, _ = self._token_meta(d_asset)

        bonus_pct = self._liquidation_bonus(c_asset)
        if bonus_pct <= 0:
            log.debug("No liquidation bonus configured for %s — skipping", c_sym)
            return None
        protocol_fee = self._liquidation_protocol_fee(c_asset)

        debt_to_cover = int(d_bal * self.close_factor(hf))
        # Seized collateral D·(1+b) cannot exceed the collateral position.
        max_cover_usd = c_usd / (1.0 + bonus_pct)
        max_cover_raw = int(max_cover_usd / d_price * 10 ** d_dec)
        debt_to_cover = min(debt_to_cover, max_cover_raw)
        if debt_to_cover <= 0:
            return None

        debt_units = debt_to_cover / 10 ** d_dec
        est_profit = self.profit_model(debt_units, d_price, bonus_pct, protocol_fee, gas_usd)

        return LiquidationOpportunity(
            borrower=account,
            collateral_asset=c_asset,
            collateral_symbol=c_sym,
            collateral_decimals=c_dec,
            debt_asset=d_asset,
            debt_symbol=d_sym,
            debt_decimals=d_dec,
            debt_to_cover=debt_to_cover,
            bonus_pct=bonus_pct,
            est_profit_usd=est_profit,
            health_factor=hf,
            chain_id=self.chain_id,
            debt_price_usd=d_price,
        )

    @staticmethod
    def realised_profit_from_receipt(receipt, executor_addr: str) -> Optional[int]:
        """
        Profit (debt-asset base units) from the LiquidationExecuted event the
        executor emitted in ``receipt``; None if absent (e.g. reverted).
        """
        if receipt is None or int(getattr(receipt, "status", 0)) != 1:
            return None
        want = Web3.to_checksum_address(executor_addr)
        for entry in getattr(receipt, "logs", None) or []:
            try:
                addr, topics, data = entry["address"], entry["topics"], entry["data"]
            except (KeyError, TypeError):
                continue
            if Web3.to_checksum_address(addr) != want or not topics:
                continue
            t0 = topics[0]
            t0_hex = (t0.hex() if isinstance(t0, (bytes, bytearray)) else str(t0)).lower()
            if t0_hex.removeprefix("0x") != LIQUIDATION_EXECUTED_TOPIC[2:]:
                continue
            raw = bytes(data) if isinstance(data, (bytes, bytearray)) else bytes.fromhex(str(data).removeprefix("0x"))
            if len(raw) < 96:
                continue
            # data = abi.encode(debtCovered, collateralSeized, profit)
            return int.from_bytes(raw[64:96], "big")
        return None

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

        In dry_run mode, logs the intent without broadcasting; the result
        carries no tx hash and zero realised profit (the estimate stays on
        ``opp.est_profit_usd``).
        """
        if dry_run:
            log.info(
                "[DRY_RUN] Would liquidate %s | collateral=%s | debt=%s | "
                "est_profit=$%.2f",
                opp.borrower[:10] + "…", opp.collateral_symbol, opp.debt_symbol,
                opp.est_profit_usd,
            )
            return LiquidationResult(
                tx_hash="",
                profit_usd=0.0,
                gas_used=None,
                status="dry_run",
                dry_run=True,
            )

        if not self.executor_addr:
            raise RuntimeError(
                "executor_addr not set. Deploy contracts/LiquidationExecutor.sol "
                "and set LIQUIDATION_EXECUTOR_ADDRESS first."
            )
        if int(min_profit_wei) < 0:
            raise ValueError("min_profit_wei must be non-negative")

        contract = self.w3.eth.contract(
            address=Web3.to_checksum_address(self.executor_addr),
            abi=_EXECUTOR_ABI,
        )

        try:
            paused = bool(contract.functions.paused().call())
        except Exception as exc:
            # Fail closed: an unreadable executor is not broadcast to blind.
            log.error("[LiquidationExecutor] paused() read failed (%s) — not executing", exc)
            paused = True
        if paused:
            log.warning("[LiquidationExecutor] Contract is paused (or unreadable) — skipping")
            return LiquidationResult(
                tx_hash="", profit_usd=0.0, gas_used=None, status="skipped", dry_run=False,
            )

        calldata = contract.encode_abi(
            "flashLiquidate",
            args=[
                Web3.to_checksum_address(opp.collateral_asset),
                Web3.to_checksum_address(opp.debt_asset),
                Web3.to_checksum_address(opp.borrower),
                opp.debt_to_cover,
                DEFAULT_SWAP_FEE_TIER,
                int(min_profit_wei),
            ],
        )

        tx = tx_manager.build_tx(
            to=self.executor_addr,
            value_wei=0,
            data=Web3.to_bytes(hexstr=calldata),
            gas_limit=LIQUIDATION_GAS_LIMIT,
        )

        try:
            receipt = tx_manager.send_and_confirm(tx)
        except Exception as exc:
            log.error("Liquidation failed for %s: %s", opp.borrower, exc)
            return LiquidationResult(
                tx_hash="", profit_usd=0.0, gas_used=None, status="reverted", dry_run=False,
            )
        status = "success" if int(getattr(receipt, "status", 0)) == 1 else "reverted"
        profit_usd = 0.0
        if status == "success":
            realised = self.realised_profit_from_receipt(receipt, self.executor_addr)
            if realised is None:
                log.error("Liquidation tx %s succeeded but emitted no LiquidationExecuted event",
                          getattr(receipt, "tx_hash", "?"))
            else:
                profit_usd = realised / 10 ** opp.debt_decimals * opp.debt_price_usd
        log.info(
            "Liquidation %s | tx=%s | gas=%s | status=%s | realised=$%.2f",
            opp.borrower[:10] + "…", str(getattr(receipt, "tx_hash", ""))[:18] + "…",
            getattr(receipt, "gas_used", None), status, profit_usd,
        )
        return LiquidationResult(
            tx_hash=getattr(receipt, "tx_hash", ""),
            profit_usd=profit_usd,
            gas_used=getattr(receipt, "gas_used", None),
            status=status,
            dry_run=False,
        )

    @staticmethod
    def min_profit_floor_wei(opp: LiquidationOpportunity, min_profit_usd: float) -> int:
        """
        On-chain profit floor in debt-asset base units: half of
        ``min_profit_usd`` converted at the debt asset's live oracle price.
        """
        if opp.debt_price_usd <= 0:
            raise ValueError("opportunity has no debt-asset price")
        return max(int(0.5 * min_profit_usd / opp.debt_price_usd * 10 ** opp.debt_decimals), 0)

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
                        # Non-zero ON-CHAIN profit floor (half the USD threshold,
                        # converted at the debt asset's oracle price) so a
                        # liquidation whose edge was eroded between scan and
                        # execution reverts instead of burning gas for no gain.
                        await self.execute(
                            opp, tx_manager, dry_run=dry_run,
                            min_profit_wei=self.min_profit_floor_wei(opp, min_profit_usd),
                        )
                else:
                    log.debug("No liquidation opportunities this cycle")
            except Exception as exc:
                log.error("Scanner error: %s", exc)

            await asyncio.sleep(scan_interval)
