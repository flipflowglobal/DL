"""
config.py — Centralised environment-variable loader for all AUREON components.

Import anywhere you need run-time config:

    from config import cfg
    print(cfg.RPC_URL)
"""

from __future__ import annotations

import math
import os
from typing import List, Optional

# Was RPC_URL set in the real process environment (shell / systemd / docker)
# before .env is loaded? Real environment always wins over .env.
_RPC_URL_FROM_PROCESS_ENV = bool(os.environ.get("RPC_URL"))

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv optional: plain environment still works
    load_dotenv = None  # type: ignore[assignment]

if load_dotenv is not None:
    load_dotenv()


def _parse_env_rpc_urls(env_path: str) -> List[str]:
    """Return every distinct RPC_URL value in *env_path*, in file order."""
    urls: List[str] = []
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            if not line.startswith("RPC_URL="):
                continue
            val = line.split("=", 1)[1].strip()
            if len(val) >= 2 and val[0] in ('"', "'") and val.endswith(val[0]):
                val = val[1:-1]
            elif " #" in val:  # strip trailing inline comment on unquoted value
                val = val.split(" #", 1)[0].rstrip()
            if val and val not in urls:
                urls.append(val)
    return urls


# Post-process .env to detect multiple RPC_URL entries: the first one is the
# primary endpoint, the rest are registered as RPC_FALLBACK_URLS. An RPC_URL
# given in the real process environment stays primary and every .env entry
# becomes a fallback.
try:
    _env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(_env_path):
        _rpc_urls = _parse_env_rpc_urls(_env_path)
        if _rpc_urls:
            if _RPC_URL_FROM_PROCESS_ENV:
                _primary = os.environ["RPC_URL"]
                _extra = [u for u in _rpc_urls if u != _primary]
            else:
                os.environ["RPC_URL"] = _rpc_urls[0]
                _extra = _rpc_urls[1:]
            if _extra:
                existing_fallbacks = [
                    u.strip() for u in os.getenv("RPC_FALLBACK_URLS", "").split(",") if u.strip()
                ]
                for u in _extra:
                    if u not in existing_fallbacks:
                        existing_fallbacks.append(u)
                os.environ["RPC_FALLBACK_URLS"] = ",".join(existing_fallbacks)
except OSError:
    pass

# Private keys that are publicly known (Hardhat/Anvil/Ganache default test
# accounts, or an all-zero/all-f placeholder). Using one of these on mainnet
# means anything sent to the wallet is instantly drainable by anyone —
# treat it exactly like an unset key.
_KNOWN_TEST_PRIVATE_KEYS = {
    "ac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",  # Hardhat #0
    "59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",  # Hardhat #1
    "5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a",  # Hardhat #2
    "7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6",  # Hardhat #3
    "47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a",  # Hardhat #4
    "8b3a350cf5c34c9194ca85829a2df0ec3153be0318b5e2d3348e872092edffba",  # Hardhat #5
    "92db14e403b83dfe3df233f83dfa3a0d7096f21ca9b0d6d6b8d88b2b4ec1564e",  # Hardhat #6
    "4bbbf85ce3377467afe5d46f804f221813b2bb87f24d81f60f1fcdbf7cbf4356",  # Hardhat #7
    "dbda1821b80551c9d65939329250298aa3472ba22feea921c0cf5d620ea67b97",  # Hardhat #8
    "2a871d0798f97d79848a013d4936a73bf4cc922c825d33c1cf7073dff6d409c6",  # Hardhat #9
    "0000000000000000000000000000000000000000000000000000000000000001",
    "0" * 64,
    "f" * 64,
}


def is_placeholder_key(key: str) -> bool:
    """True if *key* is a publicly-known test / placeholder private key."""
    if not isinstance(key, str):
        return False
    normalized = key.strip().lower().removeprefix("0x")
    return normalized in _KNOWN_TEST_PRIVATE_KEYS


def _safe_float(val: Optional[str], default: float) -> float:
    if val is None:
        return default
    # Replace common typos like letter 'o' or 'O' with '0'
    cleaned = val.strip().lower().replace("o", "0")
    try:
        parsed = float(cleaned)
    except ValueError:
        return default
    # nan / inf would silently disable every comparison-based limit
    return parsed if math.isfinite(parsed) else default


