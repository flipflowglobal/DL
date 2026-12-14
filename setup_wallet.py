#!/usr/bin/env python3
"""
AUREON Wallet Setup
───────────────────
Run once before starting the trading bot.
Choose to generate a brand-new wallet or import an existing private key.
Saves wallet to vault/wallet.json and patches .env automatically.
"""

import json
import os
import sys
import tempfile

from scripts.chain_helpers import hex_key, normalize_private_key


VAULT_DIR = os.path.join(os.path.dirname(__file__), "vault")
WALLET_FILE = os.path.join(VAULT_DIR, "wallet.json")
ENV_FILE = os.path.join(os.path.dirname(__file__), ".env")


# ── helpers ───────────────────────────────────────────────────────────────────

def _write_private(path: str, text: str) -> None:
    """
    Atomically write *text* to *path* with 0600 permissions from the start
    (no window where the secret is world-readable, no half-written file).
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp_", text=True)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _save_wallet(address: str, private_key: str) -> None:
    _write_private(
        WALLET_FILE,
        json.dumps({"address": address, "private_key": private_key}, indent=2),
    )
    print(f"  Wallet saved  → {WALLET_FILE}")


def _env_key(line: str) -> str:
    """Variable name of a .env line ('' for comments/blank), tolerating `export `."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return ""
    name = stripped.split("=", 1)[0].strip()
    if name.startswith("export "):
        name = name[len("export "):].strip()
    return name


def _patch_env(address: str, private_key: str) -> None:
    """Write / overwrite WALLET_ADDRESS and PRIVATE_KEY in .env (mode 0600)."""
    lines = []
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            lines = f.readlines()
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    updated = {"WALLET_ADDRESS": False, "PRIVATE_KEY": False}
    new_lines = []
    for line in lines:
        key = _env_key(line)
        if key == "WALLET_ADDRESS":
            new_lines.append(f"WALLET_ADDRESS={address}\n")
            updated["WALLET_ADDRESS"] = True
        elif key == "PRIVATE_KEY":
            new_lines.append(f"PRIVATE_KEY={private_key}\n")
            updated["PRIVATE_KEY"] = True
        else:
            new_lines.append(line)

    if not updated["WALLET_ADDRESS"]:
        new_lines.append(f"WALLET_ADDRESS={address}\n")
    if not updated["PRIVATE_KEY"]:
        new_lines.append(f"PRIVATE_KEY={private_key}\n")

    _write_private(ENV_FILE, "".join(new_lines))

    print("  .env patched  → WALLET_ADDRESS + PRIVATE_KEY updated")


def _validate_key(raw: str) -> str:
    """
    Normalise and validate a hex private key. Raises ValueError on bad input,
    including keys outside the secp256k1 range and publicly-known test keys
    (Hardhat/Anvil defaults) — funds sent to those are swept by bots.
    """
    key = normalize_private_key(raw)
    from config import is_placeholder_key
    if is_placeholder_key(key):
        raise ValueError(
            "This is a publicly-known test key (Hardhat/Anvil default) — "
            "anyone can drain it. Generate a new wallet instead."
        )
    return key


# ── main flow ─────────────────────────────────────────────────────────────────

def generate_wallet() -> None:
    print("\n  Generating a new Ethereum wallet …")
    from eth_account import Account
    acct = Account.create()
    address = acct.address
    # hexbytes>=1.0 returns .hex() WITHOUT 0x, so the old `.hex()[2:]` silently
    # dropped the first byte and saved a 62-char (unusable) key.
    private_key = hex_key(acct.key)
    assert len(private_key) == 64

    print("\n  ┌─────────────────────────────────────────────────────────────┐")
    print("  │  NEW WALLET GENERATED                                       │")
    print("  │                                                             │")
    print(f"  │  Address     : {address}  │")
    print(f"  │  Private key : {private_key[:8]}…{private_key[-6:]}  (saved securely)    │")
    print("  └─────────────────────────────────────────────────────────────┘")
    print()
    print("  IMPORTANT — back up your private key NOW and keep it offline.")
    print(f"  Full key: {private_key}")
    print()

    _save_wallet(address, private_key)
    _patch_env(address, private_key)


def import_wallet() -> None:
    print()
    raw = input("  Paste your private key (hex, with or without 0x prefix): ").strip()
    try:
        key_hex = _validate_key(raw)
    except ValueError as e:
        print(f"\n  ERROR: {e}")
        sys.exit(1)

    from eth_account import Account
    acct = Account.from_key(key_hex)
    address = acct.address

    print(f"\n  Address resolved: {address}")
    confirm = input("  Save this wallet? [y/N]: ").strip().lower()
    if confirm != "y":
        print("  Aborted.")
        sys.exit(0)

    _save_wallet(address, key_hex)
    _patch_env(address, key_hex)


def main() -> None:
    print()
    print("  ╔══════════════════════════════════════╗")
    print("  ║      AUREON  —  Wallet Setup          ║")
    print("  ╚══════════════════════════════════════╝")
    print()

    if os.path.exists(WALLET_FILE):
        try:
            with open(WALLET_FILE, encoding="utf-8") as f:
                existing_addr = json.load(f).get("address", "?")
        except (OSError, ValueError) as exc:
            existing_addr = f"(unreadable: {exc})"
        print(f"  Existing wallet found: {existing_addr}")
        choice = input("  Overwrite? [y/N]: ").strip().lower()
        if choice != "y":
            print("  Using existing wallet. Setup complete.")
            return

    print()
    print("  [1] Generate a new wallet")
    print("  [2] Import an existing private key")
    print()
    choice = input("  Choice [1/2]: ").strip()

    if choice == "1":
        generate_wallet()
    elif choice == "2":
        import_wallet()
    else:
        print("  Invalid choice. Exiting.")
        sys.exit(1)

    print()
    print("  Setup complete. Next steps:")
    print("  1. Fund your wallet with ETH (mainnet) for gas fees.")
    print("  2. Set your RPC_URL in .env (Alchemy or Infura recommended).")
    print("  3. Run:  python trade.py  to start the trading bot.")
    print()


if __name__ == "__main__":
    main()
