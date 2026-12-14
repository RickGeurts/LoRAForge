"""Audit-record integrity: canonical hashing and the exportable record.

Three jobs:

1. **Hashing.** `sha256_text` / `sha256_bytes` fingerprint the things an
   audit needs to pin down but shouldn't store in full — document bytes,
   prompt templates, rendered prompts.
2. **Record hash.** `record_hash` folds a run's immutable content into one
   digest, stored on the row when the run is written. Recomputing it later
   and finding a mismatch means the stored record was altered after the
   fact — the trail is tamper-evident rather than merely tamper-averse.
3. **Export.** `build_package` assembles the self-contained audit record
   (workflow as executed, every step, the review, the integrity verdict),
   and `render_markdown` renders it for an IRT case file.

Canonicalisation matters: the digest is taken over JSON with sorted keys
and no insignificant whitespace, so two semantically identical records
hash identically regardless of dict ordering.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from app.models.run import Run, TraceEntry
from app.models.workflow import Workflow

# Bumped when the shape of the exported package changes, so a record
# exported today is still interpretable against a future reader.
AUDIT_SCHEMA_VERSION = "1.2"


def canonical_json(payload: Any) -> str:
    """Deterministic JSON: sorted keys, tight separators, no NaN."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_json_default,
    )


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return iso_utc(value)
    raise TypeError(f"not JSON-serialisable for audit: {type(value).__name__}")


def iso_utc(value: datetime) -> str:
    """ISO-8601 in UTC, whether or not the value carries a timezone.

    SQLite has no timezone type: a datetime written as aware comes back
    naive. Hashing `.isoformat()` directly therefore made every record
    fail verification the moment it was read back from the database —
    the record was intact and the digest said otherwise. Everything that
    feeds the hash is normalised here instead.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def short(digest: str | None, length: int = 12) -> str:
    """First `length` hex chars — enough to cite in prose or a UI chip."""
    return (digest or "")[:length]


def _run_core(run: Run) -> dict[str, Any]:
    """The part of a run that must not change once written.

    Deliberately excludes `status` and `finishedAt`: a parked run's status
    legitimately changes when a reviewer resumes it, and the rewritten
    record is re-hashed at that point. Everything here is evidence —
    inputs, the graph that ran, each step, the decision, the sign-off.
    """
    core: dict[str, Any] = {
        "id": run.id,
        "workflowId": run.workflow_id,
        "workflowVersion": run.workflow_version,
        "workflowSnapshot": (
            run.workflow_snapshot.model_dump(by_alias=True, mode="json")
            if run.workflow_snapshot is not None
            else None
        ),
        "inputs": run.inputs,
        "trace": [e.model_dump(by_alias=True, mode="json") for e in run.trace],
        "output": (
            run.output.model_dump(by_alias=True, mode="json")
            if run.output is not None
            else None
        ),
        "review": (
            run.review.model_dump(by_alias=True, mode="json")
            if run.review is not None
            else None
        ),
        "startedAt": iso_utc(run.started_at),
    }
    # Added with projects. Omitted when unset so records written before
    # projects existed hash exactly as they did.
    if run.project_id is not None:
        core["projectId"] = run.project_id
    # Same rule for maker-checker and run purpose: omitted when absent or
    # at the default, so earlier records keep their hashes.
    if run.initiator is not None:
        core["initiator"] = run.initiator
    if run.purpose != "decision":
        core["purpose"] = run.purpose
    return core


def record_hash(run: Run) -> str:
    """sha256 over the run's canonical immutable content."""
    return sha256_text(canonical_json(_run_core(run)))


def verify(run: Run) -> dict[str, Any]:
    """Recompute the record hash and compare it to the stored one.

    `verified` is None when the run predates record hashing — unknown is
    not the same as failed, and an audit record shouldn't claim otherwise.
    """
    computed = record_hash(run)
    stored = run.record_hash
    if not stored:
        return {
            "algorithm": "sha256",
            "computedHash": computed,
            "storedHash": None,
            "verified": None,
            "note": (
                "This run was recorded before integrity hashing was "
                "introduced, so its contents cannot be verified."
            ),
        }
    ok = stored == computed
    return {
        "algorithm": "sha256",
        "computedHash": computed,
        "storedHash": stored,
        "verified": ok,
        "note": (
            "Stored record matches its hash — contents unaltered since "
            "the run was written."
            if ok
            else (
                "MISMATCH: the stored record does not match its hash. The "
                "run's contents were altered after it was written and this "
                "record must not be relied on."
            )
        ),
    }


