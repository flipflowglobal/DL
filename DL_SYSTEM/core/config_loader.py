"""
DL_SYSTEM/core/config_loader.py — Environment variable loader for DL_SYSTEM.

All DL_SYSTEM components import `Config` from here rather than reading
os.getenv() directly, keeping credential access centralised.
"""

from __future__ import annotations

import os
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

# Post-process .env to detect multiple RPC_URL entries and register them as fallbacks
try:
    _env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env")
    if os.path.exists(_env_path):
        with open(_env_path, "r", encoding="utf-8") as f:
            _rpc_urls = []
            for line in f:
                line = line.strip()
                # Skip comments or empty lines
                if not line or line.startswith("#"):
                    continue
                if line.startswith("RPC_URL="):
                    val = line.split("=", 1)[1].strip()
                    if val.startswith(('"', "'")) and val.endswith(val[0]):
                        val = val[1:-1]
                    if val and val not in _rpc_urls:
                        _rpc_urls.append(val)
            if _rpc_urls:
                os.environ["RPC_URL"] = _rpc_urls[0]
                if len(_rpc_urls) > 1:
                    existing_fallbacks = [u.strip() for u in os.getenv("RPC_FALLBACK_URLS", "").split(",") if u.strip()]
                    for u in _rpc_urls[1:]:
                        if u not in existing_fallbacks:
                            existing_fallbacks.append(u)
                    os.environ["RPC_FALLBACK_URLS"] = ",".join(existing_fallbacks)
except Exception:
    pass


class Config:
    """Centralised config for DL_SYSTEM agents and integrations."""

    # ── Blockchain ────────────────────────────────────────────────────────────
    RPC_URL:        Optional[str] = os.getenv("RPC_URL") or os.getenv("ETH_RPC")
    PRIVATE_KEY:    Optional[str] = os.getenv("PRIVATE_KEY")
    WALLET_ADDRESS: Optional[str] = os.getenv("WALLET_ADDRESS")

    # ── Quest platform credentials ────────────────────────────────────────────
    GALXE_EMAIL:      Optional[str] = os.getenv("GALXE_EMAIL")
    GALXE_PASSWORD:   Optional[str] = os.getenv("GALXE_PASSWORD")
    LAYER3_EMAIL:     Optional[str] = os.getenv("LAYER3_EMAIL")
    LAYER3_PASSWORD:  Optional[str] = os.getenv("LAYER3_PASSWORD")

    # ── Orchestration ─────────────────────────────────────────────────────────
    CYCLE_INTERVAL: int = int(os.getenv("DL_CYCLE_INTERVAL", "600"))
