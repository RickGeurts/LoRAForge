"""Review gate forms: the builder's questions, checked on the server.

Pins down that the form is read from the run's frozen graph; that the
server, not the browser, decides whether Approve is allowed; that answers,
clause verdicts and reviewer-added clauses go on the record (and into its
hash) only when a form is used; that the document pane serves only text
whose hash matches the run; and that a changed decision replaces the AI's
and says so.
"""
from __future__ import annotations

import copy
import uuid

import pytest
from fastapi.testclient import TestClient

from app.models.run import ReviewRecord
from app.services import review_form

FORM = {
    "id": "gate_mrel",
    "version": 3,
    "title": "MREL eligibility check",
    "layout": "document",
    "document": {"labels": ["status", "ranking"], "allowRelabel": True, "allowAdd": True, "requireAll": True},
    "sections": [
        {
            "id": "s1",
            "title": "What the AI found",
            "components": [
                {"id": "sum", "type": "summary", "label": "AI summary"},
                {
                    "id": "checks",
                    "type": "checklist",
                    "label": "Before you decide",
                    "items": "I read the status clause\nI checked the ranking",
                    "required": True,
                },
                {
                    "id": "agree",
                    "type": "yesno",
                    "label": "Do you agree with the AI?",
                    "required": True,
                    "reasonOn": "no",
                },
                {
                    "id": "final",
                    "type": "override",
                    "label": "Your decision",
                    "options": "Eligible\nNot eligible",
                    "showIf": {"source": "answer:agree", "op": "equals", "value": "no"},
                },
                {
                    "id": "low",
                    "type": "instruction",
                    "label": "Rules failed",
                    "text": "Three rules failed.",
                    "showIf": {"source": "run:validation_result.failed", "op": "gte", "value": 1},
                },
            ],
        }
    ],
    "approveWhen": [{"source": "answer:agree", "op": "exists"}],
}


def _workflow_with_form(client: TestClient, mrel_workflow_id: str, form: dict | None) -> str:
    wf = copy.deepcopy(client.get(f"/workflows/{mrel_workflow_id}").json())
    wf["id"] = f"wf_gate_{uuid.uuid4().hex[:8]}"
    wf["name"] = "Review gate probe"
    for node in wf["nodes"]:
        if node["type"] == "human_review":
            node["config"] = {"review_form": form} if form is not None else {}
    response = client.post("/workflows", json=wf)
    assert response.status_code == 201, response.text
    return wf["id"]


def _parked(client: TestClient, workflow_id: str) -> dict:
    run = client.post("/runs", json={"workflowId": workflow_id, "inputs": {}, "initiator": "maker"})
    assert run.status_code == 201, run.text
    body = run.json()
    assert body["status"] == "awaiting_review"
    return body


@pytest.fixture
def gated(client: TestClient, mrel_workflow_id: str) -> str:
    return _workflow_with_form(client, mrel_workflow_id, FORM)


def _all_clauses(ctx: dict) -> list[dict]:
    return [{"index": c["index"], "verdict": "correct"} for c in ctx["clauses"] if c["highlighted"]]


def test_context_shows_the_frozen_form_and_only_chosen_labels(client: TestClient, gated: str) -> None:
    run = _parked(client, gated)
    ctx = client.get(f"/runs/{run['id']}/review-context").json()
    assert ctx["form"]["id"] == "gate_mrel"
    assert ctx["formHash"] == review_form.form_hash(FORM)
    assert ctx["formProblems"] == []
    assert ctx["clauses"], "the sample prospectuses have status clauses"
    assert {c["type"] for c in ctx["clauses"] if c["highlighted"]} == {"status", "ranking"}
    assert any(not c["highlighted"] for c in ctx["clauses"])
    assert all(d["verified"] for d in ctx["documents"])
    assert "text" not in ctx["documents"][0]

    # Editing the workflow after the run started does not change its form.
    wf = client.get(f"/workflows/{gated}").json()
    for node in wf["nodes"]:
        if node["type"] == "human_review":
            node["config"] = {}
    client.put(f"/workflows/{gated}", json=wf)
    again = client.get(f"/runs/{run['id']}/review-context").json()
    assert again["formHash"] == ctx["formHash"]


def test_clause_offsets_point_at_the_clause_in_the_document(client: TestClient, gated: str) -> None:
    run = _parked(client, gated)
    ctx = client.get(f"/runs/{run['id']}/review-context").json()
    for clause in ctx["clauses"]:
        window = client.get(
            f"/runs/{run['id']}/documents/{clause['documentIndex']}/text",
            params={"start": clause["start"], "end": clause["end"]},
        )
        assert window.status_code == 200, window.text
        assert clause["text"][:40] in window.json()["text"]


def test_approve_is_refused_until_everything_required_is_there(client: TestClient, gated: str) -> None:
    run = _parked(client, gated)
    refused = client.post(
        f"/runs/{run['id']}/review",
        json={"decision": "approved", "reviewer": "checker", "responses": {"agree": {"answer": "yes"}}},
    )
    assert refused.status_code == 422
    missing = refused.json()["detail"]["missing"]
    assert any("Before you decide" in m for m in missing)
    assert any("highlighted clause" in m for m in missing)
    # Still parked: a refused approval changes nothing.
    assert client.get(f"/runs/{run['id']}").json()["status"] == "awaiting_review"


def test_answers_that_do_not_fit_are_refused(client: TestClient, gated: str) -> None:
    run = _parked(client, gated)
    for responses in (
        {"agree": {"answer": "maybe"}},
        {"checks": {"answer": [7]}},
        {"nope": {"answer": "yes"}},
    ):
        r = client.post(
            f"/runs/{run['id']}/review",
            json={"decision": "rejected", "reviewer": "checker", "responses": responses},
        )
        assert r.status_code == 422, responses


