# Copyright (c) 2026 Darcel King. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Proprietary
"""
nexus_arb/flash_loan_executor.py — Python executor for NexusFlashReceiver.sol.

Converts a token-cycle arbitrage route into on-chain calldata and submits
the `initiate()` transaction via the TransactionManager.

The ABI encoded here matches contracts/NexusFlashReceiver.sol exactly
(verified with solc 0.8.20 — see contracts/NexusFlashReceiver.sol header).
Any change to the contract's `initiate()` signature or `SwapStep` struct
layout must be mirrored here or calldata will not decode on-chain.

Architecture
------------
  1. A route describes a token cycle + per-hop Uniswap V3 fee tiers
     (nexus_arb.bellman_ford.ArbRoute or nexus_arb.revenue.flash_arb_engine.ArbOpportunity)
  2. FlashLoanExecutor encodes each hop as a SwapStep tuple
  3. Calls NexusFlashReceiver.initiate(asset, amount, encodedSteps, minProfit)
  4. TransactionManager handles EIP-1559 fees, nonce, and confirmation
  5. Profit remains on-chain in the contract; call withdraw() to sweep it

NexusFlashReceiver.SwapStep struct (10 fields, in this exact order):
  uint8   dex             (0=UniV3, 1=SushiV2, 2=Curve, 3=Balancer, 4=Camelot)
  address router          swap router / vault / pool for this hop
  address tokenIn
  address tokenOut
  uint256 amountOutMin    slippage guard
  uint24  fee             Uniswap V3 fee tier (ignored by other DEXes)
  bytes32 balancerPoolId  Balancer pool id (ignored by non-Balancer)
  int128  curveI          Curve token-in index (ignored by non-Curve)
  int128  curveJ          Curve token-out index (ignored by non-Curve)
  uint256 deadline        Unix timestamp (0 = no deadline check)
"""

from __future__ import annotations

import logging
import os
import time

from web3 import Web3
from eth_abi import encode as abi_encode

log = logging.getLogger(__name__)

# ── NexusFlashReceiver ABI ──────────────────────────────────────────────────────
# Matches the compiled contract exactly: initiate() takes pre-encoded
# SwapStep[] bytes (the contract re-wraps them with minProfit for the Aave
# flash-loan params internally) — see contracts/NexusFlashReceiver.sol.
_NEXUS_ABI = [
    {
        "name": "initiate",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "asset",     "type": "address"},
            {"name": "amount",    "type": "uint256"},
            {"name": "steps",     "type": "bytes"},
            {"name": "minProfit", "type": "uint256"},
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
        "name": "FlashExecuted",
        "type": "event",
        "inputs": [
            {"indexed": True,  "name": "asset",    "type": "address"},
            {"indexed": False, "name": "borrowed",  "type": "uint256"},
            {"indexed": False, "name": "profit",    "type": "uint256"},
            {"indexed": False, "name": "steps",     "type": "uint256"},
        ],
    },
]

# Solidity struct signature for eth_abi encoding — must match SwapStep exactly.
_SWAP_STEP_TUPLE_TYPE = (
    "(uint8,address,address,address,uint256,uint24,bytes32,int128,int128,uint256)"
)

# DEX type constants — MUST match contracts/NexusFlashReceiver.sol exactly.
DEX_UNI_V3     = 0
DEX_SUSHI_V2   = 1
DEX_CURVE      = 2
DEX_BALANCER   = 3
DEX_CAMELOT    = 4

# Uniswap V3 SwapRouter (original, deadline-based ABI) — identical deterministic
# deployment address on Ethereum mainnet, Polygon, Optimism, Arbitrum, and public
# testnets (verified: https://github.com/Uniswap/v3-periphery deploys.md).
UNISWAP_V3_ROUTER = "0xE592427A0AEce92De3Edee1F18E0157C05861564"

# Per-chain router overrides for DEX types beyond Uniswap V3. Only populate
# entries here once the address has been independently verified — an
# unverified guess is worse than an explicit error.
_CHAIN_ROUTERS: dict[int, dict[int, str]] = {
    1: {DEX_UNI_V3: UNISWAP_V3_ROUTER},
    42161: {DEX_UNI_V3: UNISWAP_V3_ROUTER},
    137: {DEX_UNI_V3: UNISWAP_V3_ROUTER},
    11155111: {DEX_UNI_V3: UNISWAP_V3_ROUTER},
}


