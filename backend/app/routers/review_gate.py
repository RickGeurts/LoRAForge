"""What a reviewer needs at a Human Review node, and how their answers are checked.

The review gate is read from the run's frozen workflow snapshot, never
from the live workflow: the reviewer answers the form the run executed
with. The document pane only ever serves text and files whose hashes
match the ones the run recorded when it loaded them.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlmodel import Session

from app.db import get_session
from app.models.run import ReviewDecision, RunTable
from app.services import audit, review_form
from app.services.executor import PendingReview

router = APIRouter(prefix="/runs", tags=["review gate"])

# The pane shows a window of the document around a clause, not the
# whole prospectus at once.
_MAX_WINDOW = 40_000
_MAX_FACT_CHARS = 4_000
# State keys that are bulky, internal or already served another way.
_HIDDEN_STATE = {"document_text", "documents", "clauses", "clauses_list", "pdf_text"}


def _pending(row: RunTable) -> PendingReview:
    if row.status != "awaiting_review" or not row.resume_state:
        raise HTTPException(
            status_code=409,
            detail=f"Run {row.id} is {row.status!r}, not awaiting review.",
        )
    return PendingReview.from_json(row.resume_state)


def review_node_config(row: RunTable, node_id: str) -> dict[str, Any]:
    """The Human Review node's config as the run executed it."""
    snapshot = row.workflow_snapshot or {}
    for node in snapshot.get("nodes") or []:
        if node.get("id") == node_id:
            return dict(node.get("config") or {})
    return {}


def _recorded_documents(row: RunTable) -> dict[str, dict[str, Any]]:
    """Document digests as the Document Handler put them on record."""
    out: dict[str, dict[str, Any]] = {}
    for entry in row.trace or []:
        if entry.get("node_type") != "document_handler":
            continue
        for doc in (entry.get("evidence") or {}).get("documents") or []:
            if isinstance(doc, dict) and doc.get("filename"):
                out[str(doc["filename"])] = doc
    return out


def verified_documents(row: RunTable, state: dict[str, Any]) -> list[dict[str, Any]]:
    """Each loaded document with whether its text can be shown.

    The text kept in the paused state is shown only if it hashes to the
    digest the run recorded. Anything else would put words in front of
    the reviewer that the model may never have read.
    """
    recorded = _recorded_documents(row)
    out = []
    for index, doc in enumerate(state.get("documents") or []):
        name = str(doc.get("filename") or "")
        text = str(doc.get("text") or "")
        on_record = recorded.get(name) or {}
        actual = audit.sha256_text(text)
        problem = None
        if not on_record:
            problem = "This document is not in the run record."
        elif actual != on_record.get("textSha256"):
            problem = "The text no longer matches the hash in the run record."
        out.append(
            {
                "index": index,
                "filename": name,
                "sha256": on_record.get("sha256") or doc.get("sha256") or "",
                "textSha256": on_record.get("textSha256") or "",
                "textChars": len(text),
                "verified": problem is None,
                "problem": problem,
                "text": text,
            }
        )
    return out


