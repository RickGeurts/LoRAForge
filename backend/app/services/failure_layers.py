"""Generic and project layers of failure ontologies.

A project layer stores only its own modes. Its generic modes come from
the snapshot of the generic version it pins, so everything that reads a
tree (review tagging, node bindings, stats, the editor) goes through
`resolve()` to see both layers as one.
"""
from __future__ import annotations

from sqlmodel import Session, select

from app.models.failure_ontology import (
    FailureMode,
    FailureOntology,
    FailureOntologyTable,
    FailureOntologyVersionTable,
)


def snapshot(
    session: Session, ontology_id: str, version: str
) -> FailureOntologyVersionTable | None:
    return session.get(
        FailureOntologyVersionTable,
        FailureOntologyVersionTable.key_for(ontology_id, version),
    )


def record_version(session: Session, ontology: FailureOntology) -> None:
    """Keep a copy of this version's vocabulary (idempotent)."""
    if snapshot(session, ontology.id, ontology.version) is None:
        session.add(FailureOntologyVersionTable.from_ontology(ontology))


def inherited_modes(
    session: Session, extends_id: str | None, extends_version: str | None
) -> list[FailureMode]:
    if not extends_id or not extends_version:
        return []
    snap = snapshot(session, extends_id, extends_version)
    return snap.modes_api() if snap is not None else []


def layers_extending(session: Session, ontology_id: str) -> list[FailureOntologyTable]:
    return list(
        session.exec(
            select(FailureOntologyTable).where(
                FailureOntologyTable.extends_id == ontology_id
            )
        ).all()
    )


def resolve(session: Session, row: FailureOntologyTable) -> FailureOntology:
    """The ontology as the API shows it: own modes plus the read-only
    generic modes of the pinned version."""
    o = row.to_api()
    o.inherited_modes = [
        m.model_copy(update={"position": o.inherited_layout.get(m.id)})
        for m in inherited_modes(session, o.extends_id, o.extends_version)
    ]
    if o.extends_id:
        base = session.get(FailureOntologyTable, o.extends_id)
        o.extends_latest_version = base.version if base is not None else None
    o.extended_by = sorted(r.id for r in layers_extending(session, o.id))
    return o


def resolve_id(session: Session, ontology_id: str) -> FailureOntology | None:
    row = session.get(FailureOntologyTable, ontology_id)
    return resolve(session, row) if row is not None else None


def effective_at(
    session: Session, ontology_id: str, version: str
) -> FailureOntology | None:
    """The whole tree (both layers) of a past version, from snapshots.

    None when that version predates snapshots and is no longer current.
    """
    snap = snapshot(session, ontology_id, version)
    if snap is None:
        return None
    modes = [
        *inherited_modes(session, snap.extends_id, snap.extends_version),
        *snap.modes_api(),
    ]
    return FailureOntology(
        id=ontology_id,
        name=snap.name,
        description=snap.description,
        version=version,
        extendsId=snap.extends_id,
        extendsVersion=snap.extends_version,
        modes=modes,
        createdAt=snap.created_at,
        updatedAt=snap.created_at,
    )