class _Config:
    # ── Ethereum / blockchain ─────────────────────────────────────────────────
    RPC_URL:        Optional[str] = os.getenv("RPC_URL") or os.getenv("ETH_RPC")
    PRIVATE_KEY:    Optional[str] = os.getenv("PRIVATE_KEY")
    WALLET_ADDRESS: Optional[str] = os.getenv("WALLET_ADDRESS")
    PROFIT_WALLET:  Optional[str] = os.getenv("PROFIT_WALLET")
    NETWORK:        str           = os.getenv("NETWORK", "sepolia")   # "mainnet" | "sepolia"

    # ── Alchemy-specific ──────────────────────────────────────────────────────
    # ALCHEMY_API_KEY is an alternative to a full RPC_URL.
    # If set and RPC_URL is empty, RPC_URL is derived automatically.
    ALCHEMY_API_KEY: Optional[str] = os.getenv("ALCHEMY_API_KEY")
    CHAIN_ID:        int           = int(os.getenv("CHAIN_ID", "1"))   # 1 = mainnet

    # ── Transaction confirmation ──────────────────────────────────────────────
    TX_CONFIRM_TIMEOUT: int   = int(os.getenv("TX_CONFIRM_TIMEOUT",  "120"))
    TX_BUMP_TIMEOUT:    int   = int(os.getenv("TX_BUMP_TIMEOUT",     "45"))
    MAX_GAS_LIMIT:      int   = int(os.getenv("MAX_GAS_LIMIT",       "500000"))
    GAS_FEE_BUFFER:     float = _safe_float(os.getenv("GAS_FEE_BUFFER_MULTIPLIER"), 1.15)

    # ── Trading parameters ────────────────────────────────────────────────────
    TRADE_SIZE_ETH:   float = _safe_float(os.getenv("TRADE_SIZE_ETH"),   0.05)
    SCAN_INTERVAL:    int   = int(os.getenv("SCAN_INTERVAL",      "30"))
    MIN_PROFIT_USD:   float = _safe_float(os.getenv("MIN_PROFIT_USD"),   0.01)  # as low as 1 cent
    GAS_BUDGET_USD:   float = _safe_float(os.getenv("GAS_BUDGET_USD"),   5.0)
    INITIAL_USD:      float = _safe_float(os.getenv("INITIAL_USD"),      10000.0)
    MAX_DAILY_TRADES: int   = int(os.getenv("MAX_DAILY_TRADES",   "20"))
    MAX_POSITION_USD: float = _safe_float(os.getenv("MAX_POSITION_USD"), 2000.0)

    # ── Flash loan parameters ──────────────────────────────────────────────────
    FLASH_LOAN_AMOUNT_ETH: float = _safe_float(os.getenv("FLASH_LOAN_AMOUNT_ETH"), 1.0)
    FLASH_LOAN_MIN_USD:    float = _safe_float(os.getenv("FLASH_LOAN_MIN_USD"),    50000.0)   # $50,000 minimum
    FLASH_LOAN_MAX_USD:    float = _safe_float(os.getenv("FLASH_LOAN_MAX_USD"),    500000000.0)  # $500M maximum

    # ── Strategy ──────────────────────────────────────────────────────────────
    STRATEGY_WINDOW:    int   = int(os.getenv("STRATEGY_WINDOW",    "12"))
    STRATEGY_THRESHOLD: float = _safe_float(os.getenv("STRATEGY_THRESHOLD"), 0.015)

    # ── Rust sidecar ports ────────────────────────────────────────────────────
    DEX_ORACLE_PORT: int = int(os.getenv("DEX_ORACLE_PORT", "9001"))
    TX_ENGINE_PORT:  int = int(os.getenv("TX_ENGINE_PORT",  "9002"))

    # ── DL_SYSTEM quest credentials ───────────────────────────────────────────
    GALXE_EMAIL:     Optional[str] = os.getenv("GALXE_EMAIL")
    GALXE_PASSWORD:  Optional[str] = os.getenv("GALXE_PASSWORD")
    LAYER3_EMAIL:    Optional[str] = os.getenv("LAYER3_EMAIL")
    LAYER3_PASSWORD: Optional[str] = os.getenv("LAYER3_PASSWORD")

    # ── Runtime ───────────────────────────────────────────────────────────────
    DEBUG: bool = os.getenv("DEBUG", "false").lower() in ("1", "true", "yes")

    # ── Derived helpers ───────────────────────────────────────────────────────

    def is_live_ready(self) -> bool:
        """Return True if all variables required for live trading are set."""
        rpc = self.RPC_URL or (
            f"https://eth-mainnet.g.alchemy.com/v2/{self.ALCHEMY_API_KEY}"
            if self.ALCHEMY_API_KEY else None
        )
        return bool(rpc and self.PRIVATE_KEY and self.WALLET_ADDRESS)

    def get_rpc_url(self) -> Optional[str]:
        """
        Return the effective RPC URL.

        Priority:
          1. RPC_URL env var (explicit full URL)
          2. ETH_RPC env var (alias)
          3. Derived from ALCHEMY_API_KEY: https://eth-mainnet.g.alchemy.com/v2/KEY
        """
        if self.RPC_URL:
            return self.RPC_URL
        if self.ALCHEMY_API_KEY:
            return f"https://eth-mainnet.g.alchemy.com/v2/{self.ALCHEMY_API_KEY}"
        return None

    def validate_live(self) -> None:
        """Raise ValueError listing every missing variable for live trading."""
        missing = []
        if not self.get_rpc_url():
            missing.append("RPC_URL (or ALCHEMY_API_KEY)")
        if not self.PRIVATE_KEY:
            missing.append("PRIVATE_KEY")
        if not self.WALLET_ADDRESS:
            missing.append("WALLET_ADDRESS")
        if missing:
            raise ValueError(
                f"Live trading requires these .env variables: {', '.join(missing)}\n"
                "Run `python setup_wallet.py` to create a wallet and patch .env.\n"
                "Get a free Alchemy API key at https://www.alchemy.com"
            )
        if self.PRIVATE_KEY and is_placeholder_key(self.PRIVATE_KEY):
            raise ValueError(
                "PRIVATE_KEY is a publicly-known test key (Hardhat/Anvil default "
                "or an all-zero/all-f placeholder). Anything sent to this wallet "
                "is instantly stealable. Run `python setup_wallet.py` to generate "
                "a real wallet before enabling live trading."
            )

    def validate_deploy(self) -> None:
        """Raise ValueError if variables required for contract deployment are absent."""
        self.validate_live()
        if not self.PROFIT_WALLET:
            raise ValueError(
                "PROFIT_WALLET must be set in .env before deploying flash-loan contracts."
            )

    def validate_flash_loan_amount(self, amount_usd: float) -> None:
        """
        Raise ValueError if the flash loan amount is outside allowed bounds.

        Args:
            amount_usd: Flash loan amount in USD equivalent.

        Bounds:
            Minimum: $50,000 (FLASH_LOAN_MIN_USD)
            Maximum: $500,000,000 (FLASH_LOAN_MAX_USD)
        """
        if amount_usd < self.FLASH_LOAN_MIN_USD:
            raise ValueError(
                f"Flash loan amount ${amount_usd:,.2f} is below minimum "
                f"${self.FLASH_LOAN_MIN_USD:,.2f}. "
                f"Aave V3 requires at least $50,000 equivalent."
            )
        if amount_usd > self.FLASH_LOAN_MAX_USD:
            raise ValueError(
                f"Flash loan amount ${amount_usd:,.2f} exceeds maximum "
                f"${self.FLASH_LOAN_MAX_USD:,.2f}."
            )

    def flash_loan_amount_eth(self, eth_price: float) -> float:
        """
        Convert FLASH_LOAN_AMOUNT_ETH to USD equivalent.

        Args:
            eth_price: Current ETH/USD price.

        Returns:
            Flash loan amount in USD.
        """
        return self.FLASH_LOAN_AMOUNT_ETH * eth_price


cfg = _Config()
