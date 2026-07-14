"""
tests/test_config.py — Unit tests for config.py module.
"""

from __future__ import annotations

import os
from typing import Optional

import pytest


class TestConfigModule:
    """Validate the _Config singleton reads env vars correctly."""

    def test_config_loads_defaults(self) -> None:
        """cfg object should exist and have expected default types."""
        from config import cfg
        assert cfg.NETWORK in ("sepolia", "mainnet")
        assert isinstance(cfg.CHAIN_ID, int)
        assert isinstance(cfg.TX_CONFIRM_TIMEOUT, int)
        assert isinstance(cfg.TRADE_SIZE_ETH, float)
        assert isinstance(cfg.DEBUG, bool)

    def test_config_rpc_url_priority(self) -> None:
        """RPC_URL takes precedence; fallback to ALCHEMY_API_KEY derivation."""
        from config import _Config

        c = _Config()
        # With explicit RPC_URL
        c.RPC_URL = "https://rpc.example.com"
        c.ALCHEMY_API_KEY = "test-key"
        assert c.get_rpc_url() == "https://rpc.example.com"

        # With only ALCHEMY_API_KEY
        c.RPC_URL = None
        assert c.get_rpc_url() == "https://eth-mainnet.g.alchemy.com/v2/test-key"

        # With nothing
        c.ALCHEMY_API_KEY = None
        assert c.get_rpc_url() is None

    def test_is_live_ready(self) -> None:
        """is_live_ready returns True only when all required fields are set."""
        from config import _Config

        c = _Config()
        c.RPC_URL = "https://rpc.example.com"
        c.PRIVATE_KEY = "0xdeadbeef"
        c.WALLET_ADDRESS = "0x1234"
        assert c.is_live_ready() is True

        c.PRIVATE_KEY = None
        assert c.is_live_ready() is False

    def test_validate_live_raises_on_missing(self) -> None:
        """validate_live should raise ValueError when variables are missing."""
        from config import _Config

        c = _Config()
        c.RPC_URL = None
        c.PRIVATE_KEY = None
        c.WALLET_ADDRESS = None
        c.ALCHEMY_API_KEY = None

        with pytest.raises(ValueError, match="Live trading requires"):
            c.validate_live()

    def test_validate_deploy_raises_without_profit_wallet(self) -> None:
        """validate_deploy should raise when PROFIT_WALLET is missing."""
        from config import _Config

        c = _Config()
        c.RPC_URL = "https://rpc.example.com"
        c.PRIVATE_KEY = "0xdeadbeef"
        c.WALLET_ADDRESS = "0x1234"
        c.PROFIT_WALLET = None

        with pytest.raises(ValueError, match="PROFIT_WALLET"):
            c.validate_deploy()

    def test_numeric_defaults_are_sane(self) -> None:
        """All numeric config fields must have positive reasonable values."""
        from config import cfg

        assert cfg.TX_CONFIRM_TIMEOUT > 0
        assert cfg.MAX_GAS_LIMIT > 0
        assert cfg.TRADE_SIZE_ETH > 0
        assert cfg.SCAN_INTERVAL > 0
        assert cfg.MIN_PROFIT_USD >= 0
        assert cfg.GAS_BUDGET_USD > 0
        assert cfg.INITIAL_USD > 0
        assert cfg.MAX_DAILY_TRADES > 0
        assert cfg.MAX_POSITION_USD > 0
        assert 0 < cfg.GAS_FEE_BUFFER < 5.0
