#!/usr/bin/env python3
"""
check_balance.py — Display ETH balance of the configured wallet.

Reads PRIVATE_KEY and RPC_URL from .env and prints the address,
chain ID, and current ETH balance.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv(".env")

# ── ANSI colour helpers (matches flashloan_terminal.py / termux-run.sh) ──────

_BOLD  = "\033[1m"
_RED   = "\033[91m"
_RESET = "\033[0m"


def _c(text: str, colour: str) -> str:
    return f"{colour}{text}{_RESET}"


PRIVATE_KEY = os.getenv("PRIVATE_KEY")
RPC_URL     = os.getenv("RPC_URL")

if not PRIVATE_KEY:
    raise RuntimeError("PRIVATE_KEY not set in .env — run setup_wallet.py first")
if not RPC_URL:
    raise RuntimeError("RPC_URL not set in .env")

from vault.wallet_config import WalletConfig

wallet = WalletConfig(PRIVATE_KEY, RPC_URL)

if not wallet.is_connected():
    raise RuntimeError(f"Web3 connection failed — check RPC_URL: {RPC_URL}")

balance_eth = wallet.get_balance_eth()
chain_id    = wallet.w3.eth.chain_id

print()
print(_c("  ╔══════════════════════════════════════════════════════════════╗", _RED))
print(_c("  ║   D.L Platform Wallet Balance  —  Termux / Local Host        ║", _RED))
print(_c("  ╚══════════════════════════════════════════════════════════════╝", _RED))
print()
print(f"  {_c('Wallet', _BOLD)}  : {wallet.address}")
print(f"  {_c('Chain', _BOLD)}   : {chain_id}")
print(f"  {_c('Balance', _BOLD)} : {balance_eth:.6f} ETH")
print()
