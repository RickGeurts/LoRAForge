from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

from app.models.run import TraceEntry

FineTuneStatus = Literal["queued", "running", "completed", "failed"]


class FineTuneHyperparams(BaseModel):
    epochs: int = PydanticField(default=3, ge=1, le=100)
    learning_rate: float = PydanticField(
        default=2e-4, alias="learningRate", gt=0, lt=1
    )
    batch_size: int = PydanticField(default=8, alias="batchSize", ge=1, le=512)

    model_config = {"populate_by_name": True}


class FineTuneStep(BaseModel):
    epoch: int
    accuracy: float
    f1: float
    eval_loss: float = PydanticField(alias="evalLoss")

    model_config = {"populate_by_name": True}


class TrainingPair(BaseModel):
    """One materialised (prompt, completion) example as it would be fed to
    a real LoRA trainer. We don't actually train, but we record these in
    the run so the audit trail captures *what* the run was learning from.
    """

    row_id: str | None = PydanticField(default=None, alias="rowId")
    prompt: str
    completion: str

    model_config = {"populate_by_name": True}


class FineTuneMetrics(BaseModel):
    accuracy: float | None = None
    f1: float | None = None
    eval_loss: float | None = PydanticField(default=None, alias="evalLoss")
    # Scored once, after training, on the dataset version's held-back
    # test rows. None when the version has no test set.
    test_accuracy: float | None = PydanticField(default=None, alias="testAccuracy")
    test_f1: float | None = PydanticField(default=None, alias="testF1")
    test_size: int | None = PydanticField(default=None, alias="testSize")
    notes: str | None = None
    history: list[FineTuneStep] = PydanticField(default_factory=list)

    model_config = {"populate_by_name": True}


class FineTuneRun(BaseModel):
    id: str
    dataset_id: str = PydanticField(alias="datasetId")
    # Which dataset version trained the adapter, and its content hash.
    # The hash is None when a draft was used: such an adapter is for
    # testing and can't be validated. All three are None for runs from
    # before dataset versions.
    dataset_version_id: str | None = PydanticField(default=None, alias="datasetVersionId")
    dataset_version: int | None = PydanticField(default=None, alias="datasetVersion")
    dataset_hash: str | None = PydanticField(default=None, alias="datasetHash")
    split_counts: dict[str, int] | None = PydanticField(default=None, alias="splitCounts")
    base_model: str = PydanticField(alias="baseModel")
    adapter_name: str = PydanticField(alias="adapterName")
    task_type: str = PydanticField(alias="taskType")
    hyperparams: FineTuneHyperparams
    status: FineTuneStatus
    metrics: FineTuneMetrics | None = None
    produced_adapter_id: str | None = PydanticField(
        default=None, alias="producedAdapterId"
    )
    trace: list[TraceEntry] = PydanticField(default_factory=list)
    training_pairs: list[TrainingPair] = PydanticField(
        default_factory=list, alias="trainingPairs"
    )
    progress: float = 0.0
    current_step: int = PydanticField(default=0, alias="currentStep")
    total_steps: int = PydanticField(default=0, alias="totalSteps")
    current_epoch: int = PydanticField(default=0, alias="currentEpoch")
    error: str | None = None
    started_at: datetime = PydanticField(alias="startedAt")
    finished_at: datetime | None = PydanticField(default=None, alias="finishedAt")

    model_config = {"populate_by_name": True}


class FineTuneRunCreate(BaseModel):
    dataset_id: str = PydanticField(alias="datasetId")
    # A specific version; default: the latest frozen one, else the latest
    # draft (test adapters only).
    dataset_version_id: str | None = PydanticField(default=None, alias="datasetVersionId")
    base_model: str = PydanticField(alias="baseModel")
    adapter_name: str = PydanticField(alias="adapterName")
    hyperparams: FineTuneHyperparams = PydanticField(default_factory=FineTuneHyperparams)

    model_config = {"populate_by_name": True}


class FineTuneRunTable(SQLModel, table=True):
    __tablename__ = "finetune_run"

    id: str = Field(primary_key=True)
    dataset_id: str = Field(foreign_key="dataset.id")
    dataset_version_id: str | None = Field(default=None, index=True)
    dataset_version: int | None = None
    dataset_hash: str | None = None
    split_counts: dict | None = Field(default=None, sa_column=Column(JSON))
    base_model: str
    adapter_name: str
    task_type: str
    hyperparams: dict = Field(default_factory=dict, sa_column=Column(JSON))
    status: str
    metrics: dict | None = Field(default=None, sa_column=Column(JSON))
    produced_adapter_id: str | None = None
    trace: list = Field(default_factory=list, sa_column=Column(JSON))
    training_pairs: list = Field(default_factory=list, sa_column=Column(JSON))
    progress: float = Field(default=0.0)
    current_step: int = Field(default=0)
    total_steps: int = Field(default=0)
    current_epoch: int = Field(default=0)
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None

    def to_api(self) -> FineTuneRun:
        metrics = FineTuneMetrics(**self.metrics) if self.metrics else None
        trace = [TraceEntry(**entry) for entry in (self.trace or [])]
        pairs = [TrainingPair(**p) for p in (self.training_pairs or [])]
        return FineTuneRun(
            id=self.id,
            datasetId=self.dataset_id,
            datasetVersionId=self.dataset_version_id,
            datasetVersion=self.dataset_version,
            datasetHash=self.dataset_hash,
            splitCounts=self.split_counts,
            baseModel=self.base_model,
            adapterName=self.adapter_name,
            taskType=self.task_type,
            hyperparams=FineTuneHyperparams(**self.hyperparams),
            status=self.status,  # type: ignore[arg-type]
            metrics=metrics,
            producedAdapterId=self.produced_adapter_id,
            trace=trace,
            trainingPairs=pairs,
            progress=float(self.progress or 0.0),
            currentStep=int(self.current_step or 0),
            totalSteps=int(self.total_steps or 0),
            currentEpoch=int(self.current_epoch or 0),
            error=self.error,
            startedAt=self.started_at,
            finishedAt=self.finished_at,
        )

    @classmethod
    def from_api(cls, run: FineTuneRun) -> "FineTuneRunTable":
        metrics = (
            run.metrics.model_dump(by_alias=False, mode="json")
            if run.metrics is not None
            else None
        )
        return cls(
            id=run.id,
            dataset_id=run.dataset_id,
            dataset_version_id=run.dataset_version_id,
            dataset_version=run.dataset_version,
            dataset_hash=run.dataset_hash,
            split_counts=run.split_counts,
            base_model=run.base_model,
            adapter_name=run.adapter_name,
            task_type=run.task_type,
            hyperparams=run.hyperparams.model_dump(by_alias=False, mode="json"),
            status=run.status,
            metrics=metrics,
            produced_adapter_id=run.produced_adapter_id,
            trace=[entry.model_dump(by_alias=False, mode="json") for entry in run.trace],
            training_pairs=[
                p.model_dump(by_alias=False, mode="json") for p in run.training_pairs
            ],
            progress=run.progress,
            current_step=run.current_step,
            total_steps=run.total_steps,
            current_epoch=run.current_epoch,
            error=run.error,
            started_at=run.started_at,
            finished_at=run.finished_at,
        )
