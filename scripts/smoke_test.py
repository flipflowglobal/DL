#!/usr/bin/env python3
"""
scripts/smoke_test.py — Dependency + module verification for D.L Platform.

There is no pytest suite in this checkout (tests/ was removed to keep the
Termux/Android build lean — see git history). This script is the practical
replacement: it verifies that every third-party dependency and every
first-party package imports cleanly, and that the FastAPI app and watchdog
kernel construct without error. Safe to run repeatedly, no network or
wallet required.

Usage:
    python scripts/smoke_test.py            # full check
    python scripts/smoke_test.py --quick     # dependency imports only (fast)
"""

from __future__ import annotations

import argparse
import importlib
import os
import pkgutil
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

_BOLD  = "\033[1m"
_GREEN = "\033[92m"
_RED   = "\033[91m"
_DIM   = "\033[2m"
_RESET = "\033[0m"


def _c(text: str, colour: str) -> str:
    if not sys.stdout.isatty():
        return text
    return f"{colour}{text}{_RESET}"


# Third-party packages this project depends on (module name → pip package name)
DEPENDENCIES = [
    ("dotenv",      "python-dotenv"),
    ("requests",    "requests"),
    ("httpx",       "httpx"),
    ("numpy",       "numpy"),
    ("web3",        "web3"),
    ("eth_account", "eth-account"),
    ("eth_abi",     "eth-abi"),
    ("tenacity",    "tenacity"),
    ("aiosqlite",   "aiosqlite"),
    ("fastapi",     "fastapi"),
    ("uvicorn",     "uvicorn"),
    ("pydantic",    "pydantic"),
    ("solcx",       "py-solc-x"),
]

# uvloop is optional (unavailable on most Android/ARM64 builds — asyncio is
# used as a fallback, see engine/*.py `try: import uvloop except ImportError`)
OPTIONAL_DEPENDENCIES = [
    ("uvloop",  "uvloop"),
    ("psutil",  "psutil"),
    ("aiohttp", "aiohttp"),
    ("rich",    "rich"),
]

# First-party packages that should import without touching the network or a
# wallet. Scripts with module-level side effects (trade.py, check_balance.py,
# flash_loan_bot.py, ...) are intentionally excluded — run those directly.
FIRST_PARTY_PACKAGES = [
    "engine", "nexus_arb", "watchdog", "intelligence", "kernel",
    "DL_SYSTEM", "hotswap", "revenue_system", "core", "database",
    "agents", "vault",
]


def check_dependencies(deps: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    failed = []
    for mod, pkg in deps:
        try:
            importlib.import_module(mod)
        except Exception as e:
            failed.append((mod, pkg, f"{type(e).__name__}: {e}"))
    return failed


def check_first_party() -> list[tuple[str, str]]:
    failed = []
    for pkg_name in FIRST_PARTY_PACKAGES:
        try:
            pkg = importlib.import_module(pkg_name)
        except Exception as e:
            failed.append((pkg_name, f"{type(e).__name__}: {e}"))
            continue
        if hasattr(pkg, "__path__"):
            for _finder, modname, _ispkg in pkgutil.walk_packages(pkg.__path__, pkg_name + "."):
                try:
                    importlib.import_module(modname)
                except Exception as e:
                    failed.append((modname, f"{type(e).__name__}: {e}"))
    return failed


def check_app_construction() -> list[tuple[str, str]]:
    failed = []
    try:
        import main  # noqa: F401  (constructs the FastAPI app at import time)
        assert hasattr(main, "app")
    except Exception as e:
        failed.append(("main.app (FastAPI)", f"{type(e).__name__}: {e}"))
    try:
        from watchdog.kernel import kernel
        kernel.health_snapshot()
    except Exception as e:
        failed.append(("watchdog.kernel", f"{type(e).__name__}: {e}"))
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description="D.L Platform smoke test")
    parser.add_argument("--quick", action="store_true", help="dependency imports only (skip package + app checks)")
    args = parser.parse_args()

    print()
    print(_c("  ╔══════════════════════════════════════════════════════════════╗", _RED))
    print(_c("  ║   D.L Platform Smoke Test  —  Termux / Local Host             ║", _RED))
    print(_c("  ╚══════════════════════════════════════════════════════════════╝", _RED))
    print()

    ok = True

    print(f"  {_c('Dependencies', _BOLD)} ({len(DEPENDENCIES)} required)")
    dep_failed = check_dependencies(DEPENDENCIES)
    if dep_failed:
        ok = False
        for mod, pkg, err in dep_failed:
            print(f"    {_c('✗', _RED)} {mod}: {err}")
            print(f"        fix: pip install {pkg}")
    else:
        print(f"    {_c('✓', _GREEN)} all {len(DEPENDENCIES)} required packages import cleanly")

    opt_failed = check_dependencies(OPTIONAL_DEPENDENCIES)
    if opt_failed:
        print(f"  {_c('Optional', _DIM)} ({len(opt_failed)}/{len(OPTIONAL_DEPENDENCIES)} missing — non-fatal, fallbacks apply)")
        for mod, pkg, _err in opt_failed:
            print(f"    {_c('·', _DIM)} {mod} not installed (pip install {pkg} to enable)")

    if not args.quick:
        print()
        print(f"  {_c('First-party packages', _BOLD)} ({len(FIRST_PARTY_PACKAGES)} top-level)")
        pkg_failed = check_first_party()
        if pkg_failed:
            ok = False
            for modname, err in pkg_failed:
                print(f"    {_c('✗', _RED)} {modname}: {err}")
        else:
            print(f"    {_c('✓', _GREEN)} all first-party modules import cleanly")

        print()
        print(f"  {_c('App construction', _BOLD)}")
        app_failed = check_app_construction()
        if app_failed:
            ok = False
            for name, err in app_failed:
                print(f"    {_c('✗', _RED)} {name}: {err}")
        else:
            print(f"    {_c('✓', _GREEN)} main.app and watchdog.kernel construct cleanly")

    print()
    if ok:
        print(f"  {_c('PASS', _GREEN + _BOLD)} — environment is ready")
    else:
        print(f"  {_c('FAIL', _RED + _BOLD)} — see fixes above, then re-run: python scripts/smoke_test.py")
    print()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
