"""What the audit record must guarantee.

These tests are the specification for LoRA Forge's central claim: that a
run's record says truthfully what happened, and can be shown to be
unaltered. Each one pins down a property that was violated at some point
in development, which is the only reason to believe it can be violated
again.
"""
from __future__ import annotations

import copy
import json

from fastapi.testclient import TestClient


def _start_run(client: TestClient, workflow_id: str, **inputs) -> dict:
    response = client.post(
        "/runs", json={"workflowId": workflow_id, "inputs": inputs, "initiator": "maker"}
    )
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------
# Self-containment: the record must describe the graph that ran
# --------------------------------------------------------------------


def test_run_freezes_the_workflow_that_executed(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    snapshot = run["workflowSnapshot"]
    assert snapshot is not None
    live = client.get(f"/workflows/{mrel_workflow_id}").json()
    assert [n["id"] for n in snapshot["nodes"]] == [n["id"] for n in live["nodes"]]
    assert snapshot["version"] == live["version"]
    assert len(snapshot["graphHash"]) == 64


def test_editing_the_workflow_does_not_rewrite_past_runs(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """The reason snapshots exist: workflow rows are mutable.

    A run's decision was produced by a particular graph. If editing the
    workflow silently changed what past runs appear to have executed, the
    trail would describe the present rather than the past.
    """
    run = _start_run(client, mrel_workflow_id)
    original_nodes = [n["id"] for n in run["workflowSnapshot"]["nodes"]]
    original_hash = run["workflowSnapshot"]["graphHash"]

    live = client.get(f"/workflows/{mrel_workflow_id}").json()
    edited = copy.deepcopy(live)
    edited["nodes"].append(
        {
            "id": "n_added_after_the_run",
            "type": "validator",
            "group": "rules",
            "label": "Added later",
            "config": {},
            "position": {"x": 0, "y": 400},
        }
    )
    put = client.put(f"/workflows/{mrel_workflow_id}", json=edited)
    assert put.status_code == 200, put.text

    after = client.get(f"/runs/{run['id']}").json()
    assert [n["id"] for n in after["workflowSnapshot"]["nodes"]] == original_nodes
    assert after["workflowSnapshot"]["graphHash"] == original_hash

    # And the audit export must say so in as many words.
    package = client.get(f"/runs/{run['id']}/audit").json()
    drift = package["workflow"]["drift"]
    assert drift["comparable"] is True
    assert drift["unchanged"] is False
    assert "edited" in drift["note"]

    # Restore so later tests see the seeded graph.
    client.put(f"/workflows/{mrel_workflow_id}", json=live)


def test_moving_a_node_is_not_a_change_to_what_the_workflow_does(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """Dragging a node across the canvas must not read as drift."""
    run = _start_run(client, mrel_workflow_id)
    live = client.get(f"/workflows/{mrel_workflow_id}").json()
    moved = copy.deepcopy(live)
    for node in moved["nodes"]:
        node["position"] = {"x": node["position"]["x"] + 37, "y": 500}
    assert client.put(f"/workflows/{mrel_workflow_id}", json=moved).status_code == 200

    package = client.get(f"/runs/{run['id']}/audit").json()
    assert package["workflow"]["drift"]["unchanged"] is True

    client.put(f"/workflows/{mrel_workflow_id}", json=live)


# --------------------------------------------------------------------
# Integrity: the record must be able to show it was not altered
# --------------------------------------------------------------------


def test_fresh_run_verifies_against_its_own_hash(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    assert run["recordHash"] and len(run["recordHash"]) == 64
    integrity = client.get(f"/runs/{run['id']}/audit").json()["integrity"]
    assert integrity["verified"] is True
    assert integrity["storedHash"] == integrity["computedHash"]


def test_altering_a_stored_trace_is_detected(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """Tamper-evidence, not tamper-proofing.

    Anyone with the SQLite file can rewrite a summary. What the record
    must not do is let the rewrite pass unnoticed.
    """
    from sqlmodel import Session

    from app.db import engine
    from app.models.run import RunTable

    run = _start_run(client, mrel_workflow_id)

    with Session(engine) as session:
        row = session.get(RunTable, run["id"])
        trace = copy.deepcopy(row.trace)
        trace[0]["summary"] = "Loaded the document and found everything in order."
        row.trace = trace
        session.add(row)
        session.commit()

    integrity = client.get(f"/runs/{run['id']}/audit").json()["integrity"]
    assert integrity["verified"] is False
    assert "MISMATCH" in integrity["note"]


def test_review_rewrites_the_record_and_re_establishes_integrity(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """Approving a parked run legitimately changes the record.

    The new contents must be re-hashed, or a lawful review would look
    exactly like a tamper.
    """
    run = _start_run(client, mrel_workflow_id)
    assert run["status"] == "awaiting_review"

    reviewed = client.post(
        f"/runs/{run['id']}/review",
        json={
            "decision": "approved",
            "reviewer": "r.geurts",
            "note": "Subordination clause checked against the prospectus.",
        },
    )
    assert reviewed.status_code == 200, reviewed.text
    body = reviewed.json()
    assert body["recordHash"] != run["recordHash"]

    package = client.get(f"/runs/{run['id']}/audit").json()
    assert package["integrity"]["verified"] is True
    assert package["review"]["reviewer"] == "r.geurts"
    assert package["review"]["decision"] == "approved"


# --------------------------------------------------------------------
# Truthfulness: nothing in the record may be invented
# --------------------------------------------------------------------


def test_sources_are_never_fabricated(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """No citation without a step that produced it.

    `_build_output` used to fall back to `["page 12 §4.2", "page 18 §6.1"]`
    whenever a document node had run — plausible-looking references to
    pages nobody read.
    """
    run = _start_run(client, mrel_workflow_id)
    package = client.get(f"/runs/{run['id']}/audit").json()
    anchors = [
        c["anchor"]
        for step in package["trace"]
        for c in ((step.get("evidence") or {}).get("clauses") or [])
    ]
    decision = package["decision"]
    if decision is not None:
        for source in decision["sources"]:
            assert source in anchors, f"{source!r} was cited but never extracted"


def test_placeholder_steps_are_marked_and_kept_out_of_the_explanation(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """With no model runtime, AI steps produce placeholders — labelled ones.

    The old behaviour wrote "Found 3 clauses: subordination (§4.2)…" into
    the trail with status `ok` and no marker when Ollama was down.
    """
    run = _start_run(client, mrel_workflow_id)
    client.post(
        f"/runs/{run['id']}/review",
        json={"decision": "approved", "reviewer": "tester"},
    )
    package = client.get(f"/runs/{run['id']}/audit").json()

    ai_steps = [s for s in package["trace"] if s["group"] == "ai"]
    assert ai_steps, "the MREL template has AI nodes"
    for step in ai_steps:
        # No Ollama in the test environment, so every AI step is a placeholder.
        assert step["synthetic"] is True
        assert "PLACEHOLDER" in step["summary"]
        assert step["status"] == "warn"

    reliability = package["reliability"]
    assert reliability["assessmentGrade"] is False
    assert reliability["caveats"]

    explanation = package["decision"]["explanation"]
    assert "not a completed assessment" in explanation
    for step in ai_steps:
        assert step["summary"] not in explanation


def test_confidence_is_absent_rather_than_invented(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """A confidence has to come from somewhere.

    Where nothing measured one, the field is null. It previously fell back
    to 0.91 / 0.85 / 0.80 — numbers that read as measurements.
    """
    run = _start_run(client, mrel_workflow_id)
    decision = run["output"]
    if decision is not None and decision["confidence"] is not None:
        package = client.get(f"/runs/{run['id']}/audit").json()
        measured = any(
            (s.get("evidence") or {}).get("confidence") is not None
            or (s.get("evidence") or {}).get("score") is not None
            for s in package["trace"]
        )
        assert measured, "a confidence was reported with nothing behind it"


def test_rejection_does_not_claim_zero_confidence(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    rejected = client.post(
        f"/runs/{run['id']}/review",
        json={"decision": "rejected", "reviewer": "tester", "note": "Wrong document."},
    ).json()
    assert rejected["status"] == "rejected"
    assert rejected["output"]["decision"] == "rejected"
    assert rejected["output"]["confidence"] is None


# --------------------------------------------------------------------
# Export: the record must stand on its own
# --------------------------------------------------------------------


def test_audit_export_is_self_contained(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    package = client.get(f"/runs/{run['id']}/audit").json()

    for key in (
        "auditSchemaVersion",
        "run",
        "integrity",
        "reliability",
        "workflow",
        "adapters",
        "decision",
        "trace",
    ):
        assert key in package, f"audit package is missing {key!r}"

    assert package["workflow"]["snapshot"]["nodes"]
    assert len(package["trace"]) == len(run["trace"])
    # Round-trips as JSON without a custom encoder — an export an auditor
    # cannot open is not an export.
    json.loads(json.dumps(package))


def test_audit_export_renders_as_a_case_file_note(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    response = client.get(f"/runs/{run['id']}/audit", params={"format": "md"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    body = response.text
    assert f"# Audit record — run `{run['id']}`" in body
    assert "## Record integrity" in body
    assert "## Execution trail" in body
    assert "## Workflow as executed" in body


def test_audit_export_rejects_an_unknown_format(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    response = client.get(f"/runs/{run['id']}/audit", params={"format": "pdf"})
    assert response.status_code == 400


def test_audit_export_404s_for_an_unknown_run(client: TestClient) -> None:
    assert client.get("/runs/run_does_not_exist/audit").status_code == 404


def test_legacy_run_without_a_hash_reports_unknown_not_verified(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """A record written before hashing can't be verified — or condemned."""
    from sqlmodel import Session

    from app.db import engine
    from app.models.run import RunTable

    run = _start_run(client, mrel_workflow_id)
    with Session(engine) as session:
        row = session.get(RunTable, run["id"])
        row.record_hash = None
        row.workflow_snapshot = None
        session.add(row)
        session.commit()

    package = client.get(f"/runs/{run['id']}/audit").json()
    assert package["integrity"]["verified"] is None
    assert package["workflow"]["drift"]["comparable"] is False


# --------------------------------------------------------------------
# Retention: records are never removed, and history can't be rewritten
# --------------------------------------------------------------------


def test_runs_cannot_be_deleted(client: TestClient, mrel_workflow_id: str) -> None:
    """An audit trail that can lose records is not a trail."""
    run = _start_run(client, mrel_workflow_id)
    assert client.delete(f"/runs/{run['id']}").status_code == 405
    assert client.get(f"/runs/{run['id']}").status_code == 200


def test_a_voided_run_stays_stored_chained_and_exportable(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    assert client.post(
        f"/runs/{run['id']}/void", json={"actor": "maker", "reason": ""}
    ).status_code == 422

    voided = client.post(
        f"/runs/{run['id']}/void",
        json={"actor": "maker", "reason": "Started on the wrong prospectus."},
    )
    assert voided.status_code == 200, voided.text
    body = voided.json()
    assert body["voidedBy"] == "maker"
    # Voiding doesn't change what the record says.
    assert body["recordHash"] == run["recordHash"]

    listed = {r["id"] for r in client.get("/runs").json()}
    assert run["id"] not in listed
    with_voided = {r["id"] for r in client.get("/runs?include_voided=true").json()}
    assert run["id"] in with_voided

    package = client.get(f"/runs/{run['id']}/audit").json()
    assert package["run"]["voided"]["reason"] == "Started on the wrong prospectus."
    assert any("voided" in c for c in package["reliability"]["caveats"])
    events = [e["event"] for e in package["integrity"]["ledger"]["entries"]]
    assert events == ["run.recorded", "run.voided"]

    # A voided run can't be reviewed back into play.
    review = client.post(
        f"/runs/{run['id']}/review",
        json={"decision": "approved", "reviewer": "checker"},
    )
    assert review.status_code == 409


def test_every_record_change_is_chained_in_the_ledger(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    reviewed = client.post(
        f"/runs/{run['id']}/review",
        json={"decision": "approved", "reviewer": "checker"},
    ).json()
    entries = client.get("/ledger", params={"subject": run["id"]}).json()
    assert [e["event"] for e in entries] == ["run.recorded", "run.reviewed"]
    assert entries[0]["subjectHash"] == run["recordHash"]
    assert entries[1]["subjectHash"] == reviewed["recordHash"]
    assert entries[0]["actor"] == "maker"
    assert entries[1]["actor"] == "checker"
    assert entries[1]["prevHash"] != entries[0]["prevHash"]

    head = client.get("/ledger/head").json()
    assert head["chain"]["verified"] is True
    package = client.get(f"/runs/{run['id']}/audit").json()
    ledger_view = package["integrity"]["ledger"]
    assert ledger_view["matchesLedger"] is True
    assert ledger_view["head"]["seq"] >= entries[1]["seq"]


def test_a_rehashed_edit_still_shows_against_the_ledger(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """The case the record hash alone can't catch.

    Whoever can write the row can also recompute its hash. The ledger
    entry was chained when the run was recorded, so it still disagrees.
    """
    from sqlmodel import Session

    from app.db import engine
    from app.models.run import RunTable
    from app.services import audit

    run = _start_run(client, mrel_workflow_id)
    with Session(engine) as session:
        row = session.get(RunTable, run["id"])
        trace = copy.deepcopy(row.trace)
        trace[0]["summary"] = "Everything in order."
        row.trace = trace
        row.record_hash = audit.record_hash(row.to_api())
        session.add(row)
        session.commit()

    integrity = client.get(f"/runs/{run['id']}/audit").json()["integrity"]
    assert integrity["verified"] is True  # the row agrees with itself...
    assert integrity["ledger"]["matchesLedger"] is False  # ...not with history
    assert "MISMATCH" in integrity["ledger"]["note"]


def test_the_database_refuses_to_change_or_remove_ledger_entries(
    client: TestClient, mrel_workflow_id: str
) -> None:
    import pytest
    from sqlalchemy import text
    from sqlalchemy.exc import DatabaseError

    from app.db import engine

    _start_run(client, mrel_workflow_id)
    for sql in (
        "UPDATE ledger_entry SET actor = 'someone else'",
        "DELETE FROM ledger_entry",
    ):
        with pytest.raises(DatabaseError, match="append-only"):
            with engine.begin() as conn:
                conn.execute(text(sql))


def test_a_rewritten_ledger_entry_breaks_the_chain(
    client: TestClient, mrel_workflow_id: str
) -> None:
    """With the guard rail removed, the chain still shows the edit."""
    from sqlalchemy import text

    from app.db import _protect_ledger, engine

    _start_run(client, mrel_workflow_id)
    assert client.get("/ledger/verify").json()["verified"] is True
    with engine.begin() as conn:
        original = conn.execute(
            text("SELECT actor FROM ledger_entry WHERE seq = 1")
        ).scalar()
        conn.execute(text("DROP TRIGGER ledger_entry_no_update"))
        conn.execute(text("UPDATE ledger_entry SET actor = 'mallory' WHERE seq = 1"))
    try:
        verdict = client.get("/ledger/verify").json()
        assert verdict["verified"] is False
        assert verdict["firstBrokenSeq"] == 1
    finally:
        # Restore, so the shared test database has a clean chain again.
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE ledger_entry SET actor = :a WHERE seq = 1"),
                {"a": original},
            )
        _protect_ledger()
    assert client.get("/ledger/verify").json()["verified"] is True


# --------------------------------------------------------------------
# Four eyes: the person who started a run cannot sign it off
# --------------------------------------------------------------------


def test_a_run_needs_an_initiator(client: TestClient, mrel_workflow_id: str) -> None:
    for body in (
        {"workflowId": mrel_workflow_id, "inputs": {}},
        {"workflowId": mrel_workflow_id, "inputs": {}, "initiator": "  "},
    ):
        assert client.post("/runs", json=body).status_code == 422


def test_the_initiator_cannot_review_their_own_run(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = _start_run(client, mrel_workflow_id)
    assert run["initiator"] == "maker"
    for reviewer in ("maker", " Maker ", ""):
        response = client.post(
            f"/runs/{run['id']}/review",
            json={"decision": "approved", "reviewer": reviewer},
        )
        assert response.status_code in (409, 422), reviewer
    assert client.get(f"/runs/{run['id']}").json()["status"] == "awaiting_review"

    ok = client.post(
        f"/runs/{run['id']}/review",
        json={"decision": "approved", "reviewer": "checker"},
    )
    assert ok.status_code == 200
    four_eyes = client.get(f"/runs/{run['id']}/audit").json()["reliability"]["fourEyes"]
    assert four_eyes == {
        "initiator": "maker",
        "reviewer": "checker",
        "shown": True,
        "note": "Started and signed off by different people.",
    }


def test_a_test_run_says_it_is_not_a_decision(
    client: TestClient, mrel_workflow_id: str
) -> None:
    run = client.post(
        "/runs",
        json={
            "workflowId": mrel_workflow_id,
            "inputs": {},
            "initiator": "maker",
            "purpose": "test",
        },
    ).json()
    package = client.get(f"/runs/{run['id']}/audit").json()
    assert package["run"]["purpose"] == "test"
    assert package["reliability"]["assessmentGrade"] is False
    assert any("test run" in c for c in package["reliability"]["caveats"])
