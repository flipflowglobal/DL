"""
engine/execution/swap_executor.py
===================================

Uniswap V3 Swap Executor — Ethereum Mainnet (EIP-1559).

Executes exact-input swaps via the Uniswap V3 SwapRouter02.
Supports:
  • ETH  → ERC-20  (wraps ETH as msg.value)
  • ERC-20 → ETH   (requires prior token approval)

EIP-1559 upgrade (replaces legacy gasPrice):
  - Uses maxFeePerGas / maxPriorityFeePerGas from AlchemyClient fee oracle
  - Gas limit auto-estimated via eth_estimateGas (+20 % buffer)
  - Waits for on-chain confirmation and detects reverts
  - Token approvals are confirmed before swap proceeds

Router: Uniswap V3 SwapRouter (deadline-based ABI) — deployed at the same
address across Ethereum mainnet, Polygon, Optimism, Arbitrum, and public
testnets (verified: https://github.com/Uniswap/v3-periphery deploys.md).
  SwapRouter : 0xE592427A0AEce92De3Edee1F18E0157C05861564
  WETH (mainnet) : 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2
  USDC (mainnet) : 0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48

Backwards compatibility:
  The constructor still accepts (WalletConfig, rpc_url) for compatibility
  with trade.py.  Internally it builds an AlchemyClient + TransactionManager
  so all new EIP-1559 features activate automatically.
"""

from __future__ import annotations

import logging
import os
import time
from decimal import ROUND_DOWN, Decimal
from typing import Optional

from web3 import Web3

from vault.wallet_config import WalletConfig
from engine.mainnet.alchemy_client      import AlchemyClient
from engine.mainnet.transaction_manager import TransactionManager

logger = logging.getLogger("aureon.swap_executor")

# ── Contract addresses (chain-aware via env) ──────────────────────────────────
# Defaults are Ethereum mainnet. Override in .env for other networks:
#   WETH_ADDRESS=0xC558DBdd856501FCd9aaF1E62eae57A9F0629a3c  # Sepolia
#   USDC_ADDRESS=0x94a9D9AC8a22534E3FaCa9F4e7F2E2cf85d5E4C8  # Sepolia

SWAP_ROUTER  = os.getenv(
    "UNISWAP_ROUTER_ADDRESS", "0xE592427A0AEce92De3Edee1F18E0157C05861564"
)
WETH_ADDRESS = os.getenv(
    "WETH_ADDRESS", "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"
)
USDC_ADDRESS = os.getenv(
    "USDC_ADDRESS", "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
)
# Uniswap V3 QuoterV1 — used to derive amountOutMinimum when the caller did
# not supply an expected output (never trade with amountOutMinimum = 0).
QUOTER_ADDRESS = os.getenv(
    "UNISWAP_QUOTER_ADDRESS", "0xb27308f9F90D607463bb33eA1BeBb41C27CE5AB6"
)

USDC_DECIMALS = 6

_ZERO_HASH = "0x" + "0" * 64


class GasCostUnavailable(RuntimeError):
    """Raised when the gas cost in USD cannot be computed from real data."""


class QuoteUnavailable(RuntimeError):
    """Raised when no on-chain quote is available to bound slippage."""


def usdc_to_raw(amount_usdc: float) -> int:
    """Convert a USDC float amount to 6-decimal base units (rounded down)."""
    return int(
        (Decimal(str(amount_usdc)) * (10 ** USDC_DECIMALS)).to_integral_value(rounding=ROUND_DOWN)
    )


