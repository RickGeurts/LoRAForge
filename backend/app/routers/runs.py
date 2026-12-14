import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session, select

from app.db import get_session
from app.models.adapter import AdapterTable
from app.models.failure_ontology import FailureOntologyTable
from app.services import task_versions
from app.services import failure_layers
from app.models.run import (
    FailureTag,
    FailureTagInput,
    ReviewDecision,
    ReviewRecord,
    Run,
    RunCreate,
    RunTable,
    TraceEntry,
    VoidRequest,
)
from app.models.workflow import WorkflowTable
from app.routers.projects import run_in_project
from app.services import audit, ledger
from app.routers.review_gate import check_review
from app.services.executor import (
    DECISION_KEY,
    ExecutionResult,
    PendingReview,
    ResumeState,
    execute_workflow,
    finalize_rejection,
    snapshot_workflow,
)

router = APIRouter(prefix="/runs", tags=["runs"])


def _resolve_failure_tags(
    row: RunTable, requested: list[FailureTagInput], session: Session
) -> list[FailureTag]:
    """Turn (node, mode) pairs into self-contained audit tags.

    A tag is accepted only for a step that actually executed before the
    review, and only with a mode from the ontology (and branch) that the
    step was bound to in the graph as it ran.
    """
    if not requested:
        return []
    run = row.to_api()
    if run.workflow_snapshot is not None:
        nodes = {n.id: n for n in run.workflow_snapshot.nodes}
    else:
        live = session.get(WorkflowTable, row.workflow_id)
        nodes = {n.id: n for n in live.to_api().nodes} if live else {}
    executed = {e.node_id: e.label for e in run.trace}

    tags: list[FailureTag] = []
    seen: set[tuple[str, str]] = set()
    for req in requested:
        key = (req.node_id, req.mode_id)
        if key in seen:
            continue
        seen.add(key)
        node = nodes.get(req.node_id)
        if node is None or req.node_id not in executed:
            raise HTTPException(
                status_code=422,
                detail=f"Step {req.node_id!r} did not run before this review, so it can't be tagged.",
            )
        if node.failure_ontology_id is None:
            raise HTTPException(
                status_code=422,
                detail=f"Step {node.label!r} has no failure ontology bound.",
            )
        onto_row = session.get(FailureOntologyTable, node.failure_ontology_id)
        if onto_row is None:
            raise HTTPException(
                status_code=422,
                detail=f"Failure ontology {node.failure_ontology_id!r} no longer exists.",
            )
        layered = failure_layers.resolve(session, onto_row)
        generic_ids = {m.id for m in layered.inherited_modes}
        # Both layers as one tree: a project layer's step can be tagged
        # with a generic mode or with one of the project's own.
        ontology = layered.effective()
        mode = ontology.mode(req.mode_id)
        allowed = (
            ontology.descendants_or_self(node.failure_mode_scope)
            if node.failure_mode_scope
            else {m.id for m in ontology.modes}
        )
        if mode is None or mode.id not in allowed:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Mode {req.mode_id!r} is not available for step "
                    f"{node.label!r} in ontology {ontology.name!r}."
                ),
            )
        tags.append(
            FailureTag(
                nodeId=node.id,
                nodeLabel=executed.get(node.id) or node.label,
                ontologyId=ontology.id,
                ontologyVersion=ontology.version,
                modeId=mode.id,
                modeLabel=mode.label,
                modePath=ontology.path(mode.id),
                # Only on a project layer: which generic version it was
                # pinned to, and whether the mode itself is generic.
                baseOntologyId=layered.extends_id,
                baseOntologyVersion=layered.extends_version,
                modeIsGeneric=True if mode.id in generic_ids else None,
            )
        )
    return tags


@router.get("", response_model=list[Run], response_model_by_alias=True)
def list_runs(
    project: str | None = None,
    include_voided: bool = False,
    session: Session = Depends(get_session),
) -> list[Run]:
    rows = session.exec(select(RunTable)).all()
    if not include_voided:
        rows = [r for r in rows if r.voided_at is None]
    if project is not None:
        wf_projects = {
            w.id: w.project_id for w in session.exec(select(WorkflowTable)).all()
        }
        rows = [r for r in rows if run_in_project(r, project, wf_projects)]
    return [row.to_api() for row in rows]


