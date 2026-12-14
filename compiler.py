#!/usr/bin/env python3
"""
AUREON Contract Compiler & Deployer
====================================
Compiles the Solidity sources in contracts/ and deploys them via web3.

  Compilation (first that works wins, both produce real solc output):
    1. py-solc-x with the pinned solc version (installs it on x86_64/macOS)
    2. A local solc binary — $SOLC_BINARY or `solc` on PATH
       (Termux: `pkg install solidity`; any version accepted by the
       contract's pragma range)

  There is deliberately NO remote-compiler or embedded-bytecode fallback:
  deploying bytecode that was not compiled from the audited source in
  contracts/ is a supply-chain risk. If no compiler is available the tool
  stops with an error that says how to install one.

  Deployment:
    * refuses publicly-known test keys (Hardhat/Anvil defaults)
    * uses the chain ID reported by the RPC node (not an env guess) to pick
      the constructor arguments, and refuses chains without verified
      addresses
    * simulates the deployment (eth_estimateGas) before signing, uses live
      EIP-1559 fees, and checks the receipt status
    * --dry-run simulates only

Usage:
  python compiler.py                    # compile + deploy FlashLoanArbitrage
  python compiler.py --compile-only     # compile only, no deploy
  python compiler.py --deploy-only      # deploy from build/ artifacts
  python compiler.py --contract NAME    # specific contract from CONTRACTS dict
  python compiler.py --dry-run          # compile + simulate the deployment
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

from scripts.chain_helpers import (
    ChainDataUnavailable,
    PreflightFailed,
    fetch_fee_params,
    mask_rpc_url,
    refuse_placeholder_key,
    with_gas_margin,
)

load_dotenv()

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
    level=logging.INFO,
)
log = logging.getLogger("aureon.compiler")

# ── Config from env ───────────────────────────────────────────────────────────

RPC_URL     = os.getenv("RPC_URL") or os.getenv("ETH_RPC", "")
PRIVATE_KEY = os.getenv("PRIVATE_KEY", "")
WALLET      = os.getenv("WALLET_ADDRESS") or os.getenv("PROFIT_WALLET", "")
PROFIT_WALLET = os.getenv("PROFIT_WALLET") or WALLET

ROOT_DIR    = Path(__file__).resolve().parent
BUILD_DIR   = ROOT_DIR / "build" / "solidity"
SOL_DIR     = ROOT_DIR / "contracts"
ENV_FILE    = ROOT_DIR / ".env"

AAVE_POOL_SEPOLIA  = "0x6Ae43d3271ff6888e7Fc43Fd7321a503ff738951"
AAVE_POOL_MAINNET  = "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"


class CompilationError(RuntimeError):
    """No available compiler could produce bytecode for the contract."""


# Verified Aave V3 Pool addresses per chain (source: github.com/bgd-labs/aave-address-book).
# Arbitrum and Polygon share an address due to identical CREATE2 deployment.
_AAVE_POOL_BY_CHAIN = {
    1:        AAVE_POOL_MAINNET,
    42161:    "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
    137:      "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
    11155111: AAVE_POOL_SEPOLIA,
}
# Uniswap V3 SwapRouter (original, deadline-based ABI). Deployed on Ethereum,
# Arbitrum and Polygon at this address (Uniswap/v3-periphery deploys.md).
# It is NOT deployed on Sepolia, which only has SwapRouter02 (no deadline field,
# incompatible with LiquidationExecutor's struct layout).
_UNISWAP_V3_ROUTER = "0xE592427A0AEce92De3Edee1F18E0157C05861564"
_UNISWAP_V3_ROUTER_CHAINS = (1, 42161, 137)


def _checksum(addr: str) -> str:
    from web3 import Web3
    return Web3.to_checksum_address(addr)


def _aave_pool_for(chain_id: int) -> str:
    pool = _AAVE_POOL_BY_CHAIN.get(int(chain_id))
    if not pool:
        raise ValueError(
            f"No verified Aave V3 Pool address for chain_id={chain_id}. "
            f"Supported: {sorted(_AAVE_POOL_BY_CHAIN)}"
        )
    return _checksum(pool)


def _require_profit_wallet(chain_id: Optional[int] = None) -> list:
    """Return [checksummed PROFIT_WALLET] or raise — never silently deploy to a dead address."""
    if not PROFIT_WALLET:
        raise ValueError(
            "PROFIT_WALLET (or WALLET_ADDRESS) must be set in .env before deploying.\n"
            "Without it the contract constructor has no recipient for profits."
        )
    return [_checksum(PROFIT_WALLET)]


def _require_aave_pool(chain_id: int) -> list:
    """Return [checksummed Aave V3 Pool address] for the connected chain."""
    return [_aave_pool_for(chain_id)]


def _require_aave_pool_and_router(chain_id: int) -> list:
    """Return [checksummed Aave V3 Pool, checksummed Uniswap V3 SwapRouter]."""
    pool = _aave_pool_for(chain_id)
    if int(chain_id) not in _UNISWAP_V3_ROUTER_CHAINS:
        raise ValueError(
            f"Uniswap V3 SwapRouter (deadline ABI) is not deployed on chain_id={chain_id}; "
            f"LiquidationExecutor supports chains {list(_UNISWAP_V3_ROUTER_CHAINS)}."
        )
    return [pool, _checksum(_UNISWAP_V3_ROUTER)]


def _require_fla_args(chain_id: int) -> list:
    """
    FlashLoanArbitrage(address pool, uint256 minProfitWei).

    The contract hard-codes Ethereum-mainnet WETH/USDC/Uniswap/Sushi addresses,
    so it is only deployable on chain 1. FLA_MIN_PROFIT_WEI (a positive integer
    number of WETH wei) is required: a zero profit floor would let the contract
    complete break-even trades that lose gas.
    """
    if int(chain_id) != 1:
        raise ValueError(
            "FlashLoanArbitrage hard-codes Ethereum-mainnet token/router addresses "
            f"and cannot be deployed on chain_id={chain_id}. Use NexusFlashReceiver."
        )
    raw = (os.getenv("FLA_MIN_PROFIT_WEI") or "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        raise ValueError("FLA_MIN_PROFIT_WEI must be set to a positive integer (WETH wei).")
    return [_aave_pool_for(chain_id), int(raw)]


def _load_contract_source(filename: str) -> str:
    """Load Solidity source from the contracts/ directory."""
    path = SOL_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"Contract source not found: {path}")
    return path.read_text(encoding="utf-8")


# Maps contract name -> the .env variable its deployed address is written to.
CONTRACT_ENV_VAR = {
    "FlashLoanArbitrage":  "FLASH_RECEIVER_ADDRESS",
    "NexusFlashReceiver":  "FLASH_RECEIVER_ADDRESS",
    "LiquidationExecutor": "LIQUIDATION_EXECUTOR_ADDRESS",
}


# ═══════════════════════════════════════════════════════════════════════════════
# CONTRACT REGISTRY — every entry is compiled from the audited file in contracts/
# ═══════════════════════════════════════════════════════════════════════════════

CONTRACTS: Dict[str, Dict[str, Any]] = {
    "FlashLoanArbitrage": {
        # WETH/USDC two-leg Uniswap V3 <-> SushiSwap arbitrage (mainnet only).
        "file": "FlashLoanArbitrage.sol",
        # Constructor takes: (address pool, uint256 minProfitWei)
        "constructor_args": _require_fla_args,
        "optimize_runs": 1_000_000,
        "solc_version":  "0.8.20",
    },
    "NexusFlashReceiver": {
        # Multi-DEX flash-loan arbitrage receiver (up to 8 swap steps).
        "file": "NexusFlashReceiver.sol",
        # Constructor takes: (address aavePool)
        "constructor_args": _require_aave_pool,
        "optimize_runs": 1_000_000,
        "solc_version":  "0.8.20",
    },
    "LiquidationExecutor": {
        # Zero-capital Aave V3 flash-liquidation executor. See
        # nexus_arb/revenue/liquidation_scanner.py for the scanner.
        "file": "LiquidationExecutor.sol",
        # Constructor takes: (address aavePool, address swapRouter)
        "constructor_args": _require_aave_pool_and_router,
        "optimize_runs": 1_000_000,
        "solc_version":  "0.8.20",
    },
}


def contract_source(cfg: Dict[str, Any]) -> str:
    """Return the Solidity source for a registry entry."""
    if "source" in cfg:
        return cfg["source"]
    return _load_contract_source(cfg["file"])


# ═══════════════════════════════════════════════════════════════════════════════
# COMPILER
# ═══════════════════════════════════════════════════════════════════════════════

def standard_json_input(name: str, source: str, runs: int) -> Dict[str, Any]:
    """Build a solc standard-JSON input for a single self-contained source."""
    return {
        "language": "Solidity",
        "sources": {f"{name}.sol": {"content": source}},
        "settings": {
            "optimizer": {"enabled": True, "runs": int(runs)},
            "outputSelection": {"*": {"*": ["abi", "evm.bytecode.object"]}},
        },
    }


def parse_standard_json_output(name: str, output: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract {"abi", "bytecode"} for contract *name* from solc standard-JSON
    output. Raises CompilationError on compiler errors or missing bytecode.
    """
    errors = [e for e in output.get("errors", []) if e.get("severity") == "error"]
    if errors:
        msg = "; ".join(e.get("formattedMessage") or e.get("message", "?") for e in errors)
        raise CompilationError(f"solc reported errors: {msg[:2000]}")
    for _src, contracts in (output.get("contracts") or {}).items():
        if name in contracts:
            c = contracts[name]
            bytecode = c.get("evm", {}).get("bytecode", {}).get("object", "")
            if not bytecode:
                raise CompilationError(f"{name} compiled to empty bytecode (abstract/interface?)")
            return {"abi": c["abi"], "bytecode": bytecode}
    raise CompilationError(f"contract {name!r} not found in compiler output")


