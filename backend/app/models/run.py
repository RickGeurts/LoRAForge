from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, model_serializer
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

from app.models.workflow import WorkflowEdge, WorkflowNode

RunStatus = Literal[
    "queued",
    "running",
    "completed",
    "failed",
    "needs_review",
    # Parked at a Human Review node. The run holds its partial state until
    # a reviewer approves (resume) or rejects (terminate) it.
    "awaiting_review",
    # A reviewer rejected the run at a Human Review node. Terminal: the
    # nodes downstream of the review point never executed.
    "rejected",
]
TraceStatus = Literal["ok", "warn", "error"]
ReviewDecisionValue = Literal["approved", "rejected"]
# "decision": a run whose record may support a regulatory decision. Only
# validated or published adapters may run in it.
# "test": a trial run, e.g. of a freshly trained adapter. Any non-
# deprecated adapter may run; the record says it is not a decision.
RunPurpose = Literal["decision", "test"]


class TraceArtifact(BaseModel):
    """Downloadable payload produced by a Transformer node.

    `content` is the rendered text — small enough to embed in the run's
    JSON column and serve back via the artifact endpoint without a
    separate file store. `saved_path` records the on-disk copy when the
    node was configured to write one.
    """

    format: str
    filename: str
    content_type: str = PydanticField(alias="contentType")
    content: str
    saved_path: str | None = PydanticField(default=None, alias="savedPath")
    byte_size: int = PydanticField(alias="byteSize")

    model_config = {"populate_by_name": True}


class TraceEntry(BaseModel):
    """One node execution recorded for audit. Order in the list = execution order."""

    node_id: str = PydanticField(alias="nodeId")
    node_type: str = PydanticField(alias="nodeType")
    label: str
    group: str
    status: TraceStatus
    summary: str
    started_at: datetime = PydanticField(alias="startedAt")
    finished_at: datetime = PydanticField(alias="finishedAt")
    # Populated when the step actually called Ollama. Optional so legacy
    # mock-only entries (and non-AI nodes) round-trip cleanly.
    model: str | None = None
    total_tokens: int | None = PydanticField(default=None, alias="totalTokens")
    latency_ms: int | None = PydanticField(default=None, alias="latencyMs")
    # Audit binding: which adapter (and its version) was responsible for
    # this step. Null for steps that ran without a bound adapter.
    adapter_id: str | None = PydanticField(default=None, alias="adapterId")
    adapter_version: str | None = PydanticField(
        default=None, alias="adapterVersion"
    )
    # Set by Transformer nodes; absent on legacy entries and on every
    # other node type. Carries the rendered content + metadata used by
    # the run-detail page (preview + download) and /runs artifact route.
    artifact: TraceArtifact | None = None
    # --- Evidence. What was this step actually asked, and did the thing
    # it claims to have done actually happen? ---
    # The exact prompt sent to the model, verbatim. An AI decision whose
    # prompt isn't on the record can't be audited at all: you cannot tell
    # whether the model was asked a leading question. Long prompts are
    # truncated for storage, but prompt_hash always covers the full text
    # so truncation can't hide a substitution.
    prompt: str | None = None
    prompt_hash: str | None = PydanticField(default=None, alias="promptHash")
    prompt_chars: int | None = PydanticField(default=None, alias="promptChars")
    system_prompt: str | None = PydanticField(default=None, alias="systemPrompt")
    # Which Task drove the prompt, and a fingerprint of the template text
    # as it stood at run time. Templates are editable, so the id alone
    # doesn't pin down what ran.
    task_id: str | None = PydanticField(default=None, alias="taskId")
    task_template_hash: str | None = PydanticField(
        default=None, alias="taskTemplateHash"
    )
    # True when `summary` is placeholder text rather than output from the
    # component this node names — a canned string stood in because Ollama
    # was unreachable, or the node type has no implementation. Fabricated
    # findings must never read as real ones.
    synthetic: bool = False
    # Structured, node-type-specific provenance: document hashes for a
    # loader, per-rule results for a validator, clause anchors for an
    # extractor. Free-form by design — each node records what a reader
    # would need in order to check its claim.
    evidence: dict[str, Any] | None = None

    model_config = {"populate_by_name": True}