def _resolve_token_address(symbol: str) -> str:
    """
    Map common token symbols to mainnet addresses.
    Falls back to the symbol itself if it looks like an address.
    """
    _ADDRESSES = {
        "WETH":  "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
        "ETH":   "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
        "USDC":  "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        "USDT":  "0xdAC17F958D2ee523a2206206994597C13D831ec7",
        "DAI":   "0x6B175474E89094C44Da98b954EedeAC495271d0F",
        "WBTC":  "0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599",
        "FRAX":  "0x853d955aCEf822Db058eb8505911ED77F175b99e",
        "LINK":  "0x514910771AF9Ca656af840dff83E8264EcF986CA",
        "UNI":   "0x1f9840a85d5aF5bf1D1762F925BDADdC4201F984",
        "AAVE":  "0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9",
    }
    if symbol in _ADDRESSES:
        return _ADDRESSES[symbol]
    if symbol.startswith("0x") and len(symbol) == 42:
        return Web3.to_checksum_address(symbol)
    raise ValueError(f"Unknown token symbol: {symbol!r}. Provide a 0x address instead.")


class FlashLoanExecutor:
    """
    Submits flash-loan arbitrage transactions to NexusFlashReceiver.sol.

    Usage:
        executor = FlashLoanExecutor(w3, contract_address, tx_manager)
        receipt  = executor.execute_route(
            addresses=opp.addresses,   # resolved token addresses, len = hops+1
            fees=opp.fees,             # Uniswap V3 fee tier per hop
            borrow_amount_wei=opp.borrow_amount,
            min_profit_wei=0,
            dry_run=DRY_RUN,
        )
    """

    # Minimum gas to reserve for the flash-loan overhead (Aave callback + repay)
    BASE_GAS     = 250_000
    GAS_PER_STEP = 150_000   # Additional gas per swap step

    def __init__(
        self,
        w3: Web3,
        contract_address: str,
        tx_manager,                       # engine.mainnet.TransactionManager
        slippage: float = 0.005,          # 0.5% default slippage guard
    ) -> None:
        self.w3               = w3
        self.contract_address = Web3.to_checksum_address(contract_address)
        self.tx_manager        = tx_manager
        self.slippage           = slippage
        self.chain_id            = w3.eth.chain_id
        self.contract         = w3.eth.contract(
            address=self.contract_address,
            abi=_NEXUS_ABI,
        )

    def _router_for(self, dex_type: int) -> str:
        chain_routers = _CHAIN_ROUTERS.get(self.chain_id, {})
        router = chain_routers.get(dex_type)
        if not router:
            raise ValueError(
                f"No verified router address for DEX type {dex_type} on chain "
                f"{self.chain_id}. Only Uniswap V3 (dex_type=0) is currently "
                f"configured — add a verified address to _CHAIN_ROUTERS before "
                f"using other DEX types."
            )
        return router

    def _encode_steps(
        self,
        addresses: list,
        fees: list,
        borrow_wei: int,
        min_hop_out_wei: int,
    ) -> bytes:
        """
        Build the ABI-encoded SwapStep[] bytes for a token cycle.

        Parameters
        ----------
        addresses : resolved token addresses along the cycle, length = hops + 1
                    (e.g. [WETH, USDC, DAI, WETH] for a 3-hop cycle)
        fees      : Uniswap V3 fee tier per hop, length = hops
        borrow_wei: flash-borrowed amount of addresses[0] (informational —
                    the contract uses its own balance, not this value)
        min_hop_out_wei : minimum output of the FIRST hop (slippage guard on
                    the flash-borrowed leg only; downstream hops use 0 since
                    exact intermediate amounts are unknown until execution)
        """
        n_hops = len(addresses) - 1
        if n_hops < 1:
            raise ValueError("Route must have at least 1 hop")
        if len(fees) != n_hops:
            raise ValueError(f"fees length ({len(fees)}) must equal hop count ({n_hops})")

        router = self._router_for(DEX_UNI_V3)
        deadline = int(time.time()) + 300  # 5-minute execution window

        steps = []
        for i in range(n_hops):
            token_in  = Web3.to_checksum_address(addresses[i])
            token_out = Web3.to_checksum_address(addresses[i + 1])
            min_out   = min_hop_out_wei if i == 0 else 0
            steps.append((
                DEX_UNI_V3,
                Web3.to_checksum_address(router),
                token_in,
                token_out,
                min_out,
                int(fees[i]),
                b"\x00" * 32,   # balancerPoolId (unused for UniV3)
                0,              # curveI (unused for UniV3)
                0,              # curveJ (unused for UniV3)
                deadline,
            ))

        return abi_encode([f"{_SWAP_STEP_TUPLE_TYPE}[]"], [steps])

    # ── Public execute ────────────────────────────────────────────────────────

    def execute_route(
        self,
        addresses: list,
        fees: list,
        borrow_amount_wei: int,
        min_profit_wei: int = 0,
        dry_run: bool = True,
    ):
        """
        Execute a flash-loan arbitrage cycle on NexusFlashReceiver.sol.

        Parameters
        ----------
        addresses         : resolved token addresses, length = hops + 1
        fees               : Uniswap V3 fee tier per hop, length = hops
        borrow_amount_wei  : amount of addresses[0] to flash-borrow (wei)
        min_profit_wei     : minimum net profit required, reverts on-chain
                              if unmet (same decimals as addresses[0])
        dry_run            : if True, build and log calldata but do NOT broadcast

        Returns
        -------
        TxReceipt from tx_manager.send_and_confirm(), or None if dry_run=True.
        """
        if self._is_paused():
            log.warning("[FlashLoanExecutor] Contract is paused — skipping")
            return None

        borrow_token = addresses[0]
        min_hop_out  = int(borrow_amount_wei * (1 - self.slippage))
        steps_bytes  = self._encode_steps(addresses, fees, borrow_amount_wei, min_hop_out)
        n_hops       = len(addresses) - 1
        gas_limit    = self.BASE_GAS + self.GAS_PER_STEP * n_hops

        log.info(
            "[FlashLoanExecutor] route=%s borrow=%d wei hops=%d gas=%d minProfit=%d",
            "→".join(a[:10] for a in addresses), borrow_amount_wei, n_hops, gas_limit, min_profit_wei,
        )

        if dry_run:
            log.info("[DRY_RUN] Would call initiate() — not broadcasting")
            return None

        calldata = self.contract.encode_abi(
            "initiate",
            args=[
                Web3.to_checksum_address(borrow_token),
                borrow_amount_wei,
                steps_bytes,
                min_profit_wei,
            ],
        )
        tx = self.tx_manager.build_tx(
            to=self.contract_address,
            value_wei=0,
            data=Web3.to_bytes(hexstr=calldata),
            gas_limit=gas_limit,
        )
        return self.tx_manager.send_and_confirm(tx)

    # ── ArbitrageResult adapter ───────────────────────────────────────────────
    # Legacy entry point for callers using nexus_arb.algorithms.bellman_ford's
    # BellmanFordArb.find_best_arbitrage() (trade.py --flash, flashloan_terminal.py).

    DEFAULT_FEE_TIER = 500  # 0.05% — used when per-hop fee data isn't available

    def execute_from_result(
        self,
        result,
        borrow_amount_eth: float,
        dry_run: bool = True,
        min_profit_wei: int = 0,
    ):
        """
        Execute a flash loan from a BellmanFordArb ArbitrageResult
        (nexus_arb.algorithms.bellman_ford.ArbitrageResult).

        `result.cycle` is a list of token SYMBOLS; `result.cycle_edges` gives
        (from, to, rate) tuples but no per-hop fee-tier data, so each hop uses
        DEFAULT_FEE_TIER. This is a real Uniswap V3 fee tier (0.05%, the most
        liquid tier for major pairs) — not a placeholder value — but it is a
        simplification when the true tier differs: the contract's on-chain
        profit floor (`minProfit`) causes a revert rather than a loss if the
        assumed tier is wrong for a given pool.

        Args:
            result:            ArbitrageResult from BellmanFordArb.find_best_arbitrage()
            borrow_amount_eth: Amount of the cycle's first token to borrow (in ether units)
            dry_run:           If True, build and log but do NOT broadcast
            min_profit_wei:    On-chain minimum profit floor (same decimals as
                                the borrowed token) — reverts on-chain if unmet

        Returns:
            TxReceipt (or None if dry_run=True or no cycle detected)
        """
        if not getattr(result, "has_cycle", False) or len(result.cycle) < 3:
            log.info("[FlashLoanExecutor] No profitable cycle in ArbitrageResult — skipping")
            return None

        addresses = [_resolve_token_address(sym) for sym in result.cycle]
        n_hops    = len(addresses) - 1
        fees      = [self.DEFAULT_FEE_TIER] * n_hops
        borrow_wei = self.w3.to_wei(borrow_amount_eth, "ether")

        return self.execute_route(
            addresses=addresses,
            fees=fees,
            borrow_amount_wei=borrow_wei,
            min_profit_wei=min_profit_wei,
            dry_run=dry_run,
        )

    # ── Status helpers ────────────────────────────────────────────────────────

    def _is_paused(self) -> bool:
        try:
            return bool(self.contract.functions.paused().call())
        except Exception:
            return False

    def total_profit_wei(self, from_block: int = 0, to_block: str = "latest") -> int:
        """
        Sum profit from on-chain FlashExecuted events. The contract does not
        track a cumulative total in storage, so this queries event logs
        directly — the only source of truth for realised profit.
        """
        try:
            event = self.contract.events.FlashExecuted()
            logs = event.get_logs(from_block=from_block, to_block=to_block)
            return sum(int(l["args"]["profit"]) for l in logs)
        except Exception as exc:
            log.error("total_profit_wei query failed: %s", exc)
            return 0

    @classmethod
    def from_env(cls, w3: Web3, tx_manager, slippage: float = 0.005):
        """Construct from environment variables (FLASH_RECEIVER_ADDRESS)."""
        addr = os.getenv("FLASH_RECEIVER_ADDRESS")
        if not addr:
            raise ValueError(
                "FLASH_RECEIVER_ADDRESS not set. "
                "Deploy NexusFlashReceiver.sol and set this variable."
            )
        return cls(w3, addr, tx_manager, slippage)
