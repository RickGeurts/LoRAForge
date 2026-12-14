"""Projects: one regulatory workstream and what was built for it.

Pins down that workflows, failure ontologies and datasets belong to a
project; that a workflow may only bind its own project's (or a shared)
failure ontology; and that a run freezes its project into the audit
record without disturbing records written before projects existed.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

from app.models.project import DEFAULT_PROJECT_ID, ProjectTable
from app.models.run import Run
from app.services import audit

MREL = "mrel_eligibility_failures"


def _project(client: TestClient, name: str) -> str:
    r = client.post("/projects", json={"name": name, "context": "Test bank"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _blank(client: TestClient, project_id: str | None) -> dict:
    params = {"name": "Probe"} | ({"project": project_id} if project_id else {})
    r = client.post("/workflows/blank", params=params)
    assert r.status_code == 201, r.text
    return r.json()


def _with_node(wf: dict, ontology_id: str | None) -> dict:
    node = {
        "id": "n1",
        "type": "classifier",
        "group": "ai",
        "label": "Classify",
        "config": {},
    }
    if ontology_id:
        node["failureOntologyId"] = ontology_id
    return {**wf, "nodes": [node], "edges": []}


def test_seed_puts_everything_in_the_default_project(
    client: TestClient, mrel_workflow_id: str
) -> None:
    p = client.get(f"/projects/{DEFAULT_PROJECT_ID}").json()
    assert p["counts"]["workflows"] >= 1
    assert p["counts"]["failureOntologies"] >= 1
    assert p["counts"]["datasets"] >= 1
    assert client.get(f"/workflows/{mrel_workflow_id}").json()["projectId"] == DEFAULT_PROJECT_ID
    assert client.get(f"/failure-ontologies/{MREL}").json()["projectId"] == DEFAULT_PROJECT_ID
    ids = {w["id"] for w in client.get("/workflows", params={"project": DEFAULT_PROJECT_ID}).json()}
    assert mrel_workflow_id in ids


def test_a_workflow_cannot_bind_another_projects_ontology(client: TestClient) -> None:
    pid = _project(client, "Binding probe")
    wf = _blank(client, pid)
    assert wf["projectId"] == pid

    foreign = client.put(f"/workflows/{wf['id']}", json=_with_node(wf, MREL))
    assert foreign.status_code == 422
    assert "another project" in foreign.json()["detail"]

    shared = client.post(
        "/failure-ontologies",
        json={"name": "Shared probe", "modes": [{"id": "a", "label": "A"}]},
    ).json()
    assert shared["projectId"] is None
    assert client.put(f"/workflows/{wf['id']}", json=_with_node(wf, shared["id"])).status_code == 200

    own = client.post(
        "/failure-ontologies",
        json={"name": "Own probe", "projectId": pid, "modes": [{"id": "a", "label": "A"}]},
    ).json()
    assert client.put(f"/workflows/{wf['id']}", json=_with_node(wf, own["id"])).status_code == 200

    bindable = {
        o["id"]
        for o in client.get(
            "/failure-ontologies", params={"project": pid, "shared": "true"}
        ).json()
    }
    assert {shared["id"], own["id"]} <= bindable and MREL not in bindable


def test_saving_a_workflow_does_not_move_it(client: TestClient) -> None:
    pid = _project(client, "Save probe")
    wf = _blank(client, pid)
    saved = client.put(f"/workflows/{wf['id']}", json={**wf, "projectId": None}).json()
    assert saved["projectId"] == pid


def test_moves_respect_ontology_ownership(client: TestClient) -> None:
    a = _project(client, "Move probe A")
    b = _project(client, "Move probe B")
    onto = client.post(
        "/failure-ontologies",
        json={"name": "Move probe onto", "projectId": a, "modes": [{"id": "a", "label": "A"}]},
    ).json()
    wf = _blank(client, a)
    client.put(f"/workflows/{wf['id']}", json=_with_node(wf, onto["id"]))

    # The workflow can't take A's vocabulary into B…
    r = client.post("/projects/move", json={"kind": "workflow", "id": wf["id"], "projectId": b})
    assert r.status_code == 409
    # …and the ontology can't leave A while A's workflow binds it.
    r = client.post(
        "/projects/move", json={"kind": "failure_ontology", "id": onto["id"], "projectId": b}
    )
    assert r.status_code == 409
    # Sharing it is always allowed; then the workflow can move.
    r = client.post(
        "/projects/move", json={"kind": "failure_ontology", "id": onto["id"], "projectId": None}
    )
    assert r.status_code == 204
    r = client.post("/projects/move", json={"kind": "workflow", "id": wf["id"], "projectId": b})
    assert r.status_code == 204
    assert client.get(f"/workflows/{wf['id']}").json()["projectId"] == b


def test_a_run_freezes_its_project_into_the_record(client: TestClient) -> None:
    a = _project(client, "Run probe A")
    b = _project(client, "Run probe B")
    wf = _blank(client, a)
    client.put(f"/workflows/{wf['id']}", json=_with_node(wf, None))
    run = client.post("/runs", json={"workflowId": wf["id"], "inputs": {}, "initiator": "maker"}).json()
    assert run["projectId"] == a

    client.post("/projects/move", json={"kind": "workflow", "id": wf["id"], "projectId": b})
    assert client.get(f"/runs/{run['id']}").json()["projectId"] == a
    assert run["id"] in {r["id"] for r in client.get("/runs", params={"project": a}).json()}
    assert run["id"] not in {r["id"] for r in client.get("/runs", params={"project": b}).json()}

    package = client.get(f"/runs/{run['id']}/audit").json()
    assert package["run"]["projectId"] == a
    assert package["integrity"]["verified"] is True


def test_records_from_before_projects_hash_as_they_did() -> None:
    ts = datetime(2025, 1, 1, tzinfo=timezone.utc)
    legacy = Run(id="r", workflowId="w", workflowVersion="1", status="completed", startedAt=ts)
    assert "projectId" not in audit._run_core(legacy)
    stamped = legacy.model_copy(update={"project_id": "p"})
    assert audit.record_hash(stamped) != audit.record_hash(legacy)


def test_a_project_with_contents_cannot_be_deleted(client: TestClient) -> None:
    pid = _project(client, "Delete probe")
    wf = _blank(client, pid)
    assert client.delete(f"/projects/{pid}").status_code == 409
    client.delete(f"/workflows/{wf['id']}")
    assert client.delete(f"/projects/{pid}").status_code == 204


def test_unknown_project_is_refused(client: TestClient) -> None:
    r = client.post("/workflows/blank", params={"project": "no-such-project"})
    assert r.status_code == 422


def test_existing_database_is_adopted_into_the_default_project(tmp_path) -> None:
    from app.models.workflow import WorkflowTable
    from app.services.seed import _adopt_into_default_project

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    SQLModel.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as s:
        s.add(WorkflowTable(id="wf_old", name="Old", version="1", created_at=now, updated_at=now))
        s.commit()
        _adopt_into_default_project(s)
        s.commit()
        assert s.get(WorkflowTable, "wf_old").project_id == DEFAULT_PROJECT_ID
        assert s.exec(select(ProjectTable)).one().id == DEFAULT_PROJECT_ID
        # Later boots leave an unassigned item alone.
        s.get(WorkflowTable, "wf_old").project_id = None
        s.commit()
        _adopt_into_default_project(s)
        assert s.get(WorkflowTable, "wf_old").project_id is None
