"""Training rows from signed-off decision runs.

A run a reviewer approved is a labelled example: the documents the run
read, and the decision that stood after review (the reviewer's changed
decision when there is one, else the AI's). Only runs that can support a
decision qualify (decision 5 of the dataset design review):

- purpose "decision" (test runs are trials, not judgements);
- review recorded and approved (pending and rejected runs are out);
- not voided.

The document text is read again from the folder the run recorded and
used only when it hashes to the digest in the run record; otherwise the
run is skipped with a reason. A row never carries words the reviewer did
not judge.

Rows are marked `origin: reviewed_run`. The split always puts them in
train: scoring a model on corrected versions of its own outputs would
flatter it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlmodel import Session, select

from app.models.run import RunTable
from app.services import audit
from app.services.dataset_recipe import REVIEWED_RUN_ORIGIN
from app.services.document_loader import DocumentLoaderError, load_document

COLUMNS = [
    "rowId",
    "runId",
    "workflowId",
    "origin",
    "document_text",
    "documents",
    "documentSha256",
    "decision",
    "aiDecision",
    "decisionChanged",
    "reviewer",
    "reviewNote",
    "reviewedAt",
    "addedClauses",
    "clauseJudgements",
]


@dataclass
class BuiltRows:
    rows: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    columns: list[str] = field(default_factory=lambda: list(COLUMNS))

    @property
    def fingerprint(self) -> str:
        return audit.sha256_text(audit.canonical_json(self.rows))


def _documents_on_record(run: RunTable) -> tuple[str | None, list[dict[str, Any]]]:
    for entry in run.trace or []:
        if entry.get("node_type") != "document_handler":
            continue
        evidence = entry.get("evidence") or {}
        docs = [d for d in evidence.get("documents") or [] if isinstance(d, dict)]
        if docs:
            return evidence.get("path"), docs
    return None, []


def reviewed_run_rows(
    session: Session, *, workflow_id: str | None = None, project_id: str | None = None
) -> BuiltRows:
    out = BuiltRows()
    query = select(RunTable).order_by(RunTable.started_at)  # type: ignore[arg-type]
    for run in session.exec(query).all():
        if workflow_id and run.workflow_id != workflow_id:
            continue
        if project_id and run.project_id != project_id:
            continue
        if (run.purpose or "decision") != "decision" or run.voided_at is not None:
            continue
        review = run.review or {}
        if review.get("decision") != "approved":
            continue
        output = run.output or {}
        override = review.get("override") or None
        decision = (override or {}).get("finalDecision") or output.get("decision")
        if not decision:
            out.skipped.append({"runId": run.id, "reason": "no decision on record"})
            continue

        path, docs = _documents_on_record(run)
        if not path or not docs:
            out.skipped.append({"runId": run.id, "reason": "no documents on record"})
            continue
        texts: list[str] = []
        problem = None
        for doc in docs:
            name = str(doc.get("filename") or "")
            try:
                loaded = load_document(path, name)
            except (DocumentLoaderError, OSError) as exc:
                problem = f"{name} can no longer be read ({exc})"
                break
            if loaded.text_sha256 != doc.get("textSha256"):
                problem = f"{name} no longer matches the hash in the run record"
                break
            texts.append(loaded.text)
        if problem:
            out.skipped.append({"runId": run.id, "reason": problem})
            continue

        out.rows.append(
            {
                "rowId": run.id,
                "runId": run.id,
                "workflowId": run.workflow_id,
                "origin": REVIEWED_RUN_ORIGIN,
                "document_text": "\n\n".join(texts),
                "documents": ", ".join(str(d.get("filename")) for d in docs),
                "documentSha256": ",".join(str(d.get("sha256") or d.get("textSha256")) for d in docs),
                "decision": decision,
                "aiDecision": (override or {}).get("aiDecision") or output.get("decision"),
                "decisionChanged": bool(override),
                "reviewer": review.get("reviewer"),
                "reviewNote": review.get("note") or None,
                "reviewedAt": review.get("reviewed_at") or review.get("reviewedAt"),
                "addedClauses": json.dumps(review.get("added_clauses") or review.get("addedClauses") or [], ensure_ascii=False, default=str),
                "clauseJudgements": json.dumps(review.get("clause_judgements") or review.get("clauseJudgements") or [], ensure_ascii=False, default=str),
            }
        )
    return out
