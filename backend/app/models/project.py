"""Project: one regulatory workstream and everything built for it.

A project groups the workflows, failure ontologies and datasets an
Internal Resolution Team uses for one context (a bank, a resolution
case, an MREL assessment cycle). Runs belong to the project of the
workflow they executed, and freeze that project id into their record so
a later move of the workflow can't change which workstream a decision
was taken in.

Adapters and tasks are deliberately not project-scoped: an adapter is a
governed, versioned artifact that several workstreams may reuse, and its
base-model compatibility doesn't depend on who uses it.

A failure ontology with no project is shared: any project's workflows
may bind it. One that belongs to a project may only be bound by that
project's workflows, which is what lets each workstream define its own
vocabulary for what went wrong.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlmodel import Field, SQLModel

DEFAULT_PROJECT_ID = "default"


class Project(BaseModel):
    id: str
    name: str
    description: str = ""
    # Free text: the bank, resolution case or assessment cycle this
    # workstream is about. Shown on every page that is filtered to it.
    context: str = ""
    created_at: datetime = PydanticField(alias="createdAt")
    updated_at: datetime = PydanticField(alias="updatedAt")

    model_config = {"populate_by_name": True}


class ProjectWrite(BaseModel):
    """Client payload for create / update. Server owns id and timestamps
    on update; on create an id may be given, else it is derived."""

    id: str | None = None
    name: str
    description: str = ""
    context: str = ""

    model_config = {"populate_by_name": True}


class ProjectTable(SQLModel, table=True):
    __tablename__ = "project"

    id: str = Field(primary_key=True)
    name: str
    description: str = ""
    context: str = ""
    created_at: datetime
    updated_at: datetime

    def to_api(self) -> Project:
        return Project(
            id=self.id,
            name=self.name,
            description=self.description or "",
            context=self.context or "",
            createdAt=self.created_at,
            updatedAt=self.updated_at,
        )

    @classmethod
    def from_api(cls, project: Project) -> "ProjectTable":
        return cls(
            id=project.id,
            name=project.name,
            description=project.description,
            context=project.context,
            created_at=project.created_at,
            updated_at=project.updated_at,
        )
