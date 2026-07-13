"""
engine/mainnet/rpc_retry.py — Shared RPC retry policy for chain calls.

A single dropped connection, RPC rate-limit, or transient timeout should
never kill a scan cycle or abort a trade decision. This module provides one
retry policy (exponential backoff, capped attempts) shared by every module
that talks to an RPC endpoint (AlchemyClient, UniswapV3, SushiSwap).

Retries are scoped to *transport*-level failures (connection drops, read
timeouts, DNS errors). Application-level failures — a reverted call, a bad
ABI, insufficient funds — are not retried, since retrying would not change
the outcome and would only delay a correct failure.
"""

from __future__ import annotations

import logging

import requests
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger("aureon.rpc_retry")

# Transport-level errors worth retrying. Deliberately excludes ValueError /
# ContractLogicError and friends, which indicate the call itself is wrong.
TRANSIENT_RPC_ERRORS = (
    ConnectionError,
    TimeoutError,
    OSError,
    requests.exceptions.RequestException,
)


def rpc_retry(max_attempts: int = 4, min_wait: float = 0.5, max_wait: float = 8.0):
    """
    Decorator: retry a synchronous RPC call with exponential backoff.

    Attempt timing with defaults: ~0.5s, 1s, 2s between the 4 attempts
    (capped at max_wait). Re-raises the last exception if all attempts fail
    so callers keep their existing fallback behaviour.
    """
    return retry(
        reraise=True,
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(multiplier=min_wait, max=max_wait),
        retry=retry_if_exception_type(TRANSIENT_RPC_ERRORS),
        before_sleep=before_sleep_log(logger, logging.WARNING),
    )
