"""
DL_SYSTEM/core/state_manager.py — Persistent task state store.

Reads and writes DL_SYSTEM/data/state.json.  The state file contains a
list of task dicts, each with at least ``id``, ``name``, ``type``, and
optionally ``last_result``.

Writes are atomic (temp file + os.replace) and serialised with a lock, and
an unreadable state file is never overwritten with an empty default — it is
left in place for manual recovery.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
from typing import Any, Optional

logger = logging.getLogger("dl_system.state_manager")

_DATA_DIR  = os.path.join(os.path.dirname(__file__), "..", "data")
STATE_FILE = os.path.join(_DATA_DIR, "state.json")

_DEFAULT_STATE: dict[str, Any] = {"tasks": []}


class StateCorruptError(RuntimeError):
    """Raised when the state file exists but cannot be parsed."""


def _atomic_write_json(path: str, data: Any) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class StateManager:
    """JSON-backed task state store."""

    def __init__(self, state_file: Optional[str] = None) -> None:
        self.state_file = state_file or STATE_FILE
        self._lock = threading.RLock()
        if not os.path.exists(self.state_file):
            self._write(copy.deepcopy(_DEFAULT_STATE))
            logger.debug("Created new state file: %s", self.state_file)

    # ── Internal I/O ──────────────────────────────────────────────────────────

    def _read_strict(self) -> dict[str, Any]:
        try:
            with open(self.state_file, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return copy.deepcopy(_DEFAULT_STATE)
        except (json.JSONDecodeError, OSError) as exc:
            raise StateCorruptError(f"state file {self.state_file} unreadable: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("tasks", []), list):
            raise StateCorruptError(f"state file {self.state_file} has invalid structure")
        data.setdefault("tasks", [])
        return data

    def _read(self) -> dict[str, Any]:
        try:
            return self._read_strict()
        except StateCorruptError as exc:
            logger.warning("%s — treating as empty (file left untouched)", exc)
            return copy.deepcopy(_DEFAULT_STATE)

    def _write(self, data: dict[str, Any]) -> None:
        with self._lock:
            _atomic_write_json(self.state_file, data)

    # ── Public API ────────────────────────────────────────────────────────────

    def load(self) -> dict[str, Any]:
        """Return the full state dict."""
        return self._read()

    def save(self, data: dict[str, Any]) -> None:
        """Overwrite the state file with *data*."""
        if not isinstance(data, dict):
            raise TypeError("state must be a dict")
        self._write(data)

    def get_tasks(self) -> list[dict[str, Any]]:
        """Return the list of task dicts."""
        return self._read().get("tasks", [])

    def update_task(self, task_id: str, result: Any) -> bool:
        """
        Persist *result* on the task matching *task_id*.

        Returns True if the task was found and updated. Nothing is written
        when the task is unknown or the state file is corrupt (so a corrupt
        file is never replaced by an empty task list).
        """
        with self._lock:
            try:
                data = self._read_strict()
            except StateCorruptError as exc:
                logger.error("update_task(%s) skipped: %s", task_id, exc)
                return False
            for task in data.get("tasks", []):
                if isinstance(task, dict) and task.get("id") == task_id:
                    task["last_result"] = result
                    self._write(data)
                    return True
        logger.warning("update_task: task_id '%s' not found", task_id)
        return False
