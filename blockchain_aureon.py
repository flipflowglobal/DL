"""
blockchain_aureon.py — Multi-chain blockchain agent server.

Manages Ethereum, BSC, and optionally Solana wallets and balance queries
through a FastAPI interface with async background workers.
"""

from __future__ import annotations

import asyncio
import logging
import os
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
from fastapi import FastAPI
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

    async def execute_task(self, task: TaskRequest) -> None:
        agent = self.agents.get(task.agent_id)
        if not agent:
            logger.warning("Agent not found: %s", task.agent_id)
            return

        agent.status = AgentStatus.RUNNING
        try:
            if agent.type == AgentType.BLOCKCHAIN:
                result = await blockchain_task(task.payload)
            else:
                result = {"status": "unknown"}
            logger.info("Task result: %s", result)
        except Exception as exc:
            logger.error("Task error: %s", exc)
        agent.status = AgentStatus.IDLE

# ---------------- BLOCKCHAIN FUNCTIONS ----------------
solana_client = SolanaClient(SOLANA_RPC) if _SOLANA else None
eth_client = Web3(Web3.HTTPProvider(ETH_RPC)) if ETH_RPC else None
bsc_client = Web3(Web3.HTTPProvider(BSC_RPC))

wallets: Dict[str, dict] = {"solana": {}, "ethereum": {}, "bsc": {}}

async def blockchain_task(payload: Dict[str, Any]) -> Dict[str, Any]:
    command = payload.get("command", "")
    chain = payload.get("chain", "").lower()

    def _is_valid_eth_address(addr: str) -> bool:
        """Validate an Ethereum/BSC address (0x + 40 hex chars)."""
        return isinstance(addr, str) and len(addr) == 42 and addr.startswith("0x") and all(c in "0123456789abcdefABCDEF" for c in addr[2:])

    if command == "new_wallet":
        if chain == "solana":
            if not _SOLANA:
                return {"error": "solana/solders not installed"}
            keypair = Keypair()
            wallets["solana"][str(keypair.pubkey())] = keypair.to_bytes().hex()
            return {"address": str(keypair.pubkey()), "private_key_hex": keypair.to_bytes().hex()}
        elif chain in ("ethereum", "bsc"):
            w3 = eth_client if chain == "ethereum" else bsc_client
            if w3 is None:
                return {"error": f"RPC not configured for {chain}"}
            acct = w3.eth.account.create()
            wallets[chain][acct.address] = acct.key.hex()
            return {"address": acct.address, "private_key_hex": acct.key.hex()}

    elif command == "check_balance":
        if chain == "solana":
            if not _SOLANA or solana_client is None:
                return {"error": "solana not available"}
            address = payload.get("address")
            if not address or not isinstance(address, str):
                return {"error": "missing or invalid Solana address"}
            res = solana_client.get_balance(address)
            return {"address": address, "balance_lamports": res.value}
        elif chain in ("ethereum", "bsc"):
            w3 = eth_client if chain == "ethereum" else bsc_client
            if w3 is None:
                return {"error": f"RPC not configured for {chain}"}
            address = payload.get("address")
            if not _is_valid_eth_address(address):
                return {"error": "invalid Ethereum/BSC address format"}
            try:
                balance = w3.eth.get_balance(address)
                return {
                    "address": address,
                    "balance_wei": balance,
                    "balance_eth": float(w3.from_wei(balance, "ether")),
                }
            except Exception as exc:
                return {"error": f"RPC call failed: {exc}"}

    return {"status": "unknown command or chain"}

# ---------------- FASTAPI ----------------
orchestrator = Orchestrator()
_worker_tasks: list[asyncio.Task] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _worker_tasks
    for _ in range(2):
        _worker_tasks.append(asyncio.create_task(orchestrator.worker()))
    yield
    # Cancel all background tasks on shutdown
    for t in _worker_tasks:
        t.cancel()
    await asyncio.gather(*_worker_tasks, return_exceptions=True)


app = FastAPI(title="Aureon Blockchain System", lifespan=lifespan)


@app.get("/")
def root() -> Dict[str, str]:
    return {"status": "running"}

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
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8010)