def min_out_from_expected(expected_raw: int, slippage: float) -> int:
    """amountOutMinimum = expected × (1 − slippage), rounded down, never < 1."""
    if not 0 <= slippage < 1:
        raise ValueError(f"slippage must be in [0, 1), got {slippage}")
    bps = int(round(slippage * 10_000))
    return max(int(expected_raw) * (10_000 - bps) // 10_000, 1)


ROUTER_ABI = [
    {
        "name": "exactInputSingle",
        "type": "function",
        "stateMutability": "payable",
        "inputs": [
            {
                "name": "params",
                "type": "tuple",
                "components": [
                    {"name": "tokenIn",           "type": "address"},
                    {"name": "tokenOut",          "type": "address"},
                    {"name": "fee",               "type": "uint24"},
                    {"name": "recipient",         "type": "address"},
                    {"name": "deadline",          "type": "uint256"},
                    {"name": "amountIn",          "type": "uint256"},
                    {"name": "amountOutMinimum",  "type": "uint256"},
                    {"name": "sqrtPriceLimitX96", "type": "uint160"},
                ],
            }
        ],
        "outputs": [{"name": "amountOut", "type": "uint256"}],
    },
    {
        "name": "multicall",
        "type": "function",
        "stateMutability": "payable",
        "inputs": [{"name": "data", "type": "bytes[]"}],
        "outputs": [{"name": "results", "type": "bytes[]"}],
    },
    {
        "name": "unwrapWETH9",
        "type": "function",
        "stateMutability": "payable",
        "inputs": [
            {"name": "amountMinimum", "type": "uint256"},
            {"name": "recipient",     "type": "address"},
        ],
        "outputs": [],
    },
]

QUOTER_ABI = [
    {
        "name":            "quoteExactInputSingle",
        "type":            "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "tokenIn",           "type": "address"},
            {"name": "tokenOut",          "type": "address"},
            {"name": "fee",               "type": "uint24"},
            {"name": "amountIn",          "type": "uint256"},
            {"name": "sqrtPriceLimitX96", "type": "uint160"},
        ],
        "outputs": [{"name": "amountOut", "type": "uint256"}],
    }
]