@router.get("/{run_id}", response_model=Run, response_model_by_alias=True)
def get_run(run_id: str, session: Session = Depends(get_session)) -> Run:
    row = session.get(RunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return row.to_api()


@router.post(
    "",
    response_model=Run,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
)
def create_run(
    payload: RunCreate, session: Session = Depends(get_session)
) -> Run:
    initiator = payload.initiator.strip()
    if not initiator:
        raise HTTPException(
            status_code=422,
            detail="Say who is starting this run: the initiator's name is required.",
        )
    workflow_row = session.get(WorkflowTable, payload.workflow_id)
    if workflow_row is None:
        raise HTTPException(
            status_code=404,
            detail=f"Workflow {payload.workflow_id} not found",
        )

    started_at = datetime.now(timezone.utc)
    workflow = workflow_row.to_api()
    adapters = {
        row.id: row.to_api() for row in session.exec(select(AdapterTable)).all()
    }
    # Latest published version per task, plus every version for nodes
    # that pin one (see services/task_versions.registry).
    tasks = task_versions.registry(session)
    # Mint the id up front so Transformer artifacts can stamp the run id
    # into their filenames at execution time.
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    result = execute_workflow(
        workflow,
        payload.inputs,
        started_at=started_at,
        adapters=adapters,
        tasks=tasks,
        run_id=run_id,
        purpose=payload.purpose,
    )

    run = Run(
        id=run_id,
        workflowId=payload.workflow_id,
        workflowVersion=workflow.version,
        # Frozen: a later move of the workflow doesn't move this decision.
        projectId=workflow.project_id,
        initiator=initiator,
        purpose=payload.purpose,
        status=result.status,  # type: ignore[arg-type]
        inputs=payload.inputs,
        output=result.output,
        trace=result.trace,
        startedAt=started_at,
        # A parked run hasn't finished; leaving this null keeps "finished"
        # meaning finished in the audit record.
        finishedAt=None if result.pending else result.finished_at,
        # Freeze the graph that ran. The workflow row stays editable, so
        # without this the record would cite a version label that may no
        # longer describe anything.
        workflowSnapshot=snapshot_workflow(workflow),
    )
    run.record_hash = audit.record_hash(run)
    row = RunTable.from_api(run)
    if result.pending is not None:
        row.resume_state = result.pending.to_json()
    session.add(row)
    # Chained in the same transaction: the run and its ledger entry are
    # stored together or not at all.
    ledger.append(
        session,
        event="run.recorded",
        subject_id=run_id,
        subject_hash=run.record_hash,
        actor=initiator,
        note=f"{payload.purpose} run, status {result.status}",
    )
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.post("/{run_id}/review", response_model=Run, response_model_by_alias=True)
def review_run(
    run_id: str,
    payload: ReviewDecision,
    session: Session = Depends(get_session),
) -> Run:
    """Record a reviewer's decision on a run parked at a Human Review node.

    Approving resumes execution from the node after the review point,
    reusing the state captured at the pause — upstream AI calls are never
    re-run, so the resumed trace stays consistent with what was reviewed.
    Rejecting terminates the run; downstream nodes never execute.
    """
    row = session.get(RunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if row.voided_at is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Run {run_id} was voided and can no longer be reviewed.",
        )
    if row.status != "awaiting_review" or not row.resume_state:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Run {run_id} is {row.status!r}, not awaiting review. "
                "Only a run parked at a Human Review node can be reviewed."
            ),
        )

    reviewer = payload.reviewer.strip()
    if not reviewer:
        raise HTTPException(
            status_code=422, detail="The reviewer's name is required."
        )
    if row.initiator and reviewer.casefold() == row.initiator.strip().casefold():
        raise HTTPException(
            status_code=409,
            detail=(
                f"{reviewer} started this run, so they cannot also sign it "
                "off. Another person must review it."
            ),
        )
    pending = PendingReview.from_json(row.resume_state)
    failure_tags = _resolve_failure_tags(row, payload.failure_tags, session)
    # The review gate form (if the node has one) is checked here, on the
    # server: a browser cannot skip a required question or approval rule.
    gate = check_review(row, pending, payload)
    review = ReviewRecord(
        nodeId=pending.node_id,
        nodeLabel=pending.node_label,
        decision=payload.decision,
        reviewer=reviewer,
        note=payload.note.strip(),
        reviewedAt=datetime.now(timezone.utc),
        failureTags=failure_tags,
        **gate,
    )
    override = gate.get("override")
    if payload.decision == "approved" and override:
        # The reviewer's decision replaces the AI's from here on. Decision
        # Output keeps it, and the output says who changed it and why.
        pending.state[DECISION_KEY] = {
            "decision": override["finalDecision"],
            "confidence": None,
            "source": "human_review_override",
            "sourceNodeId": pending.node_id,
            "reviewer": reviewer,
            "aiDecision": override.get("aiDecision"),
            "justification": override.get("justification"),
        }
    resume = ResumeState(
        pending=pending,
        trace=[TraceEntry(**entry) for entry in (row.trace or [])],
        review=review,
    )

    workflow_row = session.get(WorkflowTable, row.workflow_id)
    if workflow_row is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Workflow {row.workflow_id} no longer exists, so this run "
                "cannot be resumed."
            ),
        )
    workflow = workflow_row.to_api()

    result: ExecutionResult
    if payload.decision == "rejected":
        result = finalize_rejection(workflow, resume=resume)
    else:
        adapters = {
            r.id: r.to_api() for r in session.exec(select(AdapterTable)).all()
        }
        tasks = task_versions.registry(session)
        result = execute_workflow(
            workflow,
            row.inputs or {},
            started_at=row.started_at,
            adapters=adapters,
            tasks=tasks,
            run_id=run_id,
            resume=resume,
            purpose=row.purpose or "decision",
        )

    row.status = result.status
    row.trace = [e.model_dump(by_alias=False, mode="json") for e in result.trace]
    row.output = (
        result.output.model_dump(by_alias=False, mode="json")
        if result.output is not None
        else None
    )
    row.review = review.model_dump(by_alias=False, mode="json")
    # A workflow can hold more than one Human Review node; keep the new
    # pause point if the resumed walk parked again, otherwise clear it.
    row.resume_state = (
        result.pending.to_json() if result.pending is not None else None
    )
    row.finished_at = None if result.pending else result.finished_at
    # The record just changed — the review decision and any resumed steps
    # are now part of it — so the integrity hash is recomputed over the
    # new contents. The old hash covered the parked record and would
    # otherwise read as a tamper.
    row.record_hash = audit.record_hash(row.to_api())
    session.add(row)
    ledger.append(
        session,
        event="run.reviewed",
        subject_id=run_id,
        subject_hash=row.record_hash,
        actor=reviewer,
        note=f"{payload.decision}; run now {row.status}",
    )
    session.commit()
    session.refresh(row)
    return row.to_api()


