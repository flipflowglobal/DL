#!/usr/bin/env python3
"""
lint_alignment.py — AST security scanner for the AUREON codebase.

Scans Python source files for dangerous patterns that generic linters miss:
  - Hardcoded private keys (64-hex literals, with or without 0x), judged by
    context: assignments / keywords named *key*, *secret*, *mnemonic*, *seed*
    and literals passed to from_key()/sign calls are errors; literals named
    as hashes/topics/slots/selectors are ignored; the publicly-known
    Hardhat/Anvil test keys (config._KNOWN_TEST_PRIVATE_KEYS, kept only so
    they can be refused) are ignored; any other 64-hex literal is a warning.
  - eval / exec / bare compile() calls (code-injection vectors)
  - Swaps with a literal zero slippage guard (amountOutMinimum / amountOutMin = 0)
  - datetime.utcnow() (deprecated in 3.12+)

Exit code 0 = no errors, 1 = errors found.
Output is a JSON array of findings written to stdout.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List


@dataclass
class Finding:
    file: str
    line: int
    rule: str
    severity: str  # "error" | "warning" | "info"
    message: str


# ---------------------------------------------------------------------------
# Pattern detectors
# ---------------------------------------------------------------------------

_DANGEROUS_CALLS = {"eval", "exec", "compile"}
# __import__ is excluded — it is a standard pattern for lazy/conditional imports

_HEX64_RE = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")
_SECRET_NAME_RE = re.compile(r"(priv|secret|mnemonic|seed|(^|_)key($|_)|pk$|^pk)", re.IGNORECASE)
_SAFE_NAME_RE = re.compile(
    r"(topic|slot|hash|root|selector|sig|codehash|pool_?id|merkle|digest|salt|event)",
    re.IGNORECASE,
)
_KEY_CONSUMERS = {"from_key", "privateKeyToAccount", "sign_transaction", "sign_message",
                  "signHash", "unsafe_sign_hash"}
_SLIPPAGE_FIELDS = {"amountOutMinimum", "amountOutMin", "amount_out_min",
                    "amount_out_minimum", "min_amount_out", "minAmountOut"}
_ZERO_MIN_SWAPS = {"swapExactTokensForTokens", "swapExactETHForTokens",
                   "swapExactTokensForETH",
                   "swapExactTokensForTokensSupportingFeeOnTransferTokens"}


def _known_test_keys() -> frozenset:
    try:
        root = Path(__file__).resolve().parent.parent
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from config import _KNOWN_TEST_PRIVATE_KEYS  # type: ignore
        return frozenset(k.lower() for k in _KNOWN_TEST_PRIVATE_KEYS)
    except Exception:
        return frozenset()


_PUBLIC_TEST_KEYS = _known_test_keys()


def _is_zero(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and not isinstance(node.value, bool) and node.value == 0


def _target_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return str(node.slice.value)
    return ""


class _Visitor(ast.NodeVisitor):
    """AST visitor that collects findings for a single file."""

    def __init__(self, filepath: str) -> None:
        self.filepath = filepath
        self.findings: List[Finding] = []
        self._context: List[str] = []   # names of enclosing assignments / keywords / dict keys

    def _add(self, node: ast.AST, rule: str, severity: str, message: str) -> None:
        self.findings.append(Finding(self.filepath, getattr(node, "lineno", 0), rule, severity, message))

    def _with_context(self, name: str, node: ast.AST) -> None:
        self._context.append(name)
        try:
            self.visit(node)
        finally:
            self._context.pop()

    # -- context tracking -------------------------------------------------
    def visit_Assign(self, node: ast.Assign) -> None:
        name = " ".join(_target_name(t) for t in node.targets)
        for t in node.targets:
            self.visit(t)
        self._with_context(name, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._with_context(_target_name(node.target), node.value)

    def visit_keyword(self, node: ast.keyword) -> None:
        if node.arg in _SLIPPAGE_FIELDS and _is_zero(node.value):
            self._add(node.value, "no-zero-slippage", "error",
                      f"{node.arg}=0 disables the swap's slippage guard (sandwichable)")
        self._with_context(node.arg or "", node.value)

    def visit_Dict(self, node: ast.Dict) -> None:
        for k, v in zip(node.keys, node.values):
            key = k.value if isinstance(k, ast.Constant) and isinstance(k.value, str) else ""
            if key in _SLIPPAGE_FIELDS and _is_zero(v):
                self._add(v, "no-zero-slippage", "error",
                          f"'{key}': 0 disables the swap's slippage guard (sandwichable)")
            if k is not None:
                self.visit(k)
            self._with_context(key, v)

    # -- eval / exec / compile / key consumers / zero-min swaps -----------
    def visit_Call(self, node: ast.Call) -> None:
        func_name = ""
        is_bare = False  # True when called as a bare name (not obj.method)
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
            is_bare = True
        elif isinstance(node.func, ast.Attribute):
            func_name = node.func.attr

        # Only flag bare compile() — re.compile(), etc. are safe
        if func_name in _DANGEROUS_CALLS and (is_bare or func_name != "compile"):
            self._add(node, "no-dangerous-call", "error",
                      f"Use of '{func_name}()' detected — potential code-injection vector")
        if func_name in _ZERO_MIN_SWAPS and len(node.args) >= 2 and _is_zero(node.args[1]):
            self._add(node, "no-zero-slippage", "error",
                      f"{func_name}(…, amountOutMin=0, …) disables the slippage guard")

        self.visit(node.func)
        if func_name in _KEY_CONSUMERS:
            for a in node.args:
                self._with_context("private_key", a)
        else:
            for a in node.args:
                self.visit(a)
        for kw in node.keywords:
            self.visit(kw)

    # -- hardcoded hex strings that look like private keys ---------------
    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and _HEX64_RE.match(node.value):
            raw = node.value[2:] if node.value[:2] == "0x" else node.value
            ctx = " ".join(self._context)
            if raw.lower() in _PUBLIC_TEST_KEYS:
                return  # publicly-known test key kept only to be refused
            if _SECRET_NAME_RE.search(ctx):
                self._add(node, "no-hardcoded-key", "error",
                          f"Hardcoded 64-hex secret in '{ctx.strip()}' — load it from .env")
            elif ctx and _SAFE_NAME_RE.search(ctx):
                return  # hash / topic / slot constant
            else:
                self._add(node, "no-hardcoded-key", "warning",
                          "64-hex literal — if this is a private key, move it to .env")

    # -- datetime.utcnow() deprecation -----------------------------------
    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == "utcnow":
            # Match both `datetime.datetime.utcnow()` and `datetime.utcnow()`
            is_deprecated = False
            if isinstance(node.value, ast.Attribute) and node.value.attr == "datetime":
                is_deprecated = True
            elif isinstance(node.value, ast.Name) and node.value.id == "datetime":
                is_deprecated = True
            if is_deprecated:
                self._add(node, "no-utcnow", "warning",
                          "datetime.datetime.utcnow() is deprecated — use datetime.now(timezone.utc)")
        self.generic_visit(node)


def scan_source(source: str, filepath: str = "<string>") -> List[Finding]:
    """Scan Python *source* text and return findings."""
    try:
        tree = ast.parse(source, filename=filepath)
    except SyntaxError:
        return [Finding(
            file=filepath, line=0, rule="parse-error",
            severity="error", message="File contains a syntax error",
        )]
    visitor = _Visitor(filepath)
    visitor.visit(tree)
    return visitor.findings


def _scan_file(filepath: str) -> List[Finding]:
    """Parse a single Python file and return findings."""
    source = Path(filepath).read_text(encoding="utf-8", errors="replace")
    return scan_source(source, filepath)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

_SCAN_DIRS = [
    "engine", "intelligence", "vault", "kernel",
    "agents", "core", "nexus_arb", "DL_SYSTEM", "scripts", "hinsdale",
]

_SCAN_FILES = [
    "main.py", "tools.py", "database.py", "config.py",
    "trade.py", "aureon_server.py", "aureon_onthedl.py",
    "blockchain_aureon.py", "setup_wallet.py", "generate_wallet.py",
    "compiler.py", "aave_flashloan.py", "flash_loan_bot.py",
    "flashloan_terminal.py", "check_balance.py", "verify_tx.py",
]


def _collect_python_files(root: str) -> List[str]:
    """Collect all .py files under the configured scan dirs + root files."""
    files: List[str] = []
    for d in _SCAN_DIRS:
        dirpath = os.path.join(root, d)
        if not os.path.isdir(dirpath):
            continue
        for dirpath_walk, _, filenames in os.walk(dirpath):
            for fn in filenames:
                if fn.endswith(".py"):
                    files.append(os.path.join(dirpath_walk, fn))
    for fn in _SCAN_FILES:
        fp = os.path.join(root, fn)
        if os.path.isfile(fp):
            files.append(fp)
    return sorted(set(files))


def main() -> int:
    parser = argparse.ArgumentParser(description="AST security scanner")
    parser.add_argument(
        "--model", default=None,
        help="Ignored (accepted for backwards compatibility; scanning is AST-based)",
    )
    parser.add_argument(
        "--root", default=".",
        help="Repository root directory",
    )
    args = parser.parse_args()

    root = os.path.abspath(args.root)
    files = _collect_python_files(root)

    all_findings: List[Finding] = []
    for fp in files:
        all_findings.extend(_scan_file(fp))

    # Emit results as JSON
    output = [asdict(f) for f in all_findings]
    print(json.dumps(output, indent=2))

    errors = [f for f in all_findings if f.severity == "error"]
    if errors:
        print(f"\n❌ {len(errors)} error(s) found across {len(files)} files", file=sys.stderr)
        return 1

    print(f"\n✅ {len(files)} files scanned, {len(all_findings)} finding(s) (no errors)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
