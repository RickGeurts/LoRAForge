"""Dataset versions: recipes, freezing, lineage.

A frozen version is what an adapter can say it learned from. These tests
pin down that the recipe is deterministic, that freezing stores and
hashes exactly what the preview showed, that a frozen version can't move,
and that fine-tuning and adapter governance respect the difference
between a draft and a frozen version.
"""
from __future__ import annotations

import io
import json
import time

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models.task import Task
from app.services.dataset_recipe import Recipe, apply_recipe

NOW = "2026-01-01T00:00:00Z"


def _task(**extra) -> Task:
    body = {
        "id": "t_cls",
        "name": "cls",
        "description": "",
        "promptTemplate": "Classify: {excerpt}",
        "nodeGroup": "ai",
        "kind": "classifier",
        "labels": ["eligible", "not_eligible"],
        "createdAt": NOW,
        "updatedAt": NOW,
        **extra,
    }
    return Task.model_validate(body)


def _rows(n: int = 40) -> list[dict]:
    out = []
    for i in range(n):
        out.append(
            {
                "ISIN": f"XS{i:04d}",
                "Issuer": f"Bank {i % 8}",
                "Law": "Dutch" if i % 5 else "Luxembourg",
                "Analyst label": ["Eligible", "NE", "eligible ", "Not eligible"][i % 4],
                "Clause text": f"Clause number {i} about subordination ranking and maturity terms for issue {i}.",
                "Note": "meets 72b" if i % 3 else None,
            }
        )
    return out


def _recipe(**extra) -> Recipe:
    body = {
        "roles": {"text": "Clause text", "label": "Analyst label", "rationale": "Note", "rowId": "ISIN"},
        "transforms": [
            {"column": "Analyst label", "op": "trim"},
            {
                "column": "Analyst label",
                "op": "map",
                "mapping": {"Eligible": "eligible", "eligible": "eligible", "NE": "not_eligible", "Not eligible": "not_eligible"},
                "unmapped": "drop",
            },
        ],
        "computed": [{"name": "excerpt", "template": "{Clause text}"}],
        **extra,
    }
    return Recipe.model_validate(body)


# ── Recipe ───────────────────────────────────────────────────────────────


def test_value_map_normalises_labels_and_drops_the_unmapped() -> None:
    rows = _rows(8) + [{"ISIN": "XS9999", "Analyst label": "tbc", "Clause text": "x"}]
    result = apply_recipe(rows, _recipe(), _task())
    assert {r["Analyst label"] for r in result.rows} == {"eligible", "not_eligible"}
    dropped = [e for e in result.excluded if e["rowId"] == "XS9999"]
    assert dropped and dropped[0]["stage"] == "mapping"
    assert result.rows[0]["rowId"] == "XS0000"
    assert result.rows[0]["excerpt"] == result.rows[0]["Clause text"]


def test_labels_outside_the_task_set_are_excluded_with_a_reason() -> None:
    recipe = _recipe(transforms=[])
    result = apply_recipe(_rows(4), recipe, _task())
    # "Eligible", "NE", "eligible " (stripped -> eligible), "Not eligible"
    assert [r["rowId"] for r in result.rows] == ["XS0002"]
    reasons = {e["rowId"]: e["reason"] for e in result.excluded}
    assert "not one of the task's labels" in reasons["XS0001"]


def test_filters_and_funnel() -> None:
    recipe = _recipe(filters=[{"column": "Law", "op": "in", "value": ["Dutch"]}])
    result = apply_recipe(_rows(40), recipe, _task())
    assert all(r["Law"] == "Dutch" for r in result.rows)
    stages = {f["stage"]: f["rows"] for f in result.funnel}
    assert stages["source"] == 40 and stages["filter"] == 32
    assert any(e["reason"] == "Law is not one of Dutch" for e in result.excluded)


def test_exact_dedup_keeps_the_row_with_a_rationale() -> None:
    rows = [
        {"ISIN": "A", "Analyst label": "eligible", "Clause text": "Same  text", "Note": None},
        {"ISIN": "B", "Analyst label": "eligible", "Clause text": "same text", "Note": "why"},
    ]
    recipe = _recipe(transforms=[], computed=[], dedup={"mode": "exact", "keep": "with_rationale"}, split=None)
    result = apply_recipe(rows, recipe, _task())
    assert [r["rowId"] for r in result.rows] == ["B"]
    assert result.excluded[0]["rowId"] == "A"


