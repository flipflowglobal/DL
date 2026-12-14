"""
engine/compiler/solidity_engine.py
=====================================
NexusSolidityEngine — production-grade Solidity compiler for flash-loan
contracts.  Designed to outperform browser-based tools (Remix, etc.) through:

  • Local binary execution  — no network round-trips for compilation
  • Compile cache           — hash-based; recompiles only when source changes
  • Bytecode integrity      — keccak256 stored alongside every artifact
  • Multi-network support   — mainnet / Sepolia / Arbitrum / Base / Polygon
  • EIP-1559 deployment     — uses AUREON AlchemyClient for fee oracle when
                             provided; falls back to raw Web3 fee_history otherwise
  • One-shot pipeline       — compile → verify → deploy → update .env

Compilation layers (tried in order):
  1. py-solc-x native binary      Linux x86_64 / macOS
  2. Local solc on PATH / $SOLC_BINARY (e.g. Termux `pkg install solidity`),
     used only if its version equals the spec's solc_version
  3. Remote compiler HTTP API     opt-in only (NEXUS_ALLOW_REMOTE_COMPILER=true)
If all fail, compile() raises — there is no pre-baked bytecode fallback.

Usage
-----
from engine.compiler.solidity_engine import NexusSolidityEngine
from engine.compiler import contract_registry
from engine.mainnet.alchemy_client import AlchemyClient

engine = NexusSolidityEngine()
spec   = contract_registry.get("NexusFlashReceiver")
result = engine.compile(spec, chain_id=11155111)
print(result.bytecode_hex[:20], "...", result.byte_count, "bytes")

# Option A — with AlchemyClient (uses Alchemy fee oracle + nonce tracking)
client  = AlchemyClient(RPC_URL)
address = engine.deploy(spec, result, rpc_url=RPC_URL, private_key=PK,
                        client=client)

# Option B — plain RPC URL (falls back to Web3 fee_history)
address = engine.deploy(spec, result, rpc_url=RPC_URL, private_key=PK)
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import requests
from web3 import Web3

from engine.compiler.contract_registry import ContractSpec
from engine.mainnet.alchemy_client import AlchemyClient

log = logging.getLogger("aureon.nexus_compiler")

# ── Build artefact directory ──────────────────────────────────────────────────

BUILD_DIR = Path(__file__).parent.parent.parent / "build" / "solidity"

# Remote compiler services are untrusted: bytecode returned by a third party
# would be signed and deployed with the operator's key without any way to
# check it matches the source.  Layer 3 is therefore opt-in.
_ALLOW_REMOTE_COMPILER = os.getenv("NEXUS_ALLOW_REMOTE_COMPILER", "false").lower() in ("1", "true", "yes")

# ── Compile result dataclass ──────────────────────────────────────────────────

@dataclass
class CompileResult:
    """Artefacts produced by a successful compilation."""
    contract_name: str
    chain_id:      int
    solc_version:  str
    bytecode_hex:  str          # hex string without 0x prefix
    abi:           list[dict[str, Any]]
    source_hash:   str          # keccak256 of the Solidity source
    bytecode_hash: str          # keccak256 of the bytecode
    layer:         int          # compilation layer that succeeded (1-3)
    elapsed_s:     float = 0.0  # compilation wall time
    optimize_runs: int   = 200
    extra:         dict  = field(default_factory=dict)

    @property
    def byte_count(self) -> int:
        return len(self.bytecode_hex) // 2

    @property
    def bytecode_0x(self) -> str:
        return "0x" + self.bytecode_hex

    def to_dict(self) -> dict:
        return {
            "contract_name": self.contract_name,
            "chain_id":      self.chain_id,
            "solc_version":  self.solc_version,
            "bytecode_hex":  self.bytecode_hex,
            "abi":           self.abi,
            "source_hash":   self.source_hash,
            "bytecode_hash": self.bytecode_hash,
            "layer":         self.layer,
            "elapsed_s":     round(self.elapsed_s, 3),
            "optimize_runs": self.optimize_runs,
            "byte_count":    self.byte_count,
        }


# ── Main engine ───────────────────────────────────────────────────────────────

class NexusSolidityEngine:
    """
    Multi-layer Solidity compiler for flash-loan contracts.

    Improvements over compiler.py (and Remix IDE):
      - Compile cache skips redundant recompilation
      - Multi-network address injection from ContractRegistry
      - Bytecode integrity via keccak256 stored in JSON manifest
      - EIP-1559 deployment using AlchemyClient fee oracle when provided
      - Single Python API for compile, verify, deploy, save
    """

    def __init__(self, build_dir: Path = BUILD_DIR):
        self.build_dir = Path(build_dir)
        self.build_dir.mkdir(parents=True, exist_ok=True)

    # ── Public API ────────────────────────────────────────────────────────────

    def compile(
        self,
        spec: ContractSpec,
        chain_id: int = 11155111,
        force: bool = False,
    ) -> CompileResult:
        """
        Compile a contract through the compilation layers (see module doc).

        Parameters
        ----------
        spec     : ContractSpec from contract_registry
        chain_id : target network (used for pool address injection)
        force    : if True, skip the cache and recompile even if unchanged

        Returns
        -------
        CompileResult with bytecode, ABI, hashes, and timing.
        """
        source      = spec.source()
        source_hash = _keccak256(source.encode())

        if not force:
            cached = self._load_cache(
                spec.name, chain_id, source_hash,
                solc_version=spec.solc_version,
                optimize_runs=spec.optimize_runs,
            )
            if cached:
                log.info(
                    "[NEXUS] Cache hit: %s (chain=%d, %d bytes)",
                    spec.name, chain_id, cached.byte_count,
                )
                return cached

        log.info(
            "[NEXUS] Compiling %s (chain=%d, solc=%s, runs=%d) …",
            spec.name, chain_id, spec.solc_version, spec.optimize_runs,
        )
        t0 = time.monotonic()

        bytecode, abi, layer = self._compile_layers(spec, source, chain_id)

        elapsed = time.monotonic() - t0
        bc_hash = _keccak256(bytes.fromhex(bytecode))

        result = CompileResult(
            contract_name = spec.name,
            chain_id      = chain_id,
            solc_version  = spec.solc_version,
            bytecode_hex  = bytecode,
            abi           = abi,
            source_hash   = source_hash,
            bytecode_hash = bc_hash,
            layer         = layer,
            elapsed_s     = elapsed,
            optimize_runs = spec.optimize_runs,
        )

        self._save_cache(result)
        log.info(
            "[NEXUS] ✓ %s compiled via layer %d: %d bytes in %.2fs",
            spec.name, layer, result.byte_count, elapsed,
        )
        return result

    def verify(self, result: CompileResult) -> bool:
        """
        Verify a CompileResult's bytecode integrity using its stored keccak256.
        Returns True when the stored hash matches a fresh hash of the bytecode.
        """
        fresh = _keccak256(bytes.fromhex(result.bytecode_hex))
        ok    = fresh == result.bytecode_hash
        if ok:
            log.info("[NEXUS] ✓ Bytecode integrity verified for %s", result.contract_name)
        else:
            log.error(
                "[NEXUS] ✗ Bytecode integrity FAILED for %s (stored=%s, fresh=%s)",
                result.contract_name, result.bytecode_hash[:12], fresh[:12],
            )
        return ok

    def deploy(
        self,
        spec: ContractSpec,
        result: CompileResult,
        rpc_url: str,
        private_key: str,
        gas_buffer: float = 1.20,
        client: Optional[AlchemyClient] = None,
    ) -> str:
        """
        Deploy a compiled contract and return the deployed address.

        When ``client`` (an :class:`~engine.mainnet.alchemy_client.AlchemyClient`)
        is provided, its ``get_eip1559_fees()`` oracle and ``get_nonce()`` are used
        for accurate EIP-1559 fee estimation and pending-nonce tracking — the same
        fee-oracle layer used by the rest of the AUREON engine.

        When ``client`` is omitted, the method falls back to querying
        ``eth_feeHistory`` directly via raw Web3, which works on any HTTPS
        RPC endpoint but does not benefit from Alchemy's enhanced priority-fee
        oracle.

        Updates ``build/solidity/<name>.address.txt`` and ``.env`` on success.

        Parameters
        ----------
        spec        : ContractSpec (for constructor args)
        result      : CompileResult from compile()
        rpc_url     : HTTPS RPC endpoint (Alchemy, Infura, or any node)
        private_key : deployer private key (hex, with or without 0x)
        gas_buffer  : multiply estimated gas by this factor (default 1.20)
        client      : optional AlchemyClient; when provided, uses its
                      EIP-1559 fee oracle and nonce tracker

        Returns
        -------
        Deployed contract address (checksum).
        """
        if client is not None:
            w3 = client.w3
        else:
            w3 = Web3(Web3.HTTPProvider(rpc_url))
            if not w3.is_connected():
                raise ConnectionError(f"Cannot connect to RPC: {rpc_url}")

        chain_id = w3.eth.chain_id
        if chain_id != result.chain_id:
            raise ValueError(
                f"Chain mismatch: compiled for {result.chain_id}, "
                f"RPC is chain {chain_id}"
            )

        account = w3.eth.account.from_key(private_key)
        log.info("[NEXUS] Deploying %s to chain %d …", spec.name, chain_id)

        contract    = w3.eth.contract(abi=result.abi, bytecode=result.bytecode_hex)
        constructor = spec.constructor_args(chain_id)

        # Nonce: pending-aware so an unmined tx is never replaced by accident
        if client is not None:
            nonce = client.get_nonce(account.address, pending=True)
        else:
            nonce = w3.eth.get_transaction_count(account.address, "pending")

        # Estimate gas
        gas_estimate = contract.constructor(*constructor).estimate_gas(
            {"from": account.address}
        )
        gas_limit = int(gas_estimate * gas_buffer)
        log.info("[NEXUS] Gas estimate: %d → limit: %d", gas_estimate, gas_limit)

        # EIP-1559 fees: prefer AlchemyClient oracle, fall back to fee_history
        base_tx: dict[str, Any] = {
            "from":    account.address,
            "nonce":   nonce,
            "gas":     gas_limit,
            "chainId": chain_id,
        }
        if client is not None:
            _, priority_fee, max_fee = client.get_eip1559_fees()
            base_tx["maxPriorityFeePerGas"] = priority_fee
            base_tx["maxFeePerGas"]         = max_fee
        else:
            try:
                fee_history = w3.eth.fee_history(1, "latest", [50])
                base_fee    = fee_history["baseFeePerGas"][-1]
                priority    = w3.to_wei(1.5, "gwei")
                base_tx["maxFeePerGas"]         = base_fee * 2 + priority
                base_tx["maxPriorityFeePerGas"] = priority
            except Exception:
                base_tx["gasPrice"] = w3.eth.gas_price

        deploy_tx = contract.constructor(*constructor).build_transaction(base_tx)
        signed    = account.sign_transaction(deploy_tx)
        tx_hash   = w3.eth.send_raw_transaction(signed.raw_transaction)

        tx_hex = Web3.to_hex(tx_hash)
        log.info("[NEXUS] TX sent: %s", tx_hex)
        log.info("[NEXUS] Waiting for confirmation (120 s) …")

        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
        address = receipt.get("contractAddress")
        status  = receipt.get("status")

        # Geth populates contractAddress even when the constructor reverted,
        # so the status field is authoritative.
        if status != 1 or not address:
            raise RuntimeError(
                f"Deploy failed (status={status}, contractAddress={address}, tx={tx_hex})"
            )
        code = w3.eth.get_code(address)
        if not code or len(code) == 0:
            raise RuntimeError(f"Deploy failed — no runtime code at {address} (tx={tx_hex})")

        effective_gas_price = receipt.get("effectiveGasPrice") or \
            deploy_tx.get("gasPrice") or base_tx.get("maxFeePerGas", 0)
        gas_used = int(receipt.get("gasUsed", 0))
        cost_eth = w3.from_wei(gas_used * int(effective_gas_price), "ether")
        log.info(
            "[NEXUS] ✓ %s deployed at %s  (gas=%d, cost=%.6f ETH)",
            spec.name, address, gas_used, cost_eth,
        )

        self._save_address(spec.name, address)
        self._update_env(spec.name, address)
        return address

    def load_artifacts(self, name: str, chain_id: int) -> Optional[CompileResult]:
        """
        Load previously compiled artifacts from the build cache.

        Manifests are named ``<name>_<chain>[_solc-X][_opt-N].json`` (see
        _cache_path); the most recently written match is returned, after its
        bytecode hash is re-verified.  Returns None if nothing usable exists.
        """
        candidates = [
            p for p in self.build_dir.glob(f"{name}_{chain_id}*.json")
            if not p.name.endswith(".abi.json")
            and (p.stem == f"{name}_{chain_id}" or p.stem.startswith(f"{name}_{chain_id}_"))
        ]
        for manifest in sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                data = json.loads(manifest.read_text())
                data.pop("byte_count", None)
                result = CompileResult(**data)
            except Exception as exc:
                log.debug("[NEXUS] Failed to load manifest %s: %s", manifest, exc)
                continue
            if self.verify(result):
                return result
        return None

    def list_cached(self) -> list[dict]:
        """Return metadata for all cached compile artifacts."""
        results = []
        for path in sorted(self.build_dir.glob("*.json")):
            if path.name.endswith(".abi.json"):
                continue
            try:
                data = json.loads(path.read_text())
                results.append({
                    "contract": data.get("contract_name"),
                    "chain_id": data.get("chain_id"),
                    "bytes":    data.get("byte_count"),
                    "layer":    data.get("layer"),
                    "elapsed":  data.get("elapsed_s"),
                    "source_hash": data.get("source_hash", "")[:12],
                })
            except Exception:
                pass
        return results

    # ── Internal compilation layers ───────────────────────────────────────────

    def _compile_layers(
        self, spec: ContractSpec, source: str, chain_id: int
    ) -> tuple[str, list, int]:
        """Try each compilation layer in order. Returns (bytecode, abi, layer)."""

        # Layer 1 — py-solc-x (local binary)
        result = self._layer_solcx(spec, source)
        if result:
            return (*result, 1)

        # Layer 2 — local solc binary (PATH / $SOLC_BINARY)
        result = self._layer_arm_solc(spec, source)
        if result:
            return (*result, 2)

        # Layer 3 — remote compiler API (opt-in, untrusted)
        result = self._layer_online_api(spec, source)
        if result:
            return (*result, 3)

        raise RuntimeError(
            f"All compilation layers failed for '{spec.name}'. Install py-solc-x, "
            f"or put solc {spec.solc_version} on PATH / set SOLC_BINARY "
            "(Termux: pkg install solidity)."
        )

    def _layer_solcx(
        self, spec: ContractSpec, source: str
    ) -> Optional[tuple[str, list]]:
        try:
            import solcx  # type: ignore[import-untyped]

            installed = [str(v) for v in solcx.get_installed_solc_versions()]
            if spec.solc_version not in installed:
                log.info("[NEXUS] Installing solc %s …", spec.solc_version)
                solcx.install_solc(spec.solc_version, show_progress=False)

            solcx.set_solc_version(spec.solc_version)
            out = solcx.compile_source(
                source,
                output_values=["abi", "bin"],
                solc_version=spec.solc_version,
                optimize=True,
                optimize_runs=spec.optimize_runs,
            )
            for key, val in out.items():
                # keys look like "<stdin>:Name" — match the contract name
                # exactly, not as a substring of another contract/interface
                if key.rsplit(":", 1)[-1] == spec.name:
                    bc = val.get("bin", "")
                    if bc:
                        log.debug(
                            "[NEXUS] solcx: %d ABI entries, %d bytes",
                            len(val["abi"]), len(bc) // 2,
                        )
                        return bc, val["abi"]
        except ImportError:
            log.debug("[NEXUS] py-solc-x not installed — skipping layer 1")
        except Exception as exc:
            log.debug("[NEXUS] solcx failed: %s", exc)
        return None

    def _layer_arm_solc(
        self, spec: ContractSpec, source: str
    ) -> Optional[tuple[str, list]]:
        """
        Compile with a locally installed ``solc`` (any architecture — on
        Termux/aarch64 ``pkg install solidity`` provides one).

        The binary is $SOLC_BINARY if set, else ``solc`` on PATH.  It is used
        only when its reported version equals ``spec.solc_version`` so the
        bytecode matches the pinned compiler.
        """
        solc_bin = os.getenv("SOLC_BINARY") or shutil.which("solc")
        if not solc_bin:
            log.debug("[NEXUS] no local solc binary — skipping layer 2")
            return None

        try:
            ver = subprocess.run(
                [solc_bin, "--version"], capture_output=True, text=True, timeout=15,
            )
        except Exception as exc:
            log.debug("[NEXUS] local solc --version failed: %s", exc)
            return None
        if f"Version: {spec.solc_version}+" not in ver.stdout:
            log.warning(
                "[NEXUS] local solc (%s) is not version %s — skipping layer 2",
                ver.stdout.strip().splitlines()[-1] if ver.stdout.strip() else "unknown",
                spec.solc_version,
            )
            return None

        try:
            with tempfile.TemporaryDirectory() as tmp:
                sol_path = Path(tmp) / f"{spec.name}.sol"
                sol_path.write_text(source)
                proc = subprocess.run(
                    [
                        solc_bin, "--combined-json", "abi,bin", "--optimize",
                        f"--optimize-runs={spec.optimize_runs}", str(sol_path),
                    ],
                    capture_output=True, text=True, timeout=120,
                )
            if proc.returncode != 0:
                log.debug("[NEXUS] local solc error: %s", proc.stderr[:500])
                return None
            return _parse_combined_json(proc.stdout, spec.name)
        except Exception as exc:
            log.debug("[NEXUS] local solc execution failed: %s", exc)
        return None

    def _layer_online_api(
        self, spec: ContractSpec, source: str
    ) -> Optional[tuple[str, list]]:
        """
        Remote compiler APIs (standard JSON input).  Disabled unless
        NEXUS_ALLOW_REMOTE_COMPILER=true: their output cannot be verified
        against the source before it is deployed with a private key.
        """
        if not _ALLOW_REMOTE_COMPILER:
            log.debug("[NEXUS] remote compiler disabled (NEXUS_ALLOW_REMOTE_COMPILER)")
            return None
        endpoints = [
            "https://remix-solidity-compiler.vercel.app/api/compile",
            "https://solidity-compiler-api.onrender.com/compile",
        ]

        payload = {
            "language": "Solidity",
            "sources":  {f"{spec.name}.sol": {"content": source}},
            "settings": {
                "optimizer": {"enabled": True, "runs": spec.optimize_runs},
                # evmVersion left at the compiler default for spec.solc_version
                # ("cancun" is rejected by solc < 0.8.24).
                "outputSelection": {
                    "*": {"*": ["abi", "evm.bytecode.object"]}
                },
            },
        }

        for url in endpoints:
            try:
                resp = requests.post(url, json=payload, timeout=30)
                if resp.status_code != 200:
                    continue
                data  = resp.json()
                cdata = (
                    data.get("contracts", {})
                        .get(f"{spec.name}.sol", {})
                        .get(spec.name)
                )
                if cdata:
                    bc = cdata["evm"]["bytecode"]["object"]
                    if bc:
                        log.warning(
                            "[NEXUS] Using UNVERIFIED bytecode from remote compiler %s", url,
                        )
                        return bc, cdata["abi"]
            except Exception as exc:
                log.debug("[NEXUS] Online API %s failed: %s", url, exc)
        return None


    # ── Cache helpers ─────────────────────────────────────────────────────────

    def _cache_path(
        self,
        name: str,
        chain_id: int,
        solc_version: Optional[str] = None,
        optimize_runs: Optional[int] = None,
    ) -> Path:
        parts = [name, str(chain_id)]
        if solc_version is not None:
            parts.append(f"solc-{solc_version}")
        if optimize_runs is not None:
            parts.append(f"opt-{optimize_runs}")
        return self.build_dir / f"{'_'.join(parts)}.json"

    def _load_cache(
        self,
        name: str,
        chain_id: int,
        source_hash: str,
        solc_version: Optional[str] = None,
        optimize_runs: Optional[int] = None,
    ) -> Optional[CompileResult]:
        path = self._cache_path(name, chain_id, solc_version, optimize_runs)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text())
            if data.get("source_hash") != source_hash:
                log.debug("[NEXUS] Cache stale (source changed): %s", name)
                return None

            if solc_version is not None:
                cached_solc_version = data.get("solc_version")
                if cached_solc_version is None:
                    log.debug("[NEXUS] Cache stale (missing solc_version): %s", name)
                    return None
                if cached_solc_version != solc_version:
                    log.debug("[NEXUS] Cache stale (solc_version changed): %s", name)
                    return None

            if optimize_runs is not None:
                cached_optimize_runs = data.get("optimize_runs")
                if cached_optimize_runs is None:
                    log.debug("[NEXUS] Cache stale (missing optimize_runs): %s", name)
                    return None
                if cached_optimize_runs != optimize_runs:
                    log.debug("[NEXUS] Cache stale (optimize_runs changed): %s", name)
                    return None

            return CompileResult(**{k: v for k, v in data.items() if k != "byte_count"})
        except Exception as exc:
            log.debug("[NEXUS] Cache load failed: %s", exc)
            return None

    def _save_cache(self, result: CompileResult) -> None:
        solc_version = getattr(result, "solc_version", None)
        optimize_runs = getattr(result, "optimize_runs", None)
        path = self._cache_path(
            result.contract_name,
            result.chain_id,
            solc_version,
            optimize_runs,
        )
        data = result.to_dict()
        if solc_version is not None:
            data["solc_version"] = solc_version
        if optimize_runs is not None:
            data["optimize_runs"] = optimize_runs
        path.write_text(json.dumps(data, indent=2))

        # Also write human-friendly ABI and bytecode files, namespaced by chain
        # to avoid overwriting artifacts from the same contract compiled for
        # different networks.
        artifact_prefix = f"{result.contract_name}_{result.chain_id}"
        (self.build_dir / f"{artifact_prefix}.abi.json").write_text(
            json.dumps(result.abi, indent=2)
        )
        (self.build_dir / f"{artifact_prefix}.bin").write_text(
            result.bytecode_hex
        )
        log.debug("[NEXUS] Artifacts saved: %s", path)

    def _save_address(self, name: str, address: str) -> None:
        (self.build_dir / f"{name}.address.txt").write_text(address)

    def _update_env(self, name: str, address: str) -> None:
        env_path = Path(__file__).parent.parent.parent / ".env"
        if not env_path.exists():
            return

        # FLASH_RECEIVER_ADDRESS is read by FlashLoanExecutor, trade.py --flash,
        # flashloan_terminal.py and termux-run.sh as a NexusFlashReceiver
        # (initiate(address,uint256,bytes,uint256)).  FlashLoanArbitrage has a
        # different initiate() ABI, so it must NOT be written there.
        env_key_map = {
            "FlashLoanArbitrage":  "FLASH_LOAN_ARBITRAGE_ADDRESS",
            "NexusFlashReceiver":  "FLASH_RECEIVER_ADDRESS",
        }
        key = env_key_map.get(name, f"{name.upper()}_ADDRESS")

        lines   = env_path.read_text().splitlines(keepends=True)
        updated = []
        found   = False
        for line in lines:
            if line.startswith(f"{key}="):
                updated.append(f"{key}={address}\n")
                found = True
            else:
                updated.append(line)
        if not found:
            updated.append(f"\n{key}={address}\n")
        env_path.write_text("".join(updated))
        log.info("[NEXUS] %s=%s written to .env", key, address)


# ── Utility ───────────────────────────────────────────────────────────────────

def _parse_combined_json(stdout: str, contract_name: str) -> Optional[tuple[str, list]]:
    """Extract (bin, abi) for ``contract_name`` from ``solc --combined-json abi,bin``."""
    data = json.loads(stdout)
    for key, val in data.get("contracts", {}).items():
        if key.rsplit(":", 1)[-1] != contract_name:
            continue
        bc  = val.get("bin", "")
        abi = val.get("abi", [])
        if isinstance(abi, str):        # solc < 0.8.10 emits the ABI as a JSON string
            abi = json.loads(abi)
        if bc:
            return bc, abi
    return None


def _keccak256(data: bytes) -> str:
    """Return keccak256 hex digest of data."""
    return Web3.keccak(data).hex()