def _facts(state: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in state.items():
        if key.startswith("_") or key in _HIDDEN_STATE:
            continue
        if isinstance(value, str) and len(value) > _MAX_FACT_CHARS:
            value = value[:_MAX_FACT_CHARS] + "…"
        out[key] = value
    return out


def _clauses(form: dict[str, Any] | None, state: dict[str, Any], docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_name = {d["filename"]: d for d in docs}
    sources = list(state.get("clause_sources") or [])
    highlighted = {i for i, _ in review_form.highlighted_clauses(form, state)} if form else set()
    out = []
    for index, clause in enumerate(state.get("clauses_list") or []):
        if not isinstance(clause, dict):
            continue
        doc = by_name.get(str(clause.get("sourceFile") or "")) or (docs[0] if len(docs) == 1 else None)
        out.append(
            {
                "index": index,
                "anchor": sources[index] if index < len(sources) else str(clause.get("section") or ""),
                "section": clause.get("section"),
                "title": clause.get("title"),
                "type": clause.get("type"),
                "tags": clause.get("tags"),
                "page": clause.get("page"),
                "sourceFile": clause.get("sourceFile"),
                "documentIndex": doc["index"] if doc else None,
                "start": clause.get("start"),
                "end": clause.get("end"),
                "text": str(clause.get("text") or "")[:1500],
                # Shown in the document pane for the reviewer to judge.
                "highlighted": index in highlighted,
            }
        )
    return out


@router.get("/{run_id}/review-context")
def review_context(run_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Everything the reviewer's screen needs for a parked run."""
    row = session.get(RunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    pending = _pending(row)
    state = pending.state
    form = review_form.get_form(review_node_config(row, pending.node_id))
    docs = verified_documents(row, state)
    clauses = _clauses(form, state, docs)
    return {
        "runId": row.id,
        "nodeId": pending.node_id,
        "nodeLabel": pending.node_label,
        "initiator": row.initiator,
        "form": form,
        "formHash": review_form.form_hash(form) if form else None,
        "formProblems": review_form.validate_form(form) if form else [],
        "facts": _facts(state),
        "clauseSources": list(state.get("clause_sources") or []),
        "clauses": clauses,
        "labels": sorted({str(c.get("type")) for c in state.get("clauses_list") or [] if c.get("type")}),
        "documents": [{k: v for k, v in d.items() if k != "text"} for d in docs],
    }


@router.get("/{run_id}/documents/{index}/text")
def document_text(
    run_id: str,
    index: int,
    start: int = 0,
    end: int | None = None,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """A window of a loaded document's text, if it matches the record."""
    row = session.get(RunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    docs = verified_documents(row, _pending(row).state)
    if not 0 <= index < len(docs):
        raise HTTPException(status_code=404, detail="No such document in this run.")
    doc = docs[index]
    if not doc["verified"]:
        raise HTTPException(status_code=409, detail=doc["problem"])
    total = len(doc["text"])
    start = max(0, min(start, total))
    end = total if end is None else max(start, min(end, total))
    end = min(end, start + _MAX_WINDOW)
    return {
        "filename": doc["filename"],
        "textSha256": doc["textSha256"],
        "start": start,
        "end": end,
        "total": total,
        "text": doc["text"][start:end],
    }


@router.get("/{run_id}/documents/{index}/file")
def document_file(run_id: str, index: int, session: Session = Depends(get_session)) -> Response:
    """The original file, only if its bytes still match the record."""
    row = session.get(RunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    state = _pending(row).state
    docs = verified_documents(row, state)
    if not 0 <= index < len(docs):
        raise HTTPException(status_code=404, detail="No such document in this run.")
    doc = docs[index]
    folder = str(state.get("document_path") or "")
    if not folder or not doc["sha256"]:
        raise HTTPException(status_code=404, detail="The run did not record where this file came from.")
    target = Path(folder) / doc["filename"]
    try:
        raw = target.read_bytes()
    except OSError:
        raise HTTPException(status_code=404, detail="The file is no longer in the folder the run read it from.")
    if audit.sha256_bytes(raw) != doc["sha256"]:
        raise HTTPException(
            status_code=409,
            detail="The file in the folder has changed since the run read it, so it is not shown.",
        )
    media = mimetypes.guess_type(doc["filename"])[0] or "application/octet-stream"
    return Response(
        content=raw,
        media_type=media,
        headers={"Content-Disposition": f'inline; filename="{doc["filename"]}"'},
    )


def check_review(row: RunTable, pending: PendingReview, payload: ReviewDecision) -> dict[str, Any]:
    """Check a reviewer's answers against the node's form.

    Returns the extra ReviewRecord fields (empty when the node has no
    form) plus "_override". Raises 422 when an answer doesn't fit its
    question or, on Approve, when something required is missing.
    """
    form = review_form.get_form(review_node_config(row, pending.node_id))
    if form is None:
        return {}
    problems = review_form.validate_form(form)
    if problems:
        raise HTTPException(
            status_code=409,
            detail={"message": "This run's review form cannot be used.", "problems": problems},
        )
    state = pending.state
    responses, bad = review_form.normalise_responses(form, payload.responses, state)
    # A tags block is answered by the failure tags the reviewer set; the
    # server already checks those against each step's ontology.
    tag_ids = [f"{t.node_id}:{t.mode_id}" for t in payload.failure_tags]
    for comp in review_form.components(form):
        if comp.get("type") == "tags":
            cid = str(comp.get("id"))
            if tag_ids:
                responses[cid] = {"answer": tag_ids}
            else:
                responses.pop(cid, None)

    doc_cfg = form.get("document") or {}
    highlighted = dict(review_form.highlighted_clauses(form, state))
    sources = list(state.get("clause_sources") or [])
    judgements: dict[int, dict[str, Any]] = {}
    for j in payload.clause_judgements:
        if j.index not in highlighted:
            bad.append(f"Clause {j.index} is not one the document pane shows.")
            continue
        if j.verdict not in review_form.CLAUSE_VERDICTS:
            bad.append(f"{j.verdict!r} is not a clause verdict.")
            continue
        if j.verdict == "relabel" and not doc_cfg.get("allowRelabel"):
            bad.append("This review gate does not allow changing a clause's label.")
            continue
        if j.verdict == "relabel" and not (j.new_label or "").strip():
            bad.append("A changed label needs the new label.")
            continue
        clause = highlighted[j.index]
        entry: dict[str, Any] = {
            "index": j.index,
            "anchor": sources[j.index] if j.index < len(sources) else str(clause.get("section") or ""),
            "label": clause.get("type"),
            "verdict": j.verdict,
            "clauseTextSha256": audit.sha256_text(str(clause.get("text") or "")),
        }
        if j.verdict == "relabel":
            entry["newLabel"] = (j.new_label or "").strip()
        if j.note.strip():
            entry["note"] = j.note.strip()
        judgements[j.index] = entry

    added: list[dict[str, Any]] = []
    if payload.added_clauses:
        if not doc_cfg.get("allowAdd"):
            bad.append("This review gate does not allow adding clauses.")
        else:
            docs = {d["filename"]: d for d in verified_documents(row, state)}
            for a in payload.added_clauses:
                doc = docs.get(a.filename)
                if doc is None or not doc["verified"]:
                    bad.append(f"{a.filename!r} is not a verified document of this run.")
                    continue
                if not (0 <= a.start < a.end <= doc["textChars"]) or a.end - a.start > review_form.MAX_ADDED_CLAUSE_CHARS:
                    bad.append("An added clause points outside the document or is too long.")
                    continue
                if not a.label.strip():
                    bad.append("An added clause needs a label.")
                    continue
                text = doc["text"][a.start : a.end]
                added.append(
                    {
                        "filename": a.filename,
                        "documentTextSha256": doc["textSha256"],
                        "start": a.start,
                        "end": a.end,
                        "label": a.label.strip(),
                        "text": text,
                        "textSha256": audit.sha256_text(text),
                    }
                )
    if bad:
        raise HTTPException(status_code=422, detail={"message": "Some answers do not fit the form.", "problems": bad})

    ev = review_form.evaluate(form, state, responses, judgements)
    if payload.decision == "approved" and ev.missing:
        raise HTTPException(
            status_code=422,
            detail={"message": "Some things are still needed before Approve.", "missing": ev.missing},
        )
    override = review_form.override_from(form, ev, responses) if payload.decision == "approved" else None
    record_override = None
    if override is not None:
        current = state.get("decision_output") if isinstance(state.get("decision_output"), dict) else None
        record_override = {
            "aiDecision": (current or {}).get("decision") or state.get("ai_verdict"),
            "finalDecision": override["decision"],
            "justification": override["justification"],
        }
    return {
        "form": {
            "id": str(form.get("id") or ""),
            "version": form.get("version"),
            "sha256": review_form.form_hash(form),
        },
        "responses": review_form.recorded_responses(form, ev, responses),
        "shownBecause": ev.shown_because,
        "clauseJudgements": [judgements[k] for k in sorted(judgements)],
        "addedClauses": added,
        "override": record_override,
    }
