"""Failure ontology: a domain expert's vocabulary for what went wrong.

A failure ontology is a tree of failure modes ("Document extraction →
Table extraction", "Regulatory reasoning → Over-inference") that a
regulatory analyst draws for one workflow context. Workflow nodes bind to
an ontology; at Human Review the reviewer tags each step they disagree
with using modes from that step's ontology. Counting those tags per node
and adapter version tells the model engineer what to fix next.

Ontologies are governed artifacts like adapters: every save that changes
the tree bumps the version, and a review tag records the version and the
mode's label and path as they stood, so a later edit to the tree can't
change what a past reviewer is recorded as having said.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

from app.models.workflow import NodePosition


class FailureMode(BaseModel):
    id: str
    label: str
    description: str = ""
    # None = a top-level category. The tree is stored flat; parent links
    # are validated to be acyclic and to point at modes in the same tree.
    parent_id: str | None = PydanticField(default=None, alias="parentId")
    position: NodePosition | None = None

    model_config = {"populate_by_name": True}


class FailureOntology(BaseModel):
    id: str
    name: str
    description: str = ""
    version: str
    # None = shared: any project's workflows may bind it. Otherwise only
    # workflows in this project may.
    project_id: str | None = PydanticField(default=None, alias="projectId")
    modes: list[FailureMode] = PydanticField(default_factory=list)
    created_at: datetime = PydanticField(alias="createdAt")
    updated_at: datetime = PydanticField(alias="updatedAt")

    model_config = {"populate_by_name": True}

    def mode(self, mode_id: str) -> FailureMode | None:
        return next((m for m in self.modes if m.id == mode_id), None)

    def path(self, mode_id: str) -> list[str]:
        """Labels from the top-level category down to `mode_id`."""
        by_id = {m.id: m for m in self.modes}
        labels: list[str] = []
        current = by_id.get(mode_id)
        seen: set[str] = set()
        while current is not None and current.id not in seen:
            seen.add(current.id)
            labels.append(current.label)
            current = by_id.get(current.parent_id) if current.parent_id else None
        return list(reversed(labels))

    def descendants_or_self(self, root_ids: list[str]) -> set[str]:
        """Every mode under (and including) the given roots."""
        children: dict[str | None, list[str]] = {}
        for m in self.modes:
            children.setdefault(m.parent_id, []).append(m.id)
        out: set[str] = set()
        stack = [r for r in root_ids if self.mode(r) is not None]
        while stack:
            current = stack.pop()
            if current in out:
                continue
            out.add(current)
            stack.extend(children.get(current, []))
        return out


class FailureOntologyWrite(BaseModel):
    """Client payload for create / replace. Server owns version + timestamps."""

    id: str | None = None
    name: str
    description: str = ""
    project_id: str | None = PydanticField(default=None, alias="projectId")
    modes: list[FailureMode] = PydanticField(default_factory=list)

    model_config = {"populate_by_name": True}


class FailureOntologyTable(SQLModel, table=True):
    __tablename__ = "failure_ontology"

    id: str = Field(primary_key=True)
    name: str
    description: str = ""
    version: str
    project_id: str | None = Field(default=None, index=True)
    modes: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    created_at: datetime
    updated_at: datetime

    def to_api(self) -> FailureOntology:
        return FailureOntology(
            id=self.id,
            name=self.name,
            description=self.description,
            version=self.version,
            projectId=self.project_id,
            modes=[FailureMode(**m) for m in (self.modes or [])],
            createdAt=self.created_at,
            updatedAt=self.updated_at,
        )

    @classmethod
    def from_api(cls, ontology: FailureOntology) -> "FailureOntologyTable":
        return cls(
            id=ontology.id,
            name=ontology.name,
            description=ontology.description,
            version=ontology.version,
            project_id=ontology.project_id,
            modes=[m.model_dump(mode="json") for m in ontology.modes],
            created_at=ontology.created_at,
            updated_at=ontology.updated_at,
        )
