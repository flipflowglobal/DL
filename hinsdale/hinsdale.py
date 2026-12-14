"""
hinsdale.py — Python interface to the Hinsdale EVM decompiler
=============================================================

Wraps the Rust `hinsdale-cli` binary via subprocess (zero-copy JSON pipe).
Falls back to pure-Python disassembler if binary not found.

Usage:
    from hinsdale import Hinsdale
    h = Hinsdale()
    r = h.analyze("608060405234801561000f...")
    print(r.pseudo_source)
    print(r.risk_score)

CLI:
    python hinsdale.py <hex>
    python hinsdale.py --file contract.bin
    python hinsdale.py --hex-file contract.hex
    python hinsdale.py --security-only <hex>
    python hinsdale.py --sigs-only <hex>
    python hinsdale.py --disasm-only <hex>
    python hinsdale.py --json <hex>
"""

from __future__ import annotations
import argparse
import json
import logging
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

_log = logging.getLogger("hinsdale")

# ── Location of the Rust binary ────────────────────────────────────────────
_HERE       = Path(__file__).parent
_BINARY     = _HERE / "target" / "release" / "hinsdale-cli"
_BINARY_ALT = Path(shutil.which("hinsdale-cli") or "") if shutil.which("hinsdale-cli") else None


# ══════════════════════════════════════════════════════════════════════════════
# Data classes for the Rust JSON output (not guaranteed to be exact 1:1 mirrors)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class Instruction:
    offset:    int
    opcode:    int
    mnemonic:  str
    imm:       Optional[str]
    imm_u256:  Optional[int]
    category:  str
    stack_in:  int
    stack_out: int

    def __str__(self):
        imm = f" 0x{self.imm}" if self.imm else ""
        return f"0x{self.offset:04x}  {self.opcode:02x}  {self.mnemonic:<14}{imm}"


@dataclass
class Disassembly:
    instructions:      list[Instruction]
    jumpdests:         list[int]
    total_bytes:       int
    instruction_count: int


@dataclass
class CfgSummary:
    block_count:    int
    edge_count:     int
    jumpdest_count: int


@dataclass
class FunctionSig:
    """Mirrors Rust FunctionSignature: selector, offset, known_name, signature."""
    selector:   str
    offset:     int
    known_name: Optional[str]
    signature:  Optional[str]


@dataclass
class SignatureReport:
    """Mirrors Rust SignatureReport: functions, selector_count, resolved_count."""
    functions:      list[FunctionSig]
    selector_count: int
    resolved_count: int


@dataclass
class Finding:
    """Mirrors Rust SecurityFinding: id, title, severity, offset, description."""
    id:          str
    title:       str
    severity:    str
    offset:      Optional[int]
    description: str

    def __str__(self):
        loc = f"0x{self.offset:04x}" if self.offset is not None else "—"
        return f"[{self.severity:8s}] {self.title} (@ {loc})\n           {self.description}"


@dataclass
class SecurityReport:
    """Mirrors Rust SecurityReport."""
    findings:          list[Finding]
    has_selfdestruct:  bool
    has_delegatecall:  bool
    has_create2:       bool
    has_tx_origin:     bool
    has_timestamp_dep: bool
    has_reenter_risk:  bool
    has_unchecked_ret: bool
    risk_score:        int


@dataclass
class StorageSlot:
    slot:   int
    usages: list[str]


@dataclass
class DecompiledOutput:
    pseudo_source: str          # maps to Rust "pseudo_code"
    functions:     list[dict]
    storage_slots: list[StorageSlot]


@dataclass
class Metadata:
    bytecode_len:       int
    is_runtime:         bool
    solc_version_hint:  Optional[str]
    is_proxy:           bool
    is_erc20_like:      bool
    is_erc721_like:     bool


