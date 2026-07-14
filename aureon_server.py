"""
aureon_server.py — Aureon agent server (monitoring, execution, analysis).

Provides a FastAPI server with background worker tasks, an agent registry,
and a task queue.  Exposes REST endpoints to create agents and submit tasks.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
import platform
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, Any
from enum import Enum

logger = logging.getLogger("aureon.server")

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

import httpx

from fastapi import FastAPI
from pydantic import BaseModel
import uvicorn


# ---------------- CONFIG ----------------

class Config:
    HOST = "0.0.0.0"
    PORT = 8010
    MAX_WORKERS = 3
    DATA_DIR = Path.home() / ".aureon"


Config.DATA_DIR.mkdir(exist_ok=True)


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
    payload: Dict[str, Any] = {}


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
        self.id = str(uuid.uuid4())[:8]
        self.name = name
        self.type = agent_type
        self.status = AgentStatus.IDLE
        self.created = datetime.now()


# ---------------- ORCHESTRATOR ----------------

class Orchestrator:
    def __init__(self) -> None:
        self.agents: Dict[str, Agent] = {}
        self.task_queue: asyncio.Queue[TaskRequest] = asyncio.Queue()

    async def worker(self) -> None:
        while True:
            task = await self.task_queue.get()
            await self.execute_task(task)
            self.task_queue.task_done()

    def create_agent(self, config: AgentConfig) -> Agent:
        agent = Agent(config.name, config.agent_type)
        self.agents[agent.id] = agent
        return agent

    def list_agents(self) -> list[Agent]:
        return list(self.agents.values())

    async def execute_task(self, task: TaskRequest) -> None:
        agent = self.agents.get(task.agent_id)
        if not agent:
            return

        agent.status = AgentStatus.RUNNING
        try:
            if agent.type == AgentType.MONITOR:
                result = monitor_system()
            elif agent.type == AgentType.FILE_MANAGER:
                result = file_manager(task)
            elif agent.type == AgentType.EXECUTOR:
                result = await fetch_url(task.payload["url"])
            elif agent.type == AgentType.ANALYZER:
                result = analyze_text(task.payload["text"])
            else:
                result = {"status": "unknown"}
            logger.info("Task result: %s", result)
        except Exception as e:
            logger.error("Task error: %s", e)
        agent.status = AgentStatus.IDLE


# ---------------- FUNCTIONS ----------------

def monitor_system() -> Dict[str, Any]:
    if not _PSUTIL:
        return {"error": "psutil not installed", "timestamp": datetime.now().isoformat()}
    return {
        "cpu_percent": psutil.cpu_percent(),
        "memory_percent": psutil.virtual_memory().percent,
        "timestamp": datetime.now().isoformat(),
    }


def file_manager(task: TaskRequest) -> Dict[str, Any] | list[str]:
    action = task.payload.get("action")
    if action == "list":
        path = task.payload.get("path", ".")
        # Restrict to project directory — prevent path traversal
        base = Path(__file__).resolve().parent
        target = (base / path).resolve()
        if not str(target).startswith(str(base)):
            return {"error": "access denied — path outside project directory"}
        return [str(p) for p in target.glob("*")]
    return {"status": "unknown"}


async def fetch_url(url: str) -> Dict[str, Any]:
    """Fetch a URL with SSRF protection — blocks private/internal IPs."""
    import ipaddress
    from urllib.parse import urlparse
    import socket as _socket
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return {"error": "only http/https URLs allowed"}
        hostname = parsed.hostname
        if not hostname:
            return {"error": "invalid URL"}
        try:
            ip = ipaddress.ip_address(_socket.gethostbyname(hostname))
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                return {"error": "access to private/internal URLs denied"}
        except _socket.gaierror:
            return {"error": "could not resolve hostname"}
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            r = await client.get(url)
        return {"status": r.status_code, "size": len(r.text)}
    except Exception as e:
        return {"error": str(e)}


def analyze_text(text: str) -> Dict[str, Any]:
    try:
        import httpx as _httpx
        r = _httpx.post(
            "http://localhost:11434/api/generate",
            json={"model": "llama3", "prompt": text},
            timeout=10,
        )
        return r.json()
    except Exception:
        return {"ai": "ollama not running"}


# ---------------- SCHEDULER ----------------

async def scheduler() -> None:
    while True:
        for agent in orchestrator.agents.values():
            if agent.type == AgentType.MONITOR:
                await orchestrator.task_queue.put(
                    TaskRequest(agent_id=agent.id, task_type="monitor", payload={})
                )
        await asyncio.sleep(10)


# ---------------- FASTAPI ----------------

orchestrator = Orchestrator()
_worker_tasks: list[asyncio.Task] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _worker_tasks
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


app = FastAPI(title="Aureon Agent System", lifespan=lifespan)


@app.get("/")
def root() -> Dict[str, Any]:
    return {"status": "running", "device": device_info()}


@app.get("/agents")
def list_agents() -> list[Agent]:
    return orchestrator.list_agents()


@app.post("/agents")
def create_agent(config: AgentConfig) -> Dict[str, str]:
    agent = orchestrator.create_agent(config)
    return {"agent_id": agent.id, "name": agent.name, "type": agent.type}


@app.post("/tasks")
async def add_task(task: TaskRequest) -> Dict[str, bool]:
    await orchestrator.task_queue.put(task)
    return {"queued": True}


# ---------------- MAIN ----------------

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logger.info("AUREON SERVER STARTING on %s:%d", Config.HOST, Config.PORT)
    uvicorn.run(app, host=Config.HOST, port=Config.PORT)
