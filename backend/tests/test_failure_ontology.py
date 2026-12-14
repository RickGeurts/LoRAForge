"""Failure ontologies: the reviewer's vocabulary for what went wrong.

Pins down that an ontology is a governed, versioned tree; that review
tags are only accepted in the vocabulary bound to the step; and that a
tag is recorded self-contained in the audit trail.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.models.run import ReviewRecord
from app.models.workflow import WorkflowNode

MREL = "mrel_eligibility_failures"


def _mode(id_: str, label: str, parent: str | None = None) -> dict:
    return {"id": id_, "label": label, "parentId": parent}


def _start_run(client: TestClient, workflow_id: str) -> dict:
    response = client.post("/runs", json={"workflowId": workflow_id, "inputs": {}, "initiator": "maker"})
    assert response.status_code == 201, response.text
    return response.json()


def test_mrel_ontology_is_seeded_and_bound(client: TestClient, mrel_workflow_id: str) -> None:
    onto = client.get(f"/failure-ontologies/{MREL}").json()
    top = {m["id"] for m in onto["modes"] if m["parentId"] is None}
    assert top == {"extraction", "clauses", "reasoning", "rules"}
    wf = client.get(f"/workflows/{mrel_workflow_id}").json()
    classifier = next(n for n in wf["nodes"] if n["type"] == "classifier")
    assert classifier["failureOntologyId"] == MREL
    assert classifier["failureModeScope"] == ["reasoning"]


def test_version_bumps_only_when_the_vocabulary_changes(client: TestClient) -> None:
    created = client.post(
        "/failure-ontologies",
        json={"name": "Versioning probe", "modes": [_mode("a", "A")]},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["version"] == "1"

    moved = client.put(
        f"/failure-ontologies/{body['id']}",
        json={
            "name": "Versioning probe",
            "modes": [{**_mode("a", "A"), "position": {"x": 10, "y": 20}}],
        },
    ).json()
    assert moved["version"] == "1", "dragging a node is layout, not a new version"

    renamed = client.put(
        f"/failure-ontologies/{body['id']}",
        json={"name": "Versioning probe", "modes": [_mode("a", "A renamed")]},
    ).json()
    assert renamed["version"] == "2"
    client.delete(f"/failure-ontologies/{body['id']}")


def test_ontology_must_be_a_tree(client: TestClient) -> None:
    cycle = client.post(
        "/failure-ontologies",
        json={"name": "Loop", "modes": [_mode("a", "A", "b"), _mode("b", "B", "a")]},
    )
    assert cycle.status_code == 422
    orphan = client.post(
        "/failure-ontologies",
        json={"name": "Orphan", "modes": [_mode("a", "A", "missing")]},
    )
    assert orphan.status_code == 422


def test_review_tags_are_recorded_self_contained(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    assert run["status"] == "awaiting_review"
    classifier = next(e for e in run["trace"] if e["nodeType"] == "classifier")

    before = client.get(f"/failure-ontologies/{MREL}/stats").json()

    reviewed = client.post(
        f"/runs/{run['id']}/review",
        json={
            "decision": "rejected",
            "reviewer": "analyst",
            "note": "Treated a call option as an incentive to redeem.",
            "failureTags": [{"nodeId": classifier["nodeId"], "modeId": "reasoning_over"}],
        },
    )
    assert reviewed.status_code == 200, reviewed.text
    tags = reviewed.json()["review"]["failureTags"]
    assert tags == [
        {
            "nodeId": classifier["nodeId"],
            "nodeLabel": classifier["label"],
            "ontologyId": MREL,
            "ontologyVersion": "1",
            "modeId": "reasoning_over",
            "modeLabel": "Over-inference",
            "modePath": ["Regulatory reasoning", "Over-inference"],
        }
    ]

    package = client.get(f"/runs/{run['id']}/audit").json()
    assert package["integrity"]["verified"] is True
    markdown = client.get(f"/runs/{run['id']}/audit?format=md").text
    assert "Regulatory reasoning → Over-inference" in markdown

    after = client.get(f"/failure-ontologies/{MREL}/stats").json()
    assert after["totalTags"] == before["totalTags"] + 1
    counts = {c["modeId"]: c["count"] for c in after["byMode"]}
    assert counts["reasoning_over"] >= 1


def test_tags_outside_the_steps_scope_are_refused(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    classifier = next(e for e in run["trace"] if e["nodeType"] == "classifier")
    response = client.post(
        f"/runs/{run['id']}/review",
        json={
            "decision": "approved",
            "reviewer": "analyst",
            # The classifier is scoped to reasoning; extraction isn't its failure.
            "failureTags": [{"nodeId": classifier["nodeId"], "modeId": "clauses_missed"}],
        },
    )
    assert response.status_code == 422
    still_parked = client.get(f"/runs/{run['id']}").json()
    assert still_parked["status"] == "awaiting_review"


def test_bound_ontology_cannot_be_deleted(client: TestClient) -> None:
    assert client.delete(f"/failure-ontologies/{MREL}").status_code == 409


def test_workflow_cannot_bind_a_missing_ontology(
    client: TestClient, mrel_workflow_id: str
) -> None:
    wf = client.get(f"/workflows/{mrel_workflow_id}").json()
    wf["nodes"][0]["failureOntologyId"] = "does_not_exist"
    response = client.put(f"/workflows/{mrel_workflow_id}", json=wf)
    assert response.status_code == 422


def test_records_without_failure_data_dump_as_before() -> None:
    """Older runs are hashed over their dump; new fields must not appear in it."""
    node = WorkflowNode(id="n1", type="validator", group="rules", label="V")
    assert "failureOntologyId" not in node.model_dump(by_alias=True)
    assert "failure_mode_scope" not in node.model_dump()
    review = ReviewRecord(
        nodeId="n7",
        nodeLabel="Human Review",
        decision="approved",
        reviewer="x",
        reviewedAt="2026-01-01T00:00:00Z",
    )
    assert "failureTags" not in review.model_dump(by_alias=True)
