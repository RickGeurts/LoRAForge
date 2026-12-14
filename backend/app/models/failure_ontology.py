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

Ontologies come in two layers. A generic layer is shared (no project)
and holds the vocabulary every project uses: system failures the app
detects itself and universal AI failure modes. A project layer
`extends` one generic layer at a pinned version: it adds its own modes,
which may hang under generic ones (specialising them), but it cannot
rename, move or delete a generic mode, because generic modes are not
stored in it at all. They are read from the pinned version's snapshot,
so a later edit to the generic layer never changes a project's tree
until the project moves its pin.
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
    # Project layer: the generic ontology this one extends, and the
    # version of it that is pinned. Both None for a standalone ontology
    # (or a generic layer).
    extends_id: str | None = PydanticField(default=None, alias="extendsId")
    extends_version: str | None = PydanticField(default=None, alias="extendsVersion")
    # This layer's own modes only. Inherited modes are filled in by the
    # router (read-only) from the pinned generic version.
    modes: list[FailureMode] = PydanticField(default_factory=list)
    inherited_modes: list[FailureMode] = PydanticField(
        default_factory=list, alias="inheritedModes"
    )
    # Read-only extras the router fills in: the generic layer's current
    # version (so the UI can offer an upgrade) and which project layers
    # extend this one.
    extends_latest_version: str | None = PydanticField(
        default=None, alias="extendsLatestVersion"
    )
    extended_by: list[str] = PydanticField(default_factory=list, alias="extendedBy")
    # Where this layer's map draws the generic modes. Layout, not
    # vocabulary: never bumps the version.
    inherited_layout: dict[str, NodePosition] = PydanticField(
        default_factory=dict, alias="inheritedLayout"
    )
    created_at: datetime = PydanticField(alias="createdAt")
    updated_at: datetime = PydanticField(alias="updatedAt")

    model_config = {"populate_by_name": True}

    def all_modes(self) -> list[FailureMode]:
        """Inherited generic modes first, then this layer's own."""
        return [*self.inherited_modes, *self.modes]

    def effective(self) -> "FailureOntology":
        """A copy whose `modes` is the whole tree, both layers."""
        return self.model_copy(update={"modes": self.all_modes(), "inherited_modes": []})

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
    extends_id: str | None = PydanticField(default=None, alias="extendsId")
    # None with extends_id set = pin the generic layer's current version.
    extends_version: str | None = PydanticField(default=None, alias="extendsVersion")
    modes: list[FailureMode] = PydanticField(default_factory=list)
    inherited_layout: dict[str, NodePosition] = PydanticField(
        default_factory=dict, alias="inheritedLayout"
    )

    model_config = {"populate_by_name": True}


class FailureOntologyTable(SQLModel, table=True):
    __tablename__ = "failure_ontology"

    id: str = Field(primary_key=True)
    name: str
    description: str = ""
    version: str
    project_id: str | None = Field(default=None, index=True)
    extends_id: str | None = Field(default=None, index=True)
    extends_version: str | None = None
    modes: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    inherited_layout: dict = Field(default_factory=dict, sa_column=Column(JSON))
    created_at: datetime
    updated_at: datetime

    def to_api(self) -> FailureOntology:
        return FailureOntology(
            id=self.id,
            name=self.name,
            description=self.description,
            version=self.version,
            projectId=self.project_id,
            extendsId=self.extends_id,
            extendsVersion=self.extends_version,
            modes=[FailureMode(**m) for m in (self.modes or [])],
            inheritedLayout=self.inherited_layout or {},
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
            extends_id=ontology.extends_id,
            extends_version=ontology.extends_version,
            modes=[m.model_dump(mode="json") for m in ontology.modes],
            inherited_layout={
                k: v.model_dump(mode="json") for k, v in ontology.inherited_layout.items()
            },
            created_at=ontology.created_at,
            updated_at=ontology.updated_at,
        )


class FailureOntologyVersionTable(SQLModel, table=True):
    """Every version of every ontology's vocabulary, kept for pinning.

    A project layer reads its generic modes from the snapshot of the
    version it pins, so the generic layer can move on without changing
    any project's tree. Also lets stats roll a past tag up through the
    tree as it stood when the tag was recorded.
    """

    __tablename__ = "failure_ontology_version"

    # "<ontology id>@<version>"
    key: str = Field(primary_key=True)
    ontology_id: str = Field(index=True)
    version: str
    name: str
    description: str = ""
    extends_id: str | None = None
    extends_version: str | None = None
    modes: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    created_at: datetime

    @staticmethod
    def key_for(ontology_id: str, version: str) -> str:
        return f"{ontology_id}@{version}"

    @classmethod
    def from_ontology(cls, o: FailureOntology) -> "FailureOntologyVersionTable":
        return cls(
            key=cls.key_for(o.id, o.version),
            ontology_id=o.id,
            version=o.version,
            name=o.name,
            description=o.description,
            extends_id=o.extends_id,
            extends_version=o.extends_version,
            # Vocabulary only: positions are layout.
            modes=[
                m.model_dump(mode="json", exclude={"position"}) for m in o.modes
            ],
            created_at=o.updated_at,
        )

    def modes_api(self) -> list[FailureMode]:
        return [FailureMode(**m) for m in (self.modes or [])]
