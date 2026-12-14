"""Static template definitions: pre-built MVP workflows ready to clone.

Each template is a factory that returns a fresh `Workflow` for a given id
and timestamp, so the registry is the single source of truth for both
seeded starter workflows and user-cloned workflows.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from app.models.workflow import (
    NodePosition,
    Workflow,
    WorkflowEdge,
    WorkflowNode,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _node(
    nid: str,
    type_: str,
    group: str,
    label: str,
    x: float,
    y: float,
    *,
    adapter_id: str | None = None,
    config: dict | None = None,
) -> WorkflowNode:
    return WorkflowNode(
        id=nid,
        type=type_,
        group=group,  # type: ignore[arg-type]
        label=label,
        position=NodePosition(x=x, y=y),
        adapterId=adapter_id,
        config=config or {},
    )


def _ai_node(
    nid: str,
    kind: str,
    label: str,
    x: float,
    y: float,
    task_id: str,
    *,
    adapter_id: str | None = None,
    output_slot: str | None = None,
) -> WorkflowNode:
    """Build a generic AI node (classifier / generator) bound to a Task.

    `output_slot` pins the run-state key the node writes to. Defaults to
    a slug of `label`; pinning explicitly means a later cosmetic rename
    won't break downstream prompt templates that read this slot.
    """
    config: dict = {"task_id": task_id}
    if output_slot:
        config["output_slot"] = output_slot
    return _node(nid, kind, "ai", label, x, y, adapter_id=adapter_id, config=config)


def mrel_eligibility(
    workflow_id: str = "wf_mrel_template",
    ts: datetime | None = None,
) -> Workflow:
    t = ts or _now()
    return Workflow(
        id=workflow_id,
        name="MREL Eligibility Assessment",
        version="0.1.0",
        description="Prospectus → Extract → Classify → Validate → Review → Output",
        nodes=[
            _node("n1", "document_handler", "documents", "Document Handler", 40, 80),
            _node("n2", "clause_extractor", "documents", "Clause Extractor", 260, 80),
            _ai_node(
                "n3", "classifier", "MREL Classifier", 480, 80,
                task_id="mrel_classifier",
                # Unbound: the seeded MREL adapter is a draft with no
                # weights, and an adapter-bound step fails closed unless
                # its adapter is validated and its weights are on disk.
                # Bind a trained, validated adapter here once you have one.
                output_slot="mrel_decision",
            ),
            _node("n4", "validator", "rules", "Validator", 700, 80),
            _node("n5", "rules_threshold", "rules", "Rules Threshold", 920, 80),
            _node("n6", "ai_confidence_filter", "rules", "AI Confidence Filter", 1140, 80),
            _node("n7", "human_review", "logic", "Human Review", 1360, 80),
            _node("n8", "decision_output", "output", "Decision Output", 1580, 80),
        ],
        edges=[
            WorkflowEdge(id="e1", source="n1", target="n2"),
            WorkflowEdge(id="e2", source="n2", target="n3"),
            WorkflowEdge(id="e3", source="n3", target="n4"),
            WorkflowEdge(id="e4", source="n4", target="n5"),
            WorkflowEdge(id="e5", source="n5", target="n6"),
            WorkflowEdge(id="e6", source="n6", target="n7"),
            WorkflowEdge(id="e7", source="n7", target="n8"),
        ],
        createdAt=t,
        updatedAt=t,
    )


def prospectus_clause_extraction(
    workflow_id: str,
    ts: datetime | None = None,
) -> Workflow:
    t = ts or _now()
    return Workflow(
        id=workflow_id,
        name="Prospectus Clause Extraction",
        version="0.1.0",
        description="Prospectus → PDF Extract → Clause Extractor → Validator → Report",
        nodes=[
            _node("n1", "document_handler", "documents", "Document Handler", 40, 80),
            _node("n2", "pdf_extractor", "documents", "PDF Extractor", 260, 80),
            _node("n3", "clause_extractor", "documents", "Clause Extractor", 480, 80),
            _node("n4", "validator", "rules", "Validator", 700, 80),
            _node("n5", "report_generator", "output", "Report Generator", 920, 80),
        ],
        edges=[
            WorkflowEdge(id="e1", source="n1", target="n2"),
            WorkflowEdge(id="e2", source="n2", target="n3"),
            WorkflowEdge(id="e3", source="n3", target="n4"),
            WorkflowEdge(id="e4", source="n4", target="n5"),
        ],
        createdAt=t,
        updatedAt=t,
    )


def instrument_classification(
    workflow_id: str,
    ts: datetime | None = None,
) -> Workflow:
    t = ts or _now()
    return Workflow(
        id=workflow_id,
        name="Instrument Classification",
        version="0.1.0",
        description="Prospectus → Extract → Instrument Classifier → Validator → Confidence → Output",
        nodes=[
            _node("n1", "document_handler", "documents", "Document Handler", 40, 80),
            _node("n2", "clause_extractor", "documents", "Clause Extractor", 260, 80),
            _ai_node(
                "n3", "classifier", "Instrument Classifier", 480, 80,
                task_id="instrument_classifier",
                output_slot="instrument_classification",
            ),
            _node("n4", "validator", "rules", "Validator", 700, 80),
            _node("n5", "rules_threshold", "rules", "Rules Threshold", 920, 80),
            _node("n6", "decision_output", "output", "Decision Output", 1140, 80),
        ],
        edges=[
            WorkflowEdge(id="e1", source="n1", target="n2"),
            WorkflowEdge(id="e2", source="n2", target="n3"),
            WorkflowEdge(id="e3", source="n3", target="n4"),
            WorkflowEdge(id="e4", source="n4", target="n5"),
            WorkflowEdge(id="e5", source="n5", target="n6"),
        ],
        createdAt=t,
        updatedAt=t,
    )


@dataclass(frozen=True)
class TemplateDef:
    id: str
    name: str
    description: str
    factory: Callable[[str, datetime | None], Workflow]


TEMPLATES: list[TemplateDef] = [
    TemplateDef(
        id="mrel_eligibility",
        name="MREL Eligibility Assessment",
        description=(
            "Classify an instrument as MREL-eligible based on prospectus clauses, "
            "subordination, and maturity."
        ),
        factory=mrel_eligibility,
    ),
    TemplateDef(
        id="prospectus_clause_extraction",
        name="Prospectus Clause Extraction",
        description=(
            "Extract relevant clauses (subordination, ranking, maturity, governing law) "
            "from a prospectus PDF."
        ),
        factory=prospectus_clause_extraction,
    ),
    TemplateDef(
        id="instrument_classification",
        name="Instrument Classification",
        description=(
            "Classify a financial instrument by type, ranking, and regulatory bucket."
        ),
        factory=instrument_classification,
    ),
]


def get_template(template_id: str) -> TemplateDef | None:
    return next((t for t in TEMPLATES if t.id == template_id), None)
