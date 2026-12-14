from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, model_serializer
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

NodeGroup = Literal["documents", "ai", "rules", "logic", "output"]


class NodePosition(BaseModel):
    x: float
    y: float


class WorkflowNode(BaseModel):
    id: str
    type: str
    group: NodeGroup
    label: str
    config: dict[str, Any] = PydanticField(default_factory=dict)
    position: NodePosition | None = None
    # Bind an adapter from the registry. Currently only meaningful for AI
    # nodes; other groups ignore it. Stored in the workflow JSON so the
    # binding survives saves and shows up in the audit trail.
    adapter_id: str | None = PydanticField(default=None, alias="adapterId")
    # Which failure ontology a reviewer uses to say what went wrong at this
    # step, and optionally which branches of it apply here (a clause
    # extractor only fails in extraction ways). Empty scope = whole tree.
    failure_ontology_id: str | None = PydanticField(
        default=None, alias="failureOntologyId"
    )
    failure_mode_scope: list[str] = PydanticField(
        default_factory=list, alias="failureModeScope"
    )

    model_config = {"populate_by_name": True}

    @model_serializer(mode="wrap")
    def _omit_unset_failure_binding(self, handler):  # type: ignore[no-untyped-def]
        # Runs freeze their workflow snapshot and hash it. Snapshots taken
        # before failure ontologies existed must dump exactly as they did,
        # or every older record would fail integrity verification.
        data = handler(self)
        if isinstance(data, dict):
            if self.failure_ontology_id is None:
                data.pop("failureOntologyId", None)
                data.pop("failure_ontology_id", None)
            if not self.failure_mode_scope:
                data.pop("failureModeScope", None)
                data.pop("failure_mode_scope", None)
        return data


class WorkflowEdge(BaseModel):
    id: str
    source: str
    target: str


class Workflow(BaseModel):
    id: str
    name: str
    version: str
    description: str | None = None
    # The project (workstream) this workflow belongs to. Not part of the
    # executable graph, so it is not in the run's workflow snapshot; the
    # run stores it separately as `projectId`.
    project_id: str | None = PydanticField(default=None, alias="projectId")
    nodes: list[WorkflowNode] = PydanticField(default_factory=list)
    edges: list[WorkflowEdge] = PydanticField(default_factory=list)
    created_at: datetime = PydanticField(alias="createdAt")
    updated_at: datetime = PydanticField(alias="updatedAt")

    model_config = {"populate_by_name": True}


class WorkflowTable(SQLModel, table=True):
    __tablename__ = "workflow"

    id: str = Field(primary_key=True)
    name: str
    version: str
    description: str | None = None
    project_id: str | None = Field(default=None, index=True)
    nodes: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    edges: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    created_at: datetime
    updated_at: datetime

    def to_api(self) -> Workflow:
        return Workflow(
            id=self.id,
            name=self.name,
            version=self.version,
            description=self.description,
            projectId=self.project_id,
            nodes=[WorkflowNode(**n) for n in self.nodes],
            edges=[WorkflowEdge(**e) for e in self.edges],
            createdAt=self.created_at,
            updatedAt=self.updated_at,
        )

    @classmethod
    def from_api(cls, workflow: Workflow) -> "WorkflowTable":
        return cls(
            id=workflow.id,
            name=workflow.name,
            version=workflow.version,
            description=workflow.description,
            project_id=workflow.project_id,
            nodes=[n.model_dump() for n in workflow.nodes],
            edges=[e.model_dump() for e in workflow.edges],
            created_at=workflow.created_at,
            updated_at=workflow.updated_at,
        )