"""
blockchain_aureon.py — Multi-chain blockchain agent server.

Manages Ethereum, BSC, and optionally Solana wallets and balance queries
through a FastAPI interface with async background workers.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime
from typing import Dict, Any
from enum import Enum

logger = logging.getLogger("aureon.blockchain")

from dotenv import load_dotenv

load_dotenv(".env")

try:
    from solders.keypair import Keypair
    from solana.rpc.api import Client as SolanaClient  # pyrefly: ignore [missing-import]
    _SOLANA = True
except ImportError:
    _SOLANA = False

from web3 import Web3
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

# ---------------- CONFIG ----------------
DATA_DIR = Path.home() / ".aureon_blockchain"
DATA_DIR.mkdir(exist_ok=True)

SOLANA_RPC = os.getenv("SOLANA_RPC", "https://api.mainnet-beta.solana.com")
ETH_RPC = os.getenv("RPC_URL") or os.getenv("ETH_RPC")
BSC_RPC = os.getenv("BSC_RPC", "https://bsc-dataseed.binance.org/")

# ---------------- AGENT SETUP ----------------
class AgentType(str, Enum):
    MONITOR = "monitor"
    BLOCKCHAIN = "blockchain"

class AgentStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"

class AgentConfig(BaseModel):
    name: str
    agent_type: AgentType

class TaskRequest(BaseModel):
    agent_id: str
    task_type: str
    payload: Dict[str, Any] = {}

class Agent:
    def __init__(self, name: str, agent_type: AgentType) -> None:
        self.id = str(uuid.uuid4())[:8]
        self.name = name
        self.type = agent_type
        self.status = AgentStatus.IDLE
        self.created = datetime.now()

TASK_RESULT_TTL_S = int(os.getenv("TASK_RESULT_TTL_S", "3600"))
_SECRET_FIELDS = ("private_key_hex",)


def redact(result: Any) -> Any:
    """Return a copy of *result* safe to log (private keys replaced)."""
    if isinstance(result, dict):
        return {k: ("<redacted>" if k in _SECRET_FIELDS else redact(v)) for k, v in result.items()}
    return result


class Orchestrator:
    def __init__(self) -> None:
        self.agents: Dict[str, Agent] = {}
        self.task_queue: asyncio.Queue[tuple[str, TaskRequest]] = asyncio.Queue()
        # task_id -> {"status": queued|running|done|error, "result"/"error", "ts"}
        self.results: Dict[str, Dict[str, Any]] = {}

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

    def _prune(self) -> None:
        cutoff = time.monotonic() - TASK_RESULT_TTL_S
        for tid in [t for t, r in self.results.items()
                    if r["status"] in ("done", "error") and r["ts"] < cutoff]:
            del self.results[tid]

    async def submit(self, task: TaskRequest) -> str:
        self._prune()
        task_id = uuid.uuid4().hex
        self.results[task_id] = {"status": "queued", "ts": time.monotonic()}
        await self.task_queue.put((task_id, task))
        return task_id

    def pop_result(self, task_id: str) -> Dict[str, Any] | None:
        """
        Return the task record. Finished records are removed on read so that
        a generated private key is handed out exactly once.
        """
        rec = self.results.get(task_id)
        if rec is None:
            return None
        if rec["status"] in ("done", "error"):
            del self.results[task_id]
        return {k: v for k, v in rec.items() if k != "ts"}

    async def dispatch(self, agent: Agent, task: TaskRequest) -> Dict[str, Any]:
        """Run *task* for *agent* and return its result dict (override to extend)."""
        if agent.type == AgentType.BLOCKCHAIN:
            return await blockchain_task(task.payload)
        return {"error": f"agent type {agent.type.value} has no task handler"}

    async def execute_task(self, task_id: str, task: TaskRequest) -> None:
        rec = self.results.setdefault(task_id, {"ts": time.monotonic()})
        agent = self.agents.get(task.agent_id)
        if not agent:
            logger.warning("Agent not found: %s", task.agent_id)
            rec.update(status="error", error=f"agent not found: {task.agent_id}", ts=time.monotonic())
            return

        agent.status = AgentStatus.RUNNING
        rec["status"] = "running"
        try:
            result = await self.dispatch(agent, task)
            logger.info("Task %s result: %s", task_id, redact(result))
            failed = isinstance(result, dict) and "error" in result
            rec.update(status="error" if failed else "done", result=result,
                       ts=time.monotonic())
        except Exception as exc:
            logger.error("Task %s error: %s", task_id, exc)
            rec.update(status="error", error=str(exc), ts=time.monotonic())
        finally:
            agent.status = AgentStatus.IDLE

# ---------------- BLOCKCHAIN FUNCTIONS ----------------
solana_client = SolanaClient(SOLANA_RPC) if _SOLANA else None
eth_client = Web3(Web3.HTTPProvider(ETH_RPC)) if ETH_RPC else None
bsc_client = Web3(Web3.HTTPProvider(BSC_RPC))

# Addresses generated by this process (private keys are NOT retained in memory;
# they are returned once through the task result and then discarded).
wallets: Dict[str, list] = {"solana": [], "ethereum": [], "bsc": []}


def _is_valid_eth_address(addr: Any) -> bool:
    """Validate an Ethereum/BSC address (0x + 40 hex chars)."""
    return (isinstance(addr, str) and len(addr) == 42 and addr[:2] in ("0x", "0X")
            and all(c in "0123456789abcdefABCDEF" for c in addr[2:]))


async def blockchain_task(payload: Dict[str, Any]) -> Dict[str, Any]:
    command = payload.get("command", "")
    chain = str(payload.get("chain", "")).lower()

    if command == "new_wallet":
        if chain == "solana":
            if not _SOLANA:
                return {"error": "solana/solders not installed"}
            keypair = Keypair()
            wallets["solana"].append(str(keypair.pubkey()))
            return {"address": str(keypair.pubkey()), "private_key_hex": bytes(keypair).hex()}
        if chain in ("ethereum", "bsc"):
            # Key generation is local (no RPC needed) — same key format on both chains.
            from eth_account import Account
            acct = Account.create()
            wallets[chain].append(acct.address)
            return {"address": acct.address, "private_key_hex": bytes(acct.key).hex()}
        return {"error": f"unsupported chain for new_wallet: {chain!r}"}

    if command == "check_balance":
        address = payload.get("address")
        if chain == "solana":
            if not _SOLANA or solana_client is None:
                return {"error": "solana not available"}
            if not address or not isinstance(address, str):
                return {"error": "missing or invalid Solana address"}
            try:
                from solders.pubkey import Pubkey
                pubkey = Pubkey.from_string(address)
            except Exception:
                return {"error": "invalid Solana address"}
            try:
                res = await asyncio.to_thread(solana_client.get_balance, pubkey)
            except Exception as exc:
                return {"error": f"RPC call failed: {exc}"}
            return {"address": address, "balance_lamports": res.value,
                    "balance_sol": res.value / 1_000_000_000}
        if chain in ("ethereum", "bsc"):
            w3 = eth_client if chain == "ethereum" else bsc_client
            if w3 is None:
                return {"error": f"RPC not configured for {chain}"}
            if not _is_valid_eth_address(address):
                return {"error": "invalid Ethereum/BSC address format"}
            try:
                checksum = Web3.to_checksum_address(address)
                # web3's HTTPProvider is blocking — keep it off the event loop
                balance = await asyncio.to_thread(w3.eth.get_balance, checksum)
            except Exception as exc:
                return {"error": f"RPC call failed: {exc}"}
            return {
                "address": checksum,
                "balance_wei": str(balance),   # str: JSON numbers lose precision > 2^53
                "balance_native": str(Web3.from_wei(balance, "ether")),
            }
        return {"error": f"unsupported chain for check_balance: {chain!r}"}

    return {"error": f"unknown command {command!r}"}

# ---------------- FASTAPI ----------------
orchestrator = Orchestrator()
_worker_tasks: list[asyncio.Task] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    for _ in range(2):
        _worker_tasks.append(asyncio.create_task(orchestrator.worker()))
    yield
    # Cancel all background tasks on shutdown
    for t in _worker_tasks:
        t.cancel()
    await asyncio.gather(*_worker_tasks, return_exceptions=True)
    _worker_tasks.clear()


app = FastAPI(title="Aureon Blockchain System", lifespan=lifespan)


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
    # Default to loopback: this API hands out freshly generated private keys
    # and has no authentication, so it must not be exposed on the LAN by default.
    uvicorn.run(app, host=os.getenv("BLOCKCHAIN_API_HOST", "127.0.0.1"),
                port=int(os.getenv("BLOCKCHAIN_API_PORT", "8011")))
