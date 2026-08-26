from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

RunStatus = Literal["queued", "running", "completed", "failed", "needs_review"]
TraceStatus = Literal["ok", "warn", "error"]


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

    model_config = {"populate_by_name": True}


class RunOutput(BaseModel):
    decision: str
    confidence: float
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
    status: RunStatus
    inputs: dict[str, Any] = PydanticField(default_factory=dict)
    output: RunOutput | None = None
    trace: list[TraceEntry] = PydanticField(default_factory=list)
    started_at: datetime = PydanticField(alias="startedAt")
    finished_at: datetime | None = PydanticField(default=None, alias="finishedAt")

    model_config = {"populate_by_name": True}


class RunCreate(BaseModel):
    """Client payload to enqueue a run. Server fills id, status, started_at, workflow_version."""

    workflow_id: str = PydanticField(alias="workflowId")
    inputs: dict[str, Any] = PydanticField(default_factory=dict)

    model_config = {"populate_by_name": True}


class RunTable(SQLModel, table=True):
    __tablename__ = "run"

    id: str = Field(primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id")
    workflow_version: str
    status: str
    inputs: dict = Field(default_factory=dict, sa_column=Column(JSON))
    output: dict | None = Field(default=None, sa_column=Column(JSON))
    trace: list = Field(default_factory=list, sa_column=Column(JSON))
    started_at: datetime
    finished_at: datetime | None = None

    def to_api(self) -> Run:
        output = RunOutput(**self.output) if self.output is not None else None
        trace = [TraceEntry(**entry) for entry in (self.trace or [])]
        return Run(
            id=self.id,
            workflowId=self.workflow_id,
            workflowVersion=self.workflow_version,
            status=self.status,  # type: ignore[arg-type]
            inputs=self.inputs,
            output=output,
            trace=trace,
            startedAt=self.started_at,
            finishedAt=self.finished_at,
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
        return cls(
            id=run.id,
            workflow_id=run.workflow_id,
            workflow_version=run.workflow_version,
            status=run.status,
            inputs=run.inputs,
            output=output_dict,
            trace=trace_list,
            started_at=run.started_at,
            finished_at=run.finished_at,
        )
