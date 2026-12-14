"""
vault/wallet_manager.py — Wallet file I/O and transaction broadcast.

Provides:
    load_wallet()       — load wallet dict from vault/wallet.json
    send_transaction()  — sign and broadcast an EIP-1559 ETH transfer
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("aureon.wallet_manager")

WALLET_FILE = Path(__file__).parent / "wallet.json"

# Local dev chains (Hardhat / Anvil / Ganache) where publicly-known test keys
# are expected. Everywhere else such keys are refused.
LOCAL_CHAIN_IDS = frozenset({31337, 1337})

GWEI = 10 ** 9


def load_wallet() -> dict:
    """
    Load wallet metadata from vault/wallet.json.

    Returns:
        dict with at least ``address`` and ``private_key`` keys.

    Raises:
        FileNotFoundError: vault/wallet.json does not exist.
        ValueError:        file is not valid JSON or missing required keys.
    """
    if not WALLET_FILE.exists():
        raise FileNotFoundError(
            f"Wallet file not found: {WALLET_FILE}. "
            "Run `python setup_wallet.py` or `python generate_wallet.py` to create it."
        )
    try:
        with open(WALLET_FILE, encoding="utf-8") as f:
            wallet = json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"wallet.json is not valid JSON: {exc}") from exc

    if not isinstance(wallet, dict):
        raise ValueError("wallet.json must contain a JSON object")
    for key in ("address", "private_key"):
        if not wallet.get(key):
            raise ValueError(f"wallet.json is missing required key: '{key}'")

    return wallet


def _is_placeholder_key(key: str) -> bool:
    try:
        from config import is_placeholder_key
    except Exception:  # config unavailable (e.g. python-dotenv missing)
        normalized = key.strip().lower().removeprefix("0x")
        return normalized in {"0" * 64, "f" * 64, "0" * 63 + "1"}
    return is_placeholder_key(key)


def _redact(url: str) -> str:
    try:
        from urllib.parse import urlsplit
        p = urlsplit(url)
        return f"{p.scheme}://{p.hostname}" if p.scheme and p.hostname else "<rpc>"
    except Exception:
        return "<rpc>"


def send_transaction(
    to_address: str,
    amount_eth: float,
    rpc_url: str,
    *,
    wallet: Optional[dict] = None,
    max_fee_gwei: float = 100.0,
    priority_fee_gwei: float = 2.0,
    w3: Any = None,
    wait_for_receipt: bool = False,
    receipt_timeout: float = 120.0,
) -> str:
    """
    Sign and broadcast an EIP-1559 ETH transfer.

    Fees are derived from the live chain: ``maxPriorityFeePerGas`` is the
    node's suggested tip (capped at *priority_fee_gwei*) and
    ``maxFeePerGas`` is ``2 * baseFee + tip`` (capped at *max_fee_gwei*).
    Gas is estimated (a plain 21 000 fails for contract recipients).

    Args:
        to_address:        recipient address.
        amount_eth:        ETH amount to send (not wei); must be > 0.
        rpc_url:           JSON-RPC endpoint URL.
        wallet:            wallet dict (loads from file if None).
        max_fee_gwei:      ceiling for maxFeePerGas in Gwei.
        priority_fee_gwei: ceiling for the priority tip in Gwei.
        w3:                pre-built Web3 instance (optional; for reuse/tests).
        wait_for_receipt:  block until mined and raise if it reverted.
        receipt_timeout:   seconds to wait for the receipt.

    Returns:
        0x-prefixed transaction hash.

    Raises:
        ConnectionError: RPC endpoint unreachable.
        ValueError:      invalid amount/address, key/address mismatch,
                         publicly-known test key on a non-local chain,
                         fees above the caps, or insufficient funds.
        RuntimeError:    transaction mined but reverted (wait_for_receipt).
    """
    from web3 import Web3

    try:
        amount = Decimal(str(amount_eth))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid amount_eth: {amount_eth!r}") from exc
    if not amount.is_finite() or amount <= 0:
        raise ValueError(f"amount_eth must be a positive number, got {amount_eth!r}")
    if max_fee_gwei <= 0 or priority_fee_gwei < 0:
        raise ValueError("max_fee_gwei must be > 0 and priority_fee_gwei >= 0")

    if w3 is None:
        w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 15}))
    if not w3.is_connected():
        raise ConnectionError(f"Web3 connection failed for RPC: {_redact(rpc_url)}")

    if wallet is None:
        wallet = load_wallet()

    private_key = str(wallet["private_key"]).strip()
    if private_key.lower().startswith("0x"):
        private_key = private_key[2:]

    chain_id = int(w3.eth.chain_id)
    if _is_placeholder_key(private_key) and chain_id not in LOCAL_CHAIN_IDS:
        raise ValueError(
            "Refusing to sign: wallet private key is a publicly-known test key "
            f"(chain_id={chain_id}). Generate a real wallet with setup_wallet.py."
        )

    account   = w3.eth.account.from_key(private_key)
    from_addr = Web3.to_checksum_address(wallet["address"])
    if account.address != from_addr:
        raise ValueError(
            f"wallet address {from_addr} does not match the private key "
            f"(derives {account.address})"
        )
    to_addr   = Web3.to_checksum_address(to_address)
    value_wei = int(Web3.to_wei(amount, "ether"))

    # ── Fees from the live chain ─────────────────────────────────────────────
    max_fee_cap = int(Decimal(str(max_fee_gwei)) * GWEI)
    tip_cap     = int(Decimal(str(priority_fee_gwei)) * GWEI)
    latest      = w3.eth.get_block("latest")
    base_fee    = latest.get("baseFeePerGas") if hasattr(latest, "get") else None
    if base_fee is None:
        raise ValueError(f"chain {chain_id} does not report baseFeePerGas (no EIP-1559 support)")
    base_fee = int(base_fee)
    try:
        tip = int(w3.eth.max_priority_fee)
    except Exception:
        tip = tip_cap
    tip = min(tip, tip_cap)
    if base_fee + tip > max_fee_cap:
        raise ValueError(
            f"current base fee {base_fee / GWEI:.3f} gwei + tip {tip / GWEI:.3f} gwei "
            f"exceeds max_fee_gwei={max_fee_gwei}"
        )
    max_fee = min(2 * base_fee + tip, max_fee_cap)

    gas = int(w3.eth.estimate_gas({"from": from_addr, "to": to_addr, "value": value_wei}))

    balance = int(w3.eth.get_balance(from_addr))
    required = value_wei + gas * max_fee
    if balance < required:
        raise ValueError(
            f"insufficient funds: balance {balance} wei < value + max gas cost {required} wei"
        )

    nonce = w3.eth.get_transaction_count(from_addr, "pending")
    tx = {
        "type":                 2,          # EIP-1559
        "nonce":                nonce,
        "to":                   to_addr,
        "value":                value_wei,
        "gas":                  gas,
        "maxFeePerGas":         max_fee,
        "maxPriorityFeePerGas": tip,
        "chainId":              chain_id,
    }

    signed = account.sign_transaction(tx)
    raw = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction")
    tx_hash = Web3.to_hex(w3.eth.send_raw_transaction(raw))
    logger.info("TX sent: %s  to=%s  amount=%s ETH  chain=%d", tx_hash, to_addr, amount, chain_id)

    if wait_for_receipt:
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=receipt_timeout)
        if int(receipt["status"]) != 1:
            raise RuntimeError(f"transaction {tx_hash} reverted")
    return tx_hash
