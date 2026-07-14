"""
tests/test_integrity.py — Unit tests for core/integrity.py.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest


class TestIntegrityChecker:
    """Validate IntegrityChecker manifest generation and verification."""

    def test_generate_manifest(self, tmp_path: Path, repo_root: Path) -> None:
        """generate_manifest should create a JSON file with file hashes."""
        from core.integrity import IntegrityChecker

        manifest_path = tmp_path / "manifest.json"
        checker = IntegrityChecker(
            manifest_path=manifest_path,
            repo_root=repo_root,
        )
        manifest = checker.generate_manifest()

        assert "generated_at" in manifest
        assert "files" in manifest
        assert len(manifest["files"]) > 0
        # All entries should have sha256 and size
        for info in manifest["files"].values():
            assert "sha256" in info
            assert "size" in info
            assert len(info["sha256"]) == 64  # SHA-256 hex digest length

    def test_verify_all_passes_after_generate(self, tmp_path: Path, repo_root: Path) -> None:
        """verify_all should pass immediately after manifest generation."""
        from core.integrity import IntegrityChecker

        manifest_path = tmp_path / "manifest.json"
        checker = IntegrityChecker(
            manifest_path=manifest_path,
            repo_root=repo_root,
        )
        checker.generate_manifest()
        result = checker.verify_all()

        assert result["passed"] is True
        assert result["checked"] > 0
        assert len(result["failures"]) == 0

    def test_detects_tampering(self, tmp_path: Path, repo_root: Path) -> None:
        """Tampered file should cause verify_all to report a failure."""
        from core.integrity import IntegrityChecker

        manifest_path = tmp_path / "manifest.json"
        checker = IntegrityChecker(
            manifest_path=manifest_path,
            repo_root=repo_root,
        )
        checker.generate_manifest()

        # Tamper with config.py by appending a comment
        target = repo_root / "config.py"
        original = target.read_text()
        try:
            target.write_text(original + "\n# TAMPERED\n")
            result = checker.verify_all()
            assert result["passed"] is False
            assert "config.py" in result["failures"]
        finally:
            target.write_text(original)

    def test_first_run_generates_manifest(self, tmp_path: Path, repo_root: Path) -> None:
        """If no manifest exists, verify_all should auto-generate one."""
        from core.integrity import IntegrityChecker

        manifest_path = tmp_path / "manifest.json"
        checker = IntegrityChecker(
            manifest_path=manifest_path,
            repo_root=repo_root,
        )
        result = checker.verify_all()

        assert result["passed"] is True
        assert result["new_files"] is True
        assert manifest_path.exists()

    def test_verify_file_single(self, tmp_path: Path, repo_root: Path) -> None:
        """verify_file should return True for an unmodified file."""
        from core.integrity import IntegrityChecker

        manifest_path = tmp_path / "manifest.json"
        checker = IntegrityChecker(
            manifest_path=manifest_path,
            repo_root=repo_root,
        )
        checker.generate_manifest()

        assert checker.verify_file("config.py") is True
        assert checker.verify_file("nonexistent.py") is True  # not in manifest — skip

    def test_get_manifest_loads_from_disk(self, tmp_path: Path, repo_root: Path) -> None:
        """get_manifest should load from disk when called on a fresh checker."""
        from core.integrity import IntegrityChecker

        manifest_path = tmp_path / "manifest.json"
        checker1 = IntegrityChecker(
            manifest_path=manifest_path,
            repo_root=repo_root,
        )
        checker1.generate_manifest()

        # Create a new checker instance that loads from disk
        checker2 = IntegrityChecker(
            manifest_path=manifest_path,
            repo_root=repo_root,
        )
        manifest = checker2.get_manifest()
        assert manifest is not None
        assert "files" in manifest

    def test_missing_critical_file(self, tmp_path: Path) -> None:
        """Missing critical file should be reported in 'missing' list."""
        from core.integrity import IntegrityChecker

        manifest_path = tmp_path / "manifest.json"
        checker = IntegrityChecker(
            manifest_path=manifest_path,
            repo_root=tmp_path,
        )
        # Create manifest referencing a file that doesn't exist
        manifest_path.write_text(json.dumps({
            "generated_at": "2026-01-01T00:00:00Z",
            "files": {
                "nonexistent.py": {"sha256": "abc123", "size": 100},
            },
        }))
        result = checker.verify_all()
        assert result["passed"] is False
        assert "nonexistent.py" in result["missing"]
