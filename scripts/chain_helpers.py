"""
scripts/chain_helpers.py — Shared on-chain helpers for the root CLI tools.

Used by aave_flashloan.py, flash_loan_bot.py, compiler.py, verify_tx.py,
check_balance.py and the launcher scripts. Every helper either returns real
chain data or raises — nothing here fabricates a price, fee or receipt.

web3 is never imported at module level so the pure helpers stay importable
(and testable) on machines where web3 cannot be installed.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional


class ChainDataUnavailable(RuntimeError):
    """Raised when a required on-chain value cannot be read."""


class PreflightFailed(RuntimeError):
    """Raised when a transaction would revert or a safety precondition fails."""


# ── Display helpers ──────────────────────────────────────────────────────────

_SECRET_URL_PATTERNS = (
    # Alchemy / Infura / QuickNode style: key is the last path segment
    re.compile(r"^(https?://[^/]+/(?:v2|v3)/)([^/?#]+)(.*)$", re.IGNORECASE),
)


def mask_rpc_url(url: Optional[str]) -> str:
    """Mask the API key embedded in an RPC URL so it is safe to print."""
    if not url:
        return "NOT SET"
    for pat in _SECRET_URL_PATTERNS:
        m = pat.match(url)
        if m:
            key = m.group(2)
            shown = f"{key[:4]}…{key[-4:]}" if len(key) > 8 else "…"
            return f"{m.group(1)}{shown}{m.group(3)}"
    # Strip user:password@ credentials and query strings (often hold tokens)
    url = re.sub(r"//[^/@]+@", "//***@", url)
    url = url.split("?", 1)[0]
    return url if len(url) <= 60 else url[:57] + "…"


# ── Key safety ───────────────────────────────────────────────────────────────

def normalize_private_key(raw: str) -> str:
    """Return a 64-hex-char private key without 0x, or raise ValueError."""
    if not isinstance(raw, str):
        raise ValueError("Private key must be a string")
    key = raw.strip()
    if key[:2].lower() == "0x":
        key = key[2:]
    if not re.fullmatch(r"[0-9a-fA-F]{64}", key):
        raise ValueError("Private key must be 64 hex characters (32 bytes).")
    if int(key, 16) == 0:
        raise ValueError("Private key must not be zero.")
    # secp256k1 group order — keys >= n are invalid
    n = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
    if int(key, 16) >= n:
        raise ValueError("Private key is outside the secp256k1 curve order.")
    return key.lower()


def refuse_placeholder_key(key: str) -> None:
    """Raise if *key* is a publicly-known test key (Hardhat/Anvil default etc.)."""
    from config import is_placeholder_key
    if is_placeholder_key(key):
        raise PreflightFailed(
            "PRIVATE_KEY is a publicly-known test key (Hardhat/Anvil default or "
            "placeholder) — refusing to sign. Run setup_wallet.py for a real wallet."
        )


def hex_key(key_bytes: Any) -> str:
    """
    Hex-encode a private key without the 0x prefix, independent of the
    hexbytes version (hexbytes>=1.0 drops the 0x prefix from .hex(), older
    versions include it — slicing [2:] blindly corrupts the key on new
    versions).
    """
    raw = bytes(key_bytes)
    return raw.hex()


# ── Fees ─────────────────────────────────────────────────────────────────────

def eip1559_fee_params(
    base_fee_wei: Optional[int],
    priority_fee_wei: int,
    legacy_gas_price_wei: Optional[int] = None,
    base_fee_multiplier: int = 2,
) -> Dict[str, int]:
    """
    Build fee fields for a transaction from real chain values.

    EIP-1559 chains: maxFeePerGas = base_fee * multiplier + priority, which
    survives `multiplier`-fold base-fee growth (2x ≈ 6 full blocks).
    Pre-London chains (no baseFeePerGas): legacy gasPrice.
    """
    if priority_fee_wei < 0:
        raise ValueError("priority fee must be >= 0")
    if base_fee_wei is None:
        if legacy_gas_price_wei is None or legacy_gas_price_wei <= 0:
            raise ChainDataUnavailable("chain returned neither baseFeePerGas nor gasPrice")
        return {"gasPrice": int(legacy_gas_price_wei)}
    if base_fee_wei < 0:
        raise ValueError("base fee must be >= 0")
    return {
        "maxFeePerGas": int(base_fee_wei) * base_fee_multiplier + int(priority_fee_wei),
        "maxPriorityFeePerGas": int(priority_fee_wei),
    }


def fetch_fee_params(w3: Any) -> Dict[str, int]:
    """Read the live base fee / priority fee from the node and build fee fields."""
    try:
        block = w3.eth.get_block("latest")
    except Exception as exc:
        raise ChainDataUnavailable(f"could not read latest block: {exc}") from exc
    base_fee = block.get("baseFeePerGas") if hasattr(block, "get") else None
    if base_fee is None:
        return eip1559_fee_params(None, 0, legacy_gas_price_wei=w3.eth.gas_price)
    try:
        priority = int(w3.eth.max_priority_fee)
    except Exception:
        # Node lacks eth_maxPriorityFeePerGas — fall back to gasPrice - baseFee,
        # which is what the node itself would suggest as a tip.
        priority = max(int(w3.eth.gas_price) - int(base_fee), 0)
    return eip1559_fee_params(int(base_fee), priority)


def with_gas_margin(estimate: int, margin_pct: int = 20) -> int:
    """Pad a gas estimate by *margin_pct* percent (integer math, rounds up)."""
    if estimate <= 0:
        raise ValueError("gas estimate must be positive")
    return -(-estimate * (100 + margin_pct) // 100)


# ── Contract checks ──────────────────────────────────────────────────────────

def require_contract(w3: Any, address: str, label: str) -> None:
    """Raise PreflightFailed unless *address* has deployed bytecode."""
    try:
        code = w3.eth.get_code(address)
    except Exception as exc:
        raise ChainDataUnavailable(f"could not read code at {label} {address}: {exc}") from exc
    if not code or len(bytes(code)) == 0:
        raise PreflightFailed(
            f"{label} {address} has no contract code on this chain — "
            "a flash loan to an EOA or undeployed address always reverts."
        )


# ── Simulation + broadcast ───────────────────────────────────────────────────

def simulate_and_send(
    w3: Any,
    account: Any,
    tx: Dict[str, Any],
    *,
    dry_run: bool,
    receipt_timeout: int = 180,
) -> Dict[str, Any]:
    """
    Simulate *tx* with eth_call + eth_estimateGas against the latest block.
    If the simulation reverts, raise PreflightFailed (nothing is broadcast).
    When dry_run is False, sign, broadcast and wait for the receipt.

    Returns a dict: {"simulated": True, "gas": int, "tx_hash": str|None,
                     "status": int|None, "block_number": int|None}
    """
    call_tx = {k: v for k, v in tx.items() if k in ("from", "to", "data", "value")}
    try:
        w3.eth.call(call_tx, "latest")
        gas_est = int(w3.eth.estimate_gas(call_tx))
    except Exception as exc:
        raise PreflightFailed(f"transaction reverts in simulation: {exc}") from exc

    tx = dict(tx)
    tx["gas"] = with_gas_margin(gas_est)
    result: Dict[str, Any] = {
        "simulated": True, "gas": tx["gas"], "tx_hash": None,
        "status": None, "block_number": None,
    }
    if dry_run:
        return result

    signed = account.sign_transaction(tx)
    raw = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction")
    tx_hash = w3.eth.send_raw_transaction(raw)
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=receipt_timeout)
    h = tx_hash.hex() if hasattr(tx_hash, "hex") else str(tx_hash)
    result.update(
        tx_hash=h if h.startswith("0x") else "0x" + h,
        status=int(receipt["status"]),
        block_number=int(receipt["blockNumber"]),
    )
    return result


# ── Chainlink ETH/USD ────────────────────────────────────────────────────────

# Chainlink ETH/USD aggregator proxies (docs.chain.link/data-feeds/price-feeds/addresses).
CHAINLINK_ETH_USD_FEEDS: Dict[int, str] = {
    1:        "0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419",   # Ethereum mainnet
    42161:    "0x639Fe6ab55C921f74e7fac1ee960C0B6293ba612",   # Arbitrum One
    11155111: "0x694AA1769357215DE4FAC081bf1f309aDC325306",   # Sepolia
}

_AGGREGATOR_V3_ABI = [
    {"inputs": [], "name": "decimals",
     "outputs": [{"internalType": "uint8", "name": "", "type": "uint8"}],
     "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "latestRoundData",
     "outputs": [
         {"internalType": "uint80", "name": "roundId", "type": "uint80"},
         {"internalType": "int256", "name": "answer", "type": "int256"},
         {"internalType": "uint256", "name": "startedAt", "type": "uint256"},
         {"internalType": "uint256", "name": "updatedAt", "type": "uint256"},
         {"internalType": "uint80", "name": "answeredInRound", "type": "uint80"}],
     "stateMutability": "view", "type": "function"},
]


def decode_chainlink_answer(
    round_data: Any, decimals: int, now_ts: int, max_age_s: int = 3600,
) -> float:
    """
    Validate a Chainlink latestRoundData() tuple and return the price.

    Rejects non-positive answers, incomplete rounds (updatedAt == 0) and
    answers older than *max_age_s* (the ETH/USD heartbeat is 3600 s).
    """
    _round_id, answer, _started, updated_at, _answered = tuple(round_data)
    if updated_at == 0:
        raise ChainDataUnavailable("Chainlink round incomplete (updatedAt == 0)")
    if answer <= 0:
        raise ChainDataUnavailable(f"Chainlink returned non-positive answer {answer}")
    age = now_ts - int(updated_at)
    if age > max_age_s:
        raise ChainDataUnavailable(f"Chainlink answer is stale ({age}s old > {max_age_s}s)")
    return int(answer) / (10 ** int(decimals))


def chainlink_eth_usd(
    w3: Any, chain_id: Optional[int] = None, feed: Optional[str] = None,
    max_age_s: int = 3600,
) -> float:
    """Read ETH/USD from the Chainlink aggregator on the connected chain."""
    if chain_id is None:
        chain_id = int(w3.eth.chain_id)
    feed = feed or CHAINLINK_ETH_USD_FEEDS.get(chain_id)
    if not feed:
        raise ChainDataUnavailable(
            f"No Chainlink ETH/USD feed configured for chain {chain_id}; "
            "set CHAINLINK_ETH_USD_FEED to the aggregator proxy address."
        )
    try:
        try:
            from web3 import Web3
            feed = Web3.to_checksum_address(feed)
        except ImportError:
            pass
        agg = w3.eth.contract(address=feed, abi=_AGGREGATOR_V3_ABI)
        decimals = agg.functions.decimals().call()
        round_data = agg.functions.latestRoundData().call()
        now_ts = int(w3.eth.get_block("latest")["timestamp"])
    except Exception as exc:
        raise ChainDataUnavailable(f"Chainlink read failed at {feed}: {exc}") from exc
    return decode_chainlink_answer(round_data, decimals, now_ts, max_age_s)


def live_eth_usd(w3: Any = None) -> float:
    """
    Real ETH/USD for launchers: Chainlink on the connected chain first, then a
    direct (uncached, no-fallback) CoinGecko request. Raises if both fail —
    callers must not substitute a constant.
    """
    import os
    errors = []
    if w3 is not None:
        try:
            return chainlink_eth_usd(w3, feed=os.getenv("CHAINLINK_ETH_USD_FEED") or None)
        except ChainDataUnavailable as exc:
            errors.append(str(exc))
    try:
        import requests
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price?ids=ethereum&vs_currencies=usd",
            timeout=8,
        )
        r.raise_for_status()
        price = float(r.json()["ethereum"]["usd"])
        if price > 0:
            return price
        errors.append(f"CoinGecko returned {price}")
    except Exception as exc:
        errors.append(f"CoinGecko: {exc}")
    raise ChainDataUnavailable("ETH/USD unavailable — " + "; ".join(errors))


def require_live_eth_usd(w3: Any = None) -> float:
    """
    live_eth_usd() for launcher scripts: on failure exit with a clear message
    instead of continuing with a made-up price.
    """
    try:
        price = live_eth_usd(w3)
    except ChainDataUnavailable as exc:
        raise SystemExit(f"ERROR: {exc} — refusing to start with a guessed ETH price.")
    print(f"[price] ETH/USD = {price:,.2f} (live)")
    return price
