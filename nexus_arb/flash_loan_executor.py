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
from typing import List, NamedTuple, Optional, Sequence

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

# Legacy export names (nexus_arb/__init__.py historically re-exported these).
DEX_UNISWAP_V3 = DEX_UNI_V3
DEX_CAMELOT_V3 = DEX_CAMELOT   # NB: the contract's Camelot leg is the V2-fork router

# keccak256("FlashExecuted(address,uint256,uint256,uint256)")
FLASH_EXECUTED_TOPIC = "0x60be0b945937308fd775cbb6c13e20387acf177d84df648329dab57ae8f450d1"


class SwapStep(NamedTuple):
    """Python mirror of NexusFlashReceiver.SwapStep (field order is ABI order)."""
    dex: int
    router: str
    token_in: str
    token_out: str
    amount_out_min: int
    fee: int
    balancer_pool_id: bytes = b"\x00" * 32
    curve_i: int = 0
    curve_j: int = 0
    deadline: int = 0

    def as_abi_tuple(self) -> tuple:
        return (
            int(self.dex),
            Web3.to_checksum_address(self.router),
            Web3.to_checksum_address(self.token_in),
            Web3.to_checksum_address(self.token_out),
            int(self.amount_out_min),
            int(self.fee),
            bytes(self.balancer_pool_id),
            int(self.curve_i),
            int(self.curve_j),
            int(self.deadline),
        )


def encode_swap_steps(steps: Sequence[SwapStep]) -> bytes:
    """ABI-encode SwapStep[] exactly as NexusFlashReceiver abi.decode()s it."""
    return abi_encode([f"{_SWAP_STEP_TUPLE_TYPE}[]"], [[s.as_abi_tuple() for s in steps]])

# Uniswap V3 SwapRouter (original, deadline-based ABI) — identical deterministic
# deployment address on Ethereum mainnet, Polygon, Optimism and Arbitrum
# (https://github.com/Uniswap/v3-periphery deploys.md).  Sepolia only has
# SwapRouter02 (different, deadline-less ABI), so it is intentionally absent.
UNISWAP_V3_ROUTER = "0xE592427A0AEce92De3Edee1F18E0157C05861564"

# Per-chain router overrides for DEX types beyond Uniswap V3. Only populate
# entries here once the address has been independently verified — an
# unverified guess is worse than an explicit error.
_CHAIN_ROUTERS: dict[int, dict[int, str]] = {
    1: {DEX_UNI_V3: UNISWAP_V3_ROUTER},
    42161: {DEX_UNI_V3: UNISWAP_V3_ROUTER},
    137: {DEX_UNI_V3: UNISWAP_V3_ROUTER},
}

# Per-chain token registries.  Symbols resolve ONLY on the chain they were
# verified for — resolving a mainnet address on Arbitrum would route funds to
# a non-existent / unrelated contract.
_CHAIN_TOKENS: dict[int, dict[str, str]] = {
    1: {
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
    },
    42161: {
        "WETH":  "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",
        "ETH":   "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",
        "USDC":  "0xFF970A61A04b1cA14834A43f5dE4533eBDDB5CC8",
        "USDT":  "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
        "DAI":   "0xDA10009cBd5D07dd0CeCc66161FC93D7c9000da1",
        "WBTC":  "0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f",
        "ARB":   "0x912CE59144191C1204E64559FE8253a0e49E6548",
        "LINK":  "0xf97f4df75117a78c1A5a0DBb814Af92458539FB4",
        "UNI":   "0xFa7F8980b0f1E64A2062791cc3b0871572f1F7f0",
        "FRAX":  "0x17FC002b466eEc40DaE837Fc4bE5c67993ddBd6F",
    },
}

_ERC20_DECIMALS_ABI = [{
    "name": "decimals", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"name": "", "type": "uint8"}],
}]


