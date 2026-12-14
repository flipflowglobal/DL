#!/usr/bin/env python3
"""
verify_tx.py — Fetch and verify an on-chain transaction's receipt/status.

Usage:
    python verify_tx.py <TX_HASH> [RPC_URL]

Exit codes: 0 = mined and succeeded, 1 = usage / RPC error,
            2 = mined but reverted, 3 = not yet mined (pending) or unknown.
"""

from __future__ import annotations

import os
import re
import sys
from decimal import Decimal
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from scripts.chain_helpers import mask_rpc_url

# Colors
_BOLD   = "\033[1m"
_GREEN  = "\033[92m"
_RED    = "\033[91m"
_YELLOW = "\033[93m"
_RESET  = "\033[0m"

_TX_HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")


def _c(text: str, colour: str) -> str:
    if not sys.stdout.isatty():
        return text
    return f"{colour}{text}{_RESET}"


def normalize_tx_hash(raw: str) -> str:
    """Return a 0x-prefixed 32-byte tx hash or raise ValueError."""
    h = raw.strip()
    if not h.lower().startswith("0x"):
        h = "0x" + h
    if not _TX_HASH_RE.match(h):
        raise ValueError(f"not a valid transaction hash: {raw!r}")
    return h.lower()


def summarize(tx: Dict[str, Any], receipt: Dict[str, Any], latest_block: int) -> Dict[str, Any]:
    """
    Pure summary of a mined transaction (all amounts in wei / exact Decimal ETH).

    Fee = gasUsed * effectiveGasPrice (EIP-1559 receipts); pre-London receipts
    without effectiveGasPrice fall back to the tx's gasPrice.
    """
    gas_price = receipt.get("effectiveGasPrice")
    if gas_price is None:
        gas_price = tx.get("gasPrice")
    if gas_price is None:
        raise ValueError("neither effectiveGasPrice nor gasPrice available")
    fee_wei = int(receipt["gasUsed"]) * int(gas_price)
    block = int(receipt["blockNumber"])
    return {
        "success": int(receipt["status"]) == 1,
        "block": block,
        "confirmations": max(latest_block - block + 1, 0),
        "from": tx["from"],
        "to": tx.get("to"),
        "contract_created": receipt.get("contractAddress"),
        "value_eth": Decimal(int(tx["value"])) / Decimal(10**18),
        "gas_limit": int(tx["gas"]),
        "gas_used": int(receipt["gasUsed"]),
        "gas_price_gwei": Decimal(int(gas_price)) / Decimal(10**9),
        "fee_eth": Decimal(fee_wei) / Decimal(10**18),
        "log_count": len(receipt.get("logs", []) or []),
    }


def main(argv: Optional[list] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    load_dotenv()

    if not argv:
        print("Usage: python verify_tx.py <TX_HASH> [RPC_URL]")
        return 1
    try:
        tx_hash = normalize_tx_hash(argv[0])
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1

    rpc_url = argv[1] if len(argv) > 1 else (os.getenv("RPC_URL") or os.getenv("ETH_RPC"))
    if not rpc_url:
        print("Error: RPC_URL not specified as argument and not found in .env")
        return 1

    from web3 import Web3
    from web3.exceptions import TransactionNotFound

    print(f"Connecting to RPC: {mask_rpc_url(rpc_url)}")
    w3 = Web3(Web3.HTTPProvider(rpc_url))
    if not w3.is_connected():
        print("Error: Failed to connect to the network.")
        return 1
    print(f"Connected. Chain ID: {w3.eth.chain_id}")

    try:
        tx = w3.eth.get_transaction(tx_hash)
    except TransactionNotFound:
        print(_c("Transaction not found on this chain (wrong network, dropped, or never broadcast).", _YELLOW))
        return 3
    except Exception as exc:
        print(f"Error fetching transaction: {exc}")
        return 1

    try:
        receipt = w3.eth.get_transaction_receipt(tx_hash)
    except TransactionNotFound:
        receipt = None
    except Exception as exc:
        print(f"Error fetching receipt: {exc}")
        return 1

    if receipt is None or tx.get("blockNumber") is None:
        print(_c(f"PENDING — {tx_hash} is in the mempool and not yet mined.", _YELLOW))
        return 3

    s = summarize(dict(tx), dict(receipt), int(w3.eth.block_number))
    status_str = _c("SUCCESS", _GREEN) if s["success"] else _c("REVERTED", _RED)

    print("\n" + _c("==================================================", _BOLD))
    print(_c("           ON-CHAIN TRANSACTION VERIFICATION      ", _BOLD))
    print(_c("==================================================", _BOLD))
    print(f"  Transaction Hash : {tx_hash}")
    print(f"  Status           : {status_str}")
    print(f"  Block Number     : {s['block']}  ({s['confirmations']} confirmations)")
    print(f"  From             : {s['from']}")
    if s["to"] is None:
        print(f"  To               : (contract creation) → {s['contract_created']}")
    else:
        print(f"  To               : {s['to']}")
    print(f"  Value            : {s['value_eth']} ETH")
    print(f"  Gas Limit        : {s['gas_limit']}")
    print(f"  Gas Used         : {s['gas_used']}")
    print(f"  Gas Price        : {s['gas_price_gwei']:.4f} Gwei")
    print(f"  Transaction Fee  : {s['fee_eth']:.18f} ETH")
    print(f"  Logs Generated   : {s['log_count']}")
    print(_c("==================================================", _BOLD) + "\n")
    return 0 if s["success"] else 2


if __name__ == "__main__":
    sys.exit(main())
