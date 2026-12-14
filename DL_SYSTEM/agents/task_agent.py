"""DL_SYSTEM/agents/task_agent.py — Dispatch a task dict to its platform integration."""

from __future__ import annotations

from typing import Any, Callable, Dict

from ..integrations.galxe import run_galxe_task
from ..integrations.layer3 import run_layer3_task

HANDLERS: Dict[str, Callable[[dict], Dict[str, Any]]] = {
    "galxe": run_galxe_task,
    "layer3": run_layer3_task,
}


class TaskAgent:
    def __init__(self, handlers: Dict[str, Callable[[dict], Dict[str, Any]]] | None = None):
        self.handlers = dict(HANDLERS if handlers is None else handlers)

    def execute(self, task: dict) -> Dict[str, Any]:
        task_type = task.get("type") if isinstance(task, dict) else None
        handler = self.handlers.get(task_type)
        if handler is None:
            return {"status": "error", "error": f"unsupported task type: {task_type!r}"}
        return handler(task)
