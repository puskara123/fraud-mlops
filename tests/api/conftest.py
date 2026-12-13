"""Fixtures for the API tests: a configurable started app, and captured log events."""

from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import logs
from app.main import create_app
from tests.api.helpers import API_KEY, REPO, write_policy


@pytest.fixture
def events():
    captured: list[dict] = []
    logs.log.listeners.append(captured.append)
    yield captured
    logs.log.listeners.remove(captured.append)


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    """make_client(**env) -> context manager yielding a started TestClient."""

    @contextmanager
    def _make(**env):
        policy_path = tmp_path / "policy.yaml"
        if not policy_path.exists():
            write_policy(policy_path)
        defaults = {
            "API_KEY": API_KEY,
            "BUILD_TAG": "test-build-1",
            "MODELS_DIR": str(REPO / "ml" / "models"),
            "POLICY_PATH": str(policy_path),
            "LOGSTASH_HOST": "",
            "POLICY_POLL_SECONDS": "0.1",
            "POD_NAME": "pytest-pod",
        }
        defaults.update(env)
        for key, value in defaults.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        with TestClient(create_app()) as client:
            yield client

    return _make


@pytest.fixture
def policy_path(tmp_path) -> Path:
    return tmp_path / "policy.yaml"
