"""
DL_SYSTEM/core/orchestrator.py — Runs one execution cycle over all tasks
in the state store, logging and persisting each task's result.

A failure in one task is recorded as that task's result and never aborts
the rest of the cycle.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from ..agents.task_agent import TaskAgent
from .state_manager import StateManager
from .logger import log_event

logger = logging.getLogger("dl_system.orchestrator")


class Orchestrator:
    def __init__(self, state: StateManager | None = None, task_agent: TaskAgent | None = None):
        self.state = state or StateManager()
        self.task_agent = task_agent or TaskAgent()

    def run_cycle(self) -> List[Dict[str, Any]]:
        """Execute every task once; return [{task, result}, ...]."""
        tasks = self.state.get_tasks()
        logger.info("DL_SYSTEM cycle starting (%d tasks)", len(tasks))
        outcomes: List[Dict[str, Any]] = []

        for task in tasks:
            if not isinstance(task, dict):
                logger.warning("Skipping malformed task entry: %r", task)
                continue
            name = task.get("name") or task.get("id") or "<unnamed>"
            logger.info("Executing task: %s", name)
            try:
                result = self.task_agent.execute(task)
            except Exception as exc:  # noqa: BLE001 — isolate task failures
                logger.error("Task %s raised: %s", name, exc)
                result = {"status": "error", "error": str(exc)}

            log_event({"task": name, "result": result})
            if task.get("id") is not None:
                self.state.update_task(task["id"], result)
            outcomes.append({"task": name, "result": result})

        logger.info("DL_SYSTEM cycle complete")
        return outcomes
