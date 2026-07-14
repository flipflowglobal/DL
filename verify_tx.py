#!/usr/bin/env python3
"""
verify_tx.py — Fetch and verify on-chain transaction receipt/status.

Usage:
    python verify_tx.py <TX_HASH> [RPC_URL]
"""

import os
import sys
from dotenv import load_dotenv
from web3 import Web3

# Colors
_BOLD  = "\033[1m"
_GREEN = "\033[92m"
_RED   = "\033[91m"
_RESET = "\033[0m"

def _c(text: str, colour: str) -> str:
    if not sys.stdout.isatty():
        return text
    return f"{colour}{text}{_RESET}"

def main():
    load_dotenv()
    
    if len(sys.argv) < 2:
        print("Usage: python verify_tx.py <TX_HASH> [RPC_URL]")
        sys.exit(1)
        
    tx_hash = sys.argv[1]
    
    # Try to get RPC_URL from argument or env
    rpc_url = sys.argv[2] if len(sys.argv) > 2 else os.getenv("RPC_URL")
    
    if not rpc_url:
        print("Error: RPC_URL not specified as argument and not found in .env")
        sys.exit(1)
        
    print(f"Connecting to RPC: {rpc_url}")
    w3 = Web3(Web3.HTTPProvider(rpc_url))
    
    if not w3.is_connected():
        print("Error: Failed to connect to Ethereum network.")
        sys.exit(1)
        
    print(f"Connected. Chain ID: {w3.eth.chain_id}")
    
    try:
        # Fetch transaction details
        tx = w3.eth.get_transaction(tx_hash)
        # Fetch transaction receipt
        receipt = w3.eth.get_transaction_receipt(tx_hash)
    except Exception as e:
        print(f"Error fetching transaction: {e}")
        sys.exit(1)
        
    is_success = receipt.get('status') == 1
    status_str = _c("SUCCESS", _GREEN) if is_success else _c("REVERTED", _RED)
    value_eth = w3.from_wei(tx['value'], 'ether')
    
    gas_price = receipt.get('effectiveGasPrice', tx.get('gasPrice', 0))
    gas_fee = w3.from_wei(receipt['gasUsed'] * gas_price, 'ether')
    
    print("\n" + _c("==================================================", _BOLD))
    print(_c("           ON-CHAIN TRANSACTION VERIFICATION      ", _BOLD))
    print(_c("==================================================", _BOLD))
    print(f"  Transaction Hash : {tx_hash}")
    print(f"  Status           : {status_str}")
    print(f"  Block Number     : {receipt['blockNumber']}")
    print(f"  From             : {tx['from']}")
    print(f"  To               : {tx['to']}")
    print(f"  Value            : {value_eth} ETH")
    print(f"  Gas Limit        : {tx['gas']}")
    print(f"  Gas Used         : {receipt['gasUsed']}")
    print(f"  Gas Price        : {w3.from_wei(gas_price, 'gwei'):.4f} Gwei")
    print(f"  Transaction Fee  : {gas_fee:.6f} ETH")
    print(f"  Logs Generated   : {len(receipt.get('logs', []))}")
    print(_c("==================================================", _BOLD) + "\n")

if __name__ == "__main__":
    main()