def test_near_dedup_catches_small_edits_only() -> None:
    base = " ".join(f"word{i}" for i in range(60))
    rows = [
        {"ISIN": "A", "Analyst label": "eligible", "Clause text": base},
        {"ISIN": "B", "Analyst label": "eligible", "Clause text": base + " extra"},
        {"ISIN": "C", "Analyst label": "eligible", "Clause text": " ".join(f"other{i}" for i in range(60))},
    ]
    recipe = _recipe(transforms=[], computed=[], dedup={"mode": "near", "threshold": 0.9}, split=None)
    result = apply_recipe(rows, recipe, _task())
    assert [r["rowId"] for r in result.rows] == ["A", "C"]
    assert "near-identical" in result.excluded[0]["reason"]


def test_sampling_and_split_are_deterministic() -> None:
    recipe = _recipe(
        sample={"mode": "per_label", "n": 10, "seed": 7},
        split={"strategy": "random", "train": 0.7, "validation": 0.15, "test": 0.15, "seed": 3},
    )
    a = apply_recipe(_rows(40), recipe, _task())
    b = apply_recipe(list(reversed(_rows(40)))[::-1], recipe, _task())
    assert [r["rowId"] for r in a.rows] == [r["rowId"] for r in b.rows]
    assert a.splits == b.splits
    assert a.split_counts() == {"train": 14, "validation": 3, "test": 3}
    mix = Recipe.model_validate(recipe.dump())
    assert apply_recipe(_rows(40), mix, _task()).splits == a.splits


def test_stratified_split_keeps_label_proportions() -> None:
    recipe = _recipe(split={"strategy": "stratified", "train": 0.5, "validation": 0.5, "test": 0.0})
    result = apply_recipe(_rows(40), recipe, _task())
    mix = result.label_mix("Analyst label")
    assert mix["validation"] == {"eligible": 10, "not_eligible": 10}


def test_group_split_never_puts_one_issuer_in_two_parts() -> None:
    recipe = _recipe(split={"strategy": "group", "groupColumn": "Issuer", "train": 0.6, "validation": 0.2, "test": 0.2})
    result = apply_recipe(_rows(40), recipe, _task())
    side: dict[str, str] = {}
    for r in result.rows:
        assert side.setdefault(r["Issuer"], result.splits[r["rowId"]]) == result.splits[r["rowId"]]
    assert any(c.level == "pass" and "Issuer" in c.message for c in result.checks)


def test_split_from_a_column_and_bad_values_fail() -> None:
    rows = _rows(6)
    for i, r in enumerate(rows):
        r["part"] = ["train", "dev", "test"][i % 3]
    rows[5]["part"] = "???"
    recipe = _recipe(split={"strategy": "column", "splitColumn": "part"})
    result = apply_recipe(rows, recipe, _task())
    assert result.splits["XS0001"] == "validation"
    assert result.failed


def test_reviewed_rows_always_train_and_kept_test_rows_stay_test() -> None:
    rows = _rows(20)
    rows[0]["origin"] = "reviewed_run"
    recipe = _recipe(split={"strategy": "random", "train": 0.0, "validation": 0.5, "test": 0.5})
    result = apply_recipe(rows, recipe, _task(), keep_test={"XS0004"})
    assert result.splits["XS0000"] == "train"
    assert result.splits["XS0004"] == "test"


def test_prompt_variables_not_in_rows_come_from_the_text_column() -> None:
    from app.models.dataset import Dataset
    from app.services.finetune_executor import materialise

    task = _task(promptTemplate="Clauses:\n{clauses}\nVerdict:")
    ds = Dataset.model_validate(
        {
            "id": "d", "name": "d", "taskType": "t_cls", "sourceType": "mock", "summary": "",
            "rowCount": 1, "createdAt": NOW,
            "rows": [{"rowId": "r1", "excerpt": "The Notes are subordinated.", "label": "eligible"}],
        }
    )
    pair = materialise(ds, task).pairs[0]
    assert "The Notes are subordinated." in pair.prompt


# ── API ──────────────────────────────────────────────────────────────────


