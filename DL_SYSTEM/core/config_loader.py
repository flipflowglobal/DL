"""
DL_SYSTEM/core/config_loader.py — Environment variable loader for DL_SYSTEM.

All DL_SYSTEM components import `Config` from here rather than reading
os.getenv() directly, keeping credential access centralised.
"""

from __future__ import annotations

import os
from typing import List, Optional

# RPC_URL from the real process environment always wins over .env.
_RPC_URL_FROM_PROCESS_ENV = bool(os.environ.get("RPC_URL"))

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv optional: plain environment still works
    load_dotenv = None  # type: ignore[assignment]

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ENV_PATH = os.path.join(_REPO_ROOT, ".env")

if load_dotenv is not None:
    load_dotenv(_ENV_PATH if os.path.exists(_ENV_PATH) else None)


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
            elif " #" in val:
                val = val.split(" #", 1)[0].rstrip()
            if val and val not in urls:
                urls.append(val)
    return urls


# Multiple RPC_URL lines in .env: first is primary, the rest become
# RPC_FALLBACK_URLS (a process-env RPC_URL stays primary).
try:
    if os.path.exists(_ENV_PATH):
        _rpc_urls = _parse_env_rpc_urls(_ENV_PATH)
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


def _positive_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = int(raw)  # malformed value -> loud ValueError at import
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value}")
    return value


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
    CYCLE_INTERVAL: int = _positive_int("DL_CYCLE_INTERVAL", 600)
