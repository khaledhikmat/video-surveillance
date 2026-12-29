"""Shared pytest fixtures for configuration-backend tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'test_config.db'}"


@pytest.fixture()
def settings(db_url: str) -> Settings:
    return Settings(
        database_url=db_url,
        internal_service_api_key="test-internal-key",
        inference_backend_url="http://inference.test:8000",
        seed_demo_data=True,
        appliance_timeout_sec=30,
        notification_cooldown_sec=300,
        smtp_host=None,
    )


@pytest.fixture()
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture()
def client(app: FastAPI) -> Generator[TestClient, None, None]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def internal_headers() -> dict[str, str]:
    return {"X-API-Key": "test-internal-key"}


@pytest.fixture()
def acme_headers() -> dict[str, str]:
    return {"X-API-Key": "acme-dev-api-key"}


@pytest.fixture()
def second_tenant(client: TestClient, internal_headers: dict[str, str]) -> dict:
    resp = client.post(
        "/api/v1/tenants",
        headers=internal_headers,
        json={
            "id": "tenant-globex",
            "name": "Globex Corp",
            "slug": "globex-corp",
            "api_key": "globex-secret-api-key",
            "notification_emails": ["soc@globex.example.com"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()