def synthetic_steps(trace: list[TraceEntry]) -> list[TraceEntry]:
    return [entry for entry in trace if entry.synthetic]


def _reliability(run: Run) -> dict[str, Any]:
    """Whether this record can carry regulatory weight, and why not.

    Separate from hash integrity: a record can be perfectly unaltered and
    still be worthless because no model ran and the steps are placeholders.
    """
    synthetic = synthetic_steps(run.trace)
    ai_synthetic = [e for e in synthetic if e.group == "ai"]
    model_steps = [e for e in run.trace if e.model]
    reasons: list[str] = []
    if ai_synthetic:
        reasons.append(
            f"{len(ai_synthetic)} AI step(s) produced placeholder output "
            "because no model executed."
        )
    if synthetic and not ai_synthetic:
        reasons.append(
            f"{len(synthetic)} step(s) are unimplemented placeholders."
        )
    if run.status == "awaiting_review":
        reasons.append("The run is parked at human review and has no decision.")
    blocked = [e for e in run.trace if (e.evidence or {}).get("blocked")]
    if blocked:
        reasons.append(
            f"The run stopped at step {blocked[-1].label!r}: "
            f"{blocked[-1].evidence['blocked']}"  # type: ignore[index]
        )
    if run.purpose == "test":
        reasons.append(
            "This was a test run. It may use adapters nobody has validated "
            "and is not a decision record."
        )
    if run.voided_at is not None:
        reasons.append(
            f"The run was voided by {run.voided_by}: {run.void_reason}"
        )
    if run.review is None and any(
        e.node_type == "human_review" for e in run.trace
    ):
        reasons.append("A human review step was reached but not signed off.")
    four_eyes: dict[str, Any] = {
        "initiator": run.initiator,
        "reviewer": run.review.reviewer if run.review else None,
    }
    if run.review is None:
        four_eyes["shown"] = None
        four_eyes["note"] = "No review has been signed."
    elif run.initiator is None:
        four_eyes["shown"] = False
        four_eyes["note"] = (
            "The run predates recording who started it, so it cannot be "
            "shown that the reviewer was a different person."
        )
        reasons.append(four_eyes["note"])
    else:
        four_eyes["shown"] = True
        four_eyes["note"] = "Started and signed off by different people."
    return {
        "fourEyes": four_eyes,
        "modelBackedSteps": len(model_steps),
        "syntheticSteps": len(synthetic),
        "syntheticNodeIds": [e.node_id for e in synthetic],
        # A record is only an assessment if every step that claims to have
        # reasoned actually did.
        "assessmentGrade": not reasons,
        "caveats": reasons,
    }


