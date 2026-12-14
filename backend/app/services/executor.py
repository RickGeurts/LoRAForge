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
    WorkflowSnapshot,
)
from app.models.task import Task
from app.models.workflow import Workflow, WorkflowEdge, WorkflowNode
from app.services import task_contract
from app.services import (
    audit,
    clause_extractor,
    document_loader,
    model_identity,
    ollama_client,
    rule_engine,
    transformer,
)

_NODE_STEP_MS = 30
# Run-state keys the executor keeps for itself. Kept in `state` (not in
# locals) so they survive a Human Review pause and resume.
_DEAD_EDGES_KEY = "_dead_edges"
_SKIPPED_KEY = "_skipped_nodes"
_SLOT_ORIGIN_KEY = "_slot_origin"
_DECISION_KEY = "decision_output"
DECISION_KEY = _DECISION_KEY
# Set by POST /runs/{id}/review when the reviewer changed the decision on
# a review gate form. A later Decision Output node keeps it.
OVERRIDE_SOURCE = "human_review_override"


def _override_note(chosen: Any) -> str | None:
    """One sentence on a reviewer's changed decision, or None."""
    if not (isinstance(chosen, dict) and chosen.get("source") == OVERRIDE_SOURCE):
        return None
    ai = chosen.get("aiDecision") or "none recorded"
    text = (
        f"Decision changed at human review by {chosen.get('reviewer') or 'the reviewer'} "
        f"(AI decision: {ai})."
    )
    if chosen.get("justification"):
        text += f" Justification: {chosen['justification']}"
    return text
_FALLBACK_ADAPTER_VERSION = "0.1.0"

# Prefix stamped on every trace summary that is placeholder text rather
# than output from the component the node names. Machine-readable via
# TraceEntry.synthetic; the prefix is there so the string is self-marking
# wherever it travels — a copied summary, a CSV export, a screenshot.
_PLACEHOLDER_MARK = "[PLACEHOLDER — not model output]"
# How much of a rendered prompt to keep verbatim in the trace. The hash
# always covers the full text, so truncation cannot conceal a swap.
_PROMPT_RECORD_LIMIT = 20_000
# Per-chunk prompts in a map-reduce step are kept shorter still: a long
# document can produce dozens of them.
_CHUNK_PROMPT_RECORD_LIMIT = 4_000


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
            docs = [document_loader.load_document(path, filename)]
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


@dataclass
class AiStep:
    """Outcome of one AI node, with the evidence an audit needs.

    Replaces the old 5-tuple: the extra fields (what the model was asked,
    which template rendered it, whether a model ran at all) are the whole
    point of an auditable AI step, and threading them positionally was how
    they got left out in the first place.
    """

    status: TraceStatus
    summary: str
    model: str | None = None
    total_tokens: int | None = None
    latency_ms: int | None = None
    prompt: str | None = None
    prompt_hash: str | None = None
    prompt_chars: int | None = None
    system_prompt: str | None = None
    task_id: str | None = None
    task_template_hash: str | None = None
    synthetic: bool = False
    evidence: dict[str, Any] | None = None
    # Set when the step must not count as having run: an adapter-bound
    # step that could not run with its own weights. The executor stops the
    # run here instead of letting another model answer in its place.
    blocked: str | None = None


def _record_prompt(prompt: str, limit: int = _PROMPT_RECORD_LIMIT) -> str:
    """Prompt text for storage: full under the limit, marked when cut."""
    if len(prompt) <= limit:
        return prompt
    dropped = len(prompt) - limit
    return (
        prompt[:limit]
        + f"\n\n…[truncated for storage: {dropped:,} further chars; "
        "promptHash covers the full text]"
    )


def _task_fingerprint(task: Task | None) -> tuple[str | None, str | None]:
    """(task id, sha256 of its prompt template as it stood at run time)."""
    if task is None:
        return None, None
    return task.id, audit.sha256_text(task.prompt_template or "")


def _render_prompt(
    template: str, state: dict[str, Any], task: Task | None = None
) -> str:
    """Render a task template against run state, tolerating absent keys.

    {labels} and {label_definitions} come from the task's own label table,
    so the model reads the definitions the reviewer sees.
    """
    format_inputs = _PermissiveInputs(state)
    format_inputs.setdefault("document", "the input document")
    for key, value in task_contract.prompt_values(task).items():
        format_inputs.setdefault(key, value)
    return template.format_map(format_inputs)


def _placeholder_step(
    node: WorkflowNode,
    state: dict[str, Any],
    *,
    reason: str,
    status: TraceStatus = "warn",
    task: Task | None = None,
) -> AiStep:
    """A step that did not do what its node type claims.

    Every path that once quietly substituted a canned finding — Ollama
    unreachable, no prompt template, inference error, node type with no
    implementation — comes through here, so the trail marks it as
    placeholder instead of passing it off as a result.
    """
    _, canned = _mock_summary(node, state)
    task_id, template_hash = _task_fingerprint(task)
    return AiStep(
        status=status,
        summary=f"{_PLACEHOLDER_MARK} {reason} Illustrative text: {canned}",
        synthetic=True,
        task_id=task_id,
        task_template_hash=template_hash,
        evidence={"placeholderReason": reason},
    )


def _mock_summary(node: WorkflowNode, inputs: dict[str, Any]) -> tuple[TraceStatus, str]:
    """Canned illustrative text for a node type.

    NOT a result. Every caller must route through `_placeholder_step` so
    the string reaches the trace marked as placeholder — these sentences
    name clause sections and rule counts that no component computed, and
    unmarked they are indistinguishable from findings.
    """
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
) -> AiStep:
    """Run inference against the adapter's local LoRA weights via HF.

    On any failure (missing weights, load error, generation error) the
    step degrades to a marked placeholder with `warn` status — runs
    always finish, but never by passing canned text off as a result.

    `inputs` is the live state dict — it includes whatever previous nodes
    put there (prospectus_text, clauses, etc.).
    """
    template = task.prompt_template if task else ""
    task_id, template_hash = _task_fingerprint(task)
    if not template:
        return _placeholder_step(
            node,
            inputs,
            reason=(
                "No prompt template is bound to this node, so no inference "
                "was performed."
            ),
            task=task,
        )

    prompt = _render_prompt(template, inputs, task)

    from app.services import hf_inference

    result = hf_inference.generate(
        prompt=prompt,
        base_model=adapter.base_model,
        weights_path=adapter.weights_path or "",
    )

    recorded_prompt = _record_prompt(prompt)
    prompt_hash = audit.sha256_text(prompt)

    if result.error:
        # Fail closed: the binding says these weights answer this step.
        # If they can't, no other model may answer in their place.
        return AiStep(
            status="error",
            summary=f"LoRA inference failed ({result.error}).",
            prompt=recorded_prompt,
            prompt_hash=prompt_hash,
            prompt_chars=len(prompt),
            task_id=task_id,
            task_template_hash=template_hash,
            evidence={"inference": "local-lora", "error": result.error},
            blocked=(
                f"Adapter {adapter.id} v{adapter.version} could not run on its "
                f"own weights ({result.error})."
            ),
        )

    prefix = f"[adapter {adapter.id} v{adapter.version} (LoRA on local weights)] "
    return AiStep(
        status="ok",
        summary=prefix + result.response,
        model=result.model,
        total_tokens=result.total_tokens,
        latency_ms=result.latency_ms,
        prompt=recorded_prompt,
        prompt_hash=prompt_hash,
        prompt_chars=len(prompt),
        task_id=task_id,
        task_template_hash=template_hash,
        evidence={
            "inference": "local-lora",
            "baseModel": adapter.base_model,
            "weightsPath": adapter.weights_path,
            "modelIdentity": {
                "runtime": "transformers+peft",
                "baseModel": adapter.base_model,
                "baseModelRevision": result.base_revision,
                "adapterId": adapter.id,
                "adapterVersion": adapter.version,
                "weightsSha256": model_identity.weights_sha256(adapter.weights_path),
                "libraries": model_identity.library_versions(),
            },
        },
    )