# There is deliberately no DELETE /runs/{id}. An audit trail that can lose
# records is not a trail. A run that should not count is voided instead:
# it stays stored, chained and exportable, marked with who withdrew it and
# why.
@router.post("/{run_id}/void", response_model=Run, response_model_by_alias=True)
def void_run(
    run_id: str, payload: VoidRequest, session: Session = Depends(get_session)
) -> Run:
    row = session.get(RunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if row.voided_at is not None:
        raise HTTPException(status_code=409, detail=f"Run {run_id} is already voided.")
    actor = payload.actor.strip()
    reason = payload.reason.strip()
    if not actor or not reason:
        raise HTTPException(
            status_code=422,
            detail="Voiding a run needs both who is voiding it and why.",
        )
    now = datetime.now(timezone.utc)
    row.voided_at = now
    row.voided_by = actor
    row.void_reason = reason
    # A parked run that is voided can't be resumed later.
    row.resume_state = None
    session.add(row)
    ledger.append(
        session,
        event="run.voided",
        subject_id=run_id,
        subject_hash=audit.record_hash(row.to_api()),
        actor=actor,
        note=reason,
        at=now,
    )
    session.commit()
    session.refresh(row)
    return row.to_api()


@router.get("/{run_id}/artifacts/{node_id}")
def download_artifact(
    run_id: str, node_id: str, session: Session = Depends(get_session)
) -> Response:
    """Serve a Transformer node's rendered output as a file download.

    Reads the artifact straight off the trace JSON column — the renderer
    embedded the full content there at run time, so no separate file
    store is needed.
    """
    row = session.get(RunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    for entry in row.trace or []:
        if entry.get("node_id") != node_id:
            continue
        artifact = entry.get("artifact")
        if not artifact:
            break
        return Response(
            content=artifact["content"],
            media_type=artifact.get("content_type", "application/octet-stream"),
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{artifact["filename"]}"'
                )
            },
        )
    raise HTTPException(
        status_code=404, detail="Artifact not found for that node in this run"
    )


@router.get("/{run_id}/audit")
def export_audit_record(
    run_id: str,
    format: str = "json",
    download: bool = False,
    session: Session = Depends(get_session),
) -> Response:
    """Export the run's complete audit record.

    Self-contained by design: the graph as executed, every step with the
    prompt that drove it, the adapters cited, the human sign-off, and an
    integrity verdict from recomputing the stored hash. An analyst should
    be able to hand this file to a reviewer who has no access to the
    application and have them follow the decision end to end.

    `format=md` renders the same package as a case-file note.
    """
    row = session.get(RunTable, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    run = row.to_api()

    workflow_row = session.get(WorkflowTable, run.workflow_id)
    current_workflow = workflow_row.to_api() if workflow_row else None
    adapters = {
        r.id: r.to_api() for r in session.exec(select(AdapterTable)).all()
    }

    package = audit.build_package(
        run, current_workflow=current_workflow, adapters=adapters
    )
    # The ledger view: does the record still match what was chained for
    # it, is the chain intact, and the head to anchor this export against.
    package["integrity"]["ledger"] = {
        **ledger.run_standing(session, run.id, package["integrity"]["computedHash"]),
        "chain": ledger.verify_chain(session),
        "head": ledger.head(session),
    }

    if format == "md":
        body = audit.render_markdown(package)
        media_type = "text/markdown; charset=utf-8"
        filename = f"audit-{run_id}.md"
    elif format == "json":
        body = json.dumps(package, indent=2, ensure_ascii=False)
        media_type = "application/json"
        filename = f"audit-{run_id}.json"
    else:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format {format!r}. Use 'json' or 'md'.",
        )

    headers = (
        {"Content-Disposition": f'attachment; filename="{filename}"'}
        if download
        else {}
    )
    return Response(content=body, media_type=media_type, headers=headers)