class FailureTag(BaseModel):
    """A reviewer's statement of how one step went wrong.

    Copies the mode's label, path and the ontology version as they stood
    at review time: the ontology is editable, and a renamed or deleted
    mode must not change what the reviewer is on record as having said.
    """

    node_id: str = PydanticField(alias="nodeId")
    node_label: str = PydanticField(alias="nodeLabel")
    ontology_id: str = PydanticField(alias="ontologyId")
    ontology_version: str = PydanticField(alias="ontologyVersion")
    mode_id: str = PydanticField(alias="modeId")
    mode_label: str = PydanticField(alias="modeLabel")
    mode_path: list[str] = PydanticField(default_factory=list, alias="modePath")
    # Set only when the step's ontology is a project layer: the generic
    # layer and the version it pinned, and True when the tagged mode is a
    # generic one rather than the project's own.
    base_ontology_id: str | None = PydanticField(default=None, alias="baseOntologyId")
    base_ontology_version: str | None = PydanticField(
        default=None, alias="baseOntologyVersion"
    )
    mode_is_generic: bool | None = PydanticField(default=None, alias="modeIsGeneric")

    model_config = {"populate_by_name": True}

    @model_serializer(mode="wrap")
    def _omit_unset_layer(self, handler):  # type: ignore[no-untyped-def]
        # Tags are hashed into the record; tags from before layers existed
        # must dump exactly as they did.
        data = handler(self)
        if isinstance(data, dict):
            for attr, alias in (
                ("base_ontology_id", "baseOntologyId"),
                ("base_ontology_version", "baseOntologyVersion"),
                ("mode_is_generic", "modeIsGeneric"),
            ):
                if getattr(self, attr) is None:
                    data.pop(alias, None)
                    data.pop(attr, None)
        return data


class FailureTagInput(BaseModel):
    node_id: str = PydanticField(alias="nodeId")
    mode_id: str = PydanticField(alias="modeId")

    model_config = {"populate_by_name": True}


class ClauseJudgementInput(BaseModel):
    """A reviewer's verdict on one clause highlighted in the document pane."""

    # Position in the run's extracted clause list (state["clauses_list"]).
    index: int
    verdict: str
    new_label: str | None = PydanticField(default=None, alias="newLabel")
    note: str = ""

    model_config = {"populate_by_name": True}


class AddedClauseInput(BaseModel):
    """Text the reviewer marked in the document as a clause no step found."""

    filename: str
    start: int
    end: int
    label: str

    model_config = {"populate_by_name": True}


class ReviewRecord(BaseModel):
    """A human reviewer's sign-off on a run parked at a Human Review node.

    Part of the audit trail: records who decided what, when, and why. A
    run carries at most one record — the decision that unparked it.
    """

    node_id: str = PydanticField(alias="nodeId")
    node_label: str = PydanticField(alias="nodeLabel")
    decision: ReviewDecisionValue
    reviewer: str
    note: str = ""
    reviewed_at: datetime = PydanticField(alias="reviewedAt")
    # What the reviewer found wrong, per step, in the vocabulary of the
    # failure ontology bound to that step.
    failure_tags: list[FailureTag] = PydanticField(
        default_factory=list, alias="failureTags"
    )
    # Review gate form, when the Human Review node has one: which form
    # (id, version, sha256 of its definition) the reviewer answered.
    form: dict[str, Any] | None = None
    # Every visible question with the label and type the reviewer saw.
    responses: list[dict[str, Any]] = PydanticField(default_factory=list)
    # Why each conditional block was shown.
    shown_because: list[dict[str, Any]] = PydanticField(
        default_factory=list, alias="shownBecause"
    )
    # The reviewer's verdict on each clause they judged in the document
    # pane, and any clause they found that no step produced.
    clause_judgements: list[dict[str, Any]] = PydanticField(
        default_factory=list, alias="clauseJudgements"
    )
    added_clauses: list[dict[str, Any]] = PydanticField(
        default_factory=list, alias="addedClauses"
    )
    # Set when the reviewer changed the decision: both decisions and why.
    override: dict[str, Any] | None = None

    model_config = {"populate_by_name": True}

    @model_serializer(mode="wrap")
    def _omit_empty_tags(self, handler):  # type: ignore[no-untyped-def]
        # The review is part of the hashed record. Reviews recorded before
        # failure tags (or review forms) existed must dump exactly as they
        # did then, so every optional part is left out when empty.
        data = handler(self)
        if isinstance(data, dict):
            optional = {
                "failure_tags": "failureTags",
                "form": "form",
                "responses": "responses",
                "shown_because": "shownBecause",
                "clause_judgements": "clauseJudgements",
                "added_clauses": "addedClauses",
                "override": "override",
            }
            for attr, alias in optional.items():
                if not getattr(self, attr):
                    data.pop(alias, None)
                    data.pop(attr, None)
        return data


