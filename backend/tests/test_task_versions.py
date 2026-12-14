"""Tasks are versioned contracts.

The task row is a working copy; publishing freezes its governed content
(labels, definitions, accepted spellings, positive label, prompt) as a
numbered, hashed version in the ledger. Adapters, dataset versions,
workflow nodes and runs pin a version, so a later edit never changes what
an existing adapter was trained for or what a run was asked.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.models.adapter import Adapter
from app.models.task import Task
from app.models.workflow import Workflow, WorkflowEdge, WorkflowNode
from app.services import executor, task_contract

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _task(**extra) -> Task:
    base = dict(
        id="t", name="T", description="", nodeGroup="ai", kind="classifier",
        labels=["eligible", "not_eligible"],
        labelAliases={"not_eligible": ["not eligible", "ineligible"]},
        createdAt=NOW, updatedAt=NOW,
    )
    base.update(extra)
    return Task(**base)


def _new_task(client: TestClient, task_id: str, **extra) -> dict:
    body = {
        "id": task_id, "name": task_id, "description": "test task",
        "kind": "classifier", "labels": ["yes", "no"],
        "promptTemplate": "Answer with one of {labels}.\n{label_definitions}\n{clauses}",
        **extra,
    }
    r = client.post("/tasks", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ── Versions ─────────────────────────────────────────────────────────────


def test_existing_tasks_start_as_published_v1(client: TestClient) -> None:
    task = client.get("/tasks/mrel_classifier").json()
    assert task["publishedVersion"] >= 1
    versions = client.get("/tasks/mrel_classifier/versions").json()
    assert versions[-1]["version"] == 1
    assert versions[-1]["publishedBy"] == "system"
    assert len(versions[-1]["contentHash"]) == 64


def test_a_new_task_is_a_draft_until_published(client: TestClient) -> None:
    task = _new_task(client, "tv_new")
    assert task["publishedVersion"] is None and task["draft"] is True

    # Who publishes is on record.
    assert client.post("/tasks/tv_new/publish", json={"actor": " "}).status_code == 409
    v1 = client.post("/tasks/tv_new/publish", json={"actor": "maker", "note": "first"}).json()
    assert v1["version"] == 1 and v1["publishedBy"] == "maker"
    assert client.get("/tasks/tv_new").json()["draft"] is False

    # Publishing the same content again is refused.
    assert client.post("/tasks/tv_new/publish", json={"actor": "maker"}).status_code == 409

    entries = client.get("/ledger").json()
    entries = entries.get("entries", entries) if isinstance(entries, dict) else entries
    assert any(e["subjectId"] == "tv_new@1" and e["event"] == "task.published" for e in entries)


def test_editing_governed_content_needs_a_new_version(client: TestClient) -> None:
    task = _new_task(client, "tv_edit")
    client.post("/tasks/tv_edit/publish", json={"actor": "maker"})
    v1_hash = client.get("/tasks/tv_edit/versions/1").json()["contentHash"]

    # Name and description are not governed: no draft.
    body = {**task, "name": "Renamed", "description": "new words"}
    assert client.put("/tasks/tv_edit", json=body).json()["draft"] is False

    body = {**body, "labels": ["yes", "no", "unclear"], "labelDefinitions": {"unclear": "Not enough to decide."}}
    edited = client.put("/tasks/tv_edit", json=body).json()
    assert edited["draft"] is True
    changes = client.get("/tasks/tv_edit/draft").json()["changes"]
    assert {"change": "added", "field": "label", "label": "unclear"} in changes

    v2 = client.post("/tasks/tv_edit/publish", json={"actor": "maker", "note": "add unclear"}).json()
    assert v2["version"] == 2
    # v1 never changes.
    assert client.get("/tasks/tv_edit/versions/1").json()["contentHash"] == v1_hash
    assert client.get("/tasks/tv_edit/versions/1").json()["content"]["labels"] == ["yes", "no"]


def test_a_classifier_with_clashing_labels_cannot_be_published(client: TestClient) -> None:
    _new_task(client, "tv_bad", labels=["only"])
    r = client.post("/tasks/tv_bad/publish", json={"actor": "maker"})
    assert r.status_code == 409 and "two labels" in r.json()["detail"]

    _new_task(client, "tv_clash", labelAliases={"yes": ["no"]})
    r = client.post("/tasks/tv_clash/publish", json={"actor": "maker"})
    assert r.status_code == 409 and "both" in r.json()["detail"]


def test_builtin_label_edits_survive_a_restart(client: TestClient) -> None:
    from app.db import engine
    from app.services.seed import _reconcile_tasks

    task = client.get("/tasks/instrument_classifier").json()
    body = {**task, "labels": [*task["labels"], "Other"]}
    client.put("/tasks/instrument_classifier", json=body)
    with Session(engine) as session:
        _reconcile_tasks(session)
        session.commit()
    assert "Other" in client.get("/tasks/instrument_classifier").json()["labels"]


# ── Usage, delete, archive ───────────────────────────────────────────────


def test_a_task_in_use_cannot_be_deleted_only_archived(client: TestClient) -> None:
    # Builtins never; the seeded MREL task is also used by adapters.
    assert client.delete("/tasks/mrel_classifier").status_code == 409
    usage = client.get("/tasks/mrel_classifier/usage").json()
    assert usage["canDelete"] is False and usage["counts"]["adapters"] >= 1

    _new_task(client, "tv_unused")
    assert client.get("/tasks/tv_unused/usage").json()["canDelete"] is True
    assert client.delete("/tasks/tv_unused").status_code == 204

    _new_task(client, "tv_archive")
    assert client.post("/tasks/tv_archive/archive", json={"actor": ""}).status_code == 422
    archived = client.post("/tasks/tv_archive/archive", json={"actor": "a", "reason": "retired"}).json()
    assert archived["archivedBy"] == "a"
    assert client.put("/tasks/tv_archive", json={**archived}).status_code == 409
    assert client.post("/tasks/tv_archive/publish", json={"actor": "a"}).status_code == 409
    restored = client.post("/tasks/tv_archive/restore", json={"actor": "a"}).json()
    assert restored["archivedAt"] is None


# ── Labels in prompts and answers ────────────────────────────────────────


def test_prompt_values_come_from_the_label_table() -> None:
    task = _task(labelDefinitions={"eligible": "Counts towards MREL."})
    values = task_contract.prompt_values(task)
    assert values["labels"] == "eligible, not_eligible"
    assert values["label_definitions"] == "eligible: Counts towards MREL."
    rendered = executor._render_prompt("{labels}|{label_definitions}|{clauses}", {"clauses": "c"}, task)
    assert rendered == "eligible, not_eligible|eligible: Counts towards MREL.|c"


def test_answers_match_labels_and_accepted_spellings() -> None:
    task = _task()
    assert task_contract.match_label(task, "Eligible — Condition 3 makes it subordinated.") == "eligible"
    assert task_contract.match_label(task, "Not eligible: secured.") == "not_eligible"
    assert task_contract.match_label(task, "The notes are ineligible because") == "not_eligible"
    assert task_contract.match_label(task, "not_eligible") == "not_eligible"
    assert task_contract.match_label(task, "I cannot tell.") is None
    instruments = _task(labels=["Tier 2", "AT1", "Senior Preferred"], labelAliases={})
    assert task_contract.match_label(instruments, "Tier 2 capital instrument.") == "Tier 2"


def _ok_step(summary: str) -> executor.AiStep:
    return executor.AiStep(status="ok", summary=summary, synthetic=False)


def test_an_answer_naming_no_label_is_handled_as_the_task_says() -> None:
    task = _task(version=3, contentHash="h" * 64)

    step = _ok_step("Eligible — fine.")
    executor._apply_answer_contract(step, task)
    assert step.status == "ok"
    assert step.evidence["answer"]["matched"] == "eligible"
    assert step.evidence["task"] == {"version": 3, "hash": "h" * 64}

    step = _ok_step("Hard to say.")
    executor._apply_answer_contract(step, task)
    assert step.status == "warn" and step.evidence["answer"]["matched"] is None

    step = _ok_step("Hard to say.")
    executor._apply_answer_contract(step, task.model_copy(update={"unmatched_answer": "fail"}))
    assert step.blocked is not None

    step = _ok_step("Hard to say.")
    executor._apply_answer_contract(step, task.model_copy(update={"unmatched_answer": "unknown"}))
    assert step.status == "ok" and step.evidence["answer"]["matched"] == "unknown"

    # Placeholder text is never read as an answer.
    step = executor.AiStep(status="warn", summary="Eligible", synthetic=True)
    executor._apply_answer_contract(step, task)
    assert "answer" not in (step.evidence or {})


# ── Pinning ──────────────────────────────────────────────────────────────


def _one_node(**config) -> Workflow:
    node = WorkflowNode(id="cls", type="classifier", group="ai", label="Classify", config={"task_id": "t", **config})
    return Workflow(id="wf_t", name="t", version="1", nodes=[node], edges=[], createdAt=NOW, updatedAt=NOW)


def test_a_node_pinning_a_missing_version_stops_the_run() -> None:
    tasks = {"t": _task(version=2), "t@2": _task(version=2)}
    result = executor.execute_workflow(
        _one_node(task_version=1), {}, started_at=NOW, use_ollama=False, tasks=tasks
    )
    assert result.status == "failed"
    assert "v1" in result.trace[-1].summary


def test_a_decision_run_refuses_a_never_published_task() -> None:
    draft = _task(draft=True, publishedVersion=None)
    blocked = executor.execute_workflow(_one_node(), {}, started_at=NOW, use_ollama=False, tasks={"t": draft})
    assert blocked.status == "failed"
    test_run = executor.execute_workflow(
        _one_node(), {}, started_at=NOW, use_ollama=False, tasks={"t": draft}, purpose="test"
    )
    assert test_run.status != "failed"


def test_an_adapter_trained_for_another_task_version_is_refused() -> None:
    task = _task(version=2)
    adapter = Adapter(
        id="adp_tv", name="a", baseModel="Qwen/Qwen2.5-0.5B", taskType="t", version="1.0.0",
        status="validated", taskVersion=1, createdAt=NOW,
    )
    reason = executor._task_gate(_one_node().nodes[0], task, adapter, "decision")
    assert reason is not None and "v1" in reason and "v2" in reason
    assert executor._task_gate(_one_node().nodes[0], _task(version=1), adapter, "decision") is None


def test_adapters_cannot_name_a_task_version_that_does_not_exist(client: TestClient) -> None:
    body = {
        "id": "adp_tv_missing", "name": "x", "baseModel": "m", "taskType": "mrel_classifier",
        "version": "1.0.0", "status": "draft", "taskVersion": 99, "createdAt": NOW.isoformat(),
    }
    assert client.post("/adapters", json=body).status_code == 422
    body = {**body, "taskVersion": 1, "taskHash": "forged"}
    created = client.post("/adapters", json=body).json()
    assert created["taskHash"] == client.get("/tasks/mrel_classifier/versions/1").json()["contentHash"]


def test_dataset_versions_pin_the_task_version() -> None:
    from app.services import dataset_versions as dv

    published = _task(version=4, contentHash="c" * 64)
    assert dv.labels_snapshot(published, "t") == {"taskId": "t", "taskVersion": 4, "taskHash": "c" * 64}
    legacy = dv.labels_snapshot(_task(), "t")
    assert "labels" in legacy
    # Each shape hashes under its own scheme, so older frozen versions verify.
    assert dv.content_hash([], None, {}, legacy) != dv.content_hash([], None, {}, {**legacy, "taskVersion": 1})


def test_fine_tune_scoring_reads_the_task_labels() -> None:
    from app.services import real_finetune as rf

    three = _task(labels=["a", "b", "c"], labelAliases={})
    preds, golds = ["a", "b", "b"], ["a", "b", "c"]
    accuracy, f1 = rf._binary_metrics(preds, golds, three)
    assert round(accuracy, 3) == 0.667
    assert round(f1, 3) == round((1 + 2 / 3 + 0) / 3, 3)  # macro F1
    positive = three.model_copy(update={"positive_label": "a"})
    assert rf._binary_metrics(preds, golds, positive)[1] == 1.0
    assert rf._parse_predicted_label("C, clearly", three) == "c"
