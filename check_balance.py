#!/usr/bin/env python3
"""
check_balance.py — Display the ETH balance of the configured wallet.

Reads RPC_URL plus WALLET_ADDRESS (or derives the address from PRIVATE_KEY)
from .env and prints the address, chain ID and current on-chain balance.
A balance read never needs the private key, so WALLET_ADDRESS is preferred.
"""

from __future__ import annotations

import os
import sys

from dotenv import load_dotenv

from scripts.chain_helpers import mask_rpc_url

# ── ANSI colour helpers (matches flashloan_terminal.py / termux-run.sh) ──────

_BOLD  = "\033[1m"
_RED   = "\033[91m"
_RESET = "\033[0m"


def _c(text: str, colour: str) -> str:
    if not sys.stdout.isatty():
        return text
    return f"{colour}{text}{_RESET}"


def main() -> int:
    load_dotenv(".env")
    from web3 import Web3

    rpc_url = os.getenv("RPC_URL") or os.getenv("ETH_RPC")
    address = os.getenv("WALLET_ADDRESS")
    private_key = os.getenv("PRIVATE_KEY")

    if not rpc_url:
        raise RuntimeError("RPC_URL not set in .env")
    if not address:
        if not private_key:
            raise RuntimeError(
                "Neither WALLET_ADDRESS nor PRIVATE_KEY is set in .env — run setup_wallet.py first"
            )
        from eth_account import Account
        address = Account.from_key(private_key).address

    if not Web3.is_address(address):
        raise RuntimeError(f"WALLET_ADDRESS is not a valid address: {address!r}")
    address = Web3.to_checksum_address(address)

    w3 = Web3(Web3.HTTPProvider(rpc_url))
    if not w3.is_connected():
        raise RuntimeError(f"Web3 connection failed — check RPC_URL ({mask_rpc_url(rpc_url)})")

    balance_wei = w3.eth.get_balance(address)
    chain_id = w3.eth.chain_id
    block = w3.eth.block_number

    print()
    print(_c("  ╔══════════════════════════════════════════════════════════════╗", _RED))
    print(_c("  ║   D.L Platform Wallet Balance  —  Termux / Local Host        ║", _RED))
    print(_c("  ╚══════════════════════════════════════════════════════════════╝", _RED))
    print()
    print(f"  {_c('Wallet', _BOLD)}  : {address}")
    print(f"  {_c('Chain', _BOLD)}   : {chain_id}  (block {block})")
    # Exact decimal conversion — float() would round balances above 2^53 wei
    print(f"  {_c('Balance', _BOLD)} : {Web3.from_wei(balance_wei, 'ether'):.18f} ETH")
    print()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
