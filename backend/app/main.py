from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlmodel import Session

from app.db import engine, init_db
from app.routers import (
    adapters,
    dataset_versions,
    datasets,
    documents,
    failure_ontologies,
    finetune,
    ledger,
    ollama,
    projects,
    review_gate,
    rules,
    runs,
    tasks,
    templates,
    workflows,
)
from app.services.dataset_versions import backfill_datasets
from app.services.ledger import backfill_runs
from app.services.seed import seed_if_empty
from app.services.task_versions import backfill as backfill_tasks


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with Session(engine) as session:
        seed_if_empty(session)
        # Tasks from before versions: each becomes a published v1, so
        # dataset versions and adapters below can pin it.
        backfill_tasks(session)
        # Runs recorded before the ledger existed (and seeded runs) enter
        # the chain here, marked as backfilled.
        backfill_runs(session)
        # Datasets from before versions: their rows become a frozen v1.
        backfill_datasets(session)
    yield


app = FastAPI(
    title="LoRA Forge API",
    description="Local-first regulatory AI workflow backend",
    version="0.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(tasks.router)
app.include_router(adapters.router)
app.include_router(datasets.router)
app.include_router(dataset_versions.router)
app.include_router(documents.router)
app.include_router(workflows.router)
app.include_router(templates.router)
app.include_router(review_gate.router)
app.include_router(runs.router)
app.include_router(finetune.router)
app.include_router(ollama.router)
app.include_router(rules.router)
app.include_router(failure_ontologies.router)
app.include_router(projects.router)
app.include_router(ledger.router)


@app.get("/")
def root() -> dict[str, str]:
    return {"service": "lora-forge", "status": "ok"}
