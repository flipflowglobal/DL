#!/usr/bin/env python3
"""
setup_cython.py — engine build helper (currently a self-healing no-op).

Background
──────────
The engine's hot-path modules (engine/portfolio.py, engine/risk_manager.py,
engine/strategies/mean_reversion.py) used to ship alongside hand-written
Cython reimplementations (portfolio.pyx, risk_manager.pyx,
mean_reversion.pyx). Compiling those produced `.so` files that Python's
import system loads *in preference to* the `.py` files.

The problem: the `.py` files kept gaining features (equity-curve tracking,
drawdown/CVaR circuit breakers, OU/AR(1) half-life, performance metrics) but
the `.pyx` hand-ports were never kept in sync. Once compiled, the stale `.so`
shadowed the good `.py` and crashed callers with errors like:

    TypeError: __cinit__() got an unexpected keyword argument 'max_drawdown_pct'

These modules are not real hot loops — they're called a handful of times per
~30 s trading cycle, while the genuinely heavy math (Bellman-Ford, GARCH,
Kelly, Kalman, …) lives in nexus_arb/ as pure Python + numpy and was never
Cython-compiled. So the `.pyx` layer bought no meaningful speed while being a
correctness landmine. The `.pyx` files have been removed; the engine now runs
as pure Python everywhere.

What this script does now
─────────────────────────
Running it is safe and idempotent. It *removes* any stale compiled engine
extensions left over from an older checkout so the maintained `.py` modules
are the ones imported. If in future someone adds `.pyx` sources that are kept
in sync, populate EXTENSIONS below and normal compilation resumes.

    python setup_cython.py build_ext --inplace   # cleans stale .so, then no-op
    python setup_cython.py                        # same
"""

import glob
import os
import sys

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

# ── Compiled extensions ───────────────────────────────────────────────────────
# Intentionally empty — the engine runs as pure Python (see module docstring).
# To re-enable Cython, add Extension(...) entries here AND ship matching, in-sync
# .pyx sources, then guard against .py/.pyx drift.
EXTENSIONS: list = []

# Directories whose stale compiled artifacts must be cleaned so they don't
# shadow the maintained pure-Python modules of the same name.
_STALE_SO_GLOBS = [
    # Only the modules that once had hand-written .pyx ports — other compiled
    # extensions that may legitimately live under engine/ are left alone.
    "engine/portfolio.*.so",
    "engine/portfolio.so",
    "engine/risk_manager.*.so",
    "engine/risk_manager.so",
    "engine/strategies/mean_reversion.*.so",
    "engine/strategies/mean_reversion.so",
    # Cython by-products from older builds
    "engine/portfolio.c",
    "engine/risk_manager.c",
    "engine/strategies/mean_reversion.c",
    "engine/portfolio.html",
    "engine/risk_manager.html",
    "engine/strategies/mean_reversion.html",
]


def _remove_stale_artifacts() -> int:
    """Delete stale compiled extensions / Cython by-products. Returns count."""
    removed = 0
    for pattern in _STALE_SO_GLOBS:
        for path in glob.glob(os.path.join(REPO_ROOT, pattern)):
            try:
                os.remove(path)
                print(f"  removed stale artifact: {os.path.relpath(path, REPO_ROOT)}")
                removed += 1
            except OSError as exc:
                print(f"  [warn] could not remove {path}: {exc}", file=sys.stderr)
    return removed


def main() -> None:
    if not EXTENSIONS:
        print("[setup_cython] Engine runs as pure Python — nothing to compile.")
        n = _remove_stale_artifacts()
        if n:
            print(f"[setup_cython] Cleaned {n} stale artifact(s); pure-Python "
                  "engine modules will now be imported.")
        else:
            print("[setup_cython] No stale artifacts found — already clean.")
        return

    # Future path: real, in-sync .pyx sources present.
    from setuptools import setup
    from Cython.Build import cythonize

    setup(
        name        = "aureon_engine",
        version     = "1.0.0",
        description = "AUREON compiled trading engine extensions",
        ext_modules = cythonize(EXTENSIONS, nthreads=1, quiet=False),
        zip_safe    = False,
    )


if __name__ == "__main__":
    main()