def test_a_no_needs_a_reason_and_a_changed_decision_needs_a_justification(
    client: TestClient, gated: str
) -> None:
    run = _parked(client, gated)
    ctx = client.get(f"/runs/{run['id']}/review-context").json()
    base = {
        "decision": "approved",
        "reviewer": "checker",
        "clauseJudgements": _all_clauses(ctx),
    }
    r = client.post(
        f"/runs/{run['id']}/review",
        json={
            **base,
            "responses": {
                "checks": {"answer": [0, 1]},
                "agree": {"answer": "no"},
                "final": {"answer": "Not eligible"},
            },
        },
    )
    assert r.status_code == 422
    missing = r.json()["detail"]["missing"]
    assert any("reason" in m for m in missing)
    assert any("Justify" in m for m in missing)


def test_an_approved_override_replaces_the_ai_decision_and_is_on_record(
    client: TestClient, gated: str
) -> None:
    run = _parked(client, gated)
    ctx = client.get(f"/runs/{run['id']}/review-context").json()
    first = next(c for c in ctx["clauses"] if c["highlighted"])
    judgements = _all_clauses(ctx)
    judgements[0] = {"index": first["index"], "verdict": "relabel", "newLabel": "ranking", "note": "reads as ranking"}
    r = client.post(
        f"/runs/{run['id']}/review",
        json={
            "decision": "approved",
            "reviewer": "checker",
            "responses": {
                "checks": {"answer": [0, 1]},
                "agree": {"answer": "no", "reason": "Covered bond, not MREL."},
                "final": {"answer": "Not eligible", "justification": "Rule 3 failed and the notes are covered."},
            },
            "clauseJudgements": judgements,
            "addedClauses": [
                {"filename": first["sourceFile"], "start": first["start"], "end": first["end"], "label": "status"}
            ],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed"
    assert body["output"]["decision"] == "Not eligible"
    assert body["output"]["confidence"] is None
    assert "Decision changed at human review by checker" in body["output"]["explanation"]

    review = body["review"]
    assert review["form"] == {"id": "gate_mrel", "version": 3, "sha256": review_form.form_hash(FORM)}
    answers = {a["componentId"]: a for a in review["responses"]}
    assert answers["checks"]["answerText"] == ["I read the status clause", "I checked the ranking"]
    assert answers["agree"]["reason"] == "Covered bond, not MREL."
    assert {s["componentId"] for s in review["shownBecause"]} >= {"final", "low"}
    assert review["override"]["finalDecision"] == "Not eligible"
    assert review["override"]["justification"].startswith("Rule 3")
    relabelled = review["clauseJudgements"][0]
    assert relabelled["verdict"] == "relabel" and relabelled["newLabel"] == "ranking"
    assert len(relabelled["clauseTextSha256"]) == 64
    added = review["addedClauses"][0]
    assert added["text"].strip() and len(added["textSha256"]) == 64

    decision_step = next(e for e in body["trace"] if e["nodeType"] == "decision_output")
    assert decision_step["evidence"]["keptOverride"] is True

    audit = client.get(f"/runs/{run['id']}/audit").json()
    assert audit["integrity"]["verified"] is True
    md = client.get(f"/runs/{run['id']}/audit", params={"format": "md"})
    assert md.status_code == 200
    assert "Decision changed by the reviewer" in md.text
    assert "Clauses the reviewer added" in md.text


def test_added_clauses_cannot_point_outside_the_document(client: TestClient, gated: str) -> None:
    run = _parked(client, gated)
    ctx = client.get(f"/runs/{run['id']}/review-context").json()
    doc = ctx["documents"][0]
    r = client.post(
        f"/runs/{run['id']}/review",
        json={
            "decision": "rejected",
            "reviewer": "checker",
            "addedClauses": [{"filename": doc["filename"], "start": 0, "end": doc["textChars"] + 10, "label": "status"}],
        },
    )
    assert r.status_code == 422


def test_reject_does_not_need_the_approval_answers(client: TestClient, gated: str) -> None:
    run = _parked(client, gated)
    r = client.post(f"/runs/{run['id']}/review", json={"decision": "rejected", "reviewer": "checker"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rejected"
    assert r.json()["review"]["form"]["id"] == "gate_mrel"


def test_a_node_without_a_form_reviews_as_before(client: TestClient, mrel_workflow_id: str) -> None:
    wf = _workflow_with_form(client, mrel_workflow_id, None)
    run = _parked(client, wf)
    r = client.post(f"/runs/{run['id']}/review", json={"decision": "approved", "reviewer": "checker"})
    assert r.status_code == 200, r.text
    review = r.json()["review"]
    for key in ("form", "responses", "shownBecause", "clauseJudgements", "addedClauses", "override"):
        assert key not in review


def test_records_without_a_form_hash_as_before() -> None:
    from datetime import datetime, timezone

    record = ReviewRecord(
        nodeId="n7",
        nodeLabel="Human Review",
        decision="approved",
        reviewer="checker",
        note="",
        reviewedAt=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    dumped = record.model_dump(by_alias=True, mode="json")
    assert set(dumped) == {"nodeId", "nodeLabel", "decision", "reviewer", "note", "reviewedAt"}


def test_a_broken_form_is_reported_not_guessed() -> None:
    broken = {
        "id": "x",
        "sections": [
            {
                "id": "s",
                "components": [
                    {"id": "a", "type": "slider"},
                    {"id": "b", "type": "yesno", "showIf": {"source": "answer:c", "op": "equals", "value": "yes"}},
                    {"id": "c", "type": "yesno"},
                ],
            }
        ],
    }
    problems = review_form.validate_form(broken)
    assert any("slider" in p for p in problems)
    assert any("c" in p for p in problems)
