"""
aureon_server.py — Aureon agent server (monitoring, execution, analysis).

Provides a FastAPI server with background worker tasks, an agent registry,
and a task queue.  Exposes REST endpoints to create agents, submit tasks,
and read back task results.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import platform
import socket
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

logger = logging.getLogger("aureon.server")

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

import httpx

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import uvicorn


# ---------------- CONFIG ----------------

class Config:
    HOST = os.getenv("AUREON_SERVER_HOST", "0.0.0.0")
    PORT = int(os.getenv("AUREON_SERVER_PORT", "8010"))
    MAX_WORKERS = 3
    MONITOR_INTERVAL_S = 10.0
    MAX_TASK_RESULTS = 1000          # completed task results kept in memory
    MAX_QUEUE = 1000                 # back-pressure for /tasks
    OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
    OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3")
    PROJECT_DIR = Path(__file__).resolve().parent
    DATA_DIR = Path.home() / ".aureon"


Config.DATA_DIR.mkdir(parents=True, exist_ok=True)


# ---------------- MODELS ----------------

class AgentType(str, Enum):
    MONITOR = "monitor"
    EXECUTOR = "executor"
    ANALYZER = "analyzer"
    FILE_MANAGER = "file_manager"


class AgentStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    ERROR = "error"


class AgentConfig(BaseModel):
    name: str
    agent_type: AgentType


class TaskRequest(BaseModel):
    agent_id: str
    task_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)


# ---------------- DEVICE INFO ----------------

def device_info() -> Dict[str, str]:
    return {
        "platform": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
    }


# ---------------- AGENT ----------------

class Agent:
    def __init__(self, name: str, agent_type: AgentType) -> None:
        self.id = uuid.uuid4().hex[:8]
        self.name = name
        self.type = agent_type
        self.status = AgentStatus.IDLE
        self.created = datetime.now(timezone.utc)
        self.active_tasks = 0
        self.last_error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type.value,
            "status": self.status.value,
            "created": self.created.isoformat(),
            "active_tasks": self.active_tasks,
            "last_error": self.last_error,
        }


# ---------------- ORCHESTRATOR ----------------

class Orchestrator:
    def __init__(self) -> None:
        self.agents: Dict[str, Agent] = {}
        self._queue: Optional[asyncio.Queue] = None
        # task_id -> record; bounded, oldest evicted first
        self.tasks: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()

    @property
    def task_queue(self) -> asyncio.Queue:
        # Created lazily so it binds to the running event loop.
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=Config.MAX_QUEUE)
        return self._queue

    def _remember(self, task_id: str, record: Dict[str, Any]) -> None:
        self.tasks[task_id] = record
        self.tasks.move_to_end(task_id)
        while len(self.tasks) > Config.MAX_TASK_RESULTS:
            self.tasks.popitem(last=False)

    def submit(self, task: TaskRequest) -> str:
        """Queue *task*; raise KeyError for unknown agent, asyncio.QueueFull if saturated."""
        if task.agent_id not in self.agents:
            raise KeyError(task.agent_id)
        task_id = uuid.uuid4().hex
        self.task_queue.put_nowait((task_id, task))
        self._remember(task_id, {
            "task_id": task_id, "agent_id": task.agent_id, "task_type": task.task_type,
            "status": "queued", "result": None, "error": None,
            "queued_at": datetime.now(timezone.utc).isoformat(),
        })
        return task_id

    async def worker(self) -> None:
        while True:
            task_id, task = await self.task_queue.get()
            try:
                await self.execute_task(task_id, task)
            finally:
                self.task_queue.task_done()

    def create_agent(self, config: AgentConfig) -> Agent:
        agent = Agent(config.name, config.agent_type)
        self.agents[agent.id] = agent
        return agent

    def list_agents(self) -> list[Agent]:
        return list(self.agents.values())

    async def run_for_agent(self, agent: Agent, task: TaskRequest) -> Any:
        if agent.type == AgentType.MONITOR:
            return await asyncio.to_thread(monitor_system)
        if agent.type == AgentType.FILE_MANAGER:
            return await asyncio.to_thread(file_manager, task)
        if agent.type == AgentType.EXECUTOR:
            url = task.payload.get("url")
            if not url:
                raise ValueError("payload.url is required for executor tasks")
            return await fetch_url(url)
        if agent.type == AgentType.ANALYZER:
            text = task.payload.get("text")
            if not text:
                raise ValueError("payload.text is required for analyzer tasks")
            return await analyze_text_async(text)
        raise ValueError(f"unsupported agent type {agent.type!r}")

    async def execute_task(self, task_id: str, task: TaskRequest) -> None:
        record = self.tasks.get(task_id) or {"task_id": task_id, "agent_id": task.agent_id}
        agent = self.agents.get(task.agent_id)
        if not agent:
            record.update(status="error", error=f"agent {task.agent_id} not found")
            self._remember(task_id, record)
            return

        agent.active_tasks += 1
        agent.status = AgentStatus.RUNNING
        record["status"] = "running"
        try:
            result = await self.run_for_agent(agent, task)
            failed = isinstance(result, dict) and "error" in result
            record.update(
                status="error" if failed else "done",
                result=result,
                error=result.get("error") if failed else None,
            )
            agent.last_error = record["error"]
            logger.info("Task %s (%s) %s", task_id, agent.type.value, record["status"])
        except Exception as e:  # noqa: BLE001 — record, never kill the worker
            logger.error("Task %s error: %s", task_id, e)
            record.update(status="error", error=str(e))
            agent.last_error = str(e)
        finally:
            record["finished_at"] = datetime.now(timezone.utc).isoformat()
            self._remember(task_id, record)
            agent.active_tasks -= 1
            if agent.active_tasks == 0:
                agent.status = AgentStatus.ERROR if record["status"] == "error" else AgentStatus.IDLE


# ---------------- FUNCTIONS ----------------

def monitor_system() -> Dict[str, Any]:
    if not _PSUTIL:
        return {"error": "psutil not installed", "timestamp": datetime.now(timezone.utc).isoformat()}
    return {
        # a non-zero interval is required: the first interval=None call
        # always returns a meaningless 0.0
        "cpu_percent": psutil.cpu_percent(interval=0.5),
        "memory_percent": psutil.virtual_memory().percent,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def file_manager(task: TaskRequest) -> Dict[str, Any] | list[str]:
    action = task.payload.get("action")
    if action == "list":
        path = task.payload.get("path", ".")
        # Restrict to project directory — prevent path traversal
        base = Config.PROJECT_DIR
        target = (base / path).resolve()
        if target != base and not target.is_relative_to(base):
            return {"error": "access denied — path outside project directory"}
        if not target.is_dir():
            return {"error": f"not a directory: {path}"}
        return sorted(str(p.relative_to(base)) for p in target.iterdir())
    return {"error": f"unsupported file_manager action: {action!r}"}


def _host_is_public(hostname: str) -> bool:
    """True only if every address *hostname* resolves to is globally routable."""
    infos = socket.getaddrinfo(hostname, None)
    addrs = {info[4][0] for info in infos}
    if not addrs:
        return False
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%", 1)[0])
        if not ip.is_global or ip.is_multicast:
            return False
    return True


async def fetch_url(url: str) -> Dict[str, Any]:
    """Fetch a URL with SSRF protection — blocks non-public addresses."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return {"error": "only http/https URLs allowed"}
        hostname = parsed.hostname
        if not hostname:
            return {"error": "invalid URL"}
        try:
            public = await asyncio.to_thread(_host_is_public, hostname)
        except socket.gaierror:
            return {"error": "could not resolve hostname"}
        if not public:
            return {"error": "access to private/internal URLs denied"}
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            r = await client.get(url)
        return {"status": r.status_code, "size": len(r.content)}
    except Exception as e:
        return {"error": str(e)}


