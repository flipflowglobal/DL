"""
DL_SYSTEM/core/logger.py — JSON event log writer.

Appends structured event records to DL_SYSTEM/logs/logs.json.
Each record has a UTC ISO-8601 timestamp and the event payload.

The file is a JSON array (kept for compatibility with existing readers).
Writes are serialised with a lock and made atomic, and the log is capped at
``MAX_ENTRIES`` records so it cannot grow without bound.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("dl_system.logger")

_LOG_DIR = os.path.join(os.path.dirname(__file__), "..", "logs")
LOG_FILE = os.path.join(_LOG_DIR, "logs.json")
MAX_ENTRIES = int(os.getenv("DL_LOG_MAX_ENTRIES", "5000"))

_lock = threading.Lock()


def log_event(event: Any, log_file: str | None = None) -> bool:
    """
    Append *event* as a timestamped record to logs.json.

    Args:
        event:    any JSON-serialisable value (dict, list, str, …);
                  non-serialisable values are stored via ``str()``.
        log_file: override path (defaults to ``LOG_FILE``).

    Returns:
        True if the record was written.
    """
    path = log_file or LOG_FILE
    entry = {
        "time":  datetime.now(timezone.utc).isoformat(),
        "event": event,
    }

    with _lock:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                logger.warning("%s is not a JSON array — starting a new log", path)
                data = []
        except FileNotFoundError:
            data = []
        except (json.JSONDecodeError, OSError) as exc:
            # Keep the unreadable file for inspection instead of discarding it.
            backup = f"{path}.corrupt-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
            try:
                os.replace(path, backup)
                logger.error("Unreadable event log moved to %s (%s)", backup, exc)
            except OSError:
                logger.error("Unreadable event log %s: %s", path, exc)
            data = []

        data.append(entry)
        if MAX_ENTRIES > 0 and len(data) > MAX_ENTRIES:
            data = data[-MAX_ENTRIES:]

        directory = os.path.dirname(os.path.abspath(path))
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".logs-", suffix=".tmp", dir=directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=4, default=str)
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except (OSError, TypeError, ValueError) as exc:
            logger.error("Failed to write log file: %s", exc)
            return False
    return True