@dataclass
class HinsdaleReport:
    metadata:    Metadata
    disassembly: Disassembly
    cfg_summary: CfgSummary
    signatures:  SignatureReport
    security:    SecurityReport
    decompiled:  DecompiledOutput
    elapsed_ms:  float
    raw:         dict = field(default_factory=dict, repr=False)

    # ── Convenience properties ────────────────────────────────────────────

    @property
    def pseudo_source(self) -> str:
        return self.decompiled.pseudo_source

    @property
    def risk_score(self) -> int:
        return self.security.risk_score

    @property
    def functions(self) -> list[FunctionSig]:
        return self.signatures.functions

    @property
    def findings(self) -> list[Finding]:
        return self.security.findings

    def summary(self) -> str:
        return (
            f"HINSDALE │ {self.metadata.bytecode_len} bytes │ "
            f"{self.disassembly.instruction_count} instrs │ "
            f"{self.cfg_summary.block_count} blocks │ "
            f"{len(self.signatures.functions)} fns │ "
            f"{len(self.security.findings)} findings │ "
            f"risk={self.security.risk_score} │ "
            f"{self.elapsed_ms:.1f}ms"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Report parser (JSON → dataclasses)
# ══════════════════════════════════════════════════════════════════════════════

def _parse_report(data: dict) -> HinsdaleReport:
    d  = data["disassembly"]
    cs = data["cfg_summary"]
    sg = data["signatures"]
    se = data["security"]
    dc = data["decompiled"]
    md = data["metadata"]

    instructions = [
        Instruction(
            offset   = i["offset"],
            opcode   = i["opcode"],
            mnemonic = i["mnemonic"],
            imm      = i.get("imm"),
            imm_u256 = i.get("imm_u256"),
            category = i["category"],
            stack_in = i["stack_in"],
            stack_out= i["stack_out"],
        )
        for i in d["instructions"]
    ]

    disasm = Disassembly(
        instructions      = instructions,
        jumpdests         = d["jumpdests"],
        total_bytes       = d["total_bytes"],
        instruction_count = d["instruction_count"],
    )

    cfg_summary = CfgSummary(
        block_count    = cs["block_count"],
        edge_count     = cs["edge_count"],
        jumpdest_count = cs["jumpdest_count"],
    )

    functions = [
        FunctionSig(
            selector   = f["selector"],
            offset     = f.get("offset", 0),
            known_name = f.get("known_name"),
            signature  = f.get("signature"),
        )
        for f in sg["functions"]
    ]

    sigs = SignatureReport(
        functions      = functions,
        selector_count = sg.get("selector_count", len(functions)),
        resolved_count = sg.get("resolved_count", 0),
    )

    findings = [
        Finding(
            id          = fi.get("id", "UNKNOWN"),
            title       = fi.get("title", fi.get("id", "Unknown")),
            severity    = str(fi.get("severity", "Info")),
            offset      = fi.get("offset"),
            description = fi.get("description", ""),
        )
        for fi in se["findings"]
    ]

    security = SecurityReport(
        findings          = findings,
        has_selfdestruct  = se.get("has_selfdestruct", False),
        has_delegatecall  = se.get("has_delegatecall", False),
        has_create2       = se.get("has_create2", False),
        has_tx_origin     = se.get("has_tx_origin", False),
        has_timestamp_dep = se.get("has_timestamp_dep", False),
        has_reenter_risk  = se.get("has_reenter_risk", False),
        has_unchecked_ret = se.get("has_unchecked_ret", False),
        risk_score        = se.get("risk_score", 0),
    )

    def _fmt_ty(ty: object) -> str:
        """Normalize a Rust-serialized EvmType enum value to a readable string."""
        if ty is None:
            return "?"
        if isinstance(ty, bool):
            return "bool"
        if isinstance(ty, (int, float)):
            return str(ty)
        if isinstance(ty, str):
            return ty
        if isinstance(ty, list):
            return "(" + ", ".join(_fmt_ty(i) for i in ty) + ")"
        if isinstance(ty, dict) and len(ty) == 1:
            kind, val = next(iter(ty.items()))
            if kind == "Uint":       return f"uint{val}"
            if kind == "Int":        return f"int{val}"
            if kind == "Bytes":      return f"bytes{val}"
            if kind == "Address":    return "address"
            if kind == "Bool":       return "bool"
            if kind == "String":     return "string"
            if kind == "DynamicBytes": return "bytes"
            if kind == "Unknown":    return "?"
            if kind == "Array":      return f"{_fmt_ty(val)}[]"
            if kind == "FixedArray" and isinstance(val, dict):
                inner = val.get("ty") or val.get("inner") or val.get("element")
                size  = val.get("size") or val.get("len") or "?"
                return f"{_fmt_ty(inner)}[{size}]"
            if kind == "Mapping" and isinstance(val, dict):
                k = val.get("key") or val.get("from", "?")
                v = val.get("value") or val.get("to", "?")
                return f"mapping({_fmt_ty(k)} => {_fmt_ty(v)})"
            if kind == "Tuple":
                items = val if isinstance(val, list) else [val]
                return "(" + ", ".join(_fmt_ty(i) for i in items) + ")"
        return json.dumps(ty, sort_keys=True)

    storage_slots = [
        StorageSlot(
            slot   = s.get("slot", 0),
            usages = [_fmt_ty(u) for u in (s.get("usages") or [s.get("ty", "?")])]
        )
        for s in dc.get("storage_vars") or dc.get("storage_slots") or []
    ]

    decompiled = DecompiledOutput(
        # Rust emits "pseudo_code"; fall back to "pseudo_source" for forward compat
        pseudo_source = dc.get("pseudo_code", dc.get("pseudo_source", "")),
        functions     = dc.get("functions", []),
        storage_slots = storage_slots,
    )

    metadata = Metadata(
        bytecode_len      = md["bytecode_len"],
        is_runtime        = md["is_runtime"],
        solc_version_hint = md.get("solc_version_hint"),
        is_proxy          = md["is_proxy"],
        is_erc20_like     = md["is_erc20_like"],
        is_erc721_like    = md["is_erc721_like"],
    )

    return HinsdaleReport(
        metadata    = metadata,
        disassembly = disasm,
        cfg_summary = cfg_summary,
        signatures  = sigs,
        security    = security,
        decompiled  = decompiled,
        elapsed_ms  = data.get("elapsed_ms", 0.0),
        raw         = data,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Pure-Python fallback disassembler
# (used when Rust binary not compiled yet — basic disasm only)
# ══════════════════════════════════════════════════════════════════════════════

# opcode -> (mnemonic, stack_in, stack_out)   (Cancun opcode set)
_OPCODES: dict[int, tuple[str, int, int]] = {
    0x00: ("STOP", 0, 0), 0x01: ("ADD", 2, 1), 0x02: ("MUL", 2, 1),
    0x03: ("SUB", 2, 1), 0x04: ("DIV", 2, 1), 0x05: ("SDIV", 2, 1),
    0x06: ("MOD", 2, 1), 0x07: ("SMOD", 2, 1), 0x08: ("ADDMOD", 3, 1),
    0x09: ("MULMOD", 3, 1), 0x0a: ("EXP", 2, 1), 0x0b: ("SIGNEXTEND", 2, 1),
    0x10: ("LT", 2, 1), 0x11: ("GT", 2, 1), 0x12: ("SLT", 2, 1),
    0x13: ("SGT", 2, 1), 0x14: ("EQ", 2, 1), 0x15: ("ISZERO", 1, 1),
    0x16: ("AND", 2, 1), 0x17: ("OR", 2, 1), 0x18: ("XOR", 2, 1),
    0x19: ("NOT", 1, 1), 0x1a: ("BYTE", 2, 1), 0x1b: ("SHL", 2, 1),
    0x1c: ("SHR", 2, 1), 0x1d: ("SAR", 2, 1),
    0x20: ("KECCAK256", 2, 1),
    0x30: ("ADDRESS", 0, 1), 0x31: ("BALANCE", 1, 1), 0x32: ("ORIGIN", 0, 1),
    0x33: ("CALLER", 0, 1), 0x34: ("CALLVALUE", 0, 1), 0x35: ("CALLDATALOAD", 1, 1),
    0x36: ("CALLDATASIZE", 0, 1), 0x37: ("CALLDATACOPY", 3, 0), 0x38: ("CODESIZE", 0, 1),
    0x39: ("CODECOPY", 3, 0), 0x3a: ("GASPRICE", 0, 1), 0x3b: ("EXTCODESIZE", 1, 1),
    0x3c: ("EXTCODECOPY", 4, 0), 0x3d: ("RETURNDATASIZE", 0, 1),
    0x3e: ("RETURNDATACOPY", 3, 0), 0x3f: ("EXTCODEHASH", 1, 1),
    0x40: ("BLOCKHASH", 1, 1), 0x41: ("COINBASE", 0, 1), 0x42: ("TIMESTAMP", 0, 1),
    0x43: ("NUMBER", 0, 1), 0x44: ("PREVRANDAO", 0, 1), 0x45: ("GASLIMIT", 0, 1),
    0x46: ("CHAINID", 0, 1), 0x47: ("SELFBALANCE", 0, 1), 0x48: ("BASEFEE", 0, 1),
    0x49: ("BLOBHASH", 1, 1), 0x4a: ("BLOBBASEFEE", 0, 1),
    0x50: ("POP", 1, 0), 0x51: ("MLOAD", 1, 1), 0x52: ("MSTORE", 2, 0),
    0x53: ("MSTORE8", 2, 0), 0x54: ("SLOAD", 1, 1), 0x55: ("SSTORE", 2, 0),
    0x56: ("JUMP", 1, 0), 0x57: ("JUMPI", 2, 0), 0x58: ("PC", 0, 1),
    0x59: ("MSIZE", 0, 1), 0x5a: ("GAS", 0, 1), 0x5b: ("JUMPDEST", 0, 0),
    0x5c: ("TLOAD", 1, 1), 0x5d: ("TSTORE", 2, 0), 0x5e: ("MCOPY", 3, 0),
    0x5f: ("PUSH0", 0, 1),
    0xa0: ("LOG0", 2, 0), 0xa1: ("LOG1", 3, 0), 0xa2: ("LOG2", 4, 0),
    0xa3: ("LOG3", 5, 0), 0xa4: ("LOG4", 6, 0),
    0xf0: ("CREATE", 3, 1), 0xf1: ("CALL", 7, 1), 0xf2: ("CALLCODE", 7, 1),
    0xf3: ("RETURN", 2, 0), 0xf4: ("DELEGATECALL", 6, 1), 0xf5: ("CREATE2", 4, 1),
    0xfa: ("STATICCALL", 6, 1), 0xfd: ("REVERT", 2, 0), 0xfe: ("INVALID", 0, 0),
    0xff: ("SELFDESTRUCT", 1, 0),
}
for _i in range(1, 33):
    _OPCODES[0x5f + _i] = (f"PUSH{_i}", 0, 1)
for _i in range(1, 17):
    _OPCODES[0x7f + _i] = (f"DUP{_i}", _i, _i + 1)
    _OPCODES[0x8f + _i] = (f"SWAP{_i}", _i + 1, _i + 1)

# Backwards-compatible name -> mnemonic view
_MNEMONICS: dict[int, str] = {op: v[0] for op, v in _OPCODES.items()}


def _category(op: int) -> str:
    if 0x5f <= op <= 0x9f or op == 0x50:
        return "STACK"
    if op in (0x56, 0x57, 0x58, 0x5b, 0x00, 0xf3, 0xfd, 0xfe):
        return "FLOW"
    if op in (0x54, 0x55, 0x5c, 0x5d):
        return "STORAGE"
    if op in (0x51, 0x52, 0x53, 0x59, 0x5e):
        return "MEMORY"
    if op in (0xf0, 0xf1, 0xf2, 0xf4, 0xf5, 0xfa, 0xff):
        return "SYSTEM"
    if 0xa0 <= op <= 0xa4:
        return "LOG"
    if 0x30 <= op <= 0x4a:
        return "ENV"
    if op <= 0x20:
        return "ARITH"
    return "MISC"


# Well-known 4-byte selectors (keccak256 of the canonical signature).
_KNOWN_SELECTORS: dict[int, str] = {
    0x18160ddd: "totalSupply()",
    0x70a08231: "balanceOf(address)",
    0xa9059cbb: "transfer(address,uint256)",
    0x095ea7b3: "approve(address,uint256)",
    0x23b872dd: "transferFrom(address,address,uint256)",
    0xdd62ed3e: "allowance(address,address)",
    0x06fdde03: "name()",
    0x95d89b41: "symbol()",
    0x313ce567: "decimals()",
    0x6352211e: "ownerOf(uint256)",
    0x42842e0e: "safeTransferFrom(address,address,uint256)",
    0xb88d4fde: "safeTransferFrom(address,address,uint256,bytes)",
    0xa22cb465: "setApprovalForAll(address,bool)",
    0xe985e9c5: "isApprovedForAll(address,address)",
    0x081812fc: "getApproved(uint256)",
    0x01ffc9a7: "supportsInterface(bytes4)",
    0x8da5cb5b: "owner()",
    0xf2fde38b: "transferOwnership(address)",
    0x715018a6: "renounceOwnership()",
    0x1b11d0ff: "executeOperation(address,uint256,uint256,address,bytes)",
    0x42b0b77c: "flashLoanSimple(address,address,uint256,bytes,uint16)",
}

_ERC20_CORE = {0x18160ddd, 0x70a08231, 0xa9059cbb, 0x095ea7b3, 0x23b872dd, 0xdd62ed3e}
_ERC721_CORE = {0x70a08231, 0x6352211e, 0x42842e0e, 0xa22cb465, 0xe985e9c5}

# EIP-1167 minimal proxy runtime prefix and EIP-1967 implementation slot.
_EIP1167_PREFIX = bytes.fromhex("363d3d373d3d3d363d73")
_EIP1967_IMPL_SLOT = 0x360894A13BA1A3210667C828492DB98DCA3E2076CC3735A920A3CA505D382BBC


def split_metadata(bytecode: bytes) -> tuple[bytes, Optional[str]]:
    """
    Strip the solc CBOR metadata trailer (last 2 bytes = its length) and
    return (code, solc_version or None). Bytecode without a recognisable
    trailer is returned unchanged.
    """
    if len(bytecode) < 4:
        return bytecode, None
    n = int.from_bytes(bytecode[-2:], "big")
    if n == 0 or n + 2 > len(bytecode):
        return bytecode, None
    cbor = bytecode[-2 - n:-2]
    # CBOR map header (a1..a5) and a known key: "ipfs" / "bzzr0" / "bzzr1" / "solc"
    if not (0xa1 <= cbor[0] <= 0xa5 and (b"ipfs" in cbor or b"bzzr" in cbor or b"solc" in cbor)):
        return bytecode, None
    version = None
    idx = cbor.find(b"\x64solc\x43")   # text(4) "solc" -> bytes(3) major.minor.patch
    if idx >= 0 and idx + 9 <= len(cbor):
        maj, mnr, pat = cbor[idx + 6: idx + 9]
        version = f"{maj}.{mnr}.{pat}"
    return bytecode[:-2 - n], version


def _py_disassemble(bytecode: bytes) -> list[Instruction]:
    instrs = []
    i = 0
    while i < len(bytecode):
        b = bytecode[i]
        mn, s_in, s_out = _OPCODES.get(b, (f"UNKNOWN_{b:02x}", 0, 0))
        push_n = b - 0x5f if 0x60 <= b <= 0x7f else 0
        imm_bytes = bytecode[i+1 : i+1+push_n] if push_n else b""
        imm_hex  = imm_bytes.hex() if imm_bytes else None
        imm_int  = int.from_bytes(imm_bytes, "big") if imm_bytes else None
        instrs.append(Instruction(
            offset=i, opcode=b, mnemonic=mn,
            imm=imm_hex, imm_u256=imm_int,
            category=_category(b),
            stack_in=s_in, stack_out=s_out,
        ))
        i += 1 + push_n
    return instrs


def _find_selectors(instrs: list[Instruction]) -> list[int]:
    """
    Solidity/Vyper dispatcher pattern: PUSH3/PUSH4 <selector> … EQ … JUMPI.
    (Selectors with a leading zero byte are emitted as PUSH3.)
    """
    found: list[int] = []
    seen: set[int] = set()
    for i, ins in enumerate(instrs):
        if ins.opcode in (0x62, 0x63) and ins.imm_u256 is not None:
            nearby = instrs[i + 1:i + 6]
            if any(x.opcode == 0x14 for x in nearby) and any(x.opcode == 0x57 for x in nearby):
                if ins.imm_u256 not in seen:
                    seen.add(ins.imm_u256)
                    found.append(i)
    return found


_SEVERITY_WEIGHT = {"Critical": 40, "High": 25, "Medium": 10, "Low": 5, "Info": 0}


def _py_fallback(bytecode: bytes) -> HinsdaleReport:
    """
    Pure Python fallback: real disassembly (stack effects, categories),
    dispatcher selector recovery, opcode-level security flags, proxy and
    token-standard detection. No CFG / decompilation — those need the Rust
    binary, and the report says so instead of inventing them.
    """
    t0 = time.monotonic()
    code, solc_version = split_metadata(bytecode)
    instrs = _py_disassemble(code)
    jumpdests = [x.offset for x in instrs if x.opcode == 0x5b]
    ops = {x.opcode for x in instrs}

    disasm = Disassembly(
        instructions=instrs, jumpdests=jumpdests,
        total_bytes=len(bytecode), instruction_count=len(instrs),
    )

    functions = []
    for idx in _find_selectors(instrs):
        ins = instrs[idx]
        sel = ins.imm_u256
        known = _KNOWN_SELECTORS.get(sel)
        functions.append(FunctionSig(
            selector=f"0x{sel:08x}", offset=ins.offset,
            known_name=known.split("(")[0] if known else None, signature=known,
        ))
    selector_set = {int(f.selector, 16) for f in functions}

    sigs = SignatureReport(
        functions=functions,
        selector_count=len(functions),
        resolved_count=sum(1 for f in functions if f.signature),
    )

    has_sd = 0xff in ops
    has_dc = 0xf4 in ops
    has_origin = 0x32 in ops
    has_callcode = 0xf2 in ops
    findings = []

    def _first(op: int) -> Optional[int]:
        return next((x.offset for x in instrs if x.opcode == op), None)

    if has_sd:
        findings.append(Finding("SELFDESTRUCT", "SELFDESTRUCT", "Critical", _first(0xff),
                                "Contract contains SELFDESTRUCT"))
    if has_dc:
        findings.append(Finding("DELEGATECALL", "DELEGATECALL", "High", _first(0xf4),
                                "DELEGATECALL present — callee code runs with this contract's storage"))
    if has_callcode:
        findings.append(Finding("CALLCODE", "CALLCODE", "High", _first(0xf2),
                                "Deprecated CALLCODE present"))
    if has_origin:
        findings.append(Finding("TX_ORIGIN", "tx.origin use", "Medium", _first(0x32),
                                "ORIGIN opcode present — tx.origin auth is phishable"))

    security = SecurityReport(
        findings=findings,
        has_selfdestruct=has_sd,
        has_delegatecall=has_dc,
        has_create2=0xf5 in ops,
        has_tx_origin=has_origin,
        has_timestamp_dep=0x42 in ops,
        # Reentrancy / unchecked-return need data-flow analysis (Rust backend).
        has_reenter_risk=False,
        has_unchecked_ret=False,
        risk_score=min(sum(_SEVERITY_WEIGHT.get(f.severity, 0) for f in findings), 100),
    )

    # Creation (init) code copies the runtime with CODECOPY and RETURNs it
    # before the first INVALID separator; runtime code does not.
    first_invalid = next((k for k, x in enumerate(instrs) if x.opcode == 0xfe), len(instrs))
    head = {x.opcode for x in instrs[:first_invalid]}
    is_init = 0x39 in head and 0xf3 in head and first_invalid < len(instrs)

    is_proxy = code.startswith(_EIP1167_PREFIX) or (
        has_dc and any(x.imm_u256 == _EIP1967_IMPL_SLOT for x in instrs if x.opcode == 0x7f)
    )

    elapsed_ms = (time.monotonic() - t0) * 1000

    return HinsdaleReport(
        metadata=Metadata(
            bytecode_len=len(bytecode),
            is_runtime=not is_init,
            solc_version_hint=solc_version,
            is_proxy=is_proxy,
            is_erc20_like=_ERC20_CORE <= selector_set,
            is_erc721_like=_ERC721_CORE <= selector_set,
        ),
        disassembly=disasm,
        # Only the JUMPDEST count is known without CFG construction.
        cfg_summary=CfgSummary(0, 0, len(jumpdests)),
        signatures=sigs,
        security=security,
        decompiled=DecompiledOutput(
            "// [Python fallback — no decompilation; build the Rust binary "
            "(cargo build --release in hinsdale/) for CFG and pseudo-source]", [], []
        ),
        elapsed_ms=elapsed_ms,
        raw={},
    )


# ══════════════════════════════════════════════════════════════════════════════
# Main interface class
# ══════════════════════════════════════════════════════════════════════════════

class Hinsdale:
    """
    Hinsdale EVM decompiler interface.

    Automatically uses Rust binary if compiled, falls back to Python.

    >>> h = Hinsdale()
    >>> r = h.analyze("608060405234801561000f575f80fd...")
    >>> print(r.summary())
    >>> print(r.pseudo_source)
    """

    def __init__(self, binary: Optional[str] = None):
        self._binary = None
        candidates = [
            binary,
            str(_BINARY),
            str(_BINARY_ALT) if _BINARY_ALT else None,
            "hinsdale-cli",
        ]
        for c in candidates:
            if c and Path(c).exists():
                self._binary = c
                break
            elif c and shutil.which(c):
                self._binary = shutil.which(c)
                break

        self._using_rust = bool(self._binary)

    @property
    def backend(self) -> str:
        return f"Rust ({self._binary})" if self._using_rust else "Python (fallback)"

    def analyze(self, bytecode: str | bytes) -> HinsdaleReport:
        """
        Analyze EVM bytecode.
        bytecode: hex string (with/without 0x prefix) or raw bytes.
        """
        if isinstance(bytecode, str):
            raw = bytes.fromhex(bytecode.strip().removeprefix("0x"))
        else:
            raw = bytecode

        if self._using_rust:
            return self._run_rust(raw)
        else:
            return _py_fallback(raw)

    def analyze_file(self, path: str | Path) -> HinsdaleReport:
        """Analyze a binary .bin file or hex .hex file."""
        p = Path(path)
        if p.suffix == ".hex":
            return self.analyze(p.read_text().strip())
        else:
            return self.analyze(p.read_bytes())

    def _run_rust(self, raw: bytes) -> HinsdaleReport:
        """
        Run hinsdale-cli with --json, passing the hex on stdin (argv would
        hit the OS argument-length limit on large contracts). Both the repo's
        CLI (JSON by default, ignores unknown flags) and the packaged CLI
        (text by default, JSON with --json) accept this form.
        If the binary is missing or its output is not a parsable JSON report,
        the pure-Python analyser is used and a warning is logged.
        """
        try:
            result = subprocess.run(
                [self._binary, "--json"],
                input=raw.hex(),
                capture_output=True,
                text=True,
                timeout=120,
            )
        except FileNotFoundError:
            self._using_rust = False
            return _py_fallback(raw)
        if result.returncode != 0:
            raise RuntimeError(f"hinsdale-cli failed (exit {result.returncode}): "
                               f"{result.stderr.strip()[:500]}")
        try:
            return _parse_report(json.loads(result.stdout))
        except (ValueError, KeyError, TypeError) as exc:
            _log.warning("hinsdale-cli output is not a JSON report (%s) — "
                         "using the Python analyser", exc)
            return _py_fallback(raw)

    def disasm(self, bytecode: str | bytes) -> list[Instruction]:
        """Fast disassembly only — no CFG/decompile."""
        return self.analyze(bytecode).disassembly.instructions

    def signatures(self, bytecode: str | bytes) -> list[FunctionSig]:
        """Return recovered function signatures."""
        return self.analyze(bytecode).signatures.functions

    def security(self, bytecode: str | bytes) -> SecurityReport:
        """Return security analysis."""
        return self.analyze(bytecode).security


# ══════════════════════════════════════════════════════════════════════════════
# CLI entry point
# ══════════════════════════════════════════════════════════════════════════════

def _cli():
    p = argparse.ArgumentParser(description="Hinsdale EVM decompiler — Python interface")
    p.add_argument("hex", nargs="?", help="Bytecode hex string")
    p.add_argument("--file", help="Binary .bin or hex .hex file")
    p.add_argument("--security-only", action="store_true")
    p.add_argument("--sigs-only", action="store_true")
    p.add_argument("--disasm-only", action="store_true")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    args = p.parse_args()

    h = Hinsdale()

    if args.file:
        r = h.analyze_file(args.file)
    elif args.hex:
        r = h.analyze(args.hex)
    else:
        raw = sys.stdin.buffer.read()
        text = raw.strip()
        try:
            # stdin may carry hex text (e.g. `cat x.bin-runtime | …`) or raw bytes
            decoded = text.decode("ascii").removeprefix("0x")
            r = h.analyze(bytes.fromhex(decoded))
        except (UnicodeDecodeError, ValueError):
            r = h.analyze(raw)

    if args.json:
        print(json.dumps(r.raw, indent=2))
    elif args.security_only:
        for f in r.findings:
            print(f)
    elif args.sigs_only:
        for f in r.signatures.functions:
            print(f.selector, f.known_name or "?", f.signature or "")
    elif args.disasm_only:
        for i in r.disassembly.instructions:
            print(i)
    else:
        print(r.summary())
        if r.findings:
            print("\nSecurity findings:")
            for f in r.findings:
                print(f" {f}")
        if r.signatures.functions:
            print("\nFunction signatures:")
            for f in r.signatures.functions:
                name = f.known_name or "unknown"
                print(f"  {f.selector}  {name}  {f.signature or ''}")
        print("\nPseudo-source:")
        print(r.pseudo_source)


if __name__ == "__main__":
    _cli()
