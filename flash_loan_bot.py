#!/usr/bin/env python3
"""
flash_loan_bot.py — Single-asset flash loan via Aave V3 Pool.flashLoanSimple().

The receiver (FLASH_RECEIVER_ADDRESS) must be a deployed contract implementing
IFlashLoanSimpleReceiver.executeOperation(address,uint256,uint256,address,bytes)
that repays amount + premium. The repo's receivers (contracts/*.sol) only
accept flash loans they initiated themselves (initiator == address(this)),
so for those contracts use their own initiate()/flashLiquidate() entry points
— calling flashLoanSimple directly from an EOA against them reverts, and the
pre-flight simulation here will report that instead of burning gas.

Safety: requires a real receiver contract, refuses known test keys, simulates
before signing, and only broadcasts when DRY_RUN=false.
"""

from __future__ import annotations

import os
import sys
from typing import Optional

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
from aave_flashloan import resolve_pool_and_asset

AAVE_POOL_ABI = [
    {
        "inputs": [
            {"internalType": "address", "name": "receiverAddress", "type": "address"},
            {"internalType": "address", "name": "asset", "type": "address"},
            {"internalType": "uint256", "name": "amount", "type": "uint256"},
            {"internalType": "bytes", "name": "params", "type": "bytes"},
            {"internalType": "uint16", "name": "referralCode", "type": "uint16"},
        ],
        "name": "flashLoanSimple",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    }
]

_ctx: dict = {}


def _context() -> dict:
    """Lazily connect (importing this module must not touch the network)."""
    if _ctx:
        return _ctx
    load_dotenv(".env")
    from web3 import Web3

    private_key = os.getenv("PRIVATE_KEY")
    rpc_url = os.getenv("RPC_URL")
    if not private_key:
        raise RuntimeError("PRIVATE_KEY not set in .env")
    if not rpc_url:
        raise RuntimeError("RPC_URL not set in .env")
    refuse_placeholder_key(private_key)

    w3 = Web3(Web3.HTTPProvider(rpc_url))
    if not w3.is_connected():
        raise RuntimeError(f"Web3 connection failed — check RPC_URL ({mask_rpc_url(rpc_url)})")
    chain_id = int(w3.eth.chain_id)
    pool_addr, weth = resolve_pool_and_asset(chain_id, dict(os.environ))
    _ctx.update(
        Web3=Web3,
        w3=w3,
        chain_id=chain_id,
        account=w3.eth.account.from_key(private_key),
        pool=w3.eth.contract(address=Web3.to_checksum_address(pool_addr), abi=AAVE_POOL_ABI),
        weth=Web3.to_checksum_address(weth),
    )
    return _ctx


def execute_flash_loan(
    amount_wei: int,
    token_address: str,
    profit_wallet: Optional[str] = None,
    dry_run: Optional[bool] = None,
) -> Optional[str]:
    """
    Initiate flashLoanSimple for *amount_wei* of *token_address*.

    *profit_wallet* is informational only: flashLoanSimple has no onBehalfOf,
    profit handling is the receiver contract's job.

    Returns the tx hash when broadcast and mined successfully, None in dry-run.
    Raises PreflightFailed if the receiver is missing / not a contract or the
    call reverts in simulation, RuntimeError if the mined tx reverted.
    """
    ctx = _context()
    Web3, w3, account, pool = ctx["Web3"], ctx["w3"], ctx["account"], ctx["pool"]
    if dry_run is None:
        dry_run = os.getenv("DRY_RUN", "true").strip().lower() in ("1", "true", "yes")
    if amount_wei <= 0:
        raise ValueError("amount_wei must be > 0")

    receiver_env = os.getenv("FLASH_RECEIVER_ADDRESS")
    if not receiver_env:
        raise PreflightFailed(
            "FLASH_RECEIVER_ADDRESS not set — a flash loan needs a deployed "
            "IFlashLoanSimpleReceiver contract (an EOA receiver always reverts)."
        )
    receiver = Web3.to_checksum_address(receiver_env)
    require_contract(w3, pool.address, "Aave Pool")
    require_contract(w3, receiver, "Flash receiver")

    print(f"Flash loan         : {Web3.from_wei(amount_wei, 'ether')} of {token_address}")
    print(f"Receiver contract  : {receiver}")
    if profit_wallet:
        print(f"Profit wallet      : {profit_wallet}")

    tx = pool.functions.flashLoanSimple(
        receiver,
        Web3.to_checksum_address(token_address),
        int(amount_wei),
        b"",   # params passed to executeOperation
        0,     # referralCode
    ).build_transaction({
        "from":    account.address,
        "nonce":   w3.eth.get_transaction_count(account.address, "pending"),
        "chainId": ctx["chain_id"],
        "gas":     1,  # replaced by the simulated estimate
        **fetch_fee_params(w3),
    })

    result = simulate_and_send(w3, account, tx, dry_run=dry_run)
    if dry_run:
        print(f"DRY_RUN — simulation passed (gas {result['gas']}), not broadcast")
        return None
    if result["status"] != 1:
        raise RuntimeError(f"flash loan tx {result['tx_hash']} reverted on-chain")
    print("Flash loan TX confirmed:", result["tx_hash"], "block", result["block_number"])
    return result["tx_hash"]


def main() -> int:
    ctx = _context()
    amount = ctx["Web3"].to_wei(float(os.getenv("FLASH_LOAN_AMOUNT_ETH", "0.01")), "ether")
    execute_flash_loan(amount, ctx["weth"], os.getenv("PROFIT_WALLET") or ctx["account"].address)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (PreflightFailed, ChainDataUnavailable, RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
