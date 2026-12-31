"""Shared pytest fixtures: a real uvicorn-hosted mock Salesforce + app/client fixtures."""
from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (str(HERE), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import mock_salesforce  # noqa: E402
from app.config import Settings  # noqa: E402


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="session")
def mock_sf_url():
    port = free_port()
    config = uvicorn.Config(mock_salesforce.app, host="127.0.0.1", port=port, log_level="critical")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[assignment]
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            if httpx.get(base + "/health", timeout=0.5).status_code == 200:
                break
        except Exception:
            time.sleep(0.05)
    else:
        raise RuntimeError("mock salesforce did not start")
    yield base
    server.should_exit = True


def make_settings(base_url: str, tmp_path: Path, **overrides) -> Settings:
    kw = dict(
        sf_login_url=base_url, sf_client_id="test-client", sf_client_secret="test-secret",
        sf_auth_mode="client_credentials",
        data_dir=tmp_path / "data",
        drift_webhook_url=base_url + "/_webhook",
        dead_letter_webhook_url=base_url + "/_webhook",
        retry_backoff_base=0.01, max_attempts=3, request_timeout=5.0,
    )
    kw.update(overrides)
    return Settings(**kw)


@pytest.fixture(autouse=True)
def _reset_mock(mock_sf_url):
    httpx.post(mock_sf_url + "/_reset")
    yield


@pytest.fixture
def settings(mock_sf_url, tmp_path):
    return make_settings(mock_sf_url, tmp_path)


@pytest.fixture
def app(settings):
    from app.main import create_app
    return create_app(settings)


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        yield c
