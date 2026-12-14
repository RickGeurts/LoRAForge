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
GENERIC = "generic_failures"


def _mode(id_: str, label: str, parent: str | None = None) -> dict:
    return {"id": id_, "label": label, "parentId": parent}


def _start_run(client: TestClient, workflow_id: str) -> dict:
    response = client.post("/runs", json={"workflowId": workflow_id, "inputs": {}, "initiator": "maker"})
    assert response.status_code == 201, response.text
    return response.json()


def test_mrel_ontology_is_seeded_and_bound(client: TestClient, mrel_workflow_id: str) -> None:
    onto = client.get(f"/failure-ontologies/{MREL}").json()
    # The MREL tree is a project layer: its categories hang under generic
    # branches, and the generic modes come along read-only.
    assert onto["extendsId"] == GENERIC
    assert onto["extendsVersion"] == "1"
    parents = {m["id"]: m["parentId"] for m in onto["modes"]}
    assert parents["extraction"] == "ai_reading"
    assert parents["reasoning"] == "ai_reasoning"
    inherited = {m["id"] for m in onto["inheritedModes"]}
    assert {"system", "ai_missed_text", "ai_wrong_label"} <= inherited
    assert not inherited & set(parents)
    wf = client.get(f"/workflows/{mrel_workflow_id}").json()
    classifier = next(n for n in wf["nodes"] if n["type"] == "classifier")
    assert classifier["failureOntologyId"] == MREL
    assert "reasoning" in classifier["failureModeScope"]
    assert "ai_labelling" in classifier["failureModeScope"]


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
            "modePath": ["Reasoning", "Regulatory reasoning", "Over-inference"],
            "baseOntologyId": GENERIC,
            "baseOntologyVersion": "1",
        }
    ]

    package = client.get(f"/runs/{run['id']}/audit").json()
    assert package["integrity"]["verified"] is True
    markdown = client.get(f"/runs/{run['id']}/audit?format=md").text
    assert "Reasoning → Regulatory reasoning → Over-inference" in markdown
    assert f"on generic `{GENERIC}` v1" in markdown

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


# --- Generic and project layers -------------------------------------------


