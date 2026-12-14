#!/usr/bin/env python3
"""
aave_flashloan.py — Multi-asset flash loan via Aave V3 Pool.flashLoan().

Aave transfers the assets to FLASH_RECEIVER_ADDRESS and calls its
executeOperation(address[],uint256[],uint256[],address,bytes); the receiver
must repay amount + premium for every asset (interestRateModes = 0) within
the same transaction.

Safety behaviour:
  * FLASH_RECEIVER_ADDRESS is REQUIRED and must hold contract code — the old
    behaviour of defaulting to the signer's EOA produced a transaction that
    always reverts and burns gas.
  * Publicly-known test keys are refused.
  * The call is simulated (eth_call + estimateGas) before anything is signed.
  * DRY_RUN defaults to true: simulate only. Set DRY_RUN=false to broadcast.
  * Built-in Pool/WETH defaults are the official Aave V3 Sepolia deployment and
    are only used when the connected chain really is Sepolia; on any other
    chain AAVE_POOL_ADDRESS and WETH_ADDRESS must be set explicitly.

Usage:
    python aave_flashloan.py
"""

from __future__ import annotations

import os
import sys

from dotenv import load_dotenv

from scripts.chain_helpers import (
    ChainDataUnavailable,
    PreflightFailed,
    fetch_fee_params,
    mask_rpc_url,
    refuse_placeholder_key,
    require_contract,
    simulate_and_send,
)

SEPOLIA_CHAIN_ID = 11155111
# Official Aave V3 Sepolia deployment (bgd-labs/aave-address-book AaveV3Sepolia)
SEPOLIA_AAVE_POOL = "0x6Ae43d3271ff6888e7Fc43Fd7321a503ff738951"
SEPOLIA_WETH      = "0xC558DBdd856501FCd9aaF1E62eae57A9F0629a3c"

AAVE_POOL_ABI = [
    {
        "inputs": [
            {"internalType": "address", "name": "receiverAddress", "type": "address"},
            {"internalType": "address[]", "name": "assets", "type": "address[]"},
            {"internalType": "uint256[]", "name": "amounts", "type": "uint256[]"},
            {"internalType": "uint256[]", "name": "interestRateModes", "type": "uint256[]"},
            {"internalType": "address", "name": "onBehalfOf", "type": "address"},
            {"internalType": "bytes", "name": "params", "type": "bytes"},
            {"internalType": "uint16", "name": "referralCode", "type": "uint16"},
        ],
        "name": "flashLoan",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    }
]


def resolve_pool_and_asset(chain_id: int, env: dict) -> tuple[str, str]:
    """
    Return (pool, asset) addresses for *chain_id*. Explicit env values win;
    the Sepolia defaults are only valid on Sepolia.
    """
    pool = env.get("AAVE_POOL_ADDRESS") or ""
    asset = env.get("WETH_ADDRESS") or ""
    if chain_id == SEPOLIA_CHAIN_ID:
        pool = pool or SEPOLIA_AAVE_POOL
        asset = asset or SEPOLIA_WETH
    if not pool or not asset:
        raise PreflightFailed(
            f"Connected to chain {chain_id}: set AAVE_POOL_ADDRESS and WETH_ADDRESS "
            "explicitly (built-in defaults are Aave V3 Sepolia only)."
        )
    return pool, asset


def parse_amount_wei(amount: str, decimals: int = 18) -> int:
    """
    Convert a decimal token amount string to base units exactly (no float
    rounding). Raises ValueError for non-positive, malformed or over-precise
    amounts.
    """
    from decimal import Decimal, InvalidOperation
    try:
        value = Decimal(str(amount).strip())
    except InvalidOperation as exc:
        raise ValueError(f"invalid amount {amount!r}") from exc
    if not value.is_finite() or value <= 0:
        raise ValueError(f"amount must be > 0 (got {amount!r})")
    scaled = value.scaleb(decimals)
    if scaled != scaled.to_integral_value():
        raise ValueError(f"amount {amount!r} has more than {decimals} decimal places")
    return int(scaled)


def _env_bool(name: str, default: str = "true") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes")


def main() -> int:
    load_dotenv(".env")
    from web3 import Web3

    private_key = os.getenv("PRIVATE_KEY")
    rpc_url = os.getenv("RPC_URL")
    receiver_env = os.getenv("FLASH_RECEIVER_ADDRESS")
    dry_run = _env_bool("DRY_RUN", "true")

    if not private_key:
        raise RuntimeError("PRIVATE_KEY not set in .env")
    if not rpc_url:
        raise RuntimeError("RPC_URL not set in .env")
    if not receiver_env:
        raise RuntimeError(
            "FLASH_RECEIVER_ADDRESS not set — deploy a contract implementing "
            "IFlashLoanReceiver (executeOperation for multi-asset flashLoan) first."
        )
    refuse_placeholder_key(private_key)

    w3 = Web3(Web3.HTTPProvider(rpc_url))
    if not w3.is_connected():
        raise RuntimeError(f"Web3 connection failed — check RPC_URL ({mask_rpc_url(rpc_url)})")
    chain_id = int(w3.eth.chain_id)
    account = w3.eth.account.from_key(private_key)
    print(f"Chain ID         : {chain_id}")
    print(f"Executor wallet  : {account.address}")

    pool_addr, asset_addr = resolve_pool_and_asset(chain_id, dict(os.environ))
    pool_addr = Web3.to_checksum_address(pool_addr)
    asset_addr = Web3.to_checksum_address(asset_addr)
    receiver = Web3.to_checksum_address(receiver_env)
    on_behalf_of = Web3.to_checksum_address(os.getenv("PROFIT_WALLET") or account.address)

    require_contract(w3, pool_addr, "Aave Pool")
    require_contract(w3, receiver, "Flash receiver")

    amount_eth = os.getenv("FLASH_LOAN_AMOUNT_ETH", "0.01").strip()
    amount_wei = parse_amount_wei(amount_eth)

    pool = w3.eth.contract(address=pool_addr, abi=AAVE_POOL_ABI)
    tx = pool.functions.flashLoan(
        receiver,
        [asset_addr],
        [amount_wei],
        [0],            # 0 = no debt: must be repaid in the same transaction
        on_behalf_of,   # only used for modes 1/2; harmless for mode 0
        b"",
        0,
    ).build_transaction({
        "from":    account.address,
        "nonce":   w3.eth.get_transaction_count(account.address, "pending"),
        "chainId": chain_id,
        "gas":     1,  # replaced by the simulated estimate below
        **fetch_fee_params(w3),
    })

    print(f"Pool             : {pool_addr}")
    print(f"Receiver         : {receiver}")
    print(f"Borrow           : {amount_eth} of {asset_addr}")
    print(f"Mode             : {'DRY RUN (simulate only)' if dry_run else 'LIVE — broadcasting'}")

    result = simulate_and_send(w3, account, tx, dry_run=dry_run)
    print(f"Simulation OK    : gas limit {result['gas']}")
    if dry_run:
        print("DRY_RUN=true — transaction not broadcast.")
        return 0
    print(f"TX hash          : {result['tx_hash']}")
    if result["status"] != 1:
        print(f"TX REVERTED in block {result['block_number']}")
        return 1
    print(f"TX confirmed     : block {result['block_number']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (PreflightFailed, ChainDataUnavailable, RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