class ReviewDecision(BaseModel):
    """Client payload for POST /runs/{id}/review."""

    decision: ReviewDecisionValue
    # No auth system (explicit non-goal), so the reviewer identifies
    # themselves by name. Recorded verbatim in the audit trail. Required,
    # and must differ from the run's initiator: a sign-off by the person
    # who started the run is not a second pair of eyes.
    reviewer: str
    note: str = ""
    failure_tags: list[FailureTagInput] = PydanticField(
        default_factory=list, alias="failureTags"
    )
    # Answers to the node's review form, keyed by block id:
    # {"answer": ..., "reason"?: str, "justification"?: str}.
    responses: dict[str, Any] = PydanticField(default_factory=dict)
    clause_judgements: list[ClauseJudgementInput] = PydanticField(
        default_factory=list, alias="clauseJudgements"
    )
    added_clauses: list[AddedClauseInput] = PydanticField(
        default_factory=list, alias="addedClauses"
    )

    model_config = {"populate_by_name": True}


class WorkflowSnapshot(BaseModel):
    """The workflow exactly as it executed, frozen into the run.

    The live workflow row is mutable: nodes get added, prompts retuned,
    bindings repointed, all without the version string necessarily
    moving. A run that cites only `workflowVersion` therefore cites a
    label that may no longer describe anything. Copying the graph into
    the run makes the record self-contained — the decision can be read
    back, and re-executed, long after the workflow moved on.
    """

    name: str
    version: str
    description: str | None = None
    nodes: list[WorkflowNode] = PydanticField(default_factory=list)
    edges: list[WorkflowEdge] = PydanticField(default_factory=list)
    # sha256 over the executable content (positions excluded) — lets the
    # UI and the audit export answer "has this workflow changed since?"
    # without diffing graphs.
    graph_hash: str = PydanticField(alias="graphHash")

    model_config = {"populate_by_name": True}


class RunOutput(BaseModel):
    decision: str
    # None when no step produced a defensible confidence. This used to
    # fall back to invented constants (0.91, 0.85, 0.80); a made-up number
    # in a regulatory output is worse than an absent one, because it reads
    # as a measurement.
    confidence: float | None
    explanation: str
    sources: list[str] = PydanticField(default_factory=list)
    adapter_version: str = PydanticField(alias="adapterVersion")
    workflow_version: str = PydanticField(alias="workflowVersion")
    timestamp: datetime

    model_config = {"populate_by_name": True}


class Run(BaseModel):
    id: str
    workflow_id: str = PydanticField(alias="workflowId")
    workflow_version: str = PydanticField(alias="workflowVersion")
    # The project the workflow belonged to when it ran, frozen here so a
    # later move of the workflow doesn't rewrite which workstream this
    # decision was taken in. None for runs recorded before projects.
    project_id: str | None = PydanticField(default=None, alias="projectId")
    # Who started the run, by name (no auth system). None for runs
    # recorded before initiators were captured.
    initiator: str | None = None
    purpose: RunPurpose = "decision"
    status: RunStatus
    inputs: dict[str, Any] = PydanticField(default_factory=dict)
    output: RunOutput | None = None
    trace: list[TraceEntry] = PydanticField(default_factory=list)
    started_at: datetime = PydanticField(alias="startedAt")
    finished_at: datetime | None = PydanticField(default=None, alias="finishedAt")
    # Set once a reviewer has decided. Present on resumed (`completed`)
    # and `rejected` runs alike; absent while `awaiting_review`.
    review: ReviewRecord | None = None
    # The Human Review node the run is parked at. Only set while
    # `awaiting_review` — it tells the UI which node to prompt about.
    awaiting_node_id: str | None = PydanticField(
        default=None, alias="awaitingNodeId"
    )
    # The graph as executed. None only for runs recorded before snapshots
    # existed; such a record cannot be reconstructed and the audit export
    # says so rather than silently substituting the current workflow.
    workflow_snapshot: WorkflowSnapshot | None = PydanticField(
        default=None, alias="workflowSnapshot"
    )
    # sha256 over the run's immutable content, written when the run is
    # stored. Recomputed on export; a mismatch means the record was
    # altered after the fact. See services/audit.py.
    record_hash: str | None = PydanticField(default=None, alias="recordHash")
    # Set when the run was withdrawn. A voided run is never deleted: it
    # stays in the database and the ledger, and the void itself is a
    # ledger entry. Not part of the record hash (the record didn't change).
    voided_at: datetime | None = PydanticField(default=None, alias="voidedAt")
    voided_by: str | None = PydanticField(default=None, alias="voidedBy")
    void_reason: str | None = PydanticField(default=None, alias="voidReason")

    model_config = {"populate_by_name": True}