def _layer(client: TestClient, name: str, modes: list[dict], **extra) -> dict:
    response = client.post(
        "/failure-ontologies",
        json={"name": name, "extendsId": GENERIC, "modes": modes, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_a_generic_mode_can_tag_a_project_layer_step(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    classifier = next(e for e in run["trace"] if e["nodeType"] == "classifier")
    reviewed = client.post(
        f"/runs/{run['id']}/review",
        json={
            "decision": "rejected",
            "reviewer": "analyst",
            "failureTags": [{"nodeId": classifier["nodeId"], "modeId": "ai_wrong_label"}],
        },
    )
    assert reviewed.status_code == 200, reviewed.text
    (tag,) = reviewed.json()["review"]["failureTags"]
    assert tag["ontologyId"] == MREL
    assert tag["modeIsGeneric"] is True
    assert tag["modePath"] == ["Labelling", "Wrong label"]
    assert client.get(f"/runs/{run['id']}/audit").json()["integrity"]["verified"] is True

    # The generic layer counts tags made through the project layers on it,
    # rolled up to the generic mode: the base for comparing projects.
    stats = client.get(f"/failure-ontologies/{GENERIC}/stats").json()
    counts = {c["modeId"]: c["count"] for c in stats["byMode"]}
    assert counts.get("ai_wrong_label", 0) >= 1
    assert any(p["modeId"] == "ai_wrong_label" for p in stats["byProject"])


def test_project_mode_tags_roll_up_to_their_generic_branch(
    client: TestClient, mrel_workflow_id: str
) -> None:
    before = client.get(f"/failure-ontologies/{GENERIC}/stats").json()
    run = _start_run(client, mrel_workflow_id)
    classifier = next(e for e in run["trace"] if e["nodeType"] == "classifier")
    client.post(
        f"/runs/{run['id']}/review",
        json={
            "decision": "rejected",
            "reviewer": "analyst",
            "failureTags": [{"nodeId": classifier["nodeId"], "modeId": "reasoning_ranking"}],
        },
    ).raise_for_status()
    after = client.get(f"/failure-ontologies/{GENERIC}/stats").json()
    b = {c["modeId"]: c["count"] for c in before["byMode"]}
    a = {c["modeId"]: c["count"] for c in after["byMode"]}
    assert a["ai_reasoning"] == b.get("ai_reasoning", 0) + 1


def test_a_project_layer_cannot_redefine_generic_modes(client: TestClient) -> None:
    clash = client.post(
        "/failure-ontologies",
        json={
            "name": "Rename attempt",
            "extendsId": GENERIC,
            "modes": [_mode("ai_wrong_label", "Mislabelled")],
        },
    )
    assert clash.status_code == 422
    # Specialising a generic branch is the point of a project layer.
    layer = _layer(client, "Specialise probe", [_mode("p_rank", "Ranking", "ai_reasoning")])
    assert layer["extendsVersion"] == "1"
    assert layer["inheritedModes"]
    client.delete(f"/failure-ontologies/{layer['id']}")


def test_only_a_shared_standalone_ontology_can_be_a_generic_layer(
    client: TestClient,
) -> None:
    # MREL is itself a layer (and project-owned): two layers, no more.
    nested = client.post(
        "/failure-ontologies",
        json={"name": "Nested", "extendsId": MREL, "modes": []},
    )
    assert nested.status_code == 422
    # A generic layer with layers on it can't be deleted or taken into a project.
    assert client.delete(f"/failure-ontologies/{GENERIC}").status_code == 409
    moved = client.post(
        "/projects/move",
        json={"kind": "failure_ontology", "id": GENERIC, "projectId": "default"},
    )
    assert moved.status_code == 409


def test_a_pinned_layer_keeps_its_generic_version(client: TestClient) -> None:
    generic = client.post(
        "/failure-ontologies",
        json={"name": "Pin probe generic", "modes": [_mode("pg_a", "A")]},
    ).json()
    layer = client.post(
        "/failure-ontologies",
        json={
            "name": "Pin probe layer",
            "extendsId": generic["id"],
            "modes": [_mode("pl_x", "X", "pg_a")],
        },
    ).json()
    assert layer["extendsVersion"] == "1"

    # The generic layer moves on and drops the mode the layer hangs under…
    v2 = client.put(
        f"/failure-ontologies/{generic['id']}",
        json={"name": "Pin probe generic", "modes": [_mode("pg_b", "B")]},
    ).json()
    assert v2["version"] == "2"
    assert v2["extendedBy"] == [layer["id"]]
    # …but the layer still sees v1 until it moves its pin.
    still = client.get(f"/failure-ontologies/{layer['id']}").json()
    assert [m["id"] for m in still["inheritedModes"]] == ["pg_a"]
    assert still["extendsLatestVersion"] == "2"
    # A save that doesn't mention the pin keeps it.
    kept = client.put(
        f"/failure-ontologies/{layer['id']}",
        json={"name": "Pin probe layer", "modes": [_mode("pl_x", "X", "pg_a")]},
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["extendsVersion"] == "1"
    assert kept.json()["version"] == "1"
    # Moving to v2 needs the layer's modes to fit the new generic tree.
    broken = client.put(
        f"/failure-ontologies/{layer['id']}",
        json={
            "name": "Pin probe layer",
            "extendsId": generic["id"],
            "extendsVersion": "2",
            "modes": [_mode("pl_x", "X", "pg_a")],
        },
    )
    assert broken.status_code == 422
    upgraded = client.put(
        f"/failure-ontologies/{layer['id']}",
        json={
            "name": "Pin probe layer",
            "extendsId": generic["id"],
            "extendsVersion": "2",
            "modes": [_mode("pl_x", "X", "pg_b")],
        },
    ).json()
    assert upgraded["extendsVersion"] == "2"
    assert upgraded["version"] == "2", "a new pin is a new vocabulary"
    old = client.get(f"/failure-ontologies/{layer['id']}/versions/1").json()
    assert [m["id"] for m in old["inheritedModes"]] == ["pg_a"]

    client.delete(f"/failure-ontologies/{layer['id']}")
    client.delete(f"/failure-ontologies/{generic['id']}")


def test_a_node_can_scope_a_project_layer_to_a_generic_branch(
    client: TestClient, mrel_workflow_id: str
) -> None:
    wf = client.get(f"/workflows/{mrel_workflow_id}").json()
    validator = next(n for n in wf["nodes"] if n["type"] == "validator")
    original = list(validator["failureModeScope"])
    validator["failureModeScope"] = ["ai_output"]
    assert client.put(f"/workflows/{mrel_workflow_id}", json=wf).status_code == 200
    validator["failureModeScope"] = ["nope"]
    assert client.put(f"/workflows/{mrel_workflow_id}", json=wf).status_code == 422
    validator["failureModeScope"] = original
    assert client.put(f"/workflows/{mrel_workflow_id}", json=wf).status_code == 200


def test_tags_from_before_layers_dump_as_before() -> None:
    from app.models.run import FailureTag

    tag = FailureTag(
        nodeId="n", nodeLabel="N", ontologyId="o", ontologyVersion="1",
        modeId="m", modeLabel="M", modePath=["M"],
    )
    assert set(tag.model_dump(by_alias=True)) == {
        "nodeId", "nodeLabel", "ontologyId", "ontologyVersion", "modeId", "modeLabel", "modePath",
    }


def test_a_database_from_before_layers_gets_the_generic_layer() -> None:
    """The old standalone MREL tree becomes a project layer on boot."""
    from datetime import datetime, timezone

    from sqlmodel import Session, SQLModel, create_engine

    from app.models.failure_ontology import FailureOntologyTable
    from app.models.workflow import WorkflowTable
    from app.services import failure_layers, seed

    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
    old_modes = [
        {"id": i, "parent_id": None if i in {"extraction", "clauses", "reasoning", "rules"} else p,
         "label": label, "description": d, "position": None}
        for i, p, label, d in seed._MREL_FAILURE_MODES
    ]
    old_modes.append({"id": "my_own", "parent_id": None, "label": "Analyst's own", "description": "", "position": None})
    with Session(engine) as session:
        session.add(FailureOntologyTable(
            id=MREL, name="MREL", version="3", project_id="default",
            modes=old_modes, created_at=ts, updated_at=ts,
        ))
        session.add(WorkflowTable(
            id="wf_old", name="Old", description="", version="1",
            nodes=[
                {"id": "c", "type": "classifier", "group": "ai", "label": "C",
                 "failure_ontology_id": MREL, "failure_mode_scope": ["reasoning"]},
                {"id": "v", "type": "validator", "group": "rules", "label": "V",
                 "failure_ontology_id": MREL, "failure_mode_scope": ["rules", "my_own"]},
            ],
            edges=[], created_at=ts, updated_at=ts,
        ))
        session.commit()

        seed._snapshot_failure_ontologies(session)
        seed._layer_failure_ontologies(session)
        session.commit()

        mrel = failure_layers.resolve_id(session, MREL)
        assert mrel is not None
        assert mrel.extends_id == GENERIC and mrel.extends_version == "1"
        assert mrel.version == "4"
        parents = {m.id: m.parent_id for m in mrel.modes}
        assert parents["reasoning"] == "ai_reasoning"
        assert parents["my_own"] is None, "the analyst's own branch stays where it was"
        # The old version is still on record, standalone.
        v3 = failure_layers.effective_at(session, MREL, "3")
        assert v3 is not None and v3.extends_id is None
        nodes = {n["id"]: n for n in session.get(WorkflowTable, "wf_old").nodes}
        assert "ai_labelling" in nodes["c"]["failure_mode_scope"]
        assert nodes["v"]["failure_mode_scope"] == ["rules", "my_own"]

        # Runs once.
        seed._layer_failure_ontologies(session)
        assert failure_layers.resolve_id(session, MREL).version == "4"


def test_moving_generic_bubbles_on_a_layer_is_layout_only(client: TestClient) -> None:
    layer = client.get(f"/failure-ontologies/{MREL}").json()
    saved = client.put(
        f"/failure-ontologies/{MREL}",
        json={
            "name": layer["name"],
            "description": layer["description"],
            "modes": layer["modes"],
            "inheritedLayout": {"system": {"x": 5, "y": 7}, "not_generic": {"x": 1, "y": 1}},
        },
    ).json()
    assert saved["version"] == layer["version"]
    system = next(m for m in saved["inheritedModes"] if m["id"] == "system")
    assert system["position"] == {"x": 5, "y": 7}
    assert "not_generic" not in saved["inheritedLayout"]
