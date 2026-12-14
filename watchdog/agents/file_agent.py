"""
watchdog/agents/file_agent.py — Per-Python-file integrity watchdog.

One FileAgent is spawned for EVERY Python file in the repository.
Each agent independently monitors its assigned file for:

  1. Existence        — file was deleted
  2. Hash integrity   — unexpected modification (SHA-256)
  3. Syntax validity  — ast.parse() detects syntax errors instantly
  4. Import health    — every unconditional import resolves (periodic,
                        static: the file is never executed)

Self-healing actions:
  - Syntax error  → only after it persists for two consecutive checks (an
                    editor mid-save is not corruption): back up the broken
                    file to .watchdog_backups/, then ``git checkout HEAD``
  - Missing file  → attempt git checkout
  - Import error  → importlib.invalidate_caches() + re-check
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import importlib.util
import logging
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from watchdog.agents.base import WatchdogAgent
from watchdog.event_bus import EventBus, EventSeverity, EventType, WatchdogEvent

logger = logging.getLogger("watchdog.agent.file")

# How often to attempt a full import check (more expensive than hash)
_IMPORT_CHECK_EVERY = 6   # every N poll cycles


def _sha256(path: Path) -> Optional[str]:
    """Return hex SHA-256 of *path*, or None on read failure."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _syntax_ok(path: Path) -> tuple[bool, str]:
    """Return (True, "") if syntax is valid, else (False, error_message)."""
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        ast.parse(source, filename=str(path))
        return True, ""
    except SyntaxError as e:
        return False, f"SyntaxError at line {e.lineno}: {e.msg}"
    except Exception as e:
        return False, str(e)


def _module_name(path: Path, repo_root: Path) -> Optional[str]:
    rel = path.relative_to(repo_root)
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else None


def _local_module_exists(base: Path, dotted: str) -> bool:
    """True if ``dotted`` resolves to a module/package file under *base*."""
    target = base.joinpath(*dotted.split(".")) if dotted else base
    return (
        target.with_suffix(".py").is_file()
        or (target / "__init__.py").is_file()
        or (target.is_dir() and dotted != "")        # namespace package
        or any(target.parent.glob(target.name + ".*.so"))
    )


def _resolve_absolute(name: str, repo_root: Path) -> Optional[str]:
    """
    Check that absolute import *name* is resolvable WITHOUT executing it.

    Only the top-level name is looked up with ``find_spec`` (which never
    executes module code for a top-level name); dotted sub-modules of
    repo-local packages are then checked on the filesystem.  Returns an
    error string, or None when resolvable.
    """
    top, _, rest = name.partition(".")
    if top in sys.modules:
        mod = sys.modules[top]
        locs = list(getattr(mod, "__path__", []) or [])
    else:
        try:
            spec = importlib.util.find_spec(top)
        except (ImportError, ValueError) as exc:
            return f"{name}: {exc}"
        if spec is None:
            return f"No module named {top!r}"
        locs = list(spec.submodule_search_locations or [])
    if not rest:
        return None
    # Sub-module of a repo-local package → verify on disk.
    root = repo_root.resolve()
    for loc in locs:
        loc_path = Path(loc).resolve()
        if loc_path == root or root in loc_path.parents:
            if _local_module_exists(loc_path, rest):
                return None
            return f"No module named {name!r}"
    return None   # third-party sub-module: top-level presence is enough


def _import_ok(path: Path, repo_root: Path) -> tuple[bool, str]:
    """
    Statically verify that the module's unconditional imports resolve.

    The file is NEVER executed: running arbitrary repository scripts every
    few cycles (wallet generators, trading bots, setup scripts) from a
    watchdog would be unsafe.  Instead the AST is parsed and every
    ``import`` / ``from … import`` statement at module top level (imports
    inside ``try`` / ``if`` blocks are treated as optional) is resolved:

      * absolute imports via ``importlib.util.find_spec`` on the top-level
        name plus an on-disk check for repo-local sub-modules;
      * relative imports against the file's package directory.

    Returns (True, "") when every import resolves, else (False, reason).
    """
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as e:
        return False, f"SyntaxError at line {e.lineno}: {e.msg}"
    except OSError as e:
        return False, f"unreadable: {e}"

    try:
        repo_root = repo_root.resolve()
        path = path.resolve()
        module_name = _module_name(path, repo_root)
        problems: list[str] = []

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    err = _resolve_absolute(alias.name, repo_root)
                    if err:
                        problems.append(err)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0:
                    if node.module == "__future__":
                        continue
                    err = _resolve_absolute(node.module or "", repo_root)
                    if err:
                        problems.append(err)
                    continue
                # Relative import: anchor = this file's package directory.
                base = path.parent
                for _ in range(node.level - 1):
                    base = base.parent
                if module_name is None or (base != repo_root and repo_root not in base.parents):
                    problems.append(f"relative import beyond package: line {node.lineno}")
                    continue
                if node.module:
                    if not _local_module_exists(base, node.module):
                        problems.append(f"No module named {'.' * node.level + node.module!r}")
                else:
                    # ``from . import x`` — x may be a sub-module or a name in
                    # the package __init__; accept either.
                    init_src = base / "__init__.py"
                    for alias in node.names:
                        if _local_module_exists(base, alias.name):
                            continue
                        if init_src.is_file() and alias.name in init_src.read_text(
                            encoding="utf-8", errors="replace"
                        ):
                            continue
                        problems.append(f"cannot import {alias.name!r} from package {base.name!r}")
        if problems:
            return False, "; ".join(problems[:5])
        return True, ""
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


