#!/usr/bin/env python3
"""
merkle_lint.py — Aggregate lint/audit outputs into a single Merkle root.

Usage:
    python3 -m scripts.merkle_lint --inputs solhint.out clippy.out slither.json audit.json

The Merkle root is the SHA-256 root of the leaf hashes.  Each leaf is the
SHA-256 digest of the corresponding file's contents.

Output (JSON to stdout):
    {
        "leaves": [
            {"file": "solhint.out",  "hash": "abcd...", "bytes": 123},
            ...
        ],
        "root": "ef01...",
        "clean": false
    }

Convention:
    An all-zero root (000...000) and "clean": true mean every input file
    exists and is empty (no findings). A MISSING input is an error (exit 2),
    not a clean result: a linter that crashed or never ran must not be
    reported as clean. Pass --allow-missing to treat missing files as
    empty (they are still listed with "missing": true).
    Exit codes: 0 = clean, 1 = findings present, 2 = missing input(s).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from typing import List, Optional


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _merkle_root(hashes: List[str]) -> str:
    """Compute a binary Merkle root from a list of hex-encoded SHA-256 hashes."""
    if not hashes:
        return "0" * 64

    layer = list(hashes)
    while len(layer) > 1:
        next_layer: List[str] = []
        for i in range(0, len(layer), 2):
            left = layer[i]
            right = layer[i + 1] if i + 1 < len(layer) else left  # duplicate last
            combined = bytes.fromhex(left) + bytes.fromhex(right)
            next_layer.append(_sha256(combined))
        layer = next_layer
    return layer[0]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Merkle-root aggregator for lint outputs")
    parser.add_argument(
        "--inputs", nargs="+", required=True,
        help="Lint/audit output files to aggregate",
    )
    parser.add_argument(
        "--allow-missing", action="store_true",
        help="Treat missing input files as empty instead of failing",
    )
    args = parser.parse_args(argv)

    result = aggregate(args.inputs, allow_missing=args.allow_missing)
    print(json.dumps(result, indent=2))
    if result["missing"] and not args.allow_missing:
        print(f"ERROR: missing lint output(s): {', '.join(result['missing'])}", file=sys.stderr)
        return 2
    return 0 if result["clean"] else 1


def aggregate(paths: List[str], allow_missing: bool = False) -> dict:
    """Hash each input file and build the Merkle root (see module docstring)."""
    leaves = []
    missing: List[str] = []
    total_bytes = 0
    for path in paths:
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                data = fh.read()
            leaf = {"file": path, "hash": _sha256(data), "bytes": len(data)}
        else:
            data = b""
            missing.append(path)
            leaf = {"file": path, "hash": _sha256(data), "bytes": 0, "missing": True}
        total_bytes += len(data)
        leaves.append(leaf)

    clean = total_bytes == 0
    root = "0" * 64 if clean else _merkle_root([leaf["hash"] for leaf in leaves])
    return {"leaves": leaves, "root": root,
            "clean": clean and (allow_missing or not missing),
            "missing": missing}


if __name__ == "__main__":
    sys.exit(main())