ERC20_BALANCE_ABI = [
    {
        "name":            "balanceOf",
        "type":            "function",
        "stateMutability": "view",
        "inputs":  [{"name": "owner", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    }
]


def is_dry_run_hash(tx_hash: Optional[str]) -> bool:
    """True for the placeholder hash returned by dry-run swaps (nothing was sent)."""
    return tx_hash is None or tx_hash == _ZERO_HASH


class SwapExecutor:
    """
    Signs and broadcasts Uniswap V3 swaps on Ethereum mainnet.

    Constructor accepts the same (wallet, rpc_url) signature as before
    for backward compatibility with trade.py and the test suite.

    Internally it creates an AlchemyClient + TransactionManager so all
    transactions are EIP-1559 with automatic gas estimation and confirmation.

    Usage:
        executor = SwapExecutor(wallet, rpc_url)
        tx_hash = executor.swap_eth_to_usdc(amount_eth=0.1, slippage=0.005,
                                             expected_usdc=340.0)
        # tx_hash is returned only after the swap is confirmed on-chain
    """

    DEFAULT_FEE      = 500       # 0.05 % pool tier (most liquid ETH/USDC pool)
    DEADLINE_SECONDS = 300       # 5-minute deadline for the swap

    def __init__(self, wallet: WalletConfig, rpc_url: str) -> None:
        self.wallet = wallet

        # Build Alchemy-aware client (works with any HTTPS RPC)
        self._alchemy = AlchemyClient(rpc_url)
        self.w3       = self._alchemy.w3

        rpc_chain_id = int(self._alchemy.chain_id)
        env_chain_id = os.getenv("CHAIN_ID")
        if env_chain_id and int(env_chain_id) != rpc_chain_id:
            # Signing for one chain while broadcasting to another is always
            # rejected (EIP-155) — and token addresses would be wrong too.
            raise ValueError(
                f"CHAIN_ID={env_chain_id} does not match the RPC's chain id {rpc_chain_id}"
            )

        self._tx_mgr = TransactionManager(
            client=self._alchemy,
            private_key=wallet.private_key,
            chain_id=rpc_chain_id,
        )

        self.router = self.w3.eth.contract(
            address=Web3.to_checksum_address(SWAP_ROUTER),
            abi=ROUTER_ABI,
        )
        self.quoter = self.w3.eth.contract(
            address=Web3.to_checksum_address(QUOTER_ADDRESS),
            abi=QUOTER_ABI,
        )

    # ── balances (real, on-chain) ─────────────────────────────────────────────

    def get_eth_balance(self) -> float:
        """Native ETH balance of the wallet, in ether."""
        wei = self.w3.eth.get_balance(self.wallet.account.address)
        return float(Decimal(int(wei)) / Decimal(10 ** 18))

    def get_usdc_balance(self) -> float:
        """USDC balance of the wallet, in whole USDC (6 decimals)."""
        token = self.w3.eth.contract(
            address=Web3.to_checksum_address(USDC_ADDRESS), abi=ERC20_BALANCE_ABI,
        )
        raw = token.functions.balanceOf(self.wallet.account.address).call()
        return float(Decimal(int(raw)) / Decimal(10 ** USDC_DECIMALS))

    # ── helpers ───────────────────────────────────────────────────────────────

    def _deadline(self) -> int:
        return int(time.time()) + self.DEADLINE_SECONDS

    def quote_exact_input(self, token_in: str, token_out: str, amount_in: int) -> int:
        """On-chain Quoter output for an exact-input swap in DEFAULT_FEE pool."""
        try:
            out = self.quoter.functions.quoteExactInputSingle(
                Web3.to_checksum_address(token_in),
                Web3.to_checksum_address(token_out),
                self.DEFAULT_FEE,
                int(amount_in),
                0,
            ).call()
        except Exception as exc:
            raise QuoteUnavailable(f"Uniswap V3 quote failed: {exc}") from exc
        if not out or out <= 0:
            raise QuoteUnavailable("Uniswap V3 quote returned zero output")
        return int(out)

    def _min_out(
        self,
        token_in: str,
        token_out: str,
        amount_in: int,
        expected_raw: Optional[int],
        slippage: float,
    ) -> int:
        """
        amountOutMinimum for a swap.  When the caller gives no expectation the
        live Quoter output is used — never 0, which would let any sandwich
        bot take the entire trade.
        """
        if expected_raw is None:
            expected_raw = self.quote_exact_input(token_in, token_out, amount_in)
        return min_out_from_expected(expected_raw, slippage)

    # ── public swap methods ───────────────────────────────────────────────────

    def swap_eth_to_usdc(
        self,
        amount_eth:    float,
        slippage:      float           = 0.005,
        expected_usdc: Optional[float] = None,
        wait:          bool            = True,
        dry_run:       bool            = False,
    ) -> str:
        """
        Sell ``amount_eth`` ETH for USDC on Uniswap V3.

        Parameters
        ----------
        amount_eth    : ETH to sell (e.g. 0.05)
        slippage      : max acceptable slippage, decimal (0.005 = 0.5 %)
        expected_usdc : expected USDC output; used to compute amountOutMinimum.
                        If None, the live Uniswap V3 Quoter output is used
                        (raises QuoteUnavailable if it cannot be fetched).
        wait          : if True, waits for on-chain confirmation (default True)
        dry_run       : if True, log intent and return zero-hash without broadcasting

        Returns
        -------
        Hex transaction hash string (confirmed if wait=True), or zero-hash in dry_run.
        """
        if dry_run:
            logger.info("[DRY_RUN] Would swap %.6f ETH → USDC on chain %s (not broadcast)",
                        amount_eth, os.getenv("CHAIN_ID", "1"))
            return _ZERO_HASH

        amount_in = int(self.w3.to_wei(Decimal(str(amount_eth)), "ether"))
        if amount_in <= 0:
            raise ValueError(f"amount_eth must be > 0, got {amount_eth}")

        min_out = self._min_out(
            WETH_ADDRESS, USDC_ADDRESS, amount_in,
            usdc_to_raw(expected_usdc) if expected_usdc is not None else None,
            slippage,
        )

        params = (
            Web3.to_checksum_address(WETH_ADDRESS),
            Web3.to_checksum_address(USDC_ADDRESS),
            self.DEFAULT_FEE,
            self.wallet.account.address,
            self._deadline(),
            amount_in,
            min_out,
            0,    # no sqrt price limit
        )

        calldata = self.router.encode_abi("exactInputSingle", args=[params])

        tx = self._tx_mgr.build_tx(
            to=SWAP_ROUTER,
            value_wei=amount_in,
            data=Web3.to_bytes(hexstr=calldata),
        )

        if wait:
            receipt = self._tx_mgr.send_and_confirm(tx)
            print(
                f"[SwapExecutor] ETH→USDC confirmed  "
                f"{amount_eth} ETH  block={receipt.block_number}  "
                f"gas={receipt.gas_used:,}  tx={receipt.tx_hash[:18]}…"
            )
            return receipt.tx_hash
        else:
            tx_hash = self._tx_mgr.sign_and_send(tx)
            print(f"[SwapExecutor] ETH→USDC sent  {amount_eth} ETH  tx={tx_hash[:18]}…")
            return tx_hash

    def swap_usdc_to_eth(
        self,
        amount_usdc:  float,
        slippage:     float           = 0.005,
        expected_eth: Optional[float] = None,
        wait:         bool            = True,
        dry_run:      bool            = False,
    ) -> str:
        """
        Sell ``amount_usdc`` USDC for native ETH on Uniswap V3.

        Executed as ``multicall([exactInputSingle(→ router), unwrapWETH9])`` so
        the router unwraps the WETH and the wallet receives native ETH.

        Parameters
        ----------
        amount_usdc  : USDC to sell (e.g. 170.0)
        slippage     : max acceptable slippage (default 0.5 %)
        expected_eth : quoted ETH output for min-out calculation
        wait         : wait for on-chain confirmation (default True)
        dry_run      : if True, log intent and return zero-hash without broadcasting

        Returns
        -------
        Hex transaction hash string, or zero-hash in dry_run.
        """
        if dry_run:
            logger.info("[DRY_RUN] Would swap %.2f USDC → ETH on chain %s (not broadcast)",
                        amount_usdc, os.getenv("CHAIN_ID", "1"))
            return _ZERO_HASH

        amount_in = usdc_to_raw(amount_usdc)
        if amount_in <= 0:
            raise ValueError(f"amount_usdc must be > 0, got {amount_usdc}")
        min_out = self._min_out(
            USDC_ADDRESS, WETH_ADDRESS, amount_in,
            int(self.w3.to_wei(Decimal(str(expected_eth)), "ether")) if expected_eth is not None else None,
            slippage,
        )

        # Ensure USDC allowance before swap
        self._tx_mgr.ensure_approval(USDC_ADDRESS, SWAP_ROUTER, amount_in)

        router_cs = Web3.to_checksum_address(SWAP_ROUTER)
        params = (
            Web3.to_checksum_address(USDC_ADDRESS),
            Web3.to_checksum_address(WETH_ADDRESS),
            self.DEFAULT_FEE,
            router_cs,                # router holds the WETH until unwrap
            self._deadline(),
            amount_in,
            min_out,
            0,
        )
        swap_call   = self.router.encode_abi("exactInputSingle", args=[params])
        unwrap_call = self.router.encode_abi(
            "unwrapWETH9", args=[min_out, self.wallet.account.address]
        )
        calldata = self.router.encode_abi(
            "multicall",
            args=[[Web3.to_bytes(hexstr=swap_call), Web3.to_bytes(hexstr=unwrap_call)]],
        )

        tx = self._tx_mgr.build_tx(
            to=SWAP_ROUTER,
            value_wei=0,
            data=Web3.to_bytes(hexstr=calldata),
        )

        if wait:
            receipt = self._tx_mgr.send_and_confirm(tx)
            print(
                f"[SwapExecutor] USDC→ETH confirmed  "
                f"{amount_usdc} USDC  block={receipt.block_number}  "
                f"gas={receipt.gas_used:,}  tx={receipt.tx_hash[:18]}…"
            )
            return receipt.tx_hash
        else:
            tx_hash = self._tx_mgr.sign_and_send(tx)
            print(f"[SwapExecutor] USDC→ETH sent  {amount_usdc} USDC  tx={tx_hash[:18]}…")
            return tx_hash

    def estimate_gas_usd(self, gas: int = 200_000) -> float:
        """
        Estimate the USD cost of a transaction at current EIP-1559 gas prices.

        Uses the live fee oracle's maxFeePerGas (the worst case the tx can be
        charged) and the live ETH/USD price.  ``gas`` is the assumed gas
        usage (a Uniswap V3 single-hop swap uses ~110–180k).

        Raises GasCostUnavailable if either the fee or the ETH price cannot be
        read — callers must skip the trade rather than compare a budget
        against an invented cost.
        """
        from engine.market_data import MarketData
        eth_price = MarketData().get_price()
        if eth_price is None or eth_price <= 0:
            raise GasCostUnavailable("ETH/USD price unavailable")

        try:
            _, _, max_fee = self._alchemy.get_eip1559_fees()
        except Exception as exc:
            raise GasCostUnavailable(f"fee oracle unavailable: {exc}") from exc
        return round(gas_cost_usd(max_fee, gas, eth_price), 4)


def gas_cost_usd(max_fee_wei: int, gas_units: int, eth_price_usd: float) -> float:
    """USD cost of ``gas_units`` at ``max_fee_wei`` per gas."""
    return (int(max_fee_wei) * int(gas_units)) / 1e18 * float(eth_price_usd)