class FileAgent(WatchdogAgent):
    """
    Watchdog agent for a single Python source file.

    Spawns one instance per .py file across the entire repository.
    """

    def __init__(
        self,
        path:      Path,
        repo_root: Path,
        bus:       EventBus,
        interval:  float = 15.0,
    ) -> None:
        agent_id = "file:" + str(path.relative_to(repo_root))
        super().__init__(
            agent_id = agent_id,
            source   = str(path),
            bus      = bus,
            interval = interval,
        )
        self.path      = path
        self.repo_root = repo_root

        # Baseline state — set on first successful check
        self._baseline_hash: Optional[str] = None
        self._baseline_time: float         = 0.0
        self._hash_established             = False
        # Consecutive checks that saw a syntax error (debounces mid-save).
        self._syntax_streak: int           = 0

    # ── Check ─────────────────────────────────────────────────────────────────

    async def check(self) -> WatchdogEvent:
        try:
            return self._check_impl()
        except BaseException as exc:
            # Never let a single file agent crash the entire event loop.
            # Catch BaseException (SystemExit, KeyboardInterrupt, etc.)
            self.log.error("check() crashed for %s: %s", self.path.name, exc)
            return self._make_event(
                EventType.FILE_IMPORT_ERROR,
                EventSeverity.WARNING,
                f"Agent check crashed: {type(exc).__name__}: {exc}",
            )

    def _check_impl(self) -> WatchdogEvent:
        # ── 1. Existence ──────────────────────────────────────────────────────
        if not self.path.exists():
            return self._make_event(
                EventType.FILE_MISSING,
                EventSeverity.CRITICAL,
                f"File has been deleted: {self.path}",
            )

        current_hash = _sha256(self.path)
        if current_hash is None:
            return self._make_event(
                EventType.FILE_MISSING,
                EventSeverity.WARNING,
                "File unreadable (permissions?)",
            )

        # ── 2. Establish baseline on first check ──────────────────────────────
        if not self._hash_established:
            self._baseline_hash = current_hash
            self._baseline_time = time.time()
            self._hash_established = True
            self.log.debug("Baseline hash recorded: %s", current_hash[:12])

        # ── 3. Syntax check ───────────────────────────────────────────────────
        ok, err = _syntax_ok(self.path)
        if not ok:
            self._syntax_streak += 1
            # First sighting is a WARNING (could be an editor mid-save); only
            # a persistent error is CRITICAL and triggers the git restore.
            return self._make_event(
                EventType.FILE_SYNTAX_ERROR,
                EventSeverity.CRITICAL if self._syntax_streak >= 2 else EventSeverity.WARNING,
                err,
                details={"hash": current_hash, "streak": self._syntax_streak},
            )
        self._syntax_streak = 0

        # ── 4. Hash change detection ──────────────────────────────────────────
        if current_hash != self._baseline_hash:
            old = self._baseline_hash[:12] if self._baseline_hash else "?"
            self._baseline_hash = current_hash   # accept new state
            self._baseline_time = time.time()
            return self._make_event(
                EventType.FILE_MODIFIED,
                EventSeverity.INFO,
                f"File modified (hash {old}… → {current_hash[:12]}…)",
                details={"new_hash": current_hash},
            )

        # ── 5. Periodic import check ──────────────────────────────────────────
        if self._check_count % _IMPORT_CHECK_EVERY == 0:
            imp_ok, imp_err = _import_ok(self.path, self.repo_root)
            if not imp_ok:
                return self._make_event(
                    EventType.FILE_IMPORT_ERROR,
                    EventSeverity.WARNING,
                    f"Import failed: {imp_err}",
                    details={"hash": current_hash, "import_error": imp_err},
                )

        return self._make_event(
            EventType.FILE_OK,
            EventSeverity.INFO,
            "OK",
            details={"hash": current_hash[:12]},
        )

    # ── Heal ──────────────────────────────────────────────────────────────────

    async def heal(self, event: WatchdogEvent) -> bool:
        if event.event_type in (EventType.FILE_MISSING, EventType.FILE_SYNTAX_ERROR):
            return self._git_restore()
        if event.event_type == EventType.FILE_IMPORT_ERROR:
            return self._invalidate_and_retry()
        return False

    def _git_restore(self) -> bool:
        """Attempt `git checkout HEAD -- <file>` to restore the last committed version."""
        try:
            rel = str(self.path.relative_to(self.repo_root))
            # Never destroy work: keep a copy of the current (broken) file.
            if self.path.exists():
                backup_dir = self.repo_root / ".watchdog_backups"
                backup = backup_dir / f"{rel.replace('/', '__')}.{int(time.time())}.bak"
                try:
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self.path, backup)
                    self.log.warning("Backed up %s to %s before restore", rel, backup)
                except OSError as exc:
                    self.log.error("Backup of %s failed (%s) — NOT restoring", rel, exc)
                    return False
            result = subprocess.run(
                ["git", "checkout", "HEAD", "--", rel],
                cwd=str(self.repo_root),
                capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0:
                self._hash_established = False   # re-baseline on next check
                self._syntax_streak = 0
                self.log.warning("Restored %s via git checkout", rel)
                return True
            self.log.error("git restore failed: %s", result.stderr.strip())
            return False
        except Exception as exc:
            self.log.error("git restore exception: %s", exc)
            return False

    def _invalidate_and_retry(self) -> bool:
        """Invalidate import caches and retry loading the module."""
        try:
            importlib.invalidate_caches()
            ok, err = _import_ok(self.path, self.repo_root)
            if ok:
                self.log.info("Import recovered after cache invalidation: %s", self.path.name)
                return True
            self.log.warning("Import still failing after cache invalidation: %s", err)
            return False
        except Exception as exc:
            self.log.error("Import invalidation raised: %s", exc)
            return False