def _run_ai_node(
    node: WorkflowNode,
    inputs: dict[str, Any],
    model: str | None,
    task: Task | None,
    *,
    prefix: str = "",
) -> AiStep:
    """Call Ollama for AI nodes, degrading to a marked placeholder on failure.

    When the prompt template references {document_text} and the document
    is larger than the chunk budget, dispatches to a map-reduce pass so
    the model engages with each chunk separately instead of refusing on
    a wall-of-text input.

    `task` is the resolved Task for this node (its prompt template is the
    source of truth). `prefix` lets the caller prepend a short note (e.g.
    base-model fallback warning) to the rendered summary.
    """
    template = task.prompt_template if task else ""
    task_id, template_hash = _task_fingerprint(task)
    if not template:
        return _placeholder_step(
            node,
            inputs,
            reason=(
                "No prompt template is bound to this node, so the model was "
                "never called."
            ),
            task=task,
        )

    chunk_chars, overlap = _chunk_params(node)
    prompt = _render_prompt(template, inputs, task)
    chunk_key = _oversized_input(template, inputs, prompt, chunk_chars)
    if chunk_key is not None:
        return _run_ai_node_chunked(
            node, inputs, model, task,
            prefix=prefix, chunk_chars=chunk_chars, overlap=overlap,
            chunk_key=chunk_key,
        )

    result = ollama_client.generate(prompt, system=_AI_SYSTEM_PROMPT, model=model)

    recorded_prompt = _record_prompt(prompt)
    prompt_hash = audit.sha256_text(prompt)

    if result.stub or not result.response:
        step = _placeholder_step(
            node,
            inputs,
            reason=(
                "The model returned nothing"
                f"{f' ({result.error})' if result.error else ''}, so no "
                "analysis was performed."
            ),
            task=task,
        )
        step.prompt = recorded_prompt
        step.prompt_hash = prompt_hash
        step.prompt_chars = len(prompt)
        step.system_prompt = _AI_SYSTEM_PROMPT
        return step

    return AiStep(
        status="ok",
        summary=prefix + result.response,
        model=result.model,
        total_tokens=result.total_tokens,
        latency_ms=result.latency_ms,
        prompt=recorded_prompt,
        prompt_hash=prompt_hash,
        prompt_chars=len(prompt),
        system_prompt=_AI_SYSTEM_PROMPT,
        task_id=task_id,
        task_template_hash=template_hash,
        evidence={"inference": "ollama"},
    )


_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _oversized_input(
    template: str,
    inputs: dict[str, Any],
    prompt: str,
    chunk_chars: int,
) -> str | None:
    """Which run-state slot to map-reduce over, if the prompt is too long.

    The trigger used to be "the template mentions {document_text}", which
    missed every other way a prompt gets large. Once the clause extractor
    started returning a real prospectus's conditions, {clauses} rendered
    to well over a hundred thousand characters and went to the model in
    one piece — the same failure, through a different placeholder.

    So the question asked here is about the rendered prompt, not the
    template, and the slot chunked is simply the largest one the template
    actually reads. Returns None when the prompt fits, or when it is long
    for some reason no single slot explains (a vast template), since
    chunking could not help with that.
    """
    if len(prompt) <= chunk_chars:
        return None
    candidates = {
        name: value
        for name in set(_PLACEHOLDER.findall(template))
        if isinstance(value := inputs.get(name), str) and value
    }
    if not candidates:
        return None
    largest = max(candidates, key=lambda name: len(candidates[name]))
    # Chunking only helps if that slot is what made the prompt big.
    if len(candidates[largest]) <= chunk_chars // 2:
        return None
    return largest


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
    """Sliding-window chunker, preferring to break at a line boundary.

    Returns the original text in one piece if it already fits. When the
    window lands mid-line it backs up to the last newline in the final
    quarter of the window: a chunk of clause lines then starts and ends on
    whole clauses, instead of handing the model half a sentence and
    calling it a clause.
    """
    if len(text) <= chunk_chars:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + chunk_chars, len(text))
        if end < len(text):
            window_floor = start + (chunk_chars * 3) // 4
            newline = text.rfind("\n", window_floor, end)
            if newline > start:
                end = newline + 1
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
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
    chunk_key: str = "document_text",
) -> AiStep:
    """Map-reduce an oversized prompt over chunks of one input slot.

    Runs the prompt against each chunk sequentially (parallel doesn't help
    a single local Ollama process), concatenates the per-chunk responses
    with chunk markers so downstream nodes / the user can see which chunk
    produced which extraction.

    Each chunk is one model call, so each gets its own evidence row: the
    prompt hash, size, outcome and token count. A reader can confirm the
    document was covered, and that a failed chunk is a gap rather than a
    finding of nothing.
    """
    template = task.prompt_template if task else ""
    task_id, template_hash = _task_fingerprint(task)
    source_text = str(inputs.get(chunk_key) or "")
    chunks = _split_document_text(source_text, chunk_chars, overlap)

    chunk_outputs: list[str] = []
    chunk_evidence: list[dict[str, Any]] = []
    failures: list[str] = []
    used_model: str | None = None
    total_tokens = 0
    total_latency = 0

    for idx, chunk in enumerate(chunks, start=1):
        chunk_inputs = {**inputs, chunk_key: chunk}
        prompt = _render_prompt(template, chunk_inputs, task)
        result = ollama_client.generate(
            prompt, system=_AI_SYSTEM_PROMPT, model=model
        )
        marker = f"--- chunk {idx}/{len(chunks)} ---"
        row: dict[str, Any] = {
            "chunk": idx,
            "chunkChars": len(chunk),
            "promptChars": len(prompt),
            "promptHash": audit.sha256_text(prompt),
            "prompt": _record_prompt(prompt, _CHUNK_PROMPT_RECORD_LIMIT),
        }
        if result.stub or not result.response:
            failures.append(f"chunk {idx} ({result.error or 'no response'})")
            chunk_outputs.append(f"{marker}\n[chunk skipped — no model output]")
            row["outcome"] = "failed"
            row["error"] = result.error or "no response"
            chunk_evidence.append(row)
            continue
        used_model = result.model or used_model
        total_tokens += result.total_tokens or 0
        total_latency += result.latency_ms or 0
        chunk_outputs.append(f"{marker}\n{result.response.strip()}")
        row["outcome"] = "ok"
        row["model"] = result.model
        row["totalTokens"] = result.total_tokens
        chunk_evidence.append(row)

    aggregate = "\n\n".join(chunk_outputs)
    note = (
        f"[map-reduce: {len(chunks)} chunks × {chunk_chars:,} chars "
        f"(overlap {overlap}) over {len(source_text):,} chars of "
        f"{{{chunk_key}}}]"
    )
    # Hash over the ordered chunk prompt hashes: one digest that pins down
    # the whole dispatched set, since no single prompt represents the step.
    composite_hash = audit.sha256_text(
        audit.canonical_json([row["promptHash"] for row in chunk_evidence])
    )
    evidence: dict[str, Any] = {
        "inference": "ollama-map-reduce",
        "chunkedInput": chunk_key,
        "chunkChars": chunk_chars,
        "chunkOverlap": overlap,
        "documentChars": len(source_text),
        "chunkCount": len(chunks),
        "failedChunks": len(failures),
        "chunks": chunk_evidence,
    }

    if failures and len(failures) == len(chunks):
        # Every chunk failed. The document was not analysed at all, so the
        # step is a placeholder regardless of how much marker text the
        # aggregate contains.
        step = _placeholder_step(
            node,
            inputs,
            reason=(
                f"All {len(chunks)} chunks of {{{chunk_key}}} failed "
                f"({'; '.join(failures[:3])}"
                f"{', …' if len(failures) > 3 else ''}), so the document was "
                "not analysed."
            ),
            task=task,
        )
        step.prompt_hash = composite_hash
        step.system_prompt = _AI_SYSTEM_PROMPT
        step.evidence = {**evidence, **(step.evidence or {})}
        step.model = used_model
        step.total_tokens = total_tokens or None
        step.latency_ms = total_latency or None
        return step

    summary = f"{prefix}{note} {aggregate}".strip()
    if failures:
        summary = (
            f"{prefix}{note} [INCOMPLETE: {len(failures)} of {len(chunks)} "
            f"chunks produced no output — {'; '.join(failures[:3])}"
            f"{', …' if len(failures) > 3 else ''}] {aggregate}".strip()
        )

    return AiStep(
        status="warn" if failures else "ok",
        summary=summary,
        model=used_model,
        total_tokens=total_tokens or None,
        latency_ms=total_latency or None,
        prompt=None,  # per-chunk prompts live in evidence
        prompt_hash=composite_hash,
        prompt_chars=sum(int(r["promptChars"]) for r in chunk_evidence),
        system_prompt=_AI_SYSTEM_PROMPT,
        task_id=task_id,
        task_template_hash=template_hash,
        evidence=evidence,
    )


