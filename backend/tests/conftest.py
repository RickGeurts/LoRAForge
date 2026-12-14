"""Test fixtures.

Every test runs against a throwaway SQLite file in a tmp dir: the
application database holds audit records, and a test suite that writes to
it would be falsifying the very thing under test. `LORAFORGE_DB_PATH` has
to be set before `app.db` is imported, so the env var is written at
collection time, above the app imports.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

_TMP_DB = Path(tempfile.mkdtemp(prefix="loraforge-tests-")) / "test.db"
os.environ["LORAFORGE_DB_PATH"] = str(_TMP_DB)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(autouse=True, scope="session")
def _offline_runtime() -> None:
    """Keep the suite off any Ollama that happens to be running locally.

    These tests are about what the record says, not about what a model
    says. Left unpatched they reach a live runtime when the developer has
    one up and skip it when they don't — so the audit guarantees would be
    asserted against different executions on different machines, which is
    the opposite of what an audit spec is for. The paths that do exercise
    a real model belong in their own, explicitly-marked tests.
    """
    from app.services import ollama_client

    original_status = ollama_client.get_status
    original_models = ollama_client.list_models
    ollama_client.get_status = lambda: {"reachable": False}  # type: ignore[assignment]
    ollama_client.list_models = lambda: []  # type: ignore[assignment]
    yield
    ollama_client.get_status = original_status  # type: ignore[assignment]
    ollama_client.list_models = original_models  # type: ignore[assignment]


@pytest.fixture(scope="session")
def client(_offline_runtime: None) -> TestClient:
    """App client over the throwaway DB, seeded exactly as a fresh install."""
    with TestClient(app) as c:
        yield c


@pytest.fixture
def mrel_workflow_id(client: TestClient) -> str:
    """Id of the seeded MREL template — the canonical multi-node workflow."""
    workflows = client.get("/workflows").json()
    match = next(
        (w for w in workflows if w["id"] == "wf_mrel_template"), workflows[0]
    )
    return match["id"]