def compile_contract(name: str, cfg: dict, chain_id: Optional[int] = None) -> dict:
    """
    Compile a contract with the first available real compiler.
    Returns {"abi": [...], "bytecode": "<hex>", "compiler": "<description>"}.
    *chain_id* is accepted for backwards compatibility; the bytecode is
    chain-independent (chain-specific addresses are constructor arguments).
    """
    source = contract_source(cfg)
    solc_ver = cfg.get("solc_version", "0.8.20")
    runs = cfg.get("optimize_runs", 200)
    std_input = standard_json_input(name, source, runs)

    failures: List[str] = []
    for label, fn in (("py-solc-x", _try_solcx), ("local solc", _try_local_solc)):
        try:
            result = fn(name, std_input, solc_ver)
        except CompilationError:
            raise  # real compile errors in the source — do not mask them
        except Exception as exc:  # compiler unavailable / failed to run
            failures.append(f"{label}: {exc}")
            log.debug("[COMPILE] %s unavailable: %s", label, exc)
            continue
        if result is not None:
            log.info("[COMPILE] %s: %d ABI entries, %d bytes bytecode",
                     result["compiler"], len(result["abi"]), len(result["bytecode"]) // 2)
            return result
        failures.append(f"{label}: not available")

    raise CompilationError(
        "No Solidity compiler available (" + "; ".join(failures) + "). Install one: "
        "`pip install py-solc-x` (x86_64/macOS) or `pkg install solidity` (Termux), "
        "or point SOLC_BINARY at a solc executable."
    )


def _try_solcx(name: str, std_input: Dict[str, Any], version: str) -> Optional[dict]:
    """Compile with py-solc-x. Installs *version* only where solc-bin ships it."""
    try:
        import solcx
    except ImportError:
        return None
    installed = [str(v) for v in solcx.get_installed_solc_versions()]
    if version not in installed:
        import platform
        if platform.machine().lower() in ("aarch64", "arm64") and sys.platform != "darwin":
            # solc-bin publishes no Linux/Android aarch64 builds (Termux reports
            # sys.platform == "android"); solcx cannot install here.
            return None
        log.info("[COMPILE] Installing solc %s via py-solc-x …", version)
        solcx.install_solc(version)
    out = solcx.compile_standard(std_input, solc_version=version)
    result = parse_standard_json_output(name, out)
    result["compiler"] = f"py-solc-x solc {version}"
    return result


def _find_local_solc() -> Optional[str]:
    explicit = os.getenv("SOLC_BINARY")
    if explicit:
        if not (os.path.isfile(explicit) and os.access(explicit, os.X_OK)):
            raise FileNotFoundError(f"SOLC_BINARY={explicit} is not an executable file")
        return explicit
    return shutil.which("solc")


def _try_local_solc(name: str, std_input: Dict[str, Any], version: str) -> Optional[dict]:
    """Compile with a local solc binary via --standard-json."""
    solc = _find_local_solc()
    if not solc:
        return None
    proc = subprocess.run(
        [solc, "--standard-json"],
        input=json.dumps(std_input), capture_output=True, text=True, timeout=300,
    )
    if not proc.stdout.strip():
        raise RuntimeError(f"{solc} produced no output (exit {proc.returncode}): {proc.stderr[:300]}")
    out = json.loads(proc.stdout)
    result = parse_standard_json_output(name, out)
    ver = subprocess.run([solc, "--version"], capture_output=True, text=True, timeout=30)
    ver_line = (ver.stdout.strip().splitlines() or ["?"])[-1]
    result["compiler"] = f"{solc} ({ver_line})"
    return result


# ═══════════════════════════════════════════════════════════════════════════════
# DEPLOYER
# ═══════════════════════════════════════════════════════════════════════════════

def deploy_contract(
    name: str, compiled: dict, constructor_args: list, w3, account, dry_run: bool = False,
) -> Optional[str]:
    """
    Simulate and (unless *dry_run*) broadcast the deployment.
    Returns the deployed address, or None in dry-run mode.
    Raises PreflightFailed if the deployment would revert, RuntimeError if the
    mined transaction reverted.
    """
    chain_id = int(w3.eth.chain_id)
    log.info("[DEPLOY] Deploying %s to chain %d …", name, chain_id)

    contract = w3.eth.contract(abi=compiled["abi"], bytecode=compiled["bytecode"])
    fees = fetch_fee_params(w3)
    deploy_tx = contract.constructor(*constructor_args).build_transaction({
        "from":    account.address,
        "nonce":   w3.eth.get_transaction_count(account.address, "pending"),
        "chainId": chain_id,
        "gas":     1,  # replaced by the simulated estimate below
        **fees,
    })
    try:
        gas_est = int(w3.eth.estimate_gas(
            {"from": account.address, "data": deploy_tx["data"], "value": 0}
        ))
    except Exception as exc:
        raise PreflightFailed(f"deployment reverts in simulation: {exc}") from exc
    deploy_tx["gas"] = with_gas_margin(gas_est)
    max_fee = fees.get("maxFeePerGas", fees.get("gasPrice", 0))
    log.info("[DEPLOY] Simulation OK — gas limit %d (worst-case cost %s ETH)",
             deploy_tx["gas"], w3.from_wei(deploy_tx["gas"] * max_fee, "ether"))
    if dry_run:
        log.info("[DEPLOY] --dry-run: not broadcasting")
        return None

    signed = account.sign_transaction(deploy_tx)
    raw = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction")
    tx_hash = w3.eth.send_raw_transaction(raw)
    log.info("[DEPLOY] TX sent: %s", w3.to_hex(tx_hash))
    log.info("[DEPLOY] Waiting for confirmation (up to 300s) …")

    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=300)
    if int(receipt["status"]) != 1:
        raise RuntimeError(f"Deploy tx {w3.to_hex(tx_hash)} reverted (status=0)")
    address = receipt["contractAddress"]
    if not address:
        raise RuntimeError("Deploy failed — no contract address in receipt")

    price = receipt.get("effectiveGasPrice") or deploy_tx.get("gasPrice") or max_fee
    cost_eth = w3.from_wei(int(receipt["gasUsed"]) * int(price), "ether")
    log.info("[DEPLOY] %s deployed: %s  (gas=%d, cost=%s ETH)",
             name, address, receipt["gasUsed"], cost_eth)
    return address