class RunCreate(BaseModel):
    """Client payload to enqueue a run. Server fills id, status, started_at, workflow_version."""

    workflow_id: str = PydanticField(alias="workflowId")
    inputs: dict[str, Any] = PydanticField(default_factory=dict)
    # Who is starting the run. Required: the reviewer must be someone else.
    initiator: str
    purpose: RunPurpose = "decision"

    model_config = {"populate_by_name": True}


class VoidRequest(BaseModel):
    """Client payload for POST /runs/{id}/void."""

    actor: str
    reason: str


class RunTable(SQLModel, table=True):
    __tablename__ = "run"

    id: str = Field(primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id")
    workflow_version: str
    project_id: str | None = Field(default=None, index=True)
    initiator: str | None = None
    purpose: str = "decision"
    status: str
    inputs: dict = Field(default_factory=dict, sa_column=Column(JSON))
    output: dict | None = Field(default=None, sa_column=Column(JSON))
    trace: list = Field(default_factory=list, sa_column=Column(JSON))
    started_at: datetime
    finished_at: datetime | None = None
    review: dict | None = Field(default=None, sa_column=Column(JSON))
    workflow_snapshot: dict | None = Field(default=None, sa_column=Column(JSON))
    record_hash: str | None = None
    voided_at: datetime | None = None
    voided_by: str | None = None
    void_reason: str | None = None
    # Everything needed to pick execution back up where it paused:
    # the node id, the live state dict, the clock cursor, and the index
    # into the topological order. Internal — never surfaced by the API.
    resume_state: dict | None = Field(default=None, sa_column=Column(JSON))

    def to_api(self) -> Run:
        output = RunOutput(**self.output) if self.output is not None else None
        trace = [TraceEntry(**entry) for entry in (self.trace or [])]
        review = ReviewRecord(**self.review) if self.review is not None else None
        snapshot = (
            WorkflowSnapshot(**self.workflow_snapshot)
            if self.workflow_snapshot is not None
            else None
        )
        awaiting_node_id = (
            (self.resume_state or {}).get("node_id")
            if self.status == "awaiting_review"
            else None
        )
        return Run(
            id=self.id,
            workflowId=self.workflow_id,
            workflowVersion=self.workflow_version,
            projectId=self.project_id,
            initiator=self.initiator,
            purpose=(self.purpose or "decision"),  # type: ignore[arg-type]
            status=self.status,  # type: ignore[arg-type]
            inputs=self.inputs,
            output=output,
            trace=trace,
            startedAt=self.started_at,
            finishedAt=self.finished_at,
            review=review,
            awaitingNodeId=awaiting_node_id,
            workflowSnapshot=snapshot,
            recordHash=self.record_hash,
            voidedAt=self.voided_at,
            voidedBy=self.voided_by,
            voidReason=self.void_reason,
        )

    @classmethod
    def from_api(cls, run: Run) -> "RunTable":
        # mode="json" converts nested datetimes to ISO strings so the JSON
        # column can serialize them. Pydantic re-parses on to_api().
        output_dict = (
            run.output.model_dump(by_alias=False, mode="json")
            if run.output is not None
            else None
        )
        trace_list = [
            entry.model_dump(by_alias=False, mode="json") for entry in run.trace
        ]
        review_dict = (
            run.review.model_dump(by_alias=False, mode="json")
            if run.review is not None
            else None
        )
        snapshot_dict = (
            run.workflow_snapshot.model_dump(by_alias=False, mode="json")
            if run.workflow_snapshot is not None
            else None
        )
        return cls(
            id=run.id,
            workflow_id=run.workflow_id,
            workflow_version=run.workflow_version,
            project_id=run.project_id,
            initiator=run.initiator,
            purpose=run.purpose,
            status=run.status,
            inputs=run.inputs,
            output=output_dict,
            trace=trace_list,
            started_at=run.started_at,
            finished_at=run.finished_at,
            review=review_dict,
            workflow_snapshot=snapshot_dict,
            record_hash=run.record_hash,
            voided_at=run.voided_at,
            voided_by=run.voided_by,
            void_reason=run.void_reason,
        )