def build_package(
    run: Run,
    *,
    current_workflow: Workflow | None = None,
    adapters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the self-contained audit record for a run.

    `current_workflow` is the workflow as it stands *now* — compared against
    the snapshot so the record says plainly whether the workflow has been
    edited since this run, which is the question an auditor asks first.
    `adapters` is the live registry, used to attach full provenance for
    each adapter the run cited.
    """
    adapters = adapters or {}
    snapshot = run.workflow_snapshot

    drift: dict[str, Any]
    if snapshot is None:
        drift = {
            "comparable": False,
            "note": (
                "No workflow snapshot was stored for this run, so the graph "
                "that executed cannot be reconstructed."
            ),
        }
    elif current_workflow is None:
        drift = {
            "comparable": False,
            "note": "The workflow has since been deleted.",
        }
    else:
        executed = snapshot.graph_hash
        current = workflow_graph_hash(current_workflow)
        drift = {
            "comparable": True,
            "executedGraphHash": executed,
            "currentGraphHash": current,
            "unchanged": executed == current,
            "note": (
                "The workflow is unchanged since this run."
                if executed == current
                else (
                    "The workflow has been edited since this run. The graph "
                    "recorded here, not the current one, is what produced "
                    "this decision."
                )
            ),
        }

    cited_adapters = []
    seen: set[str] = set()
    for entry in run.trace:
        if not entry.adapter_id or entry.adapter_id in seen:
            continue
        seen.add(entry.adapter_id)
        live = adapters.get(entry.adapter_id)
        cited_adapters.append(
            {
                "adapterId": entry.adapter_id,
                "versionAtRun": entry.adapter_version,
                "stillInRegistry": live is not None,
                "currentVersion": getattr(live, "version", None),
                "baseModel": getattr(live, "base_model", None),
                "taskType": getattr(live, "task_type", None),
                "status": getattr(live, "status", None),
                "trainingDataSummary": getattr(live, "training_data_summary", None),
            }
        )

    return {
        "auditSchemaVersion": AUDIT_SCHEMA_VERSION,
        "exportedAt": iso_utc(datetime.now(timezone.utc)),
        "run": {
            "id": run.id,
            "status": run.status,
            "startedAt": iso_utc(run.started_at),
            "finishedAt": (
                iso_utc(run.finished_at) if run.finished_at else None
            ),
            "inputs": run.inputs,
            # Frozen at run time; null for runs recorded before projects.
            "projectId": run.project_id,
            "initiator": run.initiator,
            "purpose": run.purpose,
            "voided": (
                {
                    "at": iso_utc(run.voided_at),
                    "by": run.voided_by,
                    "reason": run.void_reason,
                }
                if run.voided_at is not None
                else None
            ),
        },
        "integrity": verify(run),
        "reliability": _reliability(run),
        "workflow": {
            "id": run.workflow_id,
            "versionAtRun": run.workflow_version,
            "snapshot": (
                snapshot.model_dump(by_alias=True, mode="json")
                if snapshot is not None
                else None
            ),
            "drift": drift,
        },
        "adapters": cited_adapters,
        "decision": (
            run.output.model_dump(by_alias=True, mode="json")
            if run.output is not None
            else None
        ),
        "review": (
            run.review.model_dump(by_alias=True, mode="json")
            if run.review is not None
            else None
        ),
        "trace": [e.model_dump(by_alias=True, mode="json") for e in run.trace],
    }


def workflow_graph_hash(workflow: Workflow) -> str:
    """Fingerprint a workflow's executable content.

    Node positions are cosmetic and excluded: dragging a node across the
    canvas must not read as a change to what the workflow does.
    """
    payload = {
        "version": workflow.version,
        "nodes": sorted(
            (
                {
                    "id": n.id,
                    "type": n.type,
                    "group": n.group,
                    "label": n.label,
                    "config": n.config or {},
                    "adapterId": n.adapter_id,
                }
                for n in workflow.nodes
            ),
            key=lambda n: n["id"],
        ),
        "edges": sorted(
            ({"source": e.source, "target": e.target} for e in workflow.edges),
            key=lambda e: (e["source"], e["target"]),
        ),
    }
    return sha256_text(canonical_json(payload))


def _fmt_ts(iso: str | None) -> str:
    if not iso:
        return "—"
    return iso.replace("T", " ").split(".")[0] + " UTC"


def render_markdown(package: dict[str, Any]) -> str:
    """Render an audit package as a case-file note.

    Written for a human reader who has to defend the decision: what was
    decided, on what evidence, by which model and adapter, signed off by
    whom, and whether the record can be trusted at all.
    """
    run = package["run"]
    integrity = package["integrity"]
    reliability = package["reliability"]
    workflow = package["workflow"]
    decision = package.get("decision")
    review = package.get("review")

    lines: list[str] = []
    lines.append(f"# Audit record — run `{run['id']}`")
    lines.append("")
    lines.append(f"- **Status**: {run['status']}")
    lines.append(f"- **Started**: {_fmt_ts(run['startedAt'])}")
    lines.append(f"- **Finished**: {_fmt_ts(run['finishedAt'])}")
    lines.append(
        f"- **Workflow**: `{workflow['id']}` v{workflow['versionAtRun']}"
    )
    if run.get("projectId"):
        lines.append(f"- **Project**: `{run['projectId']}`")
    if run.get("initiator"):
        lines.append(f"- **Started by**: {run['initiator']}")
    if run.get("purpose") == "test":
        lines.append("- **Purpose**: test run (not a decision record)")
    if run.get("voided"):
        v = run["voided"]
        lines.append(
            f"- **VOIDED** {_fmt_ts(v['at'])} by {v['by']}: {v['reason']}"
        )
    lines.append(f"- **Exported**: {_fmt_ts(package['exportedAt'])}")
    lines.append("")

    lines.append("## Record integrity")
    lines.append("")
    verified = integrity["verified"]
    mark = {True: "VERIFIED", False: "FAILED", None: "UNKNOWN"}[verified]
    lines.append(f"**{mark}** — {integrity['note']}")
    lines.append("")
    lines.append(f"- Algorithm: {integrity['algorithm']}")
    lines.append(f"- Stored hash: `{integrity['storedHash'] or '—'}`")
    lines.append(f"- Recomputed: `{integrity['computedHash']}`")
    lines.append("")
    led = integrity.get("ledger")
    if led:
        lines.append("### Ledger")
        lines.append("")
        lines.append(led["note"])
        lines.append("")
        for e in led["entries"]:
            lines.append(
                f"- #{e['seq']} {e['event']} by {e['actor']}, "
                f"{_fmt_ts(e['at'])}: `{short(e['subjectHash'])}`"
                + (f" ({e['note']})" if e.get("note") else "")
            )
        chain = led["chain"]
        lines.append(
            f"- Chain: {'intact' if chain['verified'] else 'BROKEN'}, "
            f"{chain['entries']} entries. {chain['note']}"
        )
        head = led["head"]
        lines.append(
            f"- Chain head at export: #{head['seq']} `{head['entryHash']}`. "
            "File this value outside LoRA Forge to anchor this export."
        )
        lines.append("")

    lines.append("## Reliability")
    lines.append("")
    if reliability["assessmentGrade"]:
        lines.append(
            "Every step in this run was executed by the component it claims. "
            "The record carries assessment weight."
        )
    else:
        lines.append(
            "**This record is not an assessment.** It must not be relied on "
            "as a regulatory conclusion:"
        )
        lines.append("")
        for caveat in reliability["caveats"]:
            lines.append(f"- {caveat}")
    lines.append("")
    lines.append(
        f"- Model-backed steps: {reliability['modelBackedSteps']}"
        f" · placeholder steps: {reliability['syntheticSteps']}"
    )
    lines.append("")

    lines.append("## Decision")
    lines.append("")
    if decision is None:
        lines.append("No decision was produced.")
    else:
        lines.append(f"**{decision['decision']}**")
        lines.append("")
        lines.append(
            f"- Confidence: {decision['confidence']:.2f}"
            if decision.get("confidence") is not None
            else "- Confidence: not computed"
        )
        lines.append(f"- Adapter version: `{decision['adapterVersion']}`")
        lines.append(f"- Workflow version: `{decision['workflowVersion']}`")
        lines.append(f"- Timestamp: {_fmt_ts(decision['timestamp'])}")
        lines.append("")
        lines.append("**Sources cited**")
        lines.append("")
        sources = decision.get("sources") or []
        if sources:
            for src in sources:
                lines.append(f"- {src}")
        else:
            lines.append("- None. No step produced a citable source anchor.")
        lines.append("")
        lines.append("**Explanation**")
        lines.append("")
        lines.append(decision["explanation"] or "—")
    lines.append("")

    lines.append("## Workflow as executed")
    lines.append("")
    lines.append(workflow["drift"]["note"])
    snapshot = workflow.get("snapshot")
    if snapshot:
        lines.append("")
        lines.append(f"- Graph hash: `{snapshot['graphHash']}`")
        lines.append(f"- Name: {snapshot['name']}")
        lines.append("")
        lines.append("| Node | Type | Group | Adapter |")
        lines.append("| --- | --- | --- | --- |")
        for node in snapshot["nodes"]:
            lines.append(
                f"| {node['label']} | `{node['type']}` | {node['group']} | "
                f"{node.get('adapterId') or '—'} |"
            )
    lines.append("")

    if package["adapters"]:
        lines.append("## Adapters cited")
        lines.append("")
        lines.append("| Adapter | Version at run | Still registered | Base model |")
        lines.append("| --- | --- | --- | --- |")
        for a in package["adapters"]:
            lines.append(
                f"| `{a['adapterId']}` | {a['versionAtRun'] or '—'} | "
                f"{'yes' if a['stillInRegistry'] else 'NO — deleted'} | "
                f"{a['baseModel'] or '—'} |"
            )
        lines.append("")

    if review:
        lines.append("## Human review")
        lines.append("")
        lines.append(f"- Decision: **{review['decision']}**")
        lines.append(f"- Reviewer: {review['reviewer']}")
        lines.append(f"- At node: {review['nodeLabel']}")
        lines.append(f"- Reviewed at: {_fmt_ts(review['reviewedAt'])}")
        lines.append(f"- Note: {review['note'] or '—'}")
        tags = review.get("failureTags") or []
        if tags:
            lines.append("- Failure modes tagged by the reviewer:")
            for tag in tags:
                path = " → ".join(tag.get("modePath") or [tag["modeLabel"]])
                base = (
                    f" on generic `{tag['baseOntologyId']}` v{tag['baseOntologyVersion']}"
                    if tag.get("baseOntologyId")
                    else ""
                )
                lines.append(
                    f"  - {tag['nodeLabel']}: {path} "
                    f"(ontology `{tag['ontologyId']}` v{tag['ontologyVersion']}{base})"
                )
        lines.extend(_review_gate_lines(review))
        lines.append("")

    lines.append("## Execution trail")
    lines.append("")
    for i, entry in enumerate(package["trace"], start=1):
        flag = " — PLACEHOLDER, NOT MODEL OUTPUT" if entry.get("synthetic") else ""
        lines.append(
            f"### {i}. {entry['label']} (`{entry['nodeType']}`)"
            f" — {entry['status']}{flag}"
        )
        lines.append("")
        lines.append(f"- Started: {_fmt_ts(entry['startedAt'])}")
        if entry.get("model"):
            lines.append(f"- Model: `{entry['model']}`")
        if entry.get("adapterId"):
            lines.append(
                f"- Adapter: `{entry['adapterId']}` v{entry.get('adapterVersion')}"
            )
        if entry.get("totalTokens") is not None:
            lines.append(f"- Tokens: {entry['totalTokens']}")
        if entry.get("taskId"):
            lines.append(
                f"- Task: `{entry['taskId']}` "
                f"(template sha256 `{short(entry.get('taskTemplateHash'))}`)"
            )
        if entry.get("promptHash"):
            lines.append(f"- Prompt sha256: `{entry['promptHash']}`")
        lines.append("")
        lines.append("**Output**")
        lines.append("")
        lines.append("```")
        lines.append(entry["summary"])
        lines.append("```")
        lines.append("")
        if entry.get("prompt"):
            lines.append("<details><summary>Prompt as sent</summary>")
            lines.append("")
            lines.append("```")
            lines.append(entry["prompt"])
            lines.append("```")
            lines.append("")
            lines.append("</details>")
            lines.append("")
        evidence = entry.get("evidence")
        if evidence:
            lines.append("**Evidence**")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(evidence, indent=2, ensure_ascii=False))
            lines.append("```")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _answer_text(entry: dict[str, Any]) -> str:
    if entry.get("answerText"):
        return "; ".join(str(x) for x in entry["answerText"])
    answer = entry.get("answer")
    if answer in (None, "", [], {}):
        return "(no answer)"
    if isinstance(answer, dict):
        return ", ".join(f"{k}: {v}" for k, v in answer.items())
    if isinstance(answer, list):
        return ", ".join(str(x) for x in answer)
    return str(answer)


def _review_gate_lines(review: dict[str, Any]) -> list[str]:
    """The review gate form's answers, as the reviewer gave them."""
    form = review.get("form")
    if not form:
        return []
    out = [
        f"- Review form: `{form.get('id')}` v{form.get('version')} "
        f"(sha256 `{short(form.get('sha256'))}`)"
    ]
    override = review.get("override")
    if override:
        out.append(
            f"- **Decision changed by the reviewer**: {override.get('aiDecision') or '—'} "
            f"→ {override.get('finalDecision')}. Justification: {override.get('justification') or '—'}"
        )
    responses = review.get("responses") or []
    if responses:
        out.append("- Answers:")
        for r in responses:
            line = f"  - {r.get('label')}: {_answer_text(r)}"
            if r.get("reason"):
                line += f" (reason: {r['reason']})"
            out.append(line)
    for item in review.get("shownBecause") or []:
        out.append(f"- `{item.get('componentId')}` was shown because {item.get('condition')}")
    judgements = review.get("clauseJudgements") or []
    if judgements:
        out.append("- Clauses judged in the document:")
        for j in judgements:
            verdict = j.get("verdict")
            if verdict == "relabel":
                verdict = f"relabel {j.get('label')} → {j.get('newLabel')}"
            line = f"  - {j.get('anchor') or j.get('index')} ({j.get('label')}): {verdict}"
            if j.get("note"):
                line += f" ({j['note']})"
            out.append(line)
    added = review.get("addedClauses") or []
    if added:
        out.append("- Clauses the reviewer added:")
        for a in added:
            out.append(
                f"  - {a.get('label')} in {a.get('filename')} at {a.get('start')}–{a.get('end')} "
                f"(sha256 `{short(a.get('textSha256'))}`)"
            )
    return out
