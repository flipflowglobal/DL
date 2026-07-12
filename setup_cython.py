#!/usr/bin/env python3
"""
setup_cython.py — Cython compilation build script for AUREON hot-path modules.

Usage:
    python setup_cython.py build_ext --inplace   # compile .pyx → .so in place
    python setup_cython.py build_ext             # compile into build/ directory

After compilation the .so files sit next to the .py stubs; Python's import
system automatically picks the compiled extension over the pure-Python fallback.

Compiler flags (GCC/Clang):
    -O3            Maximum optimisation
    -march=native  Use all CPU instruction extensions available on this machine
    -ffast-math    Aggressive float optimisation (no NaN/Inf handling overhead)
    -funroll-loops Loop unrolling for tight inner loops
    -fno-wrapv     Assume no signed-integer overflow (enables more opts)
    -DNPY_NO_DEPRECATED_API  Silence NumPy deprecation noise
"""

import os
import sys
from setuptools import setup, Extension


def _is_termux() -> bool:
    """Return True when running inside Android Termux."""
    return (
        "TERMUX_VERSION" in os.environ
        or "ANDROID_ROOT" in os.environ
        or os.path.isdir("/data/data/com.termux")
    )

try:
    from Cython.Build import cythonize
    from Cython.Compiler import Options as CythonOptions
except ImportError:
    print("[ERROR] Cython is not installed.  Run: pip install cython")
    sys.exit(1)

# ── Cython compiler directives ────────────────────────────────────────────────
# These apply globally to every .pyx file; individual files may override them
# with their own file-level directives.
DIRECTIVES = {
    "language_level":    "3",
    "boundscheck":       False,   # no index range checking
    "wraparound":        False,   # no negative-index support
    "cdivision":         True,    # C-style integer division (no ZeroDivisionError)
    "nonecheck":         False,   # no None-attribute checks
    "initializedcheck":  False,   # no memoryview initialisation checks
    "overflowcheck":     False,   # no arithmetic overflow checks
    "infer_types":       True,    # infer C types from context
    "emit_code_comments": True,   # embed C-level comments in generated code
    "profile":           False,   # profiling disabled in production
    "linetrace":         False,   # line-tracing disabled
}

# ── Platform compiler flags ───────────────────────────────────────────────────
if sys.platform == "win32":
    # MSVC flags
    _COMPILE = ["/O2", "/fp:fast", "/arch:AVX2"]
    _LINK    = []
elif _is_termux():
    # Android Termux / ARM64 — skip -march=native (bionic libc may not expose
    # every CPU extension the flag would assume); -O2 is safe across all ARMs.
    _COMPILE = [
        "-O2",
        "-ffast-math",
        "-funroll-loops",
        "-fno-wrapv",
        "-fomit-frame-pointer",
        "-DNPY_NO_DEPRECATED_API=NPY_1_7_API_VERSION",
    ]
    _LINK = ["-O2"]
else:
    # GCC / Clang flags (Linux desktop / macOS / WSL)
    _COMPILE = [
        "-O3",
        "-march=native",
        "-ffast-math",
        "-funroll-loops",
        "-fno-wrapv",
        "-fomit-frame-pointer",
        "-DNPY_NO_DEPRECATED_API=NPY_1_7_API_VERSION",
    ]
    _LINK = ["-O3"]

# ── Extension definitions ─────────────────────────────────────────────────────
extensions = [
    # Portfolio — buy/sell/summary tight loops
    Extension(
        name                 = "engine.portfolio",
        sources              = ["engine/portfolio.pyx"],
        extra_compile_args   = _COMPILE,
        extra_link_args      = _LINK,
        language             = "c",
    ),

    # RiskManager — can_trade() / record_trade() per cycle
    Extension(
        name                 = "engine.risk_manager",
        sources              = ["engine/risk_manager.pyx"],
        extra_compile_args   = _COMPILE,
        extra_link_args      = _LINK,
        language             = "c",
    ),

    # MeanReversionStrategy — C ring-buffer rolling mean
    Extension(
        name                 = "engine.strategies.mean_reversion",
        sources              = ["engine/strategies/mean_reversion.pyx"],
        extra_compile_args   = _COMPILE,
        extra_link_args      = _LINK,
        language             = "c",
    ),
]

# ── Build ─────────────────────────────────────────────────────────────────────
# NOTE: cythonize() with nthreads>1 spawns worker processes. Python 3.14 changed
# the default multiprocessing start method to 'forkserver', which re-imports this
# module in each child — so this whole block MUST sit under `if __name__ ==
# "__main__"`, otherwise the re-import re-triggers the spawn and raises
# `RuntimeError: An attempt has been made to start a new process before the
# current process has finished its bootstrapping phase`.
def _nthreads() -> int:
    # On Android/Termux, forkserver's socket handshake is unreliable and errors
    # with `ConnectionResetError: [Errno 104] Connection reset by peer`. Only 3
    # files are compiled, so serial (nthreads=1, no subprocesses at all) is both
    # safe and fast. Desktops keep parallel compilation.
    if _is_termux():
        return 1
    return os.cpu_count() or 1


def main() -> None:
    # Generate annotated engine/*.html reports (compiled-to-C vs Python coverage).
    CythonOptions.annotate = True

    setup(
        name        = "aureon_engine",
        version     = "1.0.0",
        description = "AUREON compiled trading engine extensions",
        ext_modules = cythonize(
            extensions,
            compiler_directives = DIRECTIVES,
            annotate            = True,
            nthreads            = _nthreads(),
            force               = False,                  # skip unchanged files
            quiet               = False,
        ),
        zip_safe = False,
    )


if __name__ == "__main__":
    main()
