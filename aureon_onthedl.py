"""
aureon_onthedl.py — Multi-chain OnTheDL agent server.

Agents of five kinds run tasks through a FastAPI interface backed by
async background workers:

  monitor      — host CPU / memory / disk usage (psutil)
  file_manager — list files inside the project directory (no traversal)
  blockchain   — new wallets and balance queries (shared with
                 blockchain_aureon.blockchain_task: Ethereum, BSC, Solana)
  executor     — fetch a public http(s) URL (SSRF-guarded)
  analyzer     — basic text statistics

POST /tasks returns a task_id; GET /tasks/{task_id} returns the result once.
Private keys from new_wallet are never logged or retained server-side.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
from contextlib import asynccontextmanager
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

logger = logging.getLogger("aureon.onthedl")

from dotenv import load_dotenv

load_dotenv(".env")

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

import blockchain_aureon
from blockchain_aureon import Agent, TaskRequest, blockchain_task

# ---------------- CONFIG ----------------
DATA_DIR = Path.home() / ".aureon_onthedl"
DATA_DIR.mkdir(exist_ok=True)

PROJECT_DIR = Path(__file__).resolve().parent
FETCH_MAX_BYTES = int(os.getenv("ONTHEDL_FETCH_MAX_BYTES", str(5 * 1024 * 1024)))


# ---------------- AGENT SYSTEM ----------------
class AgentType(str, Enum):
    MONITOR = "monitor"
    FILE_MANAGER = "file_manager"
    BLOCKCHAIN = "blockchain"
    EXECUTOR = "executor"
    ANALYZER = "analyzer"


class AgentConfig(BaseModel):
    name: str
    agent_type: AgentType


class Orchestrator(blockchain_aureon.Orchestrator):
    """Same queue / result store as blockchain_aureon, more agent kinds."""

    async def dispatch(self, agent: Agent, task: TaskRequest) -> Dict[str, Any]:
        t = agent.type
        if t == AgentType.MONITOR:
            return await asyncio.to_thread(monitor_system)
        if t == AgentType.FILE_MANAGER:
            return await asyncio.to_thread(file_manager, task.payload)
        if t == AgentType.BLOCKCHAIN:
            return await blockchain_task(task.payload)
        if t == AgentType.EXECUTOR:
            return await fetch_url(str(task.payload.get("url", "")))
        if t == AgentType.ANALYZER:
            return analyze_text(str(task.payload.get("text", "")))
        return {"error": f"agent type {getattr(t, 'value', t)} has no task handler"}


# ---------------- SYSTEM FUNCTIONS ----------------
def monitor_system() -> Dict[str, Any]:
    if not _PSUTIL:
        return {"error": "psutil not available", "timestamp": datetime.now().isoformat()}
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(PROJECT_DIR))
    return {
        "cpu_percent": psutil.cpu_percent(interval=0.5),
        "memory_percent": vm.percent,
        "memory_available_mb": round(vm.available / 1024 / 1024, 1),
        "disk_percent": disk.percent,
        "timestamp": datetime.now().isoformat(),
    }


def file_manager(payload: Dict[str, Any], base: Path = PROJECT_DIR) -> Dict[str, Any]:
    action = payload.get("action")
    if action != "list":
        return {"error": f"unsupported file_manager action {action!r} (supported: list)"}
    base = base.resolve()
    target = (base / str(payload.get("path", "."))).resolve()
    # Path.is_relative_to — a plain startswith() would accept /proj-evil for /proj
    if target != base and not target.is_relative_to(base):
        return {"error": "access denied — path outside project directory"}
    if not target.is_dir():
        return {"error": "not a directory"}
    entries = sorted(str(p.relative_to(base)) for p in target.iterdir())
    return {"path": str(target.relative_to(base)) or ".", "entries": entries}


def _is_public_ip(ip: ipaddress._BaseAddress) -> bool:
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified)


async def _resolve_all(host: str, port: int) -> List[ipaddress._BaseAddress]:
    infos = await asyncio.to_thread(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
    return [ipaddress.ip_address(info[4][0].split("%", 1)[0]) for info in infos]


async def fetch_url(url: str) -> Dict[str, Any]:
    """
    Fetch a public http(s) URL. Every address the host resolves to must be
    public (blocks loopback / RFC1918 / link-local / metadata endpoints),
    redirects are not followed, and the body is capped at FETCH_MAX_BYTES.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return {"error": "only http/https URLs allowed"}
    host = parsed.hostname
    if not host:
        return {"error": "invalid URL"}
    try:
        addrs = await _resolve_all(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (socket.gaierror, ValueError):
        return {"error": "could not resolve hostname"}
    if not addrs or not all(_is_public_ip(a) for a in addrs):
        return {"error": "access to private/internal URLs denied"}
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            async with client.stream("GET", url) as r:
                size = 0
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > FETCH_MAX_BYTES:
                        return {"status": r.status_code, "error": "response exceeds size cap",
                                "size_bytes": size}
                return {"status": r.status_code, "size_bytes": size,
                        "content_type": r.headers.get("content-type")}
    except httpx.HTTPError as exc:
        return {"error": f"fetch failed: {exc}"}


_SENTENCE_RE = re.compile(r"[.!?]+(?:\s|$)")


def analyze_text(text: str) -> Dict[str, Any]:
    """Deterministic text statistics."""
    words = re.findall(r"\b\w+\b", text)
    return {
        "chars": len(text),
        "words": len(words),
        "lines": text.count("\n") + 1 if text else 0,
        "sentences": len(_SENTENCE_RE.findall(text)) if text.strip() else 0,
        "unique_words": len({w.lower() for w in words}),
        "avg_word_len": round(sum(map(len, words)) / len(words), 2) if words else 0.0,
    }


# ---------------- FASTAPI ----------------
orchestrator = Orchestrator()
_worker_tasks: list[asyncio.Task] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    for _ in range(3):
        _worker_tasks.append(asyncio.create_task(orchestrator.worker()))
    yield
    for t in _worker_tasks:
        t.cancel()
    await asyncio.gather(*_worker_tasks, return_exceptions=True)
    _worker_tasks.clear()


app = FastAPI(title="Aureon + OnTheDL System", lifespan=lifespan)


@app.get("/")
def root() -> Dict[str, Any]:
    return {"status": "running", "agents": len(orchestrator.agents),
            "queued": orchestrator.task_queue.qsize()}


@app.post("/agents")
def create_agent(config: AgentConfig) -> Dict[str, str]:
    agent = orchestrator.create_agent(config)
    return {"agent_id": agent.id, "name": agent.name, "type": agent.type.value}


@app.post("/tasks")
async def add_task(task: TaskRequest) -> Dict[str, Any]:
    if task.agent_id not in orchestrator.agents:
        raise HTTPException(status_code=404, detail=f"agent not found: {task.agent_id}")
    task_id = await orchestrator.submit(task)
    return {"queued": True, "task_id": task_id}


@app.get("/tasks/{task_id}")
def get_task(task_id: str) -> Dict[str, Any]:
    rec = orchestrator.pop_result(task_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="unknown or already-collected task id")
    return {"task_id": task_id, **rec}


# ---------------- MAIN ----------------
if __name__ == "__main__":
    import uvicorn
    # Loopback by default: unauthenticated API that can mint wallets and
    # fetch URLs. Port 8012 so it does not collide with main.py on 8010.
    uvicorn.run(app, host=os.getenv("ONTHEDL_API_HOST", "127.0.0.1"),
                port=int(os.getenv("ONTHEDL_API_PORT", "8012")))
