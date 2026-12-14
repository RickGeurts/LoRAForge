"""Adapters are governed artifacts.

What an adapter is stays fixed once it leaves draft, its status moves
only forward and only through a recorded decision, and records that cite
it keep it.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlmodel import Session

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()


def _register(client: TestClient, adapter_id: str, **extra) -> dict:
    body = {
        "id": adapter_id,
        "name": "Test adapter",
        "baseModel": "Qwen/Qwen2.5-0.5B",
        "taskType": "mrel_classifier",
        "version": "1.0.0",
        "status": "draft",
        "createdAt": NOW,
        **extra,
    }
    response = client.post("/adapters", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _trained_with_weights(client: TestClient, adapter_id: str, tmp_path) -> dict:
    """An adapter as the fine-tune flow leaves it: trained, weights pinned."""
    from app.db import engine
    from app.models.adapter import AdapterTable
    from app.services import model_identity

    weights = tmp_path / adapter_id
    weights.mkdir()
    (weights / "adapter_config.json").write_text("{}")
    (weights / "adapter_model.safetensors").write_bytes(b"weights")
    _register(client, adapter_id)
    with Session(engine) as session:
        row = session.get(AdapterTable, adapter_id)
        row.status = "trained"
        row.weights_path = str(weights)
        row.weights_sha256 = model_identity.weights_sha256(str(weights))
        session.add(row)
        session.commit()
    return client.get(f"/adapters/{adapter_id}").json()


def test_a_new_registration_starts_as_draft(client: TestClient) -> None:
    body = {
        "id": "adp_gov_published",
        "name": "x",
        "baseModel": "m",
        "taskType": "mrel_classifier",
        "version": "1.0.0",
        "status": "published",
        "createdAt": NOW,
    }
    assert client.post("/adapters", json=body).status_code == 422


def test_status_moves_only_through_a_recorded_decision(
    client: TestClient, tmp_path
) -> None:
    adapter = _trained_with_weights(client, "adp_gov_flow", tmp_path)

    # Not through an edit.
    edited = {**adapter, "status": "published"}
    assert client.put("/adapters/adp_gov_flow", json=edited).status_code == 409

    # Not without a basis, and not by skipping validation.
    assert client.post(
        "/adapters/adp_gov_flow/status",
        json={"status": "validated", "actor": "checker"},
    ).status_code == 422
    assert client.post(
        "/adapters/adp_gov_flow/status",
        json={"status": "published", "actor": "checker", "note": "x"},
    ).status_code == 409

    for target, note in (
        ("validated", "Held-out F1 0.91 reviewed in ticket IRT-12."),
        ("published", "Approved for MREL workstream."),
        ("deprecated", "Superseded by v2."),
    ):
        response = client.post(
            "/adapters/adp_gov_flow/status",
            json={"status": target, "actor": "checker", "note": note},
        )
        assert response.status_code == 200, response.text

    # Nothing moves back.
    assert client.post(
        "/adapters/adp_gov_flow/status",
        json={"status": "published", "actor": "checker", "note": "undo"},
    ).status_code == 409

    history = client.get("/adapters/adp_gov_flow/history").json()
    assert [e["note"].split(":")[0] for e in history] == [
        "trained -> validated",
        "validated -> published",
        "published -> deprecated",
    ]
    assert all(e["actor"] == "checker" for e in history)
    assert client.get("/ledger/verify").json()["verified"] is True


def test_what_an_adapter_is_is_frozen_after_draft(
    client: TestClient, tmp_path
) -> None:
    adapter = _trained_with_weights(client, "adp_gov_frozen", tmp_path)
    for field, value in (
        ("baseModel", "another/base"),
        ("evaluationMetrics", {"accuracy": 0.99}),
        ("weightsPath", "elsewhere"),
    ):
        response = client.put(
            "/adapters/adp_gov_frozen", json={**adapter, field: value}
        )
        assert response.status_code == 409, field

    renamed = client.put(
        "/adapters/adp_gov_frozen", json={**adapter, "name": "Clearer name"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["weightsSha256"] == adapter["weightsSha256"]


def test_validation_refuses_weights_that_changed_since_training(
    client: TestClient, tmp_path
) -> None:
    adapter = _trained_with_weights(client, "adp_gov_swapped", tmp_path)
    (tmp_path / "adp_gov_swapped" / "adapter_model.safetensors").write_bytes(b"other")
    response = client.post(
        "/adapters/adp_gov_swapped/status",
        json={"status": "validated", "actor": "checker", "note": "eval ok"},
    )
    assert response.status_code == 409
    assert "no longer match" in response.json()["detail"]
    assert adapter["weightsSha256"]


def test_governed_adapters_are_deprecated_not_deleted(
    client: TestClient, tmp_path
) -> None:
    _trained_with_weights(client, "adp_gov_keep", tmp_path)
    client.post(
        "/adapters/adp_gov_keep/status",
        json={"status": "validated", "actor": "checker", "note": "eval ok"},
    )
    assert client.delete("/adapters/adp_gov_keep").status_code == 409

    _register(client, "adp_gov_scratch")
    assert client.delete("/adapters/adp_gov_scratch").status_code == 204