def _csv(rows: list[dict]) -> bytes:
    cols = list(rows[0].keys())
    buf = io.StringIO()
    buf.write(";".join(cols) + "\n")
    for r in rows:
        buf.write(";".join("" if r.get(c) is None else str(r[c]) for c in cols) + "\n")
    return buf.getvalue().encode("utf-8")


def _new_dataset(client: TestClient, name: str = "Versioned") -> str:
    res = client.post(
        "/datasets",
        json={"name": name, "taskType": "mrel_classifier", "sourceType": "file", "summary": "s", "rowCount": 0},
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _upload(client: TestClient, ds: str, rows: list[dict] | None = None, name: str = "f.csv", data: bytes | None = None) -> dict:
    res = client.post(
        f"/datasets/{ds}/versions/upload",
        files={"file": (name, data if data is not None else _csv(rows or _rows(40)), "application/octet-stream")},
        data={"actor": "Ann"},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _api_recipe(**split) -> dict:
    body = _recipe().dump()
    body["split"] = {"strategy": "stratified", "train": 0.7, "validation": 0.15, "test": 0.15, "seed": 1, **split}
    return body


def _freeze(client: TestClient, ds: str, vid: str) -> dict:
    res = client.post(f"/datasets/{ds}/versions/{vid}/freeze", json={"actor": "Ann"})
    assert res.status_code == 200, res.text
    return res.json()


def test_upload_preview_freeze_and_ledger(client: TestClient) -> None:
    ds = _new_dataset(client)
    draft = _upload(client, ds)
    assert draft["status"] == "draft" and draft["version"] == 1
    assert draft["source"]["rowsRead"] == 40 and len(draft["source"]["fingerprint"]) == 64
    assert "Analyst label" in draft["columns"]

    preview = client.put(f"/datasets/{ds}/versions/{draft['id']}/recipe", json=_api_recipe()).json()
    assert preview["canFreeze"] is True
    assert preview["splitCounts"]["test"] > 0

    frozen = _freeze(client, ds, draft["id"])
    assert frozen["status"] == "frozen" and len(frozen["contentHash"]) == 64
    assert frozen["rowCount"] == preview["rowCount"]
    assert frozen["splitCounts"] == preview["splitCounts"]

    detail = client.get(f"/datasets/{ds}/versions/{draft['id']}").json()
    assert detail["verified"] is True

    history = client.get(f"/datasets/{ds}/versions/{draft['id']}/history").json()
    assert history[0]["event"] == "dataset.frozen"
    assert history[0]["subjectHash"] == frozen["contentHash"]
    assert client.get("/ledger/verify").json()["verified"] is True

    mirrored = client.get(f"/datasets/{ds}").json()
    assert mirrored["rowCount"] == frozen["rowCount"]
    assert mirrored["labelColumn"] == "Analyst label"
    assert mirrored["versions"][0]["contentHash"] == frozen["contentHash"]


def test_a_frozen_version_does_not_move(client: TestClient) -> None:
    ds = _new_dataset(client)
    vid = _upload(client, ds)["id"]
    client.put(f"/datasets/{ds}/versions/{vid}/recipe", json=_api_recipe())
    _freeze(client, ds, vid)
    assert client.put(f"/datasets/{ds}/versions/{vid}/recipe", json=_api_recipe()).status_code == 409
    assert client.post(f"/datasets/{ds}/versions/{vid}/freeze", json={"actor": "Ann"}).status_code == 409
    assert client.delete(f"/datasets/{ds}/versions/{vid}").status_code == 409


def test_hash_covers_the_split(client: TestClient) -> None:
    ds = _new_dataset(client)
    hashes = []
    for seed in (1, 1, 2):
        vid = _upload(client, ds)["id"]
        client.put(f"/datasets/{ds}/versions/{vid}/recipe", json=_api_recipe(seed=seed))
        hashes.append(_freeze(client, ds, vid)["contentHash"])
    assert hashes[0] == hashes[1]
    assert hashes[0] != hashes[2]


def test_freeze_refuses_a_failing_check(client: TestClient) -> None:
    ds = _new_dataset(client)
    vid = _upload(client, ds)["id"]
    body = _api_recipe()
    body["roles"]["text"] = "No such column"
    client.put(f"/datasets/{ds}/versions/{vid}/recipe", json=body)
    res = client.post(f"/datasets/{ds}/versions/{vid}/freeze", json={"actor": "Ann"})
    assert res.status_code == 409 and "No such column" in res.json()["detail"]


def test_derive_keeps_test_rows_and_diff(client: TestClient) -> None:
    ds = _new_dataset(client)
    v1 = _upload(client, ds)["id"]
    client.put(f"/datasets/{ds}/versions/{v1}/recipe", json=_api_recipe())
    _freeze(client, ds, v1)
    v2 = client.post(f"/datasets/{ds}/versions/derive", json={"fromVersionId": v1, "actor": "Bob"}).json()
    assert v2["version"] == 2 and v2["recipe"]["split"]["keepTestFrom"] == v1
    frozen2 = _freeze(client, ds, v2["id"])
    assert frozen2["splitCounts"]["test"] >= 1
    diff = client.get(f"/datasets/{ds}/versions/{v1}/diff/{v2['id']}").json()
    assert diff["added"] == [] and diff["removed"] == [] and diff["testRowsChanged"] == 0


def test_jsonl_and_xlsx_uploads(client: TestClient) -> None:
    ds = _new_dataset(client)
    rows = _rows(5)
    jsonl = "\n".join(json.dumps(r) for r in rows).encode()
    assert _upload(client, ds, name="f.jsonl", data=jsonl)["source"]["format"] == "jsonl"

    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Instruments"
    ws.append(list(rows[0].keys()))
    for r in rows:
        ws.append(list(r.values()))
    buf = io.BytesIO()
    wb.save(buf)
    up = _upload(client, ds, name="f.xlsx", data=buf.getvalue())
    assert up["source"]["sheet"] == "Instruments" and up["source"]["rowsRead"] == 5


def test_bad_upload_is_refused_with_a_reason(client: TestClient) -> None:
    ds = _new_dataset(client)
    res = client.post(f"/datasets/{ds}/versions/upload", files={"file": ("f.exe", b"MZ", "application/octet-stream")})
    assert res.status_code == 422 and "Unsupported" in res.json()["detail"]


def _wait(client: TestClient, run_id: str) -> dict:
    for _ in range(200):
        run = client.get(f"/finetune/{run_id}").json()
        if run["status"] in {"completed", "failed"}:
            return run
        time.sleep(0.02)
    raise AssertionError("fine-tune did not finish")


def test_finetune_records_the_frozen_version_and_blocks_deletes(client: TestClient) -> None:
    ds = _new_dataset(client)
    vid = _upload(client, ds)["id"]
    client.put(f"/datasets/{ds}/versions/{vid}/recipe", json=_api_recipe())
    frozen = _freeze(client, ds, vid)
    res = client.post("/finetune", json={"datasetId": ds, "baseModel": "llama3.1:8b", "adapterName": "a"})
    assert res.status_code == 201, res.text
    assert res.json()["datasetVersionId"] == vid
    run = _wait(client, res.json()["id"])
    assert run["status"] == "completed", run.get("error")
    assert run["datasetHash"] == frozen["contentHash"]
    assert run["splitCounts"] == frozen["splitCounts"]

    lineage = client.get(f"/adapters/{run['producedAdapterId']}/lineage").json()
    assert lineage["known"] and lineage["datasetIntact"] and lineage["datasetFrozen"]
    used = client.get(f"/datasets/{ds}/versions/{vid}/used-by").json()
    assert used[0]["adapterId"] == run["producedAdapterId"]

    assert client.delete(f"/datasets/{ds}").status_code == 409
    assert client.delete(f"/finetune/{run['id']}").status_code == 409


def test_an_adapter_trained_on_a_draft_cannot_be_validated(client: TestClient) -> None:
    ds = _new_dataset(client)
    vid = _upload(client, ds)["id"]
    client.put(f"/datasets/{ds}/versions/{vid}/recipe", json=_api_recipe())
    res = client.post(
        "/finetune",
        json={"datasetId": ds, "datasetVersionId": vid, "baseModel": "llama3.1:8b", "adapterName": "draft"},
    )
    run = _wait(client, res.json()["id"])
    assert run["status"] == "completed" and run["datasetHash"] is None
    adapter_id = run["producedAdapterId"]
    res = client.post(f"/adapters/{adapter_id}/status", json={"status": "validated", "actor": "Cas", "note": "eval"})
    assert res.status_code == 409 and "draft dataset version" in res.json()["detail"]


def test_labellex_publishes_add_drafts_to_one_dataset(client: TestClient) -> None:
    def publish(n_docs: int) -> dict:
        docs = [
            {
                "id": i,
                "filename": f"p{i}.pdf",
                "documentText": "The Notes constitute subordinated obligations. " * 5,
                "annotations": [{"label": "Ranking", "text": "The Notes constitute subordinated obligations.", "startPage": 1, "endPage": 1}],
            }
            for i in range(n_docs)
        ]
        res = client.post(
            "/datasets/labellex-webhook",
            json={"project": {"id": 77, "name": "LL"}, "exportedAt": NOW, "documents": docs},
        )
        assert res.status_code == 200, res.text
        return res.json()

    first = publish(3)
    second = publish(4)
    assert first["id"] == second["id"] == "ds_ll_p77"
    assert [(v["version"], v["status"]) for v in second["versions"]] == [(1, "draft"), (2, "draft")]
    assert second["versions"][1]["rowCount"] == 4


def test_existing_datasets_are_backfilled_as_frozen_v1(client: TestClient) -> None:
    datasets = client.get("/datasets").json()
    seeded = next(d for d in datasets if d["rowCount"] >= 200)
    v1 = seeded["versions"][0]
    assert v1["status"] == "frozen" and v1["source"]["kind"] == "backfill"
    assert v1["splitCounts"] is None
    history = client.get(f"/datasets/{seeded['id']}/versions/{v1['id']}/history").json()
    assert history[0]["event"] == "dataset.backfilled"


def test_reviewed_runs_become_train_only_rows(client: TestClient, tmp_path) -> None:
    from datetime import datetime, timezone

    from app.db import engine
    from app.models.run import RunTable
    from app.services import audit

    folder = tmp_path / "docs"
    folder.mkdir()
    text = "The Notes are senior non-preferred and unsecured."
    (folder / "doc.txt").write_text(text, encoding="utf-8")
    wf = client.get("/workflows").json()[0]["id"]

    def run(run_id: str, *, purpose="decision", decision="approved", voided=False, text_hash=None) -> RunTable:
        return RunTable(
            id=run_id,
            workflow_id=wf,
            workflow_version="1",
            purpose=purpose,
            status="completed",
            output={"decision": "not_eligible", "confidence": None, "explanation": "", "sources": [],
                    "adapterVersion": "", "workflowVersion": "1", "timestamp": NOW},
            trace=[{"node_type": "document_handler", "evidence": {"path": str(folder), "documents": [
                {"filename": "doc.txt", "sha256": "abc", "textSha256": text_hash or audit.sha256_text(text)}]}}],
            started_at=datetime.now(timezone.utc),
            review={"decision": decision, "reviewer": "Rev", "note": "ranks below senior",
                    "override": {"aiDecision": "not_eligible", "finalDecision": "eligible"}},
            voided_at=datetime.now(timezone.utc) if voided else None,
        )

    with Session(engine) as session:
        session.add(run("run_rr_ok"))
        session.add(run("run_rr_test", purpose="test"))
        session.add(run("run_rr_rejected", decision="rejected"))
        session.add(run("run_rr_void", voided=True))
        session.add(run("run_rr_changed", text_hash="0" * 64))
        session.commit()

    ds = _new_dataset(client, "From reviews")
    res = client.post(f"/datasets/{ds}/versions/from-runs", json={"actor": "Ann", "workflowId": wf})
    assert res.status_code == 201, res.text
    body = res.json()
    ids = body["source"]["runIds"]
    assert "run_rr_ok" in ids
    assert not {"run_rr_test", "run_rr_rejected", "run_rr_void", "run_rr_changed"} & set(ids)
    skipped = {s["runId"]: s["reason"] for s in body["source"]["skipped"]}
    assert "no longer matches" in skipped["run_rr_changed"]
    row = next(r for r in body["sourceRows"] if r["runId"] == "run_rr_ok")
    assert row["decision"] == "eligible" and row["decisionChanged"] is True
    preview_rows = {r["rowId"]: r for r in body["preview"]["rows"]}
    assert preview_rows["run_rr_ok"]["_split"] == "train"