def _resolve_token_address(symbol: str, chain_id: int = 1) -> str:
    """
    Map a token symbol to its address on ``chain_id`` (or pass a 0x address
    through, checksummed).  Raises ValueError for unknown symbols/chains.
    """
    if symbol.startswith("0x") and len(symbol) == 42:
        return Web3.to_checksum_address(symbol)
    registry = _CHAIN_TOKENS.get(int(chain_id))
    if registry is None:
        raise ValueError(
            f"No verified token registry for chain {chain_id}; pass 0x addresses instead of symbols."
        )
    if symbol in registry:
        return registry[symbol]
    raise ValueError(
        f"Unknown token symbol {symbol!r} on chain {chain_id}. Provide a 0x address instead."
    )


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

    def build_steps(
        self,
        addresses: list,
        fees: list,
        expected_hop_outs: Optional[List[int]] = None,
    ) -> List[SwapStep]:
        """
        Build the SwapStep list for a token cycle.

        Parameters
        ----------
        addresses : resolved token addresses along the cycle, length = hops + 1
                    (e.g. [WETH, USDC, DAI, WETH] for a 3-hop cycle)
        fees      : Uniswap V3 fee tier per hop, length = hops
        expected_hop_outs : optional off-chain expected output of each hop, in
                    that hop's OUTPUT-token base units.  When supplied, each
                    hop gets amountOutMin = expected × (1 − slippage).  When
                    omitted, per-hop minimums are 0 and protection comes from
                    the contract's end-of-cycle checks (repay + minProfit) —
                    never from a guessed number in the wrong token's units.
        """
        n_hops = len(addresses) - 1
        if n_hops < 1:
            raise ValueError("Route must have at least 1 hop")
        if len(fees) != n_hops:
            raise ValueError(f"fees length ({len(fees)}) must equal hop count ({n_hops})")
        if Web3.to_checksum_address(addresses[0]) != Web3.to_checksum_address(addresses[-1]):
            raise ValueError("Flash-loan route must end in the borrowed asset (addresses[0] == addresses[-1])")
        if expected_hop_outs is not None and len(expected_hop_outs) != n_hops:
            raise ValueError("expected_hop_outs length must equal hop count")

        router = self._router_for(DEX_UNI_V3)
        deadline = int(time.time()) + 300  # 5-minute execution window

        steps: List[SwapStep] = []
        for i in range(n_hops):
            min_out = 0
            if expected_hop_outs is not None:
                min_out = max(int(int(expected_hop_outs[i]) * (1.0 - self.slippage)), 0)
            steps.append(SwapStep(
                dex=DEX_UNI_V3,
                router=router,
                token_in=addresses[i],
                token_out=addresses[i + 1],
                amount_out_min=min_out,
                fee=int(fees[i]),
                deadline=deadline,
            ))
        return steps

    def _encode_steps(
        self,
        addresses: list,
        fees: list,
        expected_hop_outs: Optional[List[int]] = None,
    ) -> bytes:
        """ABI-encoded SwapStep[] bytes for ``initiate()``."""
        return encode_swap_steps(self.build_steps(addresses, fees, expected_hop_outs))

    # ── Public execute ────────────────────────────────────────────────────────

    def execute_route(
        self,
        addresses: list,
        fees: list,
        borrow_amount_wei: int,
        min_profit_wei: int = 0,
        dry_run: bool = True,
        expected_hop_outs: Optional[List[int]] = None,
    ):
        """
        Execute a flash-loan arbitrage cycle on NexusFlashReceiver.sol.

        Parameters
        ----------
        addresses         : resolved token addresses, length = hops + 1
        fees               : Uniswap V3 fee tier per hop, length = hops
        borrow_amount_wei  : amount of addresses[0] to flash-borrow (base units)
        min_profit_wei     : minimum net profit required, reverts on-chain
                              if unmet (same decimals as addresses[0])
        dry_run            : if True, build and log calldata but do NOT broadcast
        expected_hop_outs  : optional per-hop expected outputs (see build_steps)

        Returns
        -------
        TxReceipt from tx_manager.send_and_confirm(), or None if dry_run=True
        or the contract is paused / its state cannot be read.
        """
        if int(borrow_amount_wei) <= 0:
            raise ValueError("borrow_amount_wei must be positive")
        if int(min_profit_wei) < 0:
            raise ValueError("min_profit_wei must be non-negative")
        if self._is_paused():
            log.warning("[FlashLoanExecutor] Contract is paused (or pause state unreadable) — skipping")
            return None

        borrow_token = addresses[0]
        steps_bytes  = self._encode_steps(addresses, fees, expected_hop_outs)
        n_hops       = len(addresses) - 1
        gas_limit    = self.BASE_GAS + self.GAS_PER_STEP * n_hops

        log.info(
            "[FlashLoanExecutor] route=%s borrow=%d wei hops=%d gas=%d minProfit=%d",
            "→".join(a[:10] for a in addresses), borrow_amount_wei, n_hops, gas_limit, min_profit_wei,
        )

        if dry_run:
            log.info("[DRY_RUN] Would call initiate() — not broadcasting")
            return None
        if self.tx_manager is None:
            raise RuntimeError("FlashLoanExecutor has no tx_manager — cannot broadcast a live transaction")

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
        borrow_symbol: str = "WETH",
    ):
        """
        Execute a flash loan from a BellmanFordArb ArbitrageResult
        (nexus_arb.algorithms.bellman_ford.ArbitrageResult).

        `result.cycle` is a list of token SYMBOLS resolved against THIS
        executor's chain.  The cycle is rotated so that it starts and ends at
        ``borrow_symbol`` (default WETH — callers size the loan and the
        ``min_profit_wei`` floor in WETH); a cycle that does not pass through
        the borrow asset is rejected.  `result.cycle_edges` carries no fee
        tier data, so each hop uses DEFAULT_FEE_TIER (0.05 %, a real tier);
        the on-chain repay/minProfit checks revert the whole transaction if
        that tier's pool cannot deliver.

        Args:
            result:            ArbitrageResult from BellmanFordArb.find_best_arbitrage()
            borrow_amount_eth: Amount of ``borrow_symbol`` to borrow, in whole
                               token units (converted with the token's on-chain decimals)
            dry_run:           If True, build and log but do NOT broadcast
            min_profit_wei:    On-chain minimum profit floor in the borrowed
                               token's base units — reverts on-chain if unmet
            borrow_symbol:     flash-borrowed asset; must appear in the cycle

        Returns:
            TxReceipt (or None if dry_run=True or no usable cycle)
        """
        cycle = list(getattr(result, "cycle", []) or [])
        if not getattr(result, "has_cycle", False) or len(cycle) < 3:
            log.info("[FlashLoanExecutor] No profitable cycle in ArbitrageResult — skipping")
            return None
        if cycle[0] != cycle[-1]:
            raise ValueError(f"ArbitrageResult.cycle is not closed: {cycle}")
        body = cycle[:-1]
        if borrow_symbol not in body:
            log.info("[FlashLoanExecutor] Cycle %s does not include borrow asset %s — skipping",
                     cycle, borrow_symbol)
            return None
        k = body.index(borrow_symbol)
        body = body[k:] + body[:k]
        cycle = body + [borrow_symbol]

        addresses = [_resolve_token_address(sym, self.chain_id) for sym in cycle]
        n_hops    = len(addresses) - 1
        fees      = [self.DEFAULT_FEE_TIER] * n_hops
        decimals  = self._token_decimals(addresses[0])
        borrow_wei = int(round(float(borrow_amount_eth) * 10 ** decimals))

        return self.execute_route(
            addresses=addresses,
            fees=fees,
            borrow_amount_wei=borrow_wei,
            min_profit_wei=min_profit_wei,
            dry_run=dry_run,
        )

    # ── Status helpers ────────────────────────────────────────────────────────

    def _is_paused(self) -> bool:
        """
        Read the contract's pause flag.  Fails CLOSED: if the flag cannot be
        read (RPC error, wrong address, no code) the executor treats the
        contract as unusable rather than broadcasting blind.
        """
        try:
            return bool(self.contract.functions.paused().call())
        except Exception as exc:
            log.error("[FlashLoanExecutor] paused() read failed (%s) — treating as paused", exc)
            return True

    def _token_decimals(self, address: str) -> int:
        cache = self.__dict__.setdefault("_decimals_cache", {})
        addr = Web3.to_checksum_address(address)
        if addr not in cache:
            token = self.w3.eth.contract(address=addr, abi=_ERC20_DECIMALS_ABI)
            cache[addr] = int(token.functions.decimals().call())
        return cache[addr]

    def realised_profit_from_receipt(self, receipt) -> Optional[int]:
        """
        Realised profit (borrowed-asset base units) decoded from the
        FlashExecuted event this contract emitted in ``receipt``.
        Returns None when the receipt carries no such event (e.g. reverted).
        """
        if receipt is None or int(getattr(receipt, "status", 0)) != 1:
            return None
        for entry in getattr(receipt, "logs", None) or []:
            try:
                addr = entry["address"]
                topics = entry["topics"]
                data = entry["data"]
            except (KeyError, TypeError):
                continue
            if Web3.to_checksum_address(addr) != self.contract_address or not topics:
                continue
            t0 = topics[0]
            t0_hex = (t0.hex() if isinstance(t0, (bytes, bytearray)) else str(t0)).lower()
            if t0_hex.removeprefix("0x") != FLASH_EXECUTED_TOPIC[2:]:
                continue
            raw = bytes(data) if isinstance(data, (bytes, bytearray)) else bytes.fromhex(str(data).removeprefix("0x"))
            if len(raw) < 96:
                continue
            # data = abi.encode(borrowed, profit, steps)
            return int.from_bytes(raw[32:64], "big")
        return None

    def total_profit_wei(self, from_block: int = 0, to_block: str = "latest") -> int:
        """
        Sum profit from on-chain FlashExecuted events. The contract does not
        track a cumulative total in storage, so this queries event logs
        directly — the only source of truth for realised profit.

        Raises on RPC failure (a failed query is NOT zero profit).
        """
        event = self.contract.events.FlashExecuted()
        logs = event.get_logs(from_block=from_block, to_block=to_block)
        return sum(int(l["args"]["profit"]) for l in logs)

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
