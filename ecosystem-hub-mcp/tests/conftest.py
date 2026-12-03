"""Shared pytest fixtures isolating ecosystem-hub-mcp tests from host config."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(tmp_path / "projects.json"))