def _decision_from_trace(
    trace: list[TraceEntry],
    types: set[str],
    state: dict[str, Any],
) -> tuple[str, float | None]:
    """Compute the regulatory decision + confidence.

    Precedence is by defensibility, not recency:

    1. **Deterministic rules.** If a Validator ran, its pass-rate is the
       verdict — reproducible and inspectable rule by rule.
    2. **A measured model confidence.** The AI Confidence Filter's softmax
       over candidate-token logprobs is a real number with a method behind
       it, so it can stand in when no rules ran.
    3. **A model headline, with no confidence.** The last AI step's first
       line says what the model concluded; nothing here measures how sure
       it was, so confidence is None rather than a plausible-looking
       constant.

    Placeholder steps are never a decision source. A step whose summary is
    canned text has concluded nothing, and promoting it to a verdict is
    how an outage turns into a regulatory finding.
    """
    validation = state.get("validation_result") or None
    if isinstance(validation, dict) and validation.get("rules"):
        score = float(validation.get("score", 0.0))
        failed = int(validation.get("failed", 0))
        errored = int(validation.get("errored", 0))
        if failed == 0 and errored == 0:
            return "Validation passed", score
        return "Validation failed", score

    ai_confidence = state.get("ai_confidence")
    ai_verdict = state.get("ai_verdict")
    if isinstance(ai_confidence, (int, float)) and ai_verdict:
        return str(ai_verdict), float(ai_confidence)

    for entry in reversed(trace):
        if entry.group == "ai" and not entry.synthetic and entry.status != "warn":
            cleaned = _strip_adapter_prefix(entry.summary).strip()
            if cleaned:
                head = cleaned.splitlines()[0].strip()
                if head:
                    return head[:80], None

    if "clause_extractor" in types:
        count = len(state.get("clauses_list") or [])
        return f"{count} clause(s) extracted", None
    return "No decision produced", None


def _build_output(
    workflow: Workflow,
    trace: list[TraceEntry],
    timestamp: datetime,
    state: dict[str, Any],
) -> RunOutput:
    types = {entry.node_type for entry in trace}

    chosen = state.get(_DECISION_KEY)
    if isinstance(chosen, dict) and "decision" in chosen:
        # A Decision Output node ran and said where the decision comes
        # from. Its choice wins over the default precedence.
        decision = str(chosen["decision"])
        confidence = chosen.get("confidence")
    else:
        decision, confidence = _decision_from_trace(trace, types, state)

    # Only cite what a step actually anchored. There is no fallback: an
    # invented citation ("page 12 §4.2") in a regulatory output is a
    # fabricated audit trail, and an empty source list is the honest
    # answer when nothing produced one.
    sources = list(state.get("clause_sources") or [])

    # Placeholder steps are excluded: their canned sentences name clause
    # sections and rule counts nothing computed, and an explanation is
    # the part of the output a reader is most likely to quote. What was
    # left out is then stated, so a short explanation can't be mistaken
    # for a clean run.
    real = [e for e in trace if e.status != "warn" and not e.synthetic]
    explanation = " ".join(e.summary for e in real)

    notes: list[str] = []
    placeholders = [e for e in trace if e.synthetic]
    if placeholders:
        notes.append(
            f"{len(placeholders)} step(s) produced placeholder output and are "
            "excluded from this explanation: "
            + ", ".join(f"{e.label} ({e.node_type})" for e in placeholders)
            + ". This run is not a completed assessment."
        )
    flagged = [e for e in trace if e.status == "warn" and not e.synthetic]
    if flagged:
        notes.append(
            f"{len(flagged)} step(s) were flagged and are excluded: "
            + ", ".join(f"{e.label} ({e.node_type})" for e in flagged)
            + "."
        )
    if notes:
        explanation = " ".join([explanation, *notes]).strip()
    elif not explanation:
        explanation = "Workflow executed without notable findings."
    override = _override_note(chosen)
    if override:
        explanation = f"{override} {explanation}".strip()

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