def analyze_text(text: str) -> Dict[str, Any]:
    """Run *text* through a local Ollama model (blocking)."""
    try:
        r = httpx.post(
            f"{Config.OLLAMA_URL}/api/generate",
            # stream=False: the default is NDJSON streaming, which .json() cannot parse
            json={"model": Config.OLLAMA_MODEL, "prompt": text, "stream": False},
            timeout=120,
        )
        r.raise_for_status()
        data = r.json()
        return {"model": data.get("model", Config.OLLAMA_MODEL), "response": data.get("response")}
    except httpx.ConnectError:
        return {"error": f"ollama not reachable at {Config.OLLAMA_URL}"}
    except Exception as e:
        return {"error": f"ollama request failed: {e}"}


async def analyze_text_async(text: str) -> Dict[str, Any]:
    return await asyncio.to_thread(analyze_text, text)


# ---------------- SCHEDULER ----------------

async def scheduler() -> None:
    while True:
        for agent in list(orchestrator.agents.values()):
            if agent.type == AgentType.MONITOR and agent.active_tasks == 0:
                try:
                    orchestrator.submit(
                        TaskRequest(agent_id=agent.id, task_type="monitor", payload={})
                    )
                except asyncio.QueueFull:
                    logger.warning("Task queue full — skipping scheduled monitor run")
        await asyncio.sleep(Config.MONITOR_INTERVAL_S)


# ---------------- FASTAPI ----------------

orchestrator = Orchestrator()
_worker_tasks: list[asyncio.Task] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    for _ in range(Config.MAX_WORKERS):
        _worker_tasks.append(asyncio.create_task(orchestrator.worker()))
    _scheduler_task = asyncio.create_task(scheduler())
    yield
    # Cancel all background tasks on shutdown
    for t in _worker_tasks:
        t.cancel()
    _scheduler_task.cancel()
    # Wait for tasks to finish cancellation
    await asyncio.gather(*_worker_tasks, _scheduler_task, return_exceptions=True)
    _worker_tasks.clear()


app = FastAPI(title="Aureon Agent System", lifespan=lifespan)


@app.get("/")
def root() -> Dict[str, Any]:
    return {"status": "running", "device": device_info()}


@app.get("/agents")
def list_agents() -> List[Dict[str, Any]]:
    return [a.to_dict() for a in orchestrator.list_agents()]


@app.post("/agents")
def create_agent(config: AgentConfig) -> Dict[str, str]:
    agent = orchestrator.create_agent(config)
    return {"agent_id": agent.id, "name": agent.name, "type": agent.type.value}


@app.post("/tasks", status_code=202)
async def add_task(task: TaskRequest) -> Dict[str, Any]:
    try:
        task_id = orchestrator.submit(task)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"agent {task.agent_id!r} not found")
    except asyncio.QueueFull:
        raise HTTPException(status_code=503, detail="task queue full")
    return {"queued": True, "task_id": task_id}


@app.get("/tasks/{task_id}")
def get_task(task_id: str) -> Dict[str, Any]:
    record = orchestrator.tasks.get(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail="task not found (unknown or evicted)")
    return record


# ---------------- MAIN ----------------

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logger.info("AUREON SERVER STARTING on %s:%d", Config.HOST, Config.PORT)
    uvicorn.run(app, host=Config.HOST, port=Config.PORT)
