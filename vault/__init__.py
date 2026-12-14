"""
vault — Wallet and key management.

Exports:
    WalletConfig    — wraps private key + RPC into a signing-ready object
    load_wallet     — load wallet dict from vault/wallet.json
    send_transaction — sign and broadcast an ETH transfer

Exports are resolved lazily so that importing a submodule which does not
need web3 (e.g. ``vault.wallet_manager.load_wallet``) works even where
web3 is not installed.
"""

from __future__ import annotations

from typing import Any

__all__ = ["WalletConfig", "load_wallet", "send_transaction"]


def __getattr__(name: str) -> Any:
    if name == "WalletConfig":
        from vault.wallet_config import WalletConfig
        return WalletConfig
    if name in ("load_wallet", "send_transaction"):
        from vault import wallet_manager
        return getattr(wallet_manager, name)
    raise AttributeError(f"module 'vault' has no attribute {name!r}")
