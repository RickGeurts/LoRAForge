"""Dataset versions: what a dataset held at a point in time.

A dataset is a container; its content lives in versions. A version starts
as a *draft*: the imported source rows plus a recipe (column roles,
transforms, filters, dedup, sampling, split) that can still be edited.
Freezing applies the recipe once, stores the finished rows with their
split, hashes them together with the column roles and the task's label
set, and enters the hash in the ledger. A frozen version never changes;
editing means starting a new draft from it.

What is kept after freezing is the finished rows, not the source: the
rows are what trained an adapter, so they are what an auditor needs. The
recipe and the source file's fingerprint stay as a record of how the rows
were made (decision 1 of the dataset design review).
"""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

DatasetVersionStatus = Literal["draft", "frozen"]
SplitName = Literal["train", "validation", "test"]


class DatasetVersionSummary(BaseModel):
    """A version without its rows, for lists."""

    id: str
    dataset_id: str = PydanticField(alias="datasetId")
    version: int
    status: DatasetVersionStatus
    row_count: int = PydanticField(alias="rowCount")
    source: dict[str, Any] = PydanticField(default_factory=dict)
    content_hash: str | None = PydanticField(default=None, alias="contentHash")
    recipe_hash: str | None = PydanticField(default=None, alias="recipeHash")
    split_counts: dict[str, int] | None = PydanticField(
        default=None, alias="splitCounts"
    )
    created_at: datetime = PydanticField(alias="createdAt")
    created_by: str | None = PydanticField(default=None, alias="createdBy")
    frozen_at: datetime | None = PydanticField(default=None, alias="frozenAt")
    frozen_by: str | None = PydanticField(default=None, alias="frozenBy")
    note: str = ""

    model_config = {"populate_by_name": True}


class DatasetVersion(DatasetVersionSummary):
    """A version in full. Rows are served separately (see the rows route)."""

    recipe: dict[str, Any] = PydanticField(default_factory=dict)
    # Column names found in the source, in source order.
    columns: list[str] = PydanticField(default_factory=list)
    # Column roles and label set the hash covers (frozen versions only).
    roles: dict[str, Any] | None = None
    labels: dict[str, Any] | None = None
    # What the recipe did: funnel, excluded rows with reasons, checks.
    report: dict[str, Any] | None = None


class DatasetVersionTable(SQLModel, table=True):
    __tablename__ = "dataset_version"

    id: str = Field(primary_key=True)
    dataset_id: str = Field(index=True)
    version: int
    status: str = "draft"
    source: dict = Field(default_factory=dict, sa_column=Column(JSON))
    columns: list = Field(default_factory=list, sa_column=Column(JSON))
    # Imported rows, kept while the version is a draft and dropped on
    # freeze (the finished rows replace them).
    source_rows: list = Field(default_factory=list, sa_column=Column(JSON))
    recipe: dict = Field(default_factory=dict, sa_column=Column(JSON))
    # Finished rows; set on freeze.
    rows: list = Field(default_factory=list, sa_column=Column(JSON))
    # rowId -> "train" | "validation" | "test". None means the version
    # carries no row-level split and fine-tuning falls back to its legacy
    # 90/10 split over pairs (only backfilled versions).
    splits: dict | None = Field(default=None, sa_column=Column(JSON))
    roles: dict | None = Field(default=None, sa_column=Column(JSON))
    labels: dict | None = Field(default=None, sa_column=Column(JSON))
    report: dict | None = Field(default=None, sa_column=Column(JSON))
    content_hash: str | None = None
    recipe_hash: str | None = None
    row_count: int = 0
    created_at: datetime
    created_by: str | None = None
    frozen_at: datetime | None = None
    frozen_by: str | None = None
    note: str = ""

    def _split_counts(self) -> dict[str, int] | None:
        if self.splits is None:
            return None
        counts = {"train": 0, "validation": 0, "test": 0}
        for value in self.splits.values():
            counts[value] = counts.get(value, 0) + 1
        return counts

    def _base(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "datasetId": self.dataset_id,
            "version": self.version,
            "status": self.status,
            "rowCount": self.row_count,
            "source": dict(self.source or {}),
            "contentHash": self.content_hash,
            "recipeHash": self.recipe_hash,
            "splitCounts": self._split_counts(),
            "createdAt": self.created_at,
            "createdBy": self.created_by,
            "frozenAt": self.frozen_at,
            "frozenBy": self.frozen_by,
            "note": self.note or "",
        }

    def to_summary(self) -> DatasetVersionSummary:
        return DatasetVersionSummary(**self._base())

    def to_api(self) -> DatasetVersion:
        return DatasetVersion(
            **self._base(),
            recipe=dict(self.recipe or {}),
            columns=list(self.columns or []),
            roles=self.roles,
            labels=self.labels,
            report=self.report,
        )
