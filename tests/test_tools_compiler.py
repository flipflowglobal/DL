"""Offline tests for compiler.py and the Solidity sources in contracts/."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

pytest.importorskip("web3")
import compiler  # noqa: E402


def test_registry_compiles_from_audited_files_only():
    # No inline / embedded / remote-compiled bytecode paths remain.
    assert not hasattr(compiler, "_SEPOLIA_BYTECODE")
    assert not hasattr(compiler, "_try_remix_api")
    for name, cfg in compiler.CONTRACTS.items():
        src = compiler.contract_source(cfg)
        assert f"contract {name}" in src


def test_parse_standard_json_output_errors_and_success():
    with pytest.raises(compiler.CompilationError):
        compiler.parse_standard_json_output("X", {"errors": [
            {"severity": "error", "formattedMessage": "ParserError: boom"}]})
    with pytest.raises(compiler.CompilationError):
        compiler.parse_standard_json_output("X", {"contracts": {}})
    out = {"errors": [{"severity": "warning", "message": "w"}],
           "contracts": {"X.sol": {"X": {"abi": [], "evm": {"bytecode": {"object": "6080"}}}}}}
    assert compiler.parse_standard_json_output("X", out) == {"abi": [], "bytecode": "6080"}


def test_compile_contract_raises_when_no_compiler(monkeypatch):
    monkeypatch.setattr(compiler, "_try_solcx", lambda *a: None)
    monkeypatch.setattr(compiler, "_try_local_solc", lambda *a: None)
    with pytest.raises(compiler.CompilationError, match="No Solidity compiler"):
        compiler.compile_contract("NexusFlashReceiver", compiler.CONTRACTS["NexusFlashReceiver"])


def test_constructor_args_follow_connected_chain(monkeypatch):
    assert compiler._require_aave_pool(42161) == ["0x794a61358D6845594F94dc1DB02A252b5b4814aD"]
    assert compiler._require_aave_pool(11155111) == [compiler.AAVE_POOL_SEPOLIA]
    with pytest.raises(ValueError):
        compiler._require_aave_pool(56)
    # Uniswap SwapRouter (deadline ABI) is not on Sepolia
    with pytest.raises(ValueError):
        compiler._require_aave_pool_and_router(11155111)
    pool, router = compiler._require_aave_pool_and_router(1)
    assert router == "0xE592427A0AEce92De3Edee1F18E0157C05861564"
    # FlashLoanArbitrage: mainnet only and requires a positive profit floor
    with pytest.raises(ValueError):
        compiler._require_fla_args(42161)
    monkeypatch.delenv("FLA_MIN_PROFIT_WEI", raising=False)
    with pytest.raises(ValueError):
        compiler._require_fla_args(1)
    monkeypatch.setenv("FLA_MIN_PROFIT_WEI", "0")
    with pytest.raises(ValueError):
        compiler._require_fla_args(1)
    monkeypatch.setenv("FLA_MIN_PROFIT_WEI", "1000")
    assert compiler._require_fla_args(1) == [compiler.AAVE_POOL_MAINNET, 1000]


def test_update_env_var_preserves_mode_and_other_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("PRIVATE_KEY=abc\nexport FLASH_RECEIVER_ADDRESS=0xold\n# c\nX=1")
    os.chmod(env, 0o600)
    compiler.update_env_var(env, "FLASH_RECEIVER_ADDRESS", "0xnew")
    assert env.read_text() == "PRIVATE_KEY=abc\nFLASH_RECEIVER_ADDRESS=0xnew\n# c\nX=1\n"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    compiler.update_env_var(env, "LIQUIDATION_EXECUTOR_ADDRESS", "0xliq")
    assert env.read_text().endswith("LIQUIDATION_EXECUTOR_ADDRESS=0xliq\n")


def test_save_artifacts_compile_only_never_touches_env(tmp_path, monkeypatch):
    monkeypatch.setattr(compiler, "BUILD_DIR", tmp_path / "build")
    env = tmp_path / ".env"
    env.write_text("FLASH_RECEIVER_ADDRESS=0x1111111111111111111111111111111111111111\n")
    compiler.save_artifacts("NexusFlashReceiver", {"abi": [], "bytecode": "6080"}, env_path=env)
    assert "0x1111111111111111111111111111111111111111" in env.read_text()
    assert not (tmp_path / "build" / "NexusFlashReceiver.address.txt").exists()
    with pytest.raises(ValueError):
        compiler.save_artifacts("NexusFlashReceiver", {"abi": [], "bytecode": "6080"},
                                address="PENDING", env_path=env)
    addr = "0x2222222222222222222222222222222222222222"
    compiler.save_artifacts("NexusFlashReceiver", {"abi": [], "bytecode": "6080"},
                            address=addr, env_path=env)
    assert f"FLASH_RECEIVER_ADDRESS={addr}" in env.read_text()


def test_main_refuses_placeholder_key(monkeypatch):
    monkeypatch.setattr(compiler, "RPC_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(compiler, "PRIVATE_KEY",
                        "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80")
    assert compiler.main(["--contract", "NexusFlashReceiver"]) == 1


def _have_compiler() -> bool:
    try:
        import solcx
        if "0.8.20" in [str(v) for v in solcx.get_installed_solc_versions()]:
            return True
    except Exception:
        pass
    return compiler._find_local_solc() is not None


@pytest.mark.skipif(not _have_compiler(), reason="no solc available offline")
@pytest.mark.parametrize("name, expected", [
    ("NexusFlashReceiver", {"initiate", "executeOperation", "withdraw", "setPaused"}),
    ("LiquidationExecutor", {"flashLiquidate", "executeOperation", "withdraw"}),
    ("FlashLoanArbitrage", {"initiate", "executeOperation", "withdraw", "setMinProfit"}),
])
def test_contracts_compile_with_expected_abi(name, expected, monkeypatch):
    # Never download a compiler during tests.
    monkeypatch.setattr(compiler, "_try_solcx", lambda *a: None)
    if compiler._find_local_solc() is None:
        pytest.skip("only py-solc-x available")
    out = compiler.compile_contract(name, compiler.CONTRACTS[name])
    fns = {e["name"] for e in out["abi"] if e.get("type") == "function"}
    assert expected <= fns
    # EIP-170 contract size limit
    assert 0 < len(out["bytecode"]) // 2 <= 24_576


def test_solidity_sources_have_safety_guards():
    src = {p.name: p.read_text() for p in Path(compiler.SOL_DIR).glob("*.sol")}
    for name in ("NexusFlashReceiver.sol", "LiquidationExecutor.sol", "FlashLoanArbitrage.sol"):
        s = src[name]
        assert "onlyPool" in s and "initiator == address(this)" in s
        assert "onlyOwner" in s
    nfr = src["NexusFlashReceiver.sol"]
    # closed route, Camelot's real router ABI, balance-delta Curve accounting
    assert "route must start with asset" in nfr
    assert "swapExactTokensForTokensSupportingFeeOnTransferTokens" in nfr
    assert "abi.decode(data, (uint256))" not in nfr
    le = src["LiquidationExecutor.sol"]
    assert "preexisting" in le  # profit measured against pre-loan balance