# ═══════════════════════════════════════════════════════════════════════════════
# SAVE ABI + UPDATE .ENV
# ═══════════════════════════════════════════════════════════════════════════════

def update_env_var(env_path: Path, var: str, value: str) -> None:
    """
    Set VAR=value in an existing .env file atomically, preserving its file
    mode (it holds PRIVATE_KEY, so it is usually 0600) and all other lines.
    Lines written as `export VAR=...` are recognised too.
    """
    lines = env_path.read_text(encoding="utf-8").splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    out, found = [], False
    for line in lines:
        stripped = line.strip()
        key = stripped.split("=", 1)[0].strip() if "=" in stripped and not stripped.startswith("#") else ""
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if key == var:
            out.append(f"{var}={value}\n")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f"{var}={value}\n")
    mode = env_path.stat().st_mode & 0o777
    fd, tmp = tempfile.mkstemp(dir=str(env_path.parent), prefix=".env.tmp_")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("".join(out))
        os.replace(tmp, env_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_artifacts(name: str, compiled: dict, address: Optional[str] = None,
                   env_path: Optional[Path] = None) -> None:
    """
    Write ABI + bytecode to build/solidity/. Only when a real deployed
    *address* is given is it written to <name>.address.txt and .env — a
    compile-only run never touches the recorded address.
    """
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    abi_path  = BUILD_DIR / f"{name}.abi.json"
    bin_path  = BUILD_DIR / f"{name}.bin"
    addr_path = BUILD_DIR / f"{name}.address.txt"

    abi_path.write_text(json.dumps(compiled["abi"], indent=2))
    bin_path.write_text(compiled["bytecode"])
    log.info("[ARTIFACTS] %s → %s", name, BUILD_DIR)

    if not address:
        return
    from web3 import Web3
    if not Web3.is_address(address):
        raise ValueError(f"refusing to record invalid contract address {address!r}")
    addr_path.write_text(address)

    env_var = CONTRACT_ENV_VAR.get(name, "FLASH_RECEIVER_ADDRESS")
    env_path = env_path or ENV_FILE
    if env_path.exists():
        update_env_var(env_path, env_var, address)
        log.info("[ENV] %s=%s written to .env", env_var, address)
    else:
        log.warning("[ENV] %s not found — set %s=%s manually", env_path, env_var, address)


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════════

_BOLD  = "\033[1m"
_RED   = "\033[91m"
_DIM   = "\033[2m"
_RESET = "\033[0m"


def _c(text: str, colour: str) -> str:
    if not sys.stdout.isatty():
        return text
    return f"{colour}{text}{_RESET}"


def _banner(w3, account) -> None:
    chain_id = w3.eth.chain_id
    network  = {1: "Mainnet", 11155111: "Sepolia", 42161: "Arbitrum One",
                137: "Polygon"}.get(chain_id, f"Chain {chain_id}")
    balance  = w3.from_wei(w3.eth.get_balance(account.address), "ether")
    print()
    print(_c("  ╔══════════════════════════════════════════════════════════════╗", _RED))
    print(_c("  ║   D.L Platform Contract Compiler  —  Termux / Local Host     ║", _RED))
    print(_c("  ╚══════════════════════════════════════════════════════════════╝", _RED))
    print()
    print(f"  {_c('Network', _BOLD)} : {network}")
    print(f"  {_c('Wallet', _BOLD)}  : {account.address}")
    print(f"  {_c('Balance', _BOLD)} : {balance} ETH")
    print(f"  {_c('Profit →', _BOLD)}: {PROFIT_WALLET or 'NOT SET'}")
    print(_c("  ────────────────────────────────────────────────────────────────", _DIM))
    print("  Compile: py-solc-x → local solc (no remote / embedded fallbacks)")
    print()


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="AUREON Contract Compiler & Deployer")
    parser.add_argument("--contract",     default="FlashLoanArbitrage", help="Contract name to build")
    parser.add_argument("--compile-only", action="store_true",  help="Compile only, do not deploy")
    parser.add_argument("--deploy-only",  action="store_true",  help="Deploy from saved build/ artifacts")
    parser.add_argument("--no-deploy",    action="store_true",  help="Alias for --compile-only")
    parser.add_argument("--dry-run",      action="store_true",  help="Simulate the deployment only")
    args = parser.parse_args(argv)

    if args.no_deploy:
        args.compile_only = True

    name = args.contract
    if name not in CONTRACTS:
        log.error("Unknown contract '%s'. Available: %s", name, list(CONTRACTS.keys()))
        return 1
    cfg = CONTRACTS[name]

    w3 = account = None
    chain_id: Optional[int] = None
    if not args.compile_only:
        if not RPC_URL:
            log.error("RPC_URL not set in .env — required for deployment")
            return 1
        if not PRIVATE_KEY:
            log.error("PRIVATE_KEY not set in .env — required for deployment")
            return 1
        try:
            refuse_placeholder_key(PRIVATE_KEY)
        except PreflightFailed as exc:
            log.error("%s", exc)
            return 1
        from web3 import Web3
        w3 = Web3(Web3.HTTPProvider(RPC_URL))
        if not w3.is_connected():
            log.error("Cannot connect to RPC: %s", mask_rpc_url(RPC_URL))
            return 1
        chain_id = int(w3.eth.chain_id)
        env_chain = os.getenv("CHAIN_ID")
        if env_chain and env_chain.strip().isdigit() and int(env_chain) != chain_id:
            log.error("CHAIN_ID=%s in .env but RPC_URL is chain %d — refusing to deploy",
                      env_chain, chain_id)
            return 1
        account = w3.eth.account.from_key(PRIVATE_KEY)
        _banner(w3, account)
        # Validate constructor args before compiling, so misconfiguration fails fast.
        try:
            constructor_args = cfg["constructor_args"](chain_id)
        except ValueError as exc:
            log.error("%s", exc)
            return 1

    if args.deploy_only:
        abi_path = BUILD_DIR / f"{name}.abi.json"
        bin_path = BUILD_DIR / f"{name}.bin"
        if not abi_path.exists() or not bin_path.exists():
            log.error("No saved artifacts in %s — run without --deploy-only first", BUILD_DIR)
            return 1
        compiled = {
            "abi":      json.loads(abi_path.read_text()),
            "bytecode": bin_path.read_text().strip(),
        }
        log.info("[DEPLOY-ONLY] Loaded artifacts from %s", BUILD_DIR)
    else:
        log.info("[COMPILE] Starting %s …", name)
        t0 = time.monotonic()
        try:
            compiled = compile_contract(name, cfg)
        except CompilationError as exc:
            log.error("[COMPILE] %s", exc)
            return 1
        log.info("[COMPILE] Done in %.2fs", time.monotonic() - t0)
        save_artifacts(name, compiled)

    if args.compile_only:
        print()
        print(f"  ✓ {name} compiled — {len(compiled['bytecode']) // 2} bytes bytecode")
        print(f"  ✓ ABI saved to build/solidity/{name}.abi.json")
        return 0

    log.info("[DEPLOY] Constructor args: %s", constructor_args)
    try:
        address = deploy_contract(name, compiled, constructor_args, w3, account,
                                  dry_run=args.dry_run)
    except (PreflightFailed, ChainDataUnavailable, RuntimeError, ValueError) as exc:
        log.error("[DEPLOY] Failed: %s", exc)
        return 1
    if address is None:
        print(f"\n  ✓ {name} deployment simulated successfully (dry run, nothing sent)")
        return 0
    save_artifacts(name, compiled, address)
    print()
    print(f"  ✓ {name} deployed at {address}")
    print(f"  ✓ {CONTRACT_ENV_VAR.get(name, 'FLASH_RECEIVER_ADDRESS')} updated in .env")
    print(f"  ✓ ABI saved to build/solidity/{name}.abi.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