def snapshot_workflow(workflow: Workflow) -> WorkflowSnapshot:
    """Freeze a workflow into the form stored on a run."""
    return WorkflowSnapshot(
        name=workflow.name,
        version=workflow.version,
        description=workflow.description,
        nodes=list(workflow.nodes),
        edges=list(workflow.edges),
        graphHash=audit.workflow_graph_hash(workflow),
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
    purpose: str = "decision",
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
    # Content identity of what Ollama serves under each tag, so a step
    # records which weights answered, not only which name was asked for.
    ollama_digests: dict[str, str | None] = {}
    ollama_version: str | None = None
    if use_ollama:
        # Prefer the configured default if it's installed; otherwise pick the
        # first available model so we never call generate() with a name Ollama
        # rejects.
        installed = ollama_client.list_models()
        installed_names = {
            str(m.get("name") or "") for m in installed if not m.get("stub")
        }
        ollama_digests = {
            str(m.get("name") or ""): m.get("digest")
            for m in installed
            if not m.get("stub")
        }
        if installed_names:
            ollama_version = ollama_client.get_version()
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
    edges_into: dict[str, list[WorkflowEdge]] = defaultdict(list)
    edges_out: dict[str, list[WorkflowEdge]] = defaultdict(list)
    for e in workflow.edges:
        edges_into[e.target].append(e)
        edges_out[e.source].append(e)
    # Branching state lives in `state` so it survives a Human Review pause.
    # A Router marks the edges it did not take as dead; a node runs only
    # if at least one edge into it is live (its source ran, the edge isn't
    # dead). Nodes with no incoming edges always run.
    dead_edges: set[str] = set(state.get(_DEAD_EDGES_KEY) or [])
    skipped: list[str] = list(state.get(_SKIPPED_KEY) or [])
    for index, node in enumerate(ordered):
        if index < start_index:
            continue

        incoming = edges_into.get(node.id, [])
        if incoming:
            ran = {t.node_id for t in trace}
            if not any(e.source in ran and e.id not in dead_edges for e in incoming):
                # On a branch a Router did not take (or downstream of one).
                # Not executed, so no trace entry: the Router's evidence
                # lists what its choice switched off.
                skipped.append(node.id)
                state[_SKIPPED_KEY] = skipped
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
                    evidence={
                        "pendingNodeIds": [n.id for n in ordered[index + 1 :]],
                        "stepsReviewed": index,
                    },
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
        # Structured provenance for this step, filled in by whichever
        # branch handles the node type. Reset each iteration so one node's
        # evidence can never be attributed to another.
        node_evidence: dict[str, Any] | None = None
        adapter = adapters.get(node.adapter_id) if node.adapter_id else None
        adapter_id = adapter.id if adapter else None
        adapter_version = adapter.version if adapter else None

        # Fail closed on adapter bindings. An AI step bound to an adapter
        # either runs on that adapter's own, unchanged weights under a
        # status that allows it, or the run stops here. Answering with
        # the base model (or a different one) under the adapter's name
        # would put a decision on record that the adapter never made.
        if node.group == "ai" and node.adapter_id:
            blocked, gate_evidence = _adapter_gate(node, adapter, purpose)
            if blocked is not None:
                return _blocked_result(
                    node, trace, cursor, blocked,
                    evidence=gate_evidence,
                    downstream=[n.id for n in ordered[index + 1 :]],
                    adapter_id=adapter_id,
                    adapter_version=adapter_version,
                )

        # Document Handler reads every file at the configured path and
        # concatenates them into state["document_text"]. AI nodes consume
        # the blob via {document_text}; the clause extractor consumes the
        # structured list state["documents"] so audit anchors keep the
        # source filename.
        if node.type == "document_handler":
            doc_path, docs, doc_error = _load_documents(node, state)
            doc_evidence: dict[str, Any] | None = None
            if doc_error is None and docs:
                state["documents"] = [
                    {
                        "filename": d.filename,
                        "text": d.text,
                        "sha256": d.sha256,
                        "textSha256": d.text_sha256,
                    }
                    for d in docs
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
                # The digests are the anchor for everything downstream: a
                # citation to "page 12 §4.2" only means something if the
                # record also pins down which bytes page 12 came from.
                doc_evidence = {
                    "path": doc_path,
                    "documents": [d.as_evidence() for d in docs],
                    "totalTextChars": total_chars,
                }
            else:
                status, summary = "warn", f"Document load failed: {doc_error}"
                doc_evidence = {"path": doc_path, "error": doc_error}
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
                    evidence=doc_evidence,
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
                # with_source keeps everything the extractor worked out —
                # page, part, scheme, tags — instead of rebuilding the
                # clause from four of its fields and dropping the rest.
                for c in clause_extractor.extract_clauses(text):
                    clauses.append(c.with_source(source_file))
            state["clauses_list"] = [c.as_dict() for c in clauses]
            state["clauses"] = clause_extractor.render_for_prompt(clauses)
            state["clause_sources"] = [c.source_anchor() for c in clauses]
            status, summary = "ok", clause_extractor.summary_line(clauses)
            # Every anchor the decision may later cite, with the document
            # it came from — so a source in the output can be traced back
            # to the step and the file that produced it.
            node_evidence = {
                "method": "deterministic-headings-and-keyword",
                "scheme": (
                    clauses[0].scheme if clauses else "none recognised"
                ),
                "documentsScanned": [
                    {"filename": name or "(inline text)", "chars": len(text)}
                    for name, text in pairs
                ],
                "clauses": [
                    {
                        "anchor": c.source_anchor(),
                        "section": c.section,
                        "type": c.type,
                        "tags": list(c.tags),
                        "title": c.title,
                        "sourceFile": c.source_file,
                        "page": c.page,
                        "part": c.part,
                        "scheme": c.scheme,
                        "textChars": len(c.text),
                    }
                    for c in clauses
                ],
            }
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
                    evidence=node_evidence,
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
            # Rule-by-rule outcomes, not just the pass count: when the
            # rules decide the verdict, each one has to be inspectable.
            node_evidence = {
                "rulesEvaluated": [r.as_dict() for r in results],
                "score": validation_score,
            }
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
                    evidence=node_evidence,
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
            node_evidence = {
                "threshold": threshold,
                "observedScore": confidence,
                "passed": passed,
                "source": "upstream validator pass-rate",
            }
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
                    evidence=node_evidence,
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
            node_evidence = {
                "threshold": threshold,
                "candidates": candidates,
                "method": "softmax over candidate-token logprobs",
            }
            if not context.strip():
                state["ai_confidence"] = None
                status, summary = (
                    "warn",
                    "AI confidence probe skipped: no upstream clauses or document text.",
                )
                node_evidence["outcome"] = "skipped: no upstream context"
            elif probe_model is None:
                state["ai_confidence"] = None
                status, summary = (
                    "warn",
                    "AI confidence probe skipped: Ollama unreachable.",
                )
                node_evidence["outcome"] = "skipped: no model runtime"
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
                node_evidence["promptHash"] = audit.sha256_text(probe_prompt)
                node_evidence["prompt"] = _record_prompt(probe_prompt)
                node_evidence["model"] = probe_model
                node_evidence["modelIdentity"] = model_identity.ollama_identity(
                    probe_model,
                    digests=ollama_digests,
                    runtime_version=ollama_version,
                )
                if result is None or result.error:
                    err = result.error if result else "no_result"
                    state["ai_confidence"] = None
                    status, summary = (
                        "warn",
                        f"AI confidence probe failed ({err}). "
                        "This Ollama build may not expose logprobs.",
                    )
                    node_evidence["outcome"] = f"failed: {err}"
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
                    node_evidence["outcome"] = "measured"
                    node_evidence["verdict"] = result.verdict
                    node_evidence["confidence"] = result.confidence
                    node_evidence["probabilities"] = result.probs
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
                    evidence=node_evidence,
                )
            )
            continue

        # Transformer renders one slot of the run state into JSON / CSV /
        # Markdown and attaches the rendered payload to the trace entry as
        # an artifact. Optionally writes the same payload to disk at the
        # configured output_path.
        if node.type == "router":
            outcome = _run_router_node(node, state, edges_out.get(node.id, []))
            if outcome.blocked is not None:
                return _blocked_result(
                    node, trace, cursor, outcome.blocked,
                    evidence=outcome.evidence,
                    downstream=[n.id for n in ordered[index + 1 :]],
                    adapter_id=adapter_id,
                    adapter_version=adapter_version,
                )
            dead_edges |= outcome.dead_edges
            state[_DEAD_EDGES_KEY] = sorted(dead_edges)
            cursor = cursor + timedelta(milliseconds=_NODE_STEP_MS)
            trace.append(
                TraceEntry(
                    nodeId=node.id,
                    nodeType=node.type,
                    label=node.label,
                    group=node.group,
                    status=outcome.status,
                    summary=outcome.summary,
                    startedAt=node_started,
                    finishedAt=cursor,
                    evidence=outcome.evidence,
                )
            )
            continue

        if node.type == "decision_output":
            status, summary, decision_evidence = _run_decision_output_node(
                node, trace, state
            )
            cursor = cursor + timedelta(milliseconds=_NODE_STEP_MS)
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
                    evidence=decision_evidence,
                )
            )
            continue

        if node.type == "report_generator":
            artifact, status, summary = _run_report_node(
                node,
                workflow,
                trace,
                state,
                run_id=run_id,
                started_at=node_started,
                review=resume.review if resume is not None else None,
            )
            cursor = cursor + timedelta(milliseconds=_NODE_STEP_MS)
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
                    artifact=artifact,
                    evidence=(
                        {
                            "artifactSha256": audit.sha256_text(artifact.content),
                            "format": artifact.format,
                            "byteSize": artifact.byte_size,
                            "savedPath": artifact.saved_path,
                        }
                        if artifact is not None
                        else None
                    ),
                )
            )
            continue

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
                    # Digest the rendered payload so a downloaded file can
                    # be matched back to the run that produced it.
                    evidence=(
                        {
                            "artifactSha256": audit.sha256_text(artifact.content),
                            "format": artifact.format,
                            "byteSize": artifact.byte_size,
                            "savedPath": artifact.saved_path,
                        }
                        if artifact is not None
                        else None
                    ),
                )
            )
            continue

        # Resolve the Task that drives prompt rendering. For the new
        # generic AI node types (classifier / generator), the binding lives
        # in node.config.task_id — the user picks any compatible Task in
        # the drawer, decoupled from node.type.
        task = _resolve_task_for_node(node, tasks)
        if node.group == "ai":
            task_block = _task_gate(node, task, adapter, purpose)
            if task_block is not None:
                return _blocked_result(
                    node, trace, cursor, task_block,
                    evidence={
                        "taskId": task.id if task else (node.config or {}).get("task_id"),
                        "taskVersion": task.version if task else _pinned_task_version(node),
                        "adapterTaskVersion": adapter.task_version if adapter else None,
                    },
                    downstream=[n.id for n in ordered[index + 1 :]],
                    adapter_id=adapter_id,
                    adapter_version=adapter_version,
                )

        if (
            node.group == "ai"
            and adapter is not None
            and adapter.weights_path
        ):
            # Trained LoRA bound — route through HF inference. Bypasses the
            # Ollama installed-models check entirely; the adapter knows its
            # own base model.
            step = _run_hf_node(node, state, adapter, task)
        elif use_ollama and node.group == "ai":
            base_model, status_override, prefix = _resolve_ai_model(
                node, adapter, fallback_model, installed_names
            )
            step = _run_ai_node(node, state, base_model, task, prefix=prefix)
            if status_override is not None:
                step.status = status_override
        elif node.group == "ai":
            # An AI node with no runtime behind it. The node claims to have
            # reasoned and nothing did, so this is a placeholder, not a
            # result — see _placeholder_step.
            step = _placeholder_step(
                node,
                state,
                reason=(
                    "No model runtime was available (Ollama unreachable and "
                    "no local LoRA weights bound), so nothing was analysed."
                ),
                task=task,
            )
        else:
            # A node type with no implementation (router, decision_output,
            # report_generator…). Marked synthetic but left at `ok`: an
            # unbuilt step is a gap in the product, not a finding that
            # warrants review.
            step = _placeholder_step(
                node,
                state,
                reason=f"Node type {node.type!r} has no implementation yet.",
                status="ok",
                task=task,
            )

        if node.group == "ai":
            _apply_answer_contract(step, task)

        if step.blocked is not None:
            return _blocked_result(
                node, trace, cursor, step.blocked,
                evidence=step.evidence or {},
                downstream=[n.id for n in ordered[index + 1 :]],
                adapter_id=adapter_id,
                adapter_version=adapter_version,
                prompt_hash=step.prompt_hash,
            )

        if (
            step.model
            and step.evidence is not None
            and str(step.evidence.get("inference", "")).startswith("ollama")
        ):
            step.evidence["modelIdentity"] = model_identity.ollama_identity(
                step.model, digests=ollama_digests, runtime_version=ollama_version
            )

        if node.adapter_id and adapter is None:
            # Binding points at a deleted adapter. The run cannot say which
            # weights produced this step, which is an audit failure on its
            # own terms.
            step.status = "warn"
            step.summary = (
                f"[binding broken: adapter {node.adapter_id!r} not in registry] "
                + step.summary
            )
            step.evidence = {
                **(step.evidence or {}),
                "brokenAdapterBinding": node.adapter_id,
            }

        step_ms = step.latency_ms if step.latency_ms is not None else _NODE_STEP_MS

        # Stash the step's output into state under a well-known slot so
        # downstream nodes can consume it. The summary carries the
        # [adapter ...] prefix; strip it so prompt templates render with
        # just the model output.
        if node.type in _AI_GENERIC_TYPES:
            slot = _resolve_ai_output_slot(node)
        else:
            slot = _OUTPUT_SLOTS.get(node.type)
        if slot:
            state[slot] = _strip_adapter_prefix(step.summary)
            # Remember which step filled the slot and whether it really ran,
            # so a Decision Output or Router never treats placeholder text
            # as a finding.
            origins = dict(state.get(_SLOT_ORIGIN_KEY) or {})
            origins[slot] = {
                "nodeId": node.id,
                "synthetic": step.synthetic,
                "status": step.status,
            }
            state[_SLOT_ORIGIN_KEY] = origins

        cursor = cursor + timedelta(milliseconds=step_ms)
        trace.append(
            TraceEntry(
                nodeId=node.id,
                nodeType=node.type,
                label=node.label,
                group=node.group,
                status=step.status,
                summary=step.summary,
                startedAt=node_started,
                finishedAt=cursor,
                model=step.model,
                totalTokens=step.total_tokens,
                latencyMs=step.latency_ms,
                adapterId=adapter_id,
                adapterVersion=adapter_version,
                prompt=step.prompt,
                promptHash=step.prompt_hash,
                promptChars=step.prompt_chars,
                systemPrompt=step.system_prompt,
                taskId=step.task_id,
                taskTemplateHash=step.task_template_hash,
                synthetic=step.synthetic,
                evidence=step.evidence,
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
                        + (
                            f" Changed the decision to {review.override['finalDecision']}."
                            if review.override
                            else ""
                        )
                    ),
                    "finished_at": review.reviewed_at,
                    "synthetic": False,
                    "evidence": {
                        **(entry.evidence or {}),
                        "reviewer": review.reviewer,
                        "decision": review.decision,
                        "reviewedAt": review.reviewed_at.isoformat(),
                        "note": review.note,
                        **(
                            {
                                "failureTags": [
                                    t.model_dump(by_alias=True, mode="json")
                                    for t in review.failure_tags
                                ]
                            }
                            if review.failure_tags
                            else {}
                        ),
                        **(
                            {
                                "reviewForm": review.form,
                                "answers": len(review.responses),
                                "clausesJudged": len(review.clause_judgements),
                                "clausesAdded": len(review.added_clauses),
                            }
                            if review.form
                            else {}
                        ),
                        **({"override": review.override} if review.override else {}),
                    },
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
            # Not 0.0: a reviewer rejecting a run says nothing about how
            # confident any step was, and a zero reads as a measurement.
            "confidence": None,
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
        if not (isinstance(task_id, str) and task_id):
            return None
    else:
        task_id = node.type
    pinned = _pinned_task_version(node)
    if pinned is not None:
        # A node that pins a version gets exactly that version or nothing;
        # _task_gate stops the run when it is missing.
        return tasks.get(f"{task_id}@{pinned}")
    return tasks.get(task_id)


def _pinned_task_version(node: WorkflowNode) -> int | None:
    raw = (node.config or {}).get("task_version")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def _task_gate(
    node: WorkflowNode,
    task: Task | None,
    adapter: Adapter | None,
    purpose: str,
) -> str | None:
    """Why this AI step may not run with its task, or None.

    Fails closed in three cases: the node pins a task version that does
    not exist; a decision run would use a task that was never published;
    a bound adapter was trained for a different task version than the
    one this step uses.
    """
    pinned = _pinned_task_version(node)
    if pinned is not None and task is None:
        task_id = (node.config or {}).get("task_id") or node.type
        return (
            f"The step pins task {task_id!r} v{pinned}, which does not exist, "
            "so what the step should be asked cannot be identified."
        )
    if task is None:
        return None
    if purpose != "test" and task.draft and task.published_version is None:
        return (
            f"Task {task.id!r} has never been published. Decision runs use "
            "published task versions only (a test run may use the draft)."
        )
    if (
        adapter is not None
        and adapter.task_version is not None
        and task.version is not None
        and adapter.task_version != task.version
    ):
        return (
            f"Adapter {adapter.id} v{adapter.version} was trained for task "
            f"{task.id!r} v{adapter.task_version}, but this step uses "
            f"v{task.version}. Pin the node to v{adapter.task_version} or "
            "train an adapter for the new version."
        )
    return None


def _apply_answer_contract(step: AiStep, task: Task | None) -> None:
    """Record the task version and, for a classifier, which label the
    answer gives. An answer that names no label is handled as the task
    says: sent to review, stopped, or recorded as unknown."""
    if task is None:
        return
    evidence = dict(step.evidence or {})
    if task.version is not None and task.content_hash:
        evidence["task"] = {"version": task.version, "hash": task.content_hash}
    labels = task_contract.clean_labels(task.labels)
    if (
        task.kind == "classifier"
        and labels
        and step.status == "ok"
        and not step.synthetic
        and step.blocked is None
    ):
        matched = task_contract.match_label(task, _strip_adapter_prefix(step.summary))
        answer: dict[str, Any] = {"matched": matched, "labels": labels}
        if matched is None:
            policy = task.unmatched_answer
            answer["unmatched"] = policy
            if policy == "unknown":
                answer["matched"] = "unknown"
            elif policy == "fail":
                step.status = "error"
                step.blocked = (
                    f"The answer names none of task {task.id!r}'s labels "
                    f"({', '.join(labels)}), and the task says to stop."
                )
            else:
                step.status = "warn"
                step.summary = "[answer matches no label] " + step.summary
        evidence["answer"] = answer
    if evidence:
        step.evidence = evidence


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
    """Pick the Ollama model for an AI node that has no adapter.

    Returns (model_name, forced_status_or_none, summary_prefix).

    Adapter-bound steps never reach Ollama: `_adapter_gate` either sends
    them to their own LoRA weights or stops the run. This used to fall
    back to the default model when the adapter's base model wasn't
    installed, which put an answer on record under an adapter's name that
    the adapter never gave.
    """
    if adapter is not None:  # pragma: no cover - guarded by _adapter_gate
        raise RuntimeError(
            f"adapter-bound step {node.id} reached the Ollama path"
        )
    return fallback_model, None, ""


# Adapter statuses a run may use. A decision run needs an adapter someone
# validated; a test run (e.g. trying a freshly trained adapter) may use
# any adapter that hasn't been withdrawn. Deprecated never runs.
_DECISION_ADAPTER_STATUSES = frozenset({"validated", "published"})
_TEST_ADAPTER_STATUSES = frozenset({"draft", "trained", "validated", "published"})


def _adapter_gate(
    node: WorkflowNode, adapter: Adapter | None, purpose: str
) -> tuple[str | None, dict[str, Any]]:
    """(reason the step may not run, evidence). Reason None means go.

    Checks, in order: the adapter exists; its status allows this kind of
    run; it has trained weights on disk; those weights still hash to what
    was registered at training time.
    """
    if adapter is None:
        return (
            f"The step is bound to adapter {node.adapter_id!r}, which is no "
            "longer in the registry, so the weights that should answer it "
            "cannot be identified.",
            {"brokenAdapterBinding": node.adapter_id},
        )
    evidence: dict[str, Any] = {
        "adapterStatus": adapter.status,
        "runPurpose": purpose,
        "registeredWeightsSha256": adapter.weights_sha256,
    }
    allowed = (
        _TEST_ADAPTER_STATUSES if purpose == "test" else _DECISION_ADAPTER_STATUSES
    )
    if adapter.status not in allowed:
        if adapter.status == "deprecated":
            why = "it is deprecated"
        else:
            why = (
                f"its status is {adapter.status!r}; decision runs only use "
                "validated or published adapters (a test run may use it)"
            )
        return (f"Adapter {adapter.id} v{adapter.version} may not run: {why}.", evidence)

    from app.services import hf_inference

    if not adapter.weights_path or not hf_inference.has_local_weights(
        adapter.weights_path
    ):
        return (
            f"Adapter {adapter.id} v{adapter.version} has no trained weights "
            "on disk. Running the base model alone under the adapter's name "
            "would misstate what produced this step.",
            evidence,
        )
    actual = model_identity.weights_sha256(adapter.weights_path)
    evidence["weightsSha256"] = actual
    if adapter.weights_sha256 and actual != adapter.weights_sha256:
        return (
            f"Adapter {adapter.id} v{adapter.version}'s weights on disk no "
            "longer match the hash registered when it was trained.",
            evidence,
        )
    return None, evidence


def _blocked_result(
    node: WorkflowNode,
    trace: list[TraceEntry],
    cursor: datetime,
    reason: str,
    *,
    evidence: dict[str, Any],
    downstream: list[str],
    adapter_id: str | None,
    adapter_version: str | None,
    prompt_hash: str | None = None,
) -> ExecutionResult:
    """Stop the run at a step that may not run, and say so on the record.

    The run ends `failed` with no output: nothing downstream executed, and
    a decision assembled without this step would not be the workflow's.
    """
    cursor = cursor + timedelta(milliseconds=_NODE_STEP_MS)
    trace.append(
        TraceEntry(
            nodeId=node.id,
            nodeType=node.type,
            label=node.label,
            group=node.group,
            status="error",
            summary=(
                f"[blocked] {reason} The run stopped here; "
                f"{len(downstream)} downstream step(s) did not execute."
            ),
            startedAt=cursor,
            finishedAt=cursor,
            adapterId=adapter_id,
            adapterVersion=adapter_version,
            promptHash=prompt_hash,
            evidence={
                **evidence,
                "blocked": reason,
                "notExecutedNodeIds": downstream,
            },
        )
    )
    return ExecutionResult(
        status="failed", output=None, trace=trace, finished_at=cursor
    )


# ---------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------

ROUTER_OPERATORS: dict[str, str] = {
    "equals": "is equal to",
    "not_equals": "is not equal to",
    "contains": "contains",
    "gte": "is at least",
    "lt": "is below",
    "is_true": "is true",
    "is_false": "is false",
    "exists": "has a value",
}
_NO_VALUE_OPERATORS = {"is_true", "is_false", "exists"}
_TRUE_WORDS = {"true", "yes", "passed", "pass", "1"}
_FALSE_WORDS = {"false", "no", "failed", "fail", "0"}


@dataclass
class _RouterOutcome:
    status: TraceStatus
    summary: str
    evidence: dict[str, Any]
    dead_edges: set[str] = field(default_factory=set)
    blocked: str | None = None


def _read_path(state: dict[str, Any], path: str) -> tuple[bool, Any]:
    """Read "a.b.c" from run state. Returns (found, value)."""
    current: Any = state
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return False, None
    return True, current


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    return None


def _evaluate(operator: str, actual: Any, expected: str) -> tuple[bool | None, str | None]:
    """(result, problem). Result None means it could not be evaluated."""
    if operator == "exists":
        return actual is not None and str(actual).strip() != "", None
    if operator in ("is_true", "is_false"):
        as_bool = _as_bool(actual)
        if as_bool is None:
            return None, f"value {str(actual)[:60]!r} is not true or false"
        return as_bool if operator == "is_true" else not as_bool, None
    if operator in ("gte", "lt"):
        try:
            number = float(actual)
            limit = float(expected)
        except (TypeError, ValueError):
            return None, f"cannot compare {str(actual)[:60]!r} with {expected!r} as numbers"
        return (number >= limit) if operator == "gte" else (number < limit), None
    text = str(actual).strip().lower()
    want = expected.strip().lower()
    if operator == "equals":
        return text == want, None
    if operator == "not_equals":
        return text != want, None
    if operator == "contains":
        return want in text, None
    return None, f"unknown operator {operator!r}"


def _run_router_node(
    node: WorkflowNode, state: dict[str, Any], out_edges: list[WorkflowEdge]
) -> _RouterOutcome:
    """Check one condition on the run state and switch off the other branch.

    A misconfigured Router stops the run: guessing a branch would put a
    decision on record that the workflow's author never defined. A
    condition that can't be evaluated (the value is missing, or isn't a
    number) takes the "no" branch and flags the step, so a person sees it.
    """
    config = node.config or {}
    path = str(config.get("field") or "").strip()
    operator = str(config.get("operator") or "").strip()
    expected = str(config.get("value") if config.get("value") is not None else "").strip()
    yes_target = str(config.get("true_target") or "").strip()
    no_target = str(config.get("false_target") or "").strip()
    targets = {e.target for e in out_edges}
    evidence: dict[str, Any] = {
        "field": path,
        "operator": operator,
        "value": expected,
        "trueTarget": yes_target,
        "falseTarget": no_target or None,
    }

    problem: str | None = None
    if not path:
        problem = "no field to check is set"
    elif operator not in ROUTER_OPERATORS:
        problem = f"operator {operator!r} is not one of {', '.join(ROUTER_OPERATORS)}"
    elif operator not in _NO_VALUE_OPERATORS and not expected:
        problem = f"operator {operator!r} needs a value to compare with"
    elif not yes_target:
        problem = "no 'yes' branch is chosen"
    elif yes_target not in targets:
        problem = f"the 'yes' branch {yes_target!r} is not connected to this Router"
    elif no_target and no_target not in targets:
        problem = f"the 'no' branch {no_target!r} is not connected to this Router"
    elif no_target == yes_target:
        problem = "the 'yes' and 'no' branches are the same node"
    else:
        stray = sorted(targets - {yes_target, no_target})
        if stray:
            problem = (
                "it has connections that are neither the 'yes' nor the 'no' "
                f"branch: {', '.join(stray)}"
            )
    if problem is not None:
        return _RouterOutcome(
            status="error",
            summary="",
            evidence=evidence,
            blocked=f"Router {node.label!r} is not set up correctly: {problem}.",
        )

    found, actual = _read_path(state, path)
    flagged: str | None = None
    if not found or actual is None:
        result: bool | None = None
        flagged = f"'{path}' has no value at this point in the run"
    else:
        result, flagged = _evaluate(operator, actual, expected)
    took_yes = bool(result)
    chosen = yes_target if took_yes else (no_target or None)
    dead = {
        e.id
        for e in out_edges
        if e.target != chosen
    }
    evidence.update(
        {
            "actual": None if actual is None else str(actual)[:200],
            "result": result,
            "chosenTarget": chosen,
            "deadEdgeIds": sorted(dead),
        }
    )
    phrase = ROUTER_OPERATORS[operator]
    condition = f"'{path}' {phrase}" + ("" if operator in _NO_VALUE_OPERATORS else f" {expected!r}")
    where = f"to {chosen}" if chosen else "nowhere (this path ends here)"
    if flagged is not None:
        evidence["problem"] = flagged
        return _RouterOutcome(
            status="warn",
            summary=(
                f"Could not check whether {condition}: {flagged}. Took the "
                f"'no' branch {where}; please check this route."
            ),
            evidence=evidence,
            dead_edges=dead,
        )
    return _RouterOutcome(
        status="ok",
        summary=(
            f"Checked whether {condition} (value {str(actual)[:60]!r}): "
            f"{'yes' if took_yes else 'no'}. Routed {where}."
        ),
        evidence=evidence,
        dead_edges=dead,
    )


# ---------------------------------------------------------------------
# Decision Output
# ---------------------------------------------------------------------

DECISION_SOURCES = ("auto", "validation", "ai_confidence", "ai_output")


def _run_decision_output_node(
    node: WorkflowNode, trace: list[TraceEntry], state: dict[str, Any]
) -> tuple[TraceStatus, str, dict[str, Any]]:
    """Fix the run's decision, and say exactly where it came from.

    Without this node the decision is picked by a default precedence
    (rules, then measured confidence, then the last AI answer). With it,
    the workflow's author names the source, and a source that has nothing
    to offer yields "No decision produced" rather than falling through to
    something else.
    """
    config = node.config or {}
    source = str(config.get("decision_from") or "auto").strip()
    slot = str(config.get("slot") or "").strip()
    evidence: dict[str, Any] = {"decisionFrom": source}
    existing = state.get(_DECISION_KEY)
    if _override_note(existing):
        # A reviewer changed the decision at an earlier Human Review gate.
        # Their decision stands; recomputing it from the AI would undo it.
        evidence.update(
            {
                "decision": existing["decision"],
                "confidence": None,
                "keptOverride": True,
                "reviewer": existing.get("reviewer"),
            }
        )
        return (
            "ok",
            f"Decision: {existing['decision']} (changed at human review by "
            f"{existing.get('reviewer') or 'the reviewer'}; kept).",
            evidence,
        )
    decision: str | None = None
    confidence: float | None = None
    problem: str | None = None

    if source not in DECISION_SOURCES:
        problem = f"unknown decision source {source!r}"
    elif source == "auto":
        types = {e.node_type for e in trace}
        decision, confidence = _decision_from_trace(trace, types, state)
        if decision == "No decision produced":
            problem = "no earlier step produced anything to decide on"
    elif source == "validation":
        validation = state.get("validation_result")
        if isinstance(validation, dict) and validation.get("rules"):
            ok = int(validation.get("failed", 0)) == 0 and int(validation.get("errored", 0)) == 0
            decision = "Validation passed" if ok else "Validation failed"
            confidence = float(validation.get("score", 0.0))
        else:
            problem = "no Validator ran before this node"
    elif source == "ai_confidence":
        measured = state.get("ai_confidence")
        verdict = state.get("ai_verdict")
        if isinstance(measured, (int, float)) and verdict:
            decision, confidence = str(verdict), float(measured)
        else:
            problem = "no AI Confidence Filter measured a confidence before this node"
    else:  # ai_output
        evidence["slot"] = slot
        origin = (state.get(_SLOT_ORIGIN_KEY) or {}).get(slot)
        value = state.get(slot) if slot else None
        if not slot:
            problem = "no AI output slot is chosen"
        elif value in (None, ""):
            problem = f"the AI output '{slot}' is empty or was not produced"
        elif origin and origin.get("synthetic"):
            problem = (
                f"the AI output '{slot}' is placeholder text (no model ran), "
                "so it is not a decision"
            )
        else:
            head = str(value).strip().splitlines()[0].strip()
            decision = head[:80] or None
            if decision is None:
                problem = f"the AI output '{slot}' is empty"

    if problem is not None or decision is None:
        state[_DECISION_KEY] = {
            "decision": "No decision produced",
            "confidence": None,
            "source": source,
        }
        evidence.update({"decision": "No decision produced", "confidence": None, "problem": problem})
        return (
            "warn",
            f"No decision produced: {problem}.",
            evidence,
        )
    state[_DECISION_KEY] = {
        "decision": decision,
        "confidence": confidence,
        "source": source,
    }
    evidence.update({"decision": decision, "confidence": confidence})
    conf = "not measured" if confidence is None else f"{confidence:.2f}"
    return (
        "ok",
        f"Decision: {decision} (confidence {conf}; taken from {source}).",
        evidence,
    )


# ---------------------------------------------------------------------
# Report Generator
# ---------------------------------------------------------------------


def _run_report_node(
    node: WorkflowNode,
    workflow: Workflow,
    trace: list[TraceEntry],
    state: dict[str, Any],
    *,
    run_id: str | None,
    started_at: datetime,
    review: "ReviewRecord | None",
) -> tuple[TraceArtifact, TraceStatus, str]:
    """Write a readable Markdown report of the run so far.

    The report is for people who will not open the app: the decision,
    where it came from, every step with its status, the sources, the
    review, and a plain list of what weakens the result. It is attached
    to the step (downloadable) and its sha256 is on the record, so a copy
    found later can be matched to this run.
    """
    config = node.config or {}
    title = str(config.get("title") or "").strip() or f"{workflow.name} report"
    include_prompts = _as_bool(config.get("include_prompts")) is True
    output_path = str(config.get("output_path") or "").strip()

    chosen = state.get(_DECISION_KEY)
    if isinstance(chosen, dict) and "decision" in chosen:
        decision, confidence = str(chosen["decision"]), chosen.get("confidence")
        decided_by = _override_note(chosen) or f"Decision Output node (source: {chosen.get('source')})"
    else:
        types = {e.node_type for e in trace}
        decision, confidence = _decision_from_trace(trace, types, state)
        decided_by = "default precedence (no Decision Output node ran before this report)"

    lines: list[str] = [f"# {title}", ""]
    lines.append(f"- Run: `{run_id or 'not stored yet'}`")
    lines.append(f"- Workflow: {workflow.name} (v{workflow.version})")
    lines.append(f"- Written: {audit.iso_utc(started_at)}")
    lines.append("")
    lines.append("## Decision")
    lines.append("")
    conf = "not measured" if confidence is None else f"{float(confidence):.2f}"
    lines.append(f"**{decision}** (confidence {conf})")
    lines.append("")
    lines.append(f"Decided by: {decided_by.rstrip('.')}.")
    lines.append("")

    sources = list(state.get("clause_sources") or [])
    lines.append("## Sources")
    lines.append("")
    if sources:
        lines.extend(f"- {src}" for src in sources)
    else:
        lines.append("No step produced a source reference.")
    lines.append("")

    if review is not None:
        lines.append("## Human review")
        lines.append("")
        lines.append(
            f"{review.decision.capitalize()} by {review.reviewer} at "
            f"{audit.iso_utc(review.reviewed_at)}."
            + (f" Note: {review.note}" if review.note else "")
        )
        lines.append("")

    lines.append("## Steps")
    lines.append("")
    lines.append("| # | Step | Type | Status | Model | Result |")
    lines.append("|---|------|------|--------|-------|--------|")
    for i, entry in enumerate(trace, start=1):
        status = entry.status + (" (placeholder)" if entry.synthetic else "")
        identity = (entry.evidence or {}).get("modelIdentity") or {}
        model = entry.model or ""
        if identity.get("digest"):
            model += f" @{str(identity['digest'])[:19]}"
        elif identity.get("weightsSha256"):
            model += f" weights {str(identity['weightsSha256'])[:12]}"
        result = _strip_adapter_prefix(entry.summary).replace("\n", " ").replace("|", "/")
        lines.append(
            f"| {i} | {entry.label} | {entry.node_type} | {status} | {model} | {result[:200]} |"
        )
    lines.append("")

    skipped = list(state.get(_SKIPPED_KEY) or [])
    if skipped:
        lines.append(f"Not run (branch not taken): {', '.join(skipped)}.")
        lines.append("")

    caveats: list[str] = []
    placeholders = [e for e in trace if e.synthetic]
    if placeholders:
        caveats.append(
            "Placeholder output (no model or no implementation): "
            + ", ".join(e.label for e in placeholders)
            + ". This is not a completed assessment."
        )
    flagged = [e for e in trace if e.status in ("warn", "error") and not e.synthetic]
    if flagged:
        caveats.append("Flagged steps: " + ", ".join(e.label for e in flagged) + ".")
    if review is None and any(e.node_type == "human_review" for e in trace):
        caveats.append("A human review step was reached but not signed off.")
    lines.append("## What to be careful about")
    lines.append("")
    if caveats:
        lines.extend(f"- {c}" for c in caveats)
    else:
        lines.append("Nothing flagged so far. The full audit record is the reference.")
    lines.append("")

    if include_prompts:
        lines.append("## Prompts")
        lines.append("")
        for entry in trace:
            if entry.prompt:
                lines.append(f"### {entry.label}")
                lines.append("")
                lines.append("```")
                lines.append(entry.prompt)
                lines.append("```")
                lines.append("")

    lines.append(
        "This report is a summary. The audit record of the run "
        "(GET /runs/{id}/audit) is complete and hash-verified."
    )
    content = "\n".join(lines) + "\n"
    rendered = transformer.Rendered(
        content=content, content_type="text/markdown", extension="md"
    )

    saved_path: str | None = None
    write_error: str | None = None
    if output_path:
        try:
            target_dir = Path(output_path)
            target_dir.mkdir(parents=True, exist_ok=True)
            full = target_dir / _artifact_filename(node, "markdown", run_id, started_at)
            full.write_text(content, encoding="utf-8")
            saved_path = str(full)
        except OSError as exc:
            write_error = str(exc)

    artifact = _build_artifact(
        node, "markdown", rendered, "report", run_id, started_at, output_path=saved_path
    )
    size = f"{len(content.encode('utf-8')):,} bytes"
    if write_error:
        return (
            artifact,
            "warn",
            f"Wrote report '{title}' ({size}) but saving to {output_path!r} failed: {write_error}",
        )
    where = f" and saved it to {saved_path}" if saved_path else ""
    return artifact, "ok", f"Wrote report '{title}' ({size}){where}."
