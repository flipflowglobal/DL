"""
engine/execution/web3_executor.py — EIP-1559 ETH transfer executor.

Used for plain ETH sends (e.g. profit withdrawal, test transfers).
For token swaps, use SwapExecutor.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Optional

from web3 import Web3

from vault.wallet_config import WalletConfig

logger = logging.getLogger("aureon.web3_executor")


class Web3Executor:
    """
    Executes real on-chain EIP-1559 ETH transfers using a WalletConfig.

    Args:
        wallet:  WalletConfig with private key + address.
        rpc_url: JSON-RPC endpoint URL.

    Raises:
        ConnectionError: RPC endpoint is unreachable at construction time.
    """

    def __init__(self, wallet: WalletConfig, rpc_url: str) -> None:
        self.wallet = wallet
        self.w3     = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 10}))
        if not self.w3.is_connected():
            raise ConnectionError(f"Web3 connection failed for RPC: {rpc_url}")

    def send_eth(
        self,
        to_address: str,
        amount_eth: float,
        *,
        max_fee_gwei: Optional[float] = None,
        priority_fee_gwei: Optional[float] = None,
        dry_run: bool = False,
    ) -> str:
        """
        Sign and broadcast an EIP-1559 ETH transfer.

        Args:
            to_address:        recipient checksummed address.
            amount_eth:        ETH to send (not wei).
            max_fee_gwei:      EIP-1559 maxFeePerGas ceiling (Gwei).  None =
                               2 × pending baseFee + tip, read from the chain.
            priority_fee_gwei: EIP-1559 tip (Gwei).  None = eth_maxPriorityFeePerGas.
            dry_run:           if True, log intent without broadcasting.

        Returns:
            Hex transaction hash (0x-prefixed), or zero-hash in dry_run.
        """
        if dry_run:
            logger.info("[DRY_RUN] Would send %.6f ETH → %s (not broadcast)", amount_eth, to_address)
            return "0x" + "0" * 64

        from_addr = self.wallet.account.address
        to_addr   = Web3.to_checksum_address(to_address)
        value_wei = int(self.w3.to_wei(Decimal(str(amount_eth)), "ether"))
        if value_wei <= 0:
            raise ValueError(f"amount_eth must be > 0, got {amount_eth}")
        # "pending" so a tx still in the mempool is not replaced by accident
        nonce     = self.w3.eth.get_transaction_count(from_addr, "pending")

        if priority_fee_gwei is None:
            priority_wei = int(self.w3.eth.max_priority_fee)
        else:
            priority_wei = int(self.w3.to_wei(Decimal(str(priority_fee_gwei)), "gwei"))
        if max_fee_gwei is None:
            base_fee = self.w3.eth.get_block("pending").get("baseFeePerGas")
            if base_fee is None:
                raise RuntimeError("chain does not expose baseFeePerGas (no EIP-1559)")
            max_fee_wei = 2 * int(base_fee) + priority_wei
        else:
            max_fee_wei = int(self.w3.to_wei(Decimal(str(max_fee_gwei)), "gwei"))
        if priority_wei > max_fee_wei:
            raise ValueError("priority fee exceeds max fee")

        # A plain EOA transfer is 21 000 gas, but a contract recipient (e.g. a
        # Safe) needs more — estimate instead of assuming.
        gas = int(self.w3.eth.estimate_gas({"from": from_addr, "to": to_addr, "value": value_wei}))

        tx = {
            "type":                 "0x2",
            "nonce":                nonce,
            "to":                   to_addr,
            "value":                value_wei,
            "gas":                  gas,
            "maxFeePerGas":         max_fee_wei,
            "maxPriorityFeePerGas": priority_wei,
            "chainId":              self.w3.eth.chain_id,
        }
        signed   = self.wallet.account.sign_transaction(tx)
        tx_hash  = Web3.to_hex(self.w3.eth.send_raw_transaction(signed.raw_transaction))
        logger.info("ETH sent %.6f ETH → %s  tx=%s", amount_eth, to_addr, tx_hash)
        return tx_hash
