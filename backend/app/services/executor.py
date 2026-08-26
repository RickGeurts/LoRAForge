"""Workflow executor.

Walks the workflow's nodes in topological order, emits a per-node trace
entry, and synthesises a final RunOutput. AI-group nodes call Ollama
when it's reachable so the trace records real model+token usage; on any
failure (Ollama down, slow, error response) the node falls back to a
deterministic mock summary so runs always finish.

Decision and confidence remain rule-based for now: free-form LLM output
isn't a regulatory decision source — it's an audit-relevant intermediate.
"""
from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from pathlib import Path

from app.models.adapter import Adapter
from app.models.run import (
    ReviewRecord,
    RunOutput,
    TraceArtifact,
    TraceEntry,
    TraceStatus,
)
from app.models.task import Task
from app.models.workflow import Workflow, WorkflowNode
from app.services import (
    clause_extractor,
    document_loader,
    ollama_client,
    rule_engine,
    transformer,
)

_NODE_STEP_MS = 30
_FALLBACK_ADAPTER_VERSION = "0.1.0"


@dataclass
class PendingReview:
    """Everything needed to resume a run parked at a Human Review node.

    `state` is the live run state at the moment of the pause — it has to
    persist, because re-deriving it would mean re-running every upstream
    AI call, which is both expensive and non-reproducible (and so worse
    than useless for an audit trail).
    """

    node_id: str
    node_label: str
    state: dict[str, Any]
    cursor: datetime
    next_index: int

    def to_json(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "node_label": self.node_label,
            "state": self.state,
            "cursor": self.cursor.isoformat(),
            "next_index": self.next_index,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "PendingReview":
        return cls(
            node_id=data["node_id"],
            node_label=data["node_label"],
            state=dict(data.get("state") or {}),
            cursor=datetime.fromisoformat(data["cursor"]),
            next_index=int(data["next_index"]),
        )


@dataclass
class ResumeState:
    """A paused run plus the decision that unparks it."""

    pending: PendingReview
    trace: list[TraceEntry]
    review: ReviewRecord


@dataclass
class ExecutionResult:
    """Outcome of one execution attempt (initial or resumed).

    `output` is None while `status == "awaiting_review"` — a parked run
    has no decision yet, and inventing one would put an unreviewed
    verdict into the audit record.
    """

    status: str
    output: RunOutput | None
    trace: list[TraceEntry]
    finished_at: datetime
    pending: PendingReview | None = field(default=None)
_AI_SYSTEM_PROMPT = (
    "You are a regulatory analysis assistant for bank resolution workflows. "
    "Be concise and factual. Reply in 1-2 short sentences. Do not speculate."
)
# When the rendered prompt would push past a small-model context window,
# we map-reduce: chunk `document_text`, run the prompt per chunk, concat
# the results. ~24K chars ≈ 6K tokens, well under any modern model's
# context and small enough that even a 3-8B base model engages with the
# whole chunk instead of refusing.
_AI_INPUT_CHAR_BUDGET = 24_000
# Overlap so a clause that straddles a chunk boundary still appears in
# one chunk's window in full.
_AI_CHUNK_OVERLAP = 1_000

# Output slots for the deterministic node types. Generic AI nodes
# (classifier / generator) compute their slot per-node from the user's
# label / explicit override — see _resolve_ai_output_slot.
_OUTPUT_SLOTS: dict[str, str] = {
    "clause_extractor": "clauses",
    "pdf_extractor": "pdf_text",
    "validator": "validation_result",
}

_AI_GENERIC_TYPES: frozenset[str] = frozenset({"classifier", "generator"})


def _slugify_slot(text: str) -> str:
    """Lowercase, ascii-safe identifier suitable as a state-dict key."""
    cleaned = re.sub(r"[^a-z0-9_]+", "_", (text or "").lower()).strip("_")
    return cleaned


def _resolve_ai_output_slot(node: WorkflowNode) -> str:
    """Pick the run-state slot a generic AI node should write into.

    Priority: explicit `config.output_slot` → slugified label → node id.
    Letting users pin an explicit slot means renaming a node for
    cosmetics doesn't break downstream prompt templates.
    """
    config = node.config or {}
    explicit = config.get("output_slot")
    if isinstance(explicit, str) and explicit.strip():
        return _slugify_slot(explicit) or node.id
    slug = _slugify_slot(node.label)
    return slug or node.id


def _load_documents(
    node: WorkflowNode, inputs: dict[str, Any]
) -> tuple[str | None, list[document_loader.LoadedDocument], str | None]:
    """Load documents from the node's configured path.

    With `config.filename` set, loads only that one file — useful when the
    folder holds multiple prospectuses but the workflow should process one
    at a time. Without it, loads every supported file in the folder.

    Returns (path, documents, error). `documents` is empty on error.
    """
    config = node.config or {}
    path = (config.get("path") or inputs.get("document_path") or "").strip()
    filename = str(config.get("filename") or "").strip()
    if not path:
        return None, [], "no path configured"
    try:
        if filename:
            text = document_loader.read_file(path, filename)
            docs = [document_loader.LoadedDocument(filename=filename, text=text)]
        else:
            docs = document_loader.read_all_files(path)
    except document_loader.DocumentLoaderError as exc:
        return path, [], str(exc)
    if not docs:
        return path, [], f"no readable documents in {path}"
    return path, docs, None


def _concat_documents(docs: list[document_loader.LoadedDocument]) -> str:
    """Join all loaded files into one text blob with filename headers.

    Downstream prompt templates that reference {document_text} see a
    single string; the clause extractor still attributes findings per
    file via state["documents"].
    """
    return "\n\n".join(
        f"=== {d.filename} ===\n{d.text}".rstrip() for d in docs
    )



class _PermissiveInputs(dict):
    """format_map dict that returns "" for missing keys.

    Lets users write prompts with placeholders that may not be in the
    runtime inputs (e.g. {clause}) without blowing up the run.
    """

    def __missing__(self, key: str) -> str:  # type: ignore[override]
        return ""


def _strip_adapter_prefix(summary: str) -> str:
    """Drop the leading '[adapter ...] ' that AI-node summaries carry."""
    if summary.startswith("[") and "] " in summary:
        return summary.split("] ", 1)[1]
    return summary


def _topological_order(workflow: Workflow) -> list[WorkflowNode]:
    by_id = {n.id: n for n in workflow.nodes}
    indegree: dict[str, int] = defaultdict(int)
    adj: dict[str, list[str]] = defaultdict(list)
    for n in workflow.nodes:
        indegree[n.id] = indegree.get(n.id, 0)
    for e in workflow.edges:
        if e.source in by_id and e.target in by_id:
            adj[e.source].append(e.target)
            indegree[e.target] += 1

    queue: deque[str] = deque(
        n.id for n in workflow.nodes if indegree[n.id] == 0
    )
    ordered: list[WorkflowNode] = []
    seen: set[str] = set()
    while queue:
        nid = queue.popleft()
        if nid in seen:
            continue
        seen.add(nid)
        ordered.append(by_id[nid])
        for nxt in adj[nid]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    # Cycle leftovers — append in insertion order so the run still produces
    # a trace; validation should have caught this on the client.
    if len(ordered) != len(workflow.nodes):
        for n in workflow.nodes:
            if n.id not in seen:
                ordered.append(n)
    return ordered


def _mock_summary(node: WorkflowNode, inputs: dict[str, Any]) -> tuple[TraceStatus, str]:
    doc = inputs.get("document") or "input document"
    summaries: dict[str, tuple[TraceStatus, str]] = {
        "document_handler": ("ok", f"Loaded document '{doc}'."),
        "pdf_extractor": ("ok", "Extracted 24 pages of text."),
        "clause_extractor": (
            "ok",
            "Found 3 clauses: subordination (§4.2), ranking (§5.1), maturity (§6.1).",
        ),
        "classifier": ("ok", "Classified (mock — Ollama unavailable)."),
        "generator": ("ok", "Generated text (mock — Ollama unavailable)."),
        "validator": ("ok", "Checked 5 regulatory rules — all passed."),
        "rules_threshold": ("ok", "Validation 0.87 ≥ threshold 0.80 → passed."),
        "ai_confidence_filter": ("ok", "AI probe unavailable (mock)."),
        "router": ("ok", "Routed to standard review branch."),
        # human_review never reaches here — the executor parks the run at
        # that node and returns before the mock fallback.
        "decision_output": ("ok", "Emitted decision payload."),
        "report_generator": ("ok", "Generated 1-page summary report."),
    }
    return summaries.get(node.type, ("ok", f"Executed {node.type}."))


def _run_hf_node(
    node: WorkflowNode,
    inputs: dict[str, Any],
    adapter: Adapter,
    task: Task | None,
) -> tuple[TraceStatus, str, str | None, int | None, int | None]:
    """Run inference against the adapter's local LoRA weights via HF.

    Returns (status, summary, model, total_tokens, latency_ms). On any
    failure (missing weights, load error, generation error) falls back to
    the mock summary with a 'warn' status — runs always finish.

    `inputs` is the live state dict — it includes whatever previous nodes
    put there (prospectus_text, clauses, etc.).
    """
    template = task.prompt_template if task else ""
    if not template:
        status, summary = _mock_summary(node, inputs)
        return status, summary, None, None, None

    format_inputs = _PermissiveInputs(inputs)
    format_inputs.setdefault("document", "the input document")
    prompt = template.format_map(format_inputs)

    from app.services import hf_inference

    result = hf_inference.generate(
        prompt=prompt,
        base_model=adapter.base_model,
        weights_path=adapter.weights_path or "",
    )

    prefix = f"[adapter {adapter.id} v{adapter.version} (LoRA on local weights)] "
    if result.error:
        _, mock = _mock_summary(node, inputs)
        return (
            "warn",
            f"[LoRA inference failed: {result.error}] " + mock,
            None,
            None,
            None,
        )

    return (
        "ok",
        prefix + result.response,
        result.model,
        result.total_tokens,
        result.latency_ms,
    )


def _run_ai_node(
    node: WorkflowNode,
    inputs: dict[str, Any],
    model: str | None,
    task: Task | None,
    *,
    prefix: str = "",
) -> tuple[TraceStatus, str, str | None, int | None, int | None]:
    """Call Ollama for AI nodes, falling back to the mock summary on failure.

    When the prompt template references {document_text} and the document
    is larger than the chunk budget, dispatches to a map-reduce pass so
    the model engages with each chunk separately instead of refusing on
    a wall-of-text input.

    `task` is the resolved Task for this node (its prompt template is the
    source of truth). `prefix` lets the caller prepend a short note (e.g.
    base-model fallback warning) to the rendered summary. Returns
    (status, summary, model, total_tokens, latency_ms).
    """
    template = task.prompt_template if task else ""
    if not template:
        status, summary = _mock_summary(node, inputs)
        return status, prefix + summary, None, None, None

    chunk_chars, overlap = _chunk_params(node)
    doc_text = str(inputs.get("document_text") or "")
    if "{document_text}" in template and len(doc_text) > chunk_chars:
        return _run_ai_node_chunked(
            node, inputs, model, task,
            prefix=prefix, chunk_chars=chunk_chars, overlap=overlap,
        )

    format_inputs = _PermissiveInputs(inputs)
    format_inputs.setdefault("document", "the input document")
    prompt = template.format_map(format_inputs)
    result = ollama_client.generate(prompt, system=_AI_SYSTEM_PROMPT, model=model)

    if result.stub or not result.response:
        status, summary = _mock_summary(node, inputs)
        return status, prefix + summary, None, None, None

    return (
        "ok",
        prefix + result.response,
        result.model,
        result.total_tokens,
        result.latency_ms,
    )


def _chunk_params(node: WorkflowNode) -> tuple[int, int]:
    """Per-node chunk size + overlap with sensible defaults.

    Lets a power user override on a node-by-node basis via config without
    needing a default UI surface.
    """
    config = node.config or {}
    raw_chars = config.get("chunk_chars")
    raw_overlap = config.get("chunk_overlap")
    chunk_chars = _AI_INPUT_CHAR_BUDGET
    overlap = _AI_CHUNK_OVERLAP
    try:
        if raw_chars is not None:
            chunk_chars = max(2_000, int(raw_chars))
    except (TypeError, ValueError):
        pass
    try:
        if raw_overlap is not None:
            overlap = max(0, int(raw_overlap))
    except (TypeError, ValueError):
        pass
    overlap = min(overlap, chunk_chars // 2)  # safety: never overlap more than half
    return chunk_chars, overlap


def _split_document_text(text: str, chunk_chars: int, overlap: int) -> list[str]:
    """Sliding-window chunker. Returns the original text in one piece if
    it already fits."""
    if len(text) <= chunk_chars:
        return [text]
    step = max(1, chunk_chars - overlap)
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + chunk_chars, len(text))
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start += step
    return chunks


def _run_ai_node_chunked(
    node: WorkflowNode,
    inputs: dict[str, Any],
    model: str | None,
    task: Task | None,
    *,
    prefix: str = "",
    chunk_chars: int,
    overlap: int,
) -> tuple[TraceStatus, str, str | None, int | None, int | None]:
    """Map-reduce a {document_text}-templated prompt over chunks.

    Runs the prompt against each chunk sequentially (parallel doesn't help
    a single local Ollama process), concatenates the per-chunk responses
    with chunk markers so downstream nodes / the user can see which chunk
    produced which extraction.
    """
    template = task.prompt_template if task else ""
    doc_text = str(inputs.get("document_text") or "")
    chunks = _split_document_text(doc_text, chunk_chars, overlap)

    chunk_outputs: list[str] = []
    failures: list[str] = []
    used_model: str | None = None
    total_tokens = 0
    total_latency = 0

    for idx, chunk in enumerate(chunks, start=1):
        chunk_inputs = {**inputs, "document_text": chunk}
        format_inputs = _PermissiveInputs(chunk_inputs)
        format_inputs.setdefault("document", "the input document")
        prompt = template.format_map(format_inputs)
        result = ollama_client.generate(
            prompt, system=_AI_SYSTEM_PROMPT, model=model
        )
        marker = f"--- chunk {idx}/{len(chunks)} ---"
        if result.stub or not result.response:
            failures.append(f"chunk {idx} ({result.error or 'no response'})")
            chunk_outputs.append(f"{marker}\n[chunk skipped]")
            continue
        used_model = result.model or used_model
        total_tokens += result.total_tokens or 0
        total_latency += result.latency_ms or 0
        chunk_outputs.append(f"{marker}\n{result.response.strip()}")

    aggregate = "\n\n".join(chunk_outputs)
    note = (
        f"[map-reduce: {len(chunks)} chunks × {chunk_chars:,} chars "
        f"(overlap {overlap}) over {len(doc_text):,} chars]"
    )
    summary = f"{prefix}{note} {aggregate}".strip()

    if failures and not aggregate.strip("- chunk /\n[skipped]0123456789 "):
        # Every chunk failed → degrade to mock so the run isn't poisoned
        # by an empty extraction silently.
        status, mock = _mock_summary(node, inputs)
        return (
            "warn",
            f"{prefix}{note} all chunks failed: {'; '.join(failures)} → {mock}",
            used_model,
            total_tokens or None,
            total_latency or None,
        )

    status: TraceStatus = "warn" if failures else "ok"
    return (
        status,
        summary,
        used_model,
        total_tokens or None,
        total_latency or None,
    )


def _decision_from_trace(
    trace: list[TraceEntry],
    types: set[str],
    state: dict[str, Any],
) -> tuple[str, float]:
    """Compute the regulatory decision + confidence.

    Deterministic rules win when the Validator ran — that's the audit
    story. The AI verdict is informational and still appears in the
    trace, but it doesn't override a rule-based fail. When no Validator
    ran, fall back to the most recent AI step's headline so generic
    classifier / generator nodes still produce something sensible.
    """
    validation = state.get("validation_result") or None
    if isinstance(validation, dict) and validation.get("rules"):
        score = float(validation.get("score", 0.0))
        failed = int(validation.get("failed", 0))
        errored = int(validation.get("errored", 0))
        if failed == 0 and errored == 0:
            return "Validation passed", score
        return "Validation failed", score

    for entry in reversed(trace):
        if entry.group == "ai" and entry.status != "warn":
            cleaned = _strip_adapter_prefix(entry.summary).strip()
            if cleaned:
                head = cleaned.splitlines()[0].strip()
                return head[:80] or "Processed", 0.85

    if "clause_extractor" in types:
        return "3 clauses extracted", 0.91
    return "Processed", 0.80


def _build_output(
    workflow: Workflow,
    trace: list[TraceEntry],
    timestamp: datetime,
    state: dict[str, Any],
) -> RunOutput:
    types = {entry.node_type for entry in trace}

    # Rules-derived verdict wins when the Validator ran (deterministic,
    # auditable). Falls back to the AI classifier's parsed output or the
    # legacy defaults when no rule evaluation is available.
    decision, confidence = _decision_from_trace(trace, types, state)

    # Cite the actual clause sections the extractor identified. Falls back
    # to legacy placeholders only when no extraction ran (e.g. a workflow
    # without a clause_extractor node).
    extracted_sources = state.get("clause_sources") or []
    if extracted_sources:
        sources = list(extracted_sources)
    elif "document_handler" in types or "pdf_extractor" in types:
        sources = ["page 12 §4.2", "page 18 §6.1"]
    else:
        sources = []

    explanation = " ".join(
        entry.summary for entry in trace if entry.status != "warn"
    ) or "Workflow executed without notable findings."

    # If any AI step ran with a bound adapter, cite that adapter's version
    # in the audit-relevant decision payload. Otherwise fall back so legacy
    # workflows still produce a sensible value.
    adapter_version = next(
        (entry.adapter_version for entry in trace if entry.adapter_version),
        _FALLBACK_ADAPTER_VERSION,
    )

    return RunOutput(
        decision=decision,
        confidence=confidence,
        explanation=explanation,
        sources=sources,
        adapterVersion=adapter_version,
        workflowVersion=workflow.version,
        timestamp=timestamp,
    )


def execute_workflow(
    workflow: Workflow,
    inputs: dict[str, Any],
    *,
    started_at: datetime | None = None,
    use_ollama: bool | None = None,
    adapters: dict[str, Adapter] | None = None,
    tasks: dict[str, Task] | None = None,
    run_id: str | None = None,
    resume: "ResumeState | None" = None,
) -> ExecutionResult:
    """Run a workflow against inputs.

    `use_ollama` defaults to whether the local runtime is reachable. Pass
    False explicitly (e.g. seed-time) to keep the executor deterministic.

    `adapters` is the live registry, keyed by id. Used to resolve
    workflow-node bindings: an AI node's `adapter_id` selects the base
    model and is recorded in the trace for audit. When omitted, AI nodes
    behave as before (global default model, no adapter citation).

    `tasks` is the live Task registry, keyed by id. AI nodes look up
    `tasks[node.type].prompt_template` to build the Ollama prompt. When
    omitted or the lookup misses, the node falls back to the mock summary.

    Document Handler nodes read node.config.path / .filename to load a
    text file off the host filesystem into state["document_text"]. When
    misconfigured the run still finishes — the node trace records the
    error and downstream extraction sees empty text.

    `resume` restarts a run that parked at a Human Review node: execution
    picks up at the node after the review point with the saved state, and
    the review node's trace entry is rewritten to carry the reviewer's
    decision. Passing it for an approved review continues the run; a
    rejected review is terminated by `finalize_rejection` instead.

    Returns an ExecutionResult; `status == "awaiting_review"` means the
    walk stopped at a Human Review node and `pending` says where.
    """
    started = started_at or datetime.now(timezone.utc)
    adapters = adapters or {}
    tasks = tasks or {}
    if use_ollama is None:
        status_info = ollama_client.get_status()
        use_ollama = bool(status_info.get("reachable"))

    installed_names: set[str] = set()
    fallback_model: str | None = None
    if use_ollama:
        # Prefer the configured default if it's installed; otherwise pick the
        # first available model so we never call generate() with a name Ollama
        # rejects.
        installed = ollama_client.list_models()
        installed_names = {
            str(m.get("name") or "") for m in installed if not m.get("stub")
        }
        if ollama_client.OLLAMA_DEFAULT_MODEL in installed_names:
            fallback_model = ollama_client.OLLAMA_DEFAULT_MODEL
        elif installed_names:
            fallback_model = next(iter(installed_names))
        else:
            use_ollama = False

    # State grows as nodes complete: prior outputs are made available to
    # downstream nodes via prompt-template substitution.
    state: dict[str, Any] = dict(inputs)
    state.setdefault("document", "the input document")

    trace: list[TraceEntry] = []
    cursor = started
    start_index = 0
    if resume is not None:
        # Restore the paused run verbatim: same state, same clock, same
        # trace — then stamp the reviewer's decision onto the review
        # node's entry and continue past it.
        state = dict(resume.pending.state)
        # Nodes after the review point really do execute after the review,
        # so the clock restarts at the decision rather than at the stale
        # pause cursor — otherwise the run's finishedAt would predate its
        # own reviewedAt in the audit record.
        cursor = max(resume.pending.cursor, resume.review.reviewed_at)
        start_index = resume.pending.next_index
        trace = _record_review_decision(resume.trace, resume.review)
    # Warnings raised before this point were visible to the reviewer when
    # they approved, so they don't re-flag the run. Anything after it is
    # new information nobody has signed off on.
    reviewed_upto = len(trace)

    ordered = _topological_order(workflow)
    for index, node in enumerate(ordered):
        if index < start_index:
            continue

        # Human Review parks the run. Everything upstream is already in
        # `state` and the trace; everything downstream waits for a person.
        # On resume we never re-enter here — start_index is past this node.
        if node.type == "human_review":
            cursor = cursor + timedelta(milliseconds=_NODE_STEP_MS)
            trace.append(
                TraceEntry(
                    nodeId=node.id,
                    nodeType=node.type,
                    label=node.label,
                    group=node.group,
                    status="warn",
                    summary=(
                        "Awaiting human review — run parked. "
                        f"{len(ordered) - index - 1} downstream node(s) "
                        "not yet executed."
                    ),
                    startedAt=cursor,
                    finishedAt=cursor,
                )
            )
            return ExecutionResult(
                status="awaiting_review",
                output=None,
                trace=trace,
                finished_at=cursor,
                pending=PendingReview(
                    node_id=node.id,
                    node_label=node.label,
                    state=state,
                    cursor=cursor,
                    next_index=index + 1,
                ),
            )

        node_started = cursor
        adapter = adapters.get(node.adapter_id) if node.adapter_id else None
        adapter_id = adapter.id if adapter else None
        adapter_version = adapter.version if adapter else None

        # Document Handler reads every file at the configured path and
        # concatenates them into state["document_text"]. AI nodes consume
        # the blob via {document_text}; the clause extractor consumes the
        # structured list state["documents"] so audit anchors keep the
        # source filename.
        if node.type == "document_handler":
            doc_path, docs, doc_error = _load_documents(node, state)
            if doc_error is None and docs:
                state["documents"] = [
                    {"filename": d.filename, "text": d.text} for d in docs
                ]
                state["document_text"] = _concat_documents(docs)
                state["document_path"] = doc_path
                state["document"] = (
                    docs[0].filename if len(docs) == 1 else f"{len(docs)} files"
                )
                total_chars = sum(len(d.text) for d in docs)
                names = ", ".join(d.filename for d in docs)
                status, summary = (
                    "ok",
                    f"Loaded {len(docs)} document{'' if len(docs) == 1 else 's'} "
                    f"from {doc_path}: {names} ({total_chars:,} chars total).",
                )
            else:
                status, summary = "warn", f"Document load failed: {doc_error}"
            step_ms = _NODE_STEP_MS
            cursor = cursor + timedelta(milliseconds=step_ms)
            trace.append(
                TraceEntry(
                    nodeId=node.id,
                    nodeType=node.type,
                    label=node.label,
                    group=node.group,
                    status=status,
                    summary=summary,
                    startedAt=node_started,
                    finishedAt=cursor,
                    model=None,
                    totalTokens=None,
                    latencyMs=None,
                    adapterId=adapter_id,
                    adapterVersion=adapter_version,
                )
            )
            continue

        if node.type == "pdf_extractor":
            state.setdefault("pdf_text", state.get("document_text", ""))

        # Clause extraction is deterministic (regex + keyword classify) so
        # the audit trail can cite which clause drove a verdict. Runs each
        # loaded document separately so clauses keep their source filename.
        if node.type == "clause_extractor":
            documents = state.get("documents")
            if isinstance(documents, list) and documents:
                pairs = [
                    (str(d.get("filename", "")), str(d.get("text", "")))
                    for d in documents
                ]
            else:
                pairs = [("", state.get("document_text", ""))]
            clauses: list[clause_extractor.Clause] = []
            for source_file, text in pairs:
                for c in clause_extractor.extract_clauses(text):
                    clauses.append(
                        clause_extractor.Clause(
                            section=c.section,
                            title=c.title,
                            type=c.type,
                            text=c.text,
                            source_file=source_file or None,
                        )
                    )
            state["clauses_list"] = [c.as_dict() for c in clauses]
            state["clauses"] = clause_extractor.render_for_prompt(clauses)
            state["clause_sources"] = [c.source_anchor() for c in clauses]
            status, summary = "ok", clause_extractor.summary_line(clauses)
            step_ms = _NODE_STEP_MS
            cursor = cursor + timedelta(milliseconds=step_ms)
            trace.append(
                TraceEntry(
                    nodeId=node.id,
                    nodeType=node.type,
                    label=node.label,
                    group=node.group,
                    status=status,
                    summary=summary,
                    startedAt=node_started,
                    finishedAt=cursor,
                    model=None,
                    totalTokens=None,
                    latencyMs=None,
                    adapterId=adapter_id,
                    adapterVersion=adapter_version,
                )
            )
            continue

        # Validator runs each configured rule against the run state. Rules
        # are generic primitives (text_contains, regex_matches, etc.) that
        # the workflow builder composes per node — no hardcoded ruleset.
        if node.type == "validator":
            configured = (node.config or {}).get("rules") or []
            rule_list = list(configured) if isinstance(configured, list) else []
            results = rule_engine.evaluate(rule_list, state)
            validation_score = rule_engine.score(results)
            state["validation_result"] = {
                "rules": [r.as_dict() for r in results],
                "score": validation_score,
                "passed": sum(1 for r in results if r.status == "pass"),
                "failed": sum(1 for r in results if r.status == "fail"),
                "errored": sum(1 for r in results if r.status == "error"),
            }
            state["validation_score"] = validation_score
            any_failed = any(r.status != "pass" for r in results)
            status = "warn" if any_failed else "ok"
            if not rule_list:
                status, summary = "warn", "No rules configured on this Validator."
            else:
                summary = rule_engine.summary_line(results)
            step_ms = _NODE_STEP_MS
            cursor = cursor + timedelta(milliseconds=step_ms)
            trace.append(
                TraceEntry(
                    nodeId=node.id,
                    nodeType=node.type,
                    label=node.label,
                    group=node.group,
                    status=status,
                    summary=summary,
                    startedAt=node_started,
                    finishedAt=cursor,
                    model=None,
                    totalTokens=None,
                    latencyMs=None,
                    adapterId=adapter_id,
                    adapterVersion=adapter_version,
                )
            )
            continue

        # Rules Threshold compares the upstream Validator pass-rate against
        # a configurable threshold. Drives needs_review on the final run
        # when deterministic rules don't clear the bar.
        if node.type == "rules_threshold":
            threshold = float((node.config or {}).get("threshold", 0.80))
            confidence = float(state.get("validation_score", 0.0))
            passed = confidence >= threshold
            state["rules_threshold_pass"] = passed
            state["rules_threshold_value"] = threshold
            status = "ok" if passed else "warn"
            summary = (
                f"Validation {confidence:.2f} "
                f"{'≥' if passed else '<'} threshold {threshold:.2f} "
                f"→ {'passed' if passed else 'flagged'}."
            )
            step_ms = _NODE_STEP_MS
            cursor = cursor + timedelta(milliseconds=step_ms)
            trace.append(
                TraceEntry(
                    nodeId=node.id,
                    nodeType=node.type,
                    label=node.label,
                    group=node.group,
                    status=status,
                    summary=summary,
                    startedAt=node_started,
                    finishedAt=cursor,
                    model=None,
                    totalTokens=None,
                    latencyMs=None,
                    adapterId=adapter_id,
                    adapterVersion=adapter_version,
                )
            )
            continue

        # AI Confidence Filter probes the model with a single-token,
        # constrained prompt and captures top_logprobs for the candidate
        # verdict tokens via Ollama's OpenAI-compatible endpoint. Confidence
        # = softmax over the matched candidates. Independent of the rules.
        if node.type == "ai_confidence_filter":
            threshold = float((node.config or {}).get("threshold", 0.70))
            raw_candidates = (node.config or {}).get(
                "candidates", ["eligible", "not_eligible"]
            )
            candidates = (
                [str(c).strip() for c in raw_candidates if str(c).strip()]
                if isinstance(raw_candidates, list)
                else ["eligible", "not_eligible"]
            )
            context = state.get("clauses") or state.get("document_text") or ""
            probe_model = (
                fallback_model
                if use_ollama and fallback_model
                else None
            )
            if not context.strip():
                state["ai_confidence"] = None
                status, summary = (
                    "warn",
                    "AI confidence probe skipped: no upstream clauses or document text.",
                )
            elif probe_model is None:
                state["ai_confidence"] = None
                status, summary = (
                    "warn",
                    "AI confidence probe skipped: Ollama unreachable.",
                )
            else:
                probe_prompt = (
                    "You are a regulatory analyst. Read the clauses below and "
                    "answer with exactly one word from this set: "
                    + ", ".join(candidates)
                    + ".\n\nClauses:\n"
                    + context
                    + "\n\nAnswer:"
                )
                result = ollama_client.score_verdict(
                    probe_prompt, candidates, model=probe_model
                )
                if result is None or result.error:
                    err = result.error if result else "no_result"
                    state["ai_confidence"] = None
                    status, summary = (
                        "warn",
                        f"AI confidence probe failed ({err}). "
                        "This Ollama build may not expose logprobs.",
                    )
                else:
                    state["ai_confidence"] = result.confidence
                    state["ai_verdict"] = result.verdict
                    state["ai_confidence_probs"] = result.probs
                    probs_str = ", ".join(
                        f"{k}={v:.2f}" for k, v in result.probs.items()
                    )
                    passed = result.confidence >= threshold
                    status = "ok" if passed else "warn"
                    summary = (
                        f"AI verdict '{result.verdict}' "
                        f"p={result.confidence:.2f} "
                        f"({probs_str}) "
                        f"{'≥' if passed else '<'} threshold {threshold:.2f} "
                        f"→ {'confident' if passed else 'uncertain'}."
                    )
            step_ms = _NODE_STEP_MS
            cursor = cursor + timedelta(milliseconds=step_ms)
            trace.append(
                TraceEntry(
                    nodeId=node.id,
                    nodeType=node.type,
                    label=node.label,
                    group=node.group,
                    status=status,
                    summary=summary,
                    startedAt=node_started,
                    finishedAt=cursor,
                    model=None,
                    totalTokens=None,
                    latencyMs=None,
                    adapterId=adapter_id,
                    adapterVersion=adapter_version,
                )
            )
            continue

        # Transformer renders one slot of the run state into JSON / CSV /
        # Markdown and attaches the rendered payload to the trace entry as
        # an artifact. Optionally writes the same payload to disk at the
        # configured output_path.
        if node.type == "transformer":
            artifact, status, summary = _run_transformer_node(
                node, state, run_id=run_id, started_at=node_started
            )
            step_ms = _NODE_STEP_MS
            cursor = cursor + timedelta(milliseconds=step_ms)
            trace.append(
                TraceEntry(
                    nodeId=node.id,
                    nodeType=node.type,
                    label=node.label,
                    group=node.group,
                    status=status,
                    summary=summary,
                    startedAt=node_started,
                    finishedAt=cursor,
                    model=None,
                    totalTokens=None,
                    latencyMs=None,
                    adapterId=adapter_id,
                    adapterVersion=adapter_version,
                    artifact=artifact,
                )
            )
            continue

        # Resolve the Task that drives prompt rendering. For the new
        # generic AI node types (classifier / generator), the binding lives
        # in node.config.task_id — the user picks any compatible Task in
        # the drawer, decoupled from node.type.
        task = _resolve_task_for_node(node, tasks)

        if (
            node.group == "ai"
            and adapter is not None
            and adapter.weights_path
        ):
            # Trained LoRA bound — route through HF inference. Bypasses the
            # Ollama installed-models check entirely; the adapter knows its
            # own base model.
            status, summary, model, tokens, latency_ms = _run_hf_node(
                node, state, adapter, task
            )
            step_ms = latency_ms if latency_ms is not None else _NODE_STEP_MS
        elif use_ollama and node.group == "ai":
            base_model, status_override, prefix = _resolve_ai_model(
                node, adapter, fallback_model, installed_names
            )
            status, summary, model, tokens, latency_ms = _run_ai_node(
                node, state, base_model, task, prefix=prefix
            )
            if status_override is not None:
                status = status_override
            step_ms = latency_ms if latency_ms is not None else _NODE_STEP_MS
        else:
            status, summary = _mock_summary(node, state)
            if node.adapter_id and adapter is None:
                # Binding points at a deleted adapter — surface it.
                status = "warn"
                summary = (
                    f"[binding broken: adapter {node.adapter_id!r} not in registry] "
                    + summary
                )
            model, tokens, latency_ms = None, None, None
            step_ms = _NODE_STEP_MS

        # Stash the AI response (or mock summary) into state under a
        # well-known slot so downstream nodes can consume it. The summary
        # carries the [adapter ...] prefix; strip it so prompt templates
        # render with just the model output.
        if node.type in _AI_GENERIC_TYPES:
            slot = _resolve_ai_output_slot(node)
        else:
            slot = _OUTPUT_SLOTS.get(node.type)
        if slot:
            state[slot] = _strip_adapter_prefix(summary)

        cursor = cursor + timedelta(milliseconds=step_ms)
        trace.append(
            TraceEntry(
                nodeId=node.id,
                nodeType=node.type,
                label=node.label,
                group=node.group,
                status=status,
                summary=summary,
                startedAt=node_started,
                finishedAt=cursor,
                model=model,
                totalTokens=tokens,
                latencyMs=latency_ms,
                adapterId=adapter_id,
                adapterVersion=adapter_version,
            )
        )

    output = _build_output(workflow, trace, cursor, state)
    final_status = (
        "needs_review"
        if any(entry.status == "warn" for entry in trace[reviewed_upto:])
        else "completed"
    )
    return ExecutionResult(
        status=final_status,
        output=output,
        trace=trace,
        finished_at=cursor,
    )


def _record_review_decision(
    trace: list[TraceEntry], review: ReviewRecord
) -> list[TraceEntry]:
    """Rewrite the parked node's trace entry to carry the decision.

    Returns a new list; the "awaiting" placeholder is replaced in place so
    the audit trail reads as one entry per node execution rather than an
    orphaned pending marker followed by a separate approval.
    """
    note = f" Note: {review.note}" if review.note.strip() else ""
    updated: list[TraceEntry] = []
    for entry in trace:
        if entry.node_id != review.node_id:
            updated.append(entry)
            continue
        approved = review.decision == "approved"
        updated.append(
            entry.model_copy(
                update={
                    "status": "ok" if approved else "error",
                    "summary": (
                        f"{'Approved' if approved else 'Rejected'} by "
                        f"{review.reviewer} at "
                        f"{review.reviewed_at.isoformat()}.{note}"
                    ),
                    "finished_at": review.reviewed_at,
                }
            )
        )
    return updated


def finalize_rejection(
    workflow: Workflow,
    *,
    resume: ResumeState,
) -> ExecutionResult:
    """Terminate a run whose reviewer rejected it at the review node.

    Nodes downstream of the review point are deliberately left out of the
    trace rather than recorded as skipped: the trace is a log of what
    executed, and a rejected run's downstream nodes never did. The
    resulting output carries the rejection as the decision so the run
    still has a complete, citable audit record.
    """
    trace = _record_review_decision(resume.trace, resume.review)
    finished_at = resume.review.reviewed_at
    output = _build_output(workflow, trace, finished_at, resume.pending.state)
    note = f" Note: {resume.review.note}" if resume.review.note.strip() else ""
    output = output.model_copy(
        update={
            "decision": "rejected",
            "confidence": 0.0,
            "explanation": (
                f"Rejected at human review ('{resume.pending.node_label}') by "
                f"{resume.review.reviewer}.{note}"
            ),
        }
    )
    return ExecutionResult(
        status="rejected",
        output=output,
        trace=trace,
        finished_at=finished_at,
    )


def _resolve_task_for_node(
    node: WorkflowNode, tasks: dict[str, Task]
) -> Task | None:
    """Pick the Task that drives this node's prompt rendering.

    Generic AI nodes carry a `task_id` in their config (the user picks a
    Task in the drawer). Other node types still resolve by node.type so
    legacy nodes (e.g. clause_extractor) and the validator continue to
    work without change.
    """
    if node.type in _AI_GENERIC_TYPES:
        task_id = (node.config or {}).get("task_id")
        if isinstance(task_id, str) and task_id:
            return tasks.get(task_id)
        return None
    return tasks.get(node.type)


def _safe_filename_segment(value: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in value)[:64]


def _run_transformer_node(
    node: WorkflowNode,
    state: dict[str, Any],
    *,
    run_id: str | None,
    started_at: datetime,
) -> tuple[TraceArtifact | None, TraceStatus, str]:
    """Render the configured state slot and (optionally) write to disk.

    Status is `warn` when the source slot is missing or the disk write
    fails — the artifact still gets attached so the user can inspect /
    download what was rendered. Returns (artifact, status, summary).
    """
    config = node.config or {}
    source_field = str(config.get("source_field") or "").strip()
    fmt = transformer.normalise_format(config.get("format"))
    output_path = str(config.get("output_path") or "").strip()

    if not source_field:
        return None, "warn", "Transformer skipped: no source_field configured."

    if source_field not in state:
        rendered = transformer.render(None, fmt)
        warning = (
            f"Transformer source field '{source_field}' not in run state — "
            "rendered an empty payload."
        )
        artifact = _build_artifact(
            node, fmt, rendered, source_field, run_id, started_at, output_path=None
        )
        return artifact, "warn", warning

    value = state[source_field]
    rendered = transformer.render(value, fmt)
    saved_path: str | None = None
    write_error: str | None = None

    if output_path:
        try:
            target_dir = Path(output_path)
            target_dir.mkdir(parents=True, exist_ok=True)
            filename = _artifact_filename(node, fmt, run_id, started_at)
            full = target_dir / filename
            full.write_text(rendered.content, encoding="utf-8")
            saved_path = str(full)
        except OSError as exc:
            write_error = str(exc)

    artifact = _build_artifact(
        node, fmt, rendered, source_field, run_id, started_at, output_path=saved_path
    )
    if write_error:
        return (
            artifact,
            "warn",
            (
                f"Rendered '{source_field}' as {fmt} ({len(rendered.content):,} bytes) "
                f"but disk write to {output_path!r} failed: {write_error}"
            ),
        )
    save_note = f" → {saved_path}" if saved_path else ""
    return (
        artifact,
        "ok",
        f"Rendered '{source_field}' as {fmt} ({len(rendered.content):,} bytes){save_note}.",
    )


def _artifact_filename(
    node: WorkflowNode,
    fmt: transformer.Format,
    run_id: str | None,
    started_at: datetime,
) -> str:
    stem_parts = [
        run_id or started_at.strftime("%Y%m%d_%H%M%S"),
        _safe_filename_segment(node.id),
    ]
    return f"{'_'.join(stem_parts)}.{transformer._FORMAT_EXT[fmt]}"


def _build_artifact(
    node: WorkflowNode,
    fmt: transformer.Format,
    rendered: transformer.Rendered,
    source_field: str,
    run_id: str | None,
    started_at: datetime,
    *,
    output_path: str | None,
) -> TraceArtifact:
    filename = _artifact_filename(node, fmt, run_id, started_at)
    return TraceArtifact(
        format=fmt,
        filename=filename,
        contentType=rendered.content_type,
        content=rendered.content,
        savedPath=output_path,
        byteSize=len(rendered.content.encode("utf-8")),
    )


def _resolve_ai_model(
    node: WorkflowNode,
    adapter: Adapter | None,
    fallback_model: str | None,
    installed_names: set[str],
) -> tuple[str | None, TraceStatus | None, str]:
    """Pick the base model for an AI node and build any summary prefix.

    Returns (model_name, forced_status_or_none, summary_prefix).
    """
    # No binding — keep the previous behaviour.
    if adapter is None:
        if node.adapter_id:
            return (
                fallback_model,
                "warn",
                f"[binding broken: adapter {node.adapter_id!r} not in registry] ",
            )
        return fallback_model, None, ""

    # Adapter exists. Prefer its baseModel, but only if Ollama actually has
    # that model installed; otherwise warn and fall back so the run still
    # completes.
    if adapter.base_model in installed_names:
        return adapter.base_model, None, f"[adapter {adapter.id} v{adapter.version}] "
    return (
        fallback_model,
        "warn",
        f"[adapter {adapter.id} requires base model {adapter.base_model!r}, "
        f"not installed — falling back to {fallback_model!r}] ",
    )
