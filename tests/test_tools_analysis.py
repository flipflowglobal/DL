"""Offline tests for hinsdale/hinsdale.py, scripts/lint_alignment.py,
scripts/merkle_lint.py and test_harness.py."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(mod)
    return mod


hinsdale = _load("hinsdale_mod", REPO / "hinsdale" / "hinsdale.py")


# ── hinsdale Python analyser ──────────────────────────────────────────────────

def _dispatcher(selectors):
    """PUSH0 CALLDATALOAD PUSH1 e0 SHR, then DUP1 PUSH4 sel EQ PUSH2 dest JUMPI per selector."""
    code = bytes.fromhex("5f35" "60e0" "1c")
    for i, sel in enumerate(selectors):
        code += bytes([0x80, 0x63]) + sel.to_bytes(4, "big") + bytes([0x14, 0x61]) \
            + (0x100 + i).to_bytes(2, "big") + bytes([0x57])
    return code + bytes([0x00])


def test_disassembler_stack_effects_and_push_immediates():
    ins = hinsdale._py_disassemble(bytes.fromhex("6080604052" "7f" + "11" * 32 + "f1" "32"))
    assert [i.mnemonic for i in ins] == ["PUSH1", "PUSH1", "MSTORE", "PUSH32", "CALL", "ORIGIN"]
    assert ins[2].stack_in == 2 and ins[2].stack_out == 0
    assert ins[3].imm_u256 == int("11" * 32, 16)   # PUSH32 immediates fully decoded
    assert ins[4].stack_in == 7 and ins[4].category == "SYSTEM"


def test_fallback_recovers_selectors_and_token_standard():
    erc20 = [0x18160ddd, 0x70a08231, 0xa9059cbb, 0x095ea7b3, 0x23b872dd, 0xdd62ed3e]
    r = hinsdale._py_fallback(_dispatcher(erc20))
    assert [int(f.selector, 16) for f in r.functions] == erc20
    assert r.signatures.resolved_count == 6
    assert r.metadata.is_erc20_like and not r.metadata.is_erc721_like
    assert r.metadata.is_runtime


def test_fallback_security_flags_and_proxy_detection():
    # EIP-1167 minimal proxy runtime
    proxy = bytes.fromhex("363d3d373d3d3d363d73" + "be" * 20 +
                          "5af43d82803e903d91602b57fd5bf3")
    r = hinsdale._py_fallback(proxy)
    assert r.metadata.is_proxy and r.security.has_delegatecall
    assert any(f.id == "DELEGATECALL" for f in r.findings)
    r2 = hinsdale._py_fallback(bytes.fromhex("32ff"))
    assert r2.security.has_tx_origin and r2.security.has_selfdestruct
    assert r2.risk_score == 40 + 10


def test_split_metadata_reads_solc_version():
    cbor = bytes.fromhex("a2") + b"\x64ipfs\x58\x22" + b"\x00" * 34 + b"\x64solc\x43" + bytes([0, 8, 20])
    code = bytes.fromhex("6080") + cbor + len(cbor).to_bytes(2, "big")
    stripped, ver = hinsdale.split_metadata(code)
    assert stripped == bytes.fromhex("6080") and ver == "0.8.20"
    assert hinsdale.split_metadata(bytes.fromhex("600160020100")) == (bytes.fromhex("600160020100"), None)


def test_rust_backend_called_with_json_flag_and_stdin(monkeypatch):
    seen = {}

    def _run(cmd, input, capture_output, text, timeout):
        seen["cmd"], seen["input"] = cmd, input
        return subprocess.CompletedProcess(cmd, 0, stdout="not json", stderr="")

    h = hinsdale.Hinsdale.__new__(hinsdale.Hinsdale)
    h._binary, h._using_rust = "/bin/hinsdale-cli", True
    monkeypatch.setattr(hinsdale.subprocess, "run", _run)
    r = h.analyze("0x6080")
    assert seen["cmd"] == ["/bin/hinsdale-cli", "--json"] and seen["input"] == "6080"
    # unparsable output → real Python analysis, not a crash or a fake report
    assert r.disassembly.instruction_count == 1


# ── lint_alignment ────────────────────────────────────────────────────────────

lint = _load("lint_alignment_mod", REPO / "scripts" / "lint_alignment.py")


def test_lint_flags_keys_by_context_and_zero_slippage():
    src = (
        f'PRIVATE_KEY = "0x{"ab" * 32}"\n'
        f'TRANSFER_TOPIC = "0x{"cd" * 32}"\n'
        f'acct = Account.from_key("{"12" * 32}")\n'
        'p = {"amountOutMinimum": 0}\n'
        'router.swapExactTokensForTokens(a, 0, path, me, dl)\n'
        'eval("1")\n'
        'import re; re.compile("x")\n'
    )
    got = {(f.line, f.rule, f.severity) for f in lint.scan_source(src)}
    assert (1, "no-hardcoded-key", "error") in got
    assert not any(line == 2 for line, *_ in got)
    assert (3, "no-hardcoded-key", "error") in got
    assert (4, "no-zero-slippage", "error") in got
    assert (5, "no-zero-slippage", "error") in got
    assert (6, "no-dangerous-call", "error") in got
    assert not any(line == 7 for line, *_ in got)


def test_lint_ignores_public_test_keys_kept_for_refusal():
    src = 'KNOWN = {"ac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"}\n'
    assert lint.scan_source(src) == []


# ── merkle_lint ───────────────────────────────────────────────────────────────

merkle = _load("merkle_lint_mod", REPO / "scripts" / "merkle_lint.py")


def test_merkle_root_matches_manual_computation(tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    a.write_bytes(b"x")
    b.write_bytes(b"")
    c.write_bytes(b"y")
    res = merkle.aggregate([str(a), str(b), str(c)])
    h = [hashlib.sha256(d).hexdigest() for d in (b"x", b"", b"y")]
    l1 = hashlib.sha256(bytes.fromhex(h[0]) + bytes.fromhex(h[1])).hexdigest()
    l2 = hashlib.sha256(bytes.fromhex(h[2]) + bytes.fromhex(h[2])).hexdigest()
    assert res["root"] == hashlib.sha256(bytes.fromhex(l1) + bytes.fromhex(l2)).hexdigest()
    assert res["clean"] is False


def test_merkle_missing_input_is_not_clean(tmp_path, capsys):
    empty = tmp_path / "e"
    empty.write_bytes(b"")
    assert merkle.main(["--inputs", str(empty)]) == 0
    assert json.loads(capsys.readouterr().out)["root"] == "0" * 64
    assert merkle.main(["--inputs", str(empty), str(tmp_path / "missing")]) == 2
    capsys.readouterr()
    assert merkle.main(["--inputs", str(tmp_path / "missing"), "--allow-missing"]) == 0


# ── test_harness ──────────────────────────────────────────────────────────────

def test_harness_hit_records_exactly_once_and_handles_204():
    httpx = pytest.importorskip("httpx")
    import asyncio
    harness = _load("harness_mod", REPO / "test_harness.py")

    def handler(request):
        if request.method == "DELETE":
            return httpx.Response(204)
        if request.url.path == "/bad":
            return httpx.Response(500, json={"detail": "x"})
        return httpx.Response(200, json={"agent_id": "a1"})

    async def go():
        m = harness.Metrics()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="http://t") as c:
            assert await harness.hit(c, "DELETE", "/agents/1", m) is None
            assert await harness.hit(c, "GET", "/ok", m) == {"agent_id": "a1"}
            assert await harness.hit(c, "GET", "/bad", m) is None
        return m

    m = asyncio.run(go())
    assert m.total_requests == 3 and m.successes == 2 and m.failures == 1
    assert m.status_codes == {204: 1, 200: 1, 500: 1}


def test_harness_percentile_nearest_rank():
    harness = _load("harness_mod2", REPO / "test_harness.py")
    m = harness.Metrics(latencies=[float(i) for i in range(1, 101)])
    assert m.percentile(50) == 50.0 and m.percentile(99) == 99.0 and m.percentile(100) == 100.0
