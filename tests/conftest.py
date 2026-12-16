"""Shared pytest fixtures ensuring deterministic offline MOCK_MODE=true runs."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture()
def mock_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Return isolated Settings forced into offline Mock Mode with zero external keys."""
    monkeypatch.setenv("MOCK_MODE", "true")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("SERPAPI_API_KEY", "")
    return Settings(
        mock_mode=True,
        openrouter_api_key="",
        serpapi_api_key="",
        sqlite_cache_path=str(tmp_path / "test_cache.db"),
        cache_ttl_hours=24,
        max_hidden_city_spokes=4,
    )


@pytest.fixture()
def api_client(mock_settings: Settings) -> Iterator[TestClient]:
    """Provide a FastAPI TestClient wired to offline Mock Mode settings."""
    app = create_app(settings=mock_settings)
    with TestClient(app) as client:
        yield client
