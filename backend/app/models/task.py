"""User-definable task contracts.

A Task ties together a prompt template, an expected output spec, and a
palette group. Adapters declare they can perform a task; datasets declare
they can train one; workflow AI nodes declare they consume one.

A Task also carries a `kind` — classifier (fixed label set, can be
softmax-probed for confidence) or generator (free-form text). Adapters
of the same task type inherit this; downstream nodes like the AI
Confidence Filter use it to validate connections and auto-populate
candidate verdict lists.
"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

from app.models.workflow import NodeGroup

TaskKind = Literal["classifier", "generator"]
# What an AI step does when a classifier's answer matches no label and no
# accepted spelling: hand the run to a reviewer, stop it as failed, or
# record the answer as "unknown" and carry on.
UnmatchedAnswer = Literal["review", "fail", "unknown"]


class Task(BaseModel):
    id: str
    name: str
    description: str
    prompt_template: str = PydanticField(default="", alias="promptTemplate")
    expected_output: str = PydanticField(default="", alias="expectedOutput")
    node_group: NodeGroup = PydanticField(alias="nodeGroup")
    default_base_model: str = PydanticField(
        default="llama3.1:8b", alias="defaultBaseModel"
    )
    kind: TaskKind = "generator"
    labels: list[str] = PydanticField(default_factory=list)
    # Per label: what it means (read by the analyst and, through
    # {label_definitions}, by the model) and other spellings a model answer
    # may use for it ("not eligible" for not_eligible).
    label_definitions: dict[str, str] = PydanticField(
        default_factory=dict, alias="labelDefinitions"
    )
    label_aliases: dict[str, list[str]] = PydanticField(
        default_factory=dict, alias="labelAliases"
    )
    # The label fine-tune evaluation scores F1 for. None: macro F1.
    positive_label: str | None = PydanticField(default=None, alias="positiveLabel")
    unmatched_answer: UnmatchedAnswer = PydanticField(
        default="review", alias="unmatchedAnswer"
    )
    builtin: bool = False
    created_at: datetime = PydanticField(alias="createdAt")
    updated_at: datetime = PydanticField(alias="updatedAt")
    # --- Versioning. The task row is the working copy; publishing freezes
    # its governed content (see services/task_contract.py) as a numbered
    # version that adapters, dataset versions, workflow nodes and runs pin.
    # The version this content is, when it is a published one; None for
    # a working copy that differs from every published version.
    version: int | None = None
    # Latest published version of this task (None: never published).
    published_version: int | None = PydanticField(
        default=None, alias="publishedVersion"
    )
    # sha256 of the governed content as it stands in this object.
    content_hash: str | None = PydanticField(default=None, alias="contentHash")
    # True when the working copy differs from the latest published version.
    draft: bool = False
    archived_at: datetime | None = PydanticField(default=None, alias="archivedAt")
    archived_by: str | None = PydanticField(default=None, alias="archivedBy")
    archive_reason: str | None = PydanticField(default=None, alias="archiveReason")

    model_config = {"populate_by_name": True}


class TaskTable(SQLModel, table=True):
    __tablename__ = "task"

    id: str = Field(primary_key=True)
    name: str
    description: str
    prompt_template: str = ""
    expected_output: str = ""
    node_group: str
    default_base_model: str = "llama3.1:8b"
    kind: str = "generator"
    labels: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    label_definitions: dict[str, str] = Field(
        default_factory=dict, sa_column=Column(JSON)
    )
    label_aliases: dict[str, list[str]] = Field(
        default_factory=dict, sa_column=Column(JSON)
    )
    positive_label: str | None = None
    unmatched_answer: str = "review"
    builtin: bool = False
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None
    archived_by: str | None = None
    archive_reason: str | None = None

    def to_api(self) -> Task:
        return Task(
            id=self.id,
            name=self.name,
            description=self.description,
            promptTemplate=self.prompt_template,
            expectedOutput=self.expected_output,
            nodeGroup=self.node_group,  # type: ignore[arg-type]
            defaultBaseModel=self.default_base_model,
            kind=self.kind,  # type: ignore[arg-type]
            labels=list(self.labels or []),
            labelDefinitions=dict(self.label_definitions or {}),
            labelAliases={k: list(v or []) for k, v in (self.label_aliases or {}).items()},
            positiveLabel=self.positive_label,
            unmatchedAnswer=self.unmatched_answer or "review",  # type: ignore[arg-type]
            builtin=self.builtin,
            createdAt=self.created_at,
            updatedAt=self.updated_at,
            archivedAt=self.archived_at,
            archivedBy=self.archived_by,
            archiveReason=self.archive_reason,
        )

    @classmethod
    def from_api(cls, task: Task) -> "TaskTable":
        return cls(
            id=task.id,
            name=task.name,
            description=task.description,
            prompt_template=task.prompt_template,
            expected_output=task.expected_output,
            node_group=task.node_group,
            default_base_model=task.default_base_model,
            kind=task.kind,
            labels=list(task.labels or []),
            label_definitions=dict(task.label_definitions or {}),
            label_aliases={k: list(v or []) for k, v in (task.label_aliases or {}).items()},
            positive_label=task.positive_label,
            unmatched_answer=task.unmatched_answer,
            builtin=task.builtin,
            created_at=task.created_at,
            updated_at=task.updated_at,
            archived_at=task.archived_at,
            archived_by=task.archived_by,
            archive_reason=task.archive_reason,
        )


class TaskVersion(BaseModel):
    """A published task version: frozen governed content plus who and why."""

    id: str
    task_id: str = PydanticField(alias="taskId")
    version: int
    name: str
    description: str = ""
    # The governed content exactly as hashed (task_contract.governed_content).
    content: dict
    content_hash: str = PydanticField(alias="contentHash")
    published_at: datetime = PydanticField(alias="publishedAt")
    published_by: str = PydanticField(alias="publishedBy")
    note: str = ""

    model_config = {"populate_by_name": True}


class TaskVersionTable(SQLModel, table=True):
    __tablename__ = "task_version"

    id: str = Field(primary_key=True)  # "<task id>@<version>"
    task_id: str = Field(index=True)
    version: int
    name: str
    description: str = ""
    content: dict = Field(default_factory=dict, sa_column=Column(JSON))
    content_hash: str
    published_at: datetime
    published_by: str
    note: str = ""

    def to_api(self) -> TaskVersion:
        return TaskVersion(
            id=self.id,
            taskId=self.task_id,
            version=self.version,
            name=self.name,
            description=self.description,
            content=dict(self.content or {}),
            contentHash=self.content_hash,
            publishedAt=self.published_at,
            publishedBy=self.published_by,
            note=self.note,
        )
