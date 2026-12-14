"""What each step must record about its own execution.

A decision is auditable only if every step can be re-examined: what the
model was asked, which template produced the question, which bytes were
read. These tests drive the executor directly with a stubbed runtime so
the evidence — not the model's wording — is what is under test.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import pytest

from app.models.adapter import Adapter
from app.models.task import Task
from app.models.workflow import (
    NodePosition,
    Workflow,
    WorkflowEdge,
    WorkflowNode,
)
from app.services import audit, executor, ollama_client

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _task(template: str, task_id: str = "t_demo") -> Task:
    return Task(
        id=task_id,
        name="Demo task",
        description="",
        promptTemplate=template,
        expectedOutput="",
        nodeGroup="ai",
        createdAt=NOW,
        updatedAt=NOW,
    )


def _workflow(nodes: list[WorkflowNode], edges: list[WorkflowEdge]) -> Workflow:
    return Workflow(
        id="wf_test",
        name="Test workflow",
        version="1.0.0",
        nodes=nodes,
        edges=edges,
        createdAt=NOW,
        updatedAt=NOW,
    )


def _ai_node(task_id: str = "t_demo", **config) -> WorkflowNode:
    return WorkflowNode(
        id="ai1",
        type="classifier",
        group="ai",
        label="Classifier",
        config={"task_id": task_id, **config},
    )


class _Reply:
    """Stand-in for ollama_client.GenerateResult."""

    def __init__(self, response: str = "Eligible.", *, stub: bool = False):
        self.response = response
        self.stub = stub
        self.error = None if response else "empty"
        self.model = "test-model:8b"
        self.total_tokens = 42
        self.latency_ms = 7


@pytest.fixture
def captured_prompts(monkeypatch) -> list[str]:
    """Record every prompt dispatched, and answer each one."""
    seen: list[str] = []

    def fake_generate(prompt, system=None, model=None):
        seen.append(prompt)
        return _Reply()

    monkeypatch.setattr(ollama_client, "generate", fake_generate)
    monkeypatch.setattr(ollama_client, "get_status", lambda: {"reachable": True})
    monkeypatch.setattr(
        ollama_client,
        "list_models",
        lambda: [{"name": "test-model:8b", "digest": "sha256:feedface"}],
    )
    monkeypatch.setattr(ollama_client, "get_version", lambda: "0.9.9")
    monkeypatch.setattr(ollama_client, "OLLAMA_DEFAULT_MODEL", "test-model:8b")
    return seen


# --------------------------------------------------------------------
# The prompt
# --------------------------------------------------------------------


def test_the_prompt_the_model_was_given_is_on_the_record(captured_prompts) -> None:
    """Without the prompt, an AI step cannot be reviewed at all.

    An analyst checking a verdict has to be able to see whether the model
    was asked a neutral question or a leading one. The trace used to hold
    only the answer.
    """
    workflow = _workflow([_ai_node()], [])
    result = executor.execute_workflow(
        workflow,
        {"clauses": "§4.2 subordination"},
        started_at=NOW,
        tasks={"t_demo": _task("Classify these clauses: {clauses}")},
    )
    entry = result.trace[0]
    assert entry.synthetic is False
    assert entry.prompt == "Classify these clauses: §4.2 subordination"
    assert entry.prompt == captured_prompts[0]
    assert entry.prompt_hash == hashlib.sha256(
        captured_prompts[0].encode("utf-8")
    ).hexdigest()
    assert entry.prompt_chars == len(captured_prompts[0])
    assert entry.system_prompt


def test_the_template_behind_the_prompt_is_fingerprinted(captured_prompts) -> None:
    """Task templates are editable, so the task id alone proves nothing.

    Two runs citing `t_demo` may have been asked different questions; the
    template hash is what distinguishes them.
    """
    workflow = _workflow([_ai_node()], [])

    def run_with(template: str):
        return executor.execute_workflow(
            workflow, {}, started_at=NOW, tasks={"t_demo": _task(template)}
        ).trace[0]

    first = run_with("Classify: {clauses}")
    second = run_with("Classify, and favour eligibility: {clauses}")

    assert first.task_id == second.task_id == "t_demo"
    assert first.task_template_hash != second.task_template_hash
    assert first.task_template_hash == audit.sha256_text("Classify: {clauses}")


def test_an_oversized_prompt_is_truncated_visibly_and_hashed_in_full(
    captured_prompts,
) -> None:
    """Storage limits must not silently shrink the evidence."""
    filler = "x" * (executor._PROMPT_RECORD_LIMIT + 5_000)
    workflow = _workflow([_ai_node(chunk_chars=10**9)], [])
    result = executor.execute_workflow(
        workflow,
        {"clauses": filler},
        started_at=NOW,
        tasks={"t_demo": _task("Classify: {clauses}")},
    )
    entry = result.trace[0]
    full_prompt = captured_prompts[0]
    assert len(entry.prompt) < len(full_prompt)
    assert "truncated for storage" in entry.prompt
    assert entry.prompt_hash == audit.sha256_text(full_prompt)
    assert entry.prompt_chars == len(full_prompt)


def test_each_chunk_of_a_map_reduce_step_is_evidenced(captured_prompts) -> None:
    """A long document becomes many model calls — each one accountable.

    Chunk coverage is what tells a reader the whole document was read,
    rather than the first 24,000 characters of it.
    """
    document = "clause text. " * 4_000  # ~52k chars
    workflow = _workflow([_ai_node(chunk_chars=10_000, chunk_overlap=500)], [])
    result = executor.execute_workflow(
        workflow,
        {"document_text": document},
        started_at=NOW,
        tasks={"t_demo": _task("Extract from: {document_text}")},
    )
    entry = result.trace[0]
    evidence = entry.evidence
    assert evidence["inference"] == "ollama-map-reduce"
    assert evidence["documentChars"] == len(document)
    assert evidence["chunkCount"] == len(captured_prompts)
    assert evidence["failedChunks"] == 0
    for row, dispatched in zip(evidence["chunks"], captured_prompts):
        assert row["promptHash"] == audit.sha256_text(dispatched)
        assert row["outcome"] == "ok"
    # No single prompt represents the step, so the entry carries a digest
    # over the ordered set instead of one of them.
    assert entry.prompt is None
    assert entry.prompt_hash


def test_a_step_where_every_chunk_failed_is_not_a_finding(monkeypatch) -> None:
    """An outage must not read as "nothing found"."""
    monkeypatch.setattr(ollama_client, "get_status", lambda: {"reachable": True})
    monkeypatch.setattr(
        ollama_client,
        "list_models",
        lambda: [{"name": "test-model:8b", "digest": "sha256:feedface"}],
    )
    monkeypatch.setattr(ollama_client, "get_version", lambda: "0.9.9")
    monkeypatch.setattr(
        ollama_client,
        "generate",
        lambda prompt, system=None, model=None: _Reply("", stub=True),
    )
    workflow = _workflow([_ai_node(chunk_chars=10_000)], [])
    result = executor.execute_workflow(
        workflow,
        {"document_text": "clause text. " * 4_000},
        started_at=NOW,
        tasks={"t_demo": _task("Extract from: {document_text}")},
    )
    entry = result.trace[0]
    assert entry.synthetic is True
    assert entry.status == "warn"
    assert "PLACEHOLDER" in entry.summary
    assert entry.evidence["failedChunks"] == entry.evidence["chunkCount"]


def test_a_node_with_no_template_does_not_pretend_to_have_run(
    captured_prompts,
) -> None:
    workflow = _workflow([_ai_node("t_missing")], [])
    result = executor.execute_workflow(workflow, {}, started_at=NOW, tasks={})
    entry = result.trace[0]
    assert entry.synthetic is True
    assert entry.prompt is None
    assert captured_prompts == []


def test_the_model_that_answered_is_pinned_by_digest(captured_prompts) -> None:
    """A tag can be re-pulled with other weights; the digest can't."""
    workflow = _workflow([_ai_node()], [])
    result = executor.execute_workflow(
        workflow,
        {"clauses": "x"},
        started_at=NOW,
        tasks={"t_demo": _task("Classify: {clauses}")},
    )
    identity = result.trace[0].evidence["modelIdentity"]
    assert identity == {
        "runtime": "ollama",
        "runtimeVersion": "0.9.9",
        "model": "test-model:8b",
        "digest": "sha256:feedface",
    }


def _adapter(status: str = "published", **extra) -> Adapter:
    return Adapter(
        id="adp_mrel",
        name="MREL classifier",
        baseModel="Qwen/Qwen2.5-0.5B",
        taskType="t_demo",
        version="2.3.0",
        status=status,
        createdAt=NOW,
        **extra,
    )


def _run_bound(adapter: Adapter | None, purpose: str = "decision"):
    node = _ai_node()
    node.adapter_id = "adp_mrel" if adapter is None else adapter.id
    downstream = WorkflowNode(
        id="v1", type="validator", group="rules", label="Validator"
    )
    workflow = _workflow(
        [node, downstream], [WorkflowEdge(id="e1", source="ai1", target="v1")]
    )
    return executor.execute_workflow(
        workflow,
        {"clauses": "x"},
        started_at=NOW,
        tasks={"t_demo": _task("Classify: {clauses}")},
        adapters={} if adapter is None else {adapter.id: adapter},
        purpose=purpose,
    )


def _weights(tmp_path, content: bytes = b"lora") -> str:
    d = tmp_path / "adp_mrel"
    d.mkdir()
    (d / "adapter_config.json").write_text("{}")
    (d / "adapter_model.safetensors").write_bytes(content)
    return str(d)


def _assert_blocked(result, captured_prompts, fragment: str) -> None:
    """The run stops at the step; nothing answers in the adapter's place."""
    assert result.status == "failed"
    assert result.output is None
    assert [e.node_id for e in result.trace] == ["ai1"]
    entry = result.trace[0]
    assert entry.status == "error"
    assert fragment in entry.evidence["blocked"]
    assert entry.evidence["notExecutedNodeIds"] == ["v1"]
    assert captured_prompts == []


def test_a_broken_adapter_binding_stops_the_run(captured_prompts) -> None:
    """A step that cannot name the weights it used is not auditable."""
    result = _run_bound(None)
    _assert_blocked(result, captured_prompts, "no longer in the registry")
    assert result.trace[0].evidence["brokenAdapterBinding"] == "adp_mrel"


def test_an_adapter_without_weights_does_not_fall_back_to_the_base_model(
    captured_prompts,
) -> None:
    """The old behaviour: run the base model and cite the adapter anyway."""
    result = _run_bound(_adapter())
    _assert_blocked(result, captured_prompts, "no trained weights")


@pytest.mark.parametrize("status", ["draft", "trained", "deprecated"])
def test_a_decision_run_only_uses_validated_or_published_adapters(
    captured_prompts, tmp_path, status
) -> None:
    result = _run_bound(_adapter(status, weightsPath=_weights(tmp_path)))
    _assert_blocked(result, captured_prompts, "may not run")


def test_a_deprecated_adapter_does_not_run_even_in_a_test_run(
    captured_prompts, tmp_path
) -> None:
    result = _run_bound(
        _adapter("deprecated", weightsPath=_weights(tmp_path)), purpose="test"
    )
    _assert_blocked(result, captured_prompts, "deprecated")


def test_weights_changed_since_training_stop_the_run(
    captured_prompts, tmp_path
) -> None:
    path = _weights(tmp_path, b"retrained")
    registered = audit.sha256_text("something else")
    result = _run_bound(_adapter(weightsPath=path, weightsSha256=registered))
    _assert_blocked(result, captured_prompts, "no longer match")


def _fake_hf(monkeypatch, *, error: str | None = None) -> None:
    from app.services import hf_inference

    def fake(**kwargs):
        return hf_inference.HfInferenceResult(
            response="" if error else "Eligible.",
            model="Qwen/Qwen2.5-0.5B+adp_mrel",
            total_tokens=12,
            latency_ms=5,
            error=error,
            base_revision="abc123",
        )

    monkeypatch.setattr(hf_inference, "generate", fake)


def test_a_bound_adapter_runs_on_its_own_pinned_weights(
    captured_prompts, tmp_path, monkeypatch
) -> None:
    from app.services import model_identity

    _fake_hf(monkeypatch)
    path = _weights(tmp_path)
    pinned = model_identity.weights_sha256(path)
    result = _run_bound(_adapter(weightsPath=path, weightsSha256=pinned))
    assert result.status != "failed"
    assert [e.node_id for e in result.trace] == ["ai1", "v1"]
    entry = result.trace[0]
    assert entry.adapter_id == "adp_mrel"
    assert entry.adapter_version == "2.3.0"
    identity = entry.evidence["modelIdentity"]
    assert identity["weightsSha256"] == pinned
    assert identity["baseModelRevision"] == "abc123"
    assert "transformers" in identity["libraries"]
    # Ollama never answered for the adapter.
    assert captured_prompts == []


def test_a_test_run_may_try_a_trained_adapter(
    captured_prompts, tmp_path, monkeypatch
) -> None:
    _fake_hf(monkeypatch)
    result = _run_bound(
        _adapter("trained", weightsPath=_weights(tmp_path)), purpose="test"
    )
    assert result.status != "failed"
    assert result.trace[0].status == "ok"


def test_local_lora_failure_stops_the_run(
    captured_prompts, tmp_path, monkeypatch
) -> None:
    _fake_hf(monkeypatch, error="CUDA out of memory")
    result = _run_bound(_adapter(weightsPath=_weights(tmp_path)))
    _assert_blocked(result, captured_prompts, "CUDA out of memory")


# --------------------------------------------------------------------
# The documents
# --------------------------------------------------------------------


def _document_workflow() -> Workflow:
    return _workflow(
        [
            WorkflowNode(
                id="d1",
                type="document_handler",
                group="documents",
                label="Document Handler",
                config={},
            )
        ],
        [],
    )


def test_loaded_documents_are_fingerprinted(tmp_path) -> None:
    """"Loaded 2 documents" is not evidence; a digest is.

    A citation to a page means nothing unless the record also pins down
    which bytes that page came from.
    """
    (tmp_path / "a.txt").write_text("Clause 4.2 — subordination.", encoding="utf-8")
    (tmp_path / "b.md").write_text("Clause 6.1 — maturity.", encoding="utf-8")

    workflow = _document_workflow()
    workflow.nodes[0].config = {"path": str(tmp_path)}
    result = executor.execute_workflow(
        workflow, {}, started_at=NOW, use_ollama=False
    )
    entry = result.trace[0]
    assert entry.status == "ok"
    documents = entry.evidence["documents"]
    assert [d["filename"] for d in documents] == ["a.txt", "b.md"]
    for doc in documents:
        raw = (tmp_path / doc["filename"]).read_bytes()
        assert doc["sha256"] == hashlib.sha256(raw).hexdigest()
        assert doc["byteSize"] == len(raw)
        assert doc["textSha256"]


def test_a_changed_document_changes_its_fingerprint(tmp_path) -> None:
    target = tmp_path / "prospectus.txt"
    target.write_text("Clause 4.2 — subordinated.", encoding="utf-8")
    workflow = _document_workflow()
    workflow.nodes[0].config = {"path": str(tmp_path), "filename": "prospectus.txt"}

    first = executor.execute_workflow(
        workflow, {}, started_at=NOW, use_ollama=False
    ).trace[0]
    target.write_text("Clause 4.2 — senior preferred.", encoding="utf-8")
    second = executor.execute_workflow(
        workflow, {}, started_at=NOW, use_ollama=False
    ).trace[0]

    assert (
        first.evidence["documents"][0]["sha256"]
        != second.evidence["documents"][0]["sha256"]
    )


def test_a_failed_document_load_records_the_gap(tmp_path) -> None:
    workflow = _document_workflow()
    workflow.nodes[0].config = {"path": str(tmp_path / "nowhere")}
    entry = executor.execute_workflow(
        workflow, {}, started_at=NOW, use_ollama=False
    ).trace[0]
    assert entry.status == "warn"
    assert entry.evidence["error"]


def test_the_real_prospectus_pdf_is_fingerprinted() -> None:
    """The fixture is a real bank prospectus, not a synthetic sample."""
    from pathlib import Path

    folder = Path(__file__).resolve().parent.parent / "data" / "sample-documents"
    pdfs = sorted(folder.glob("*.pdf")) if folder.is_dir() else []
    if not pdfs:
        pytest.skip("no sample prospectus available")

    workflow = _document_workflow()
    workflow.nodes[0].config = {"path": str(folder), "filename": pdfs[0].name}
    entry = executor.execute_workflow(
        workflow, {}, started_at=NOW, use_ollama=False
    ).trace[0]
    doc = entry.evidence["documents"][0]
    assert doc["sha256"] == hashlib.sha256(pdfs[0].read_bytes()).hexdigest()
    assert doc["byteSize"] == pdfs[0].stat().st_size
    # Extracted text is a reading of the bytes, so it gets its own digest.
    assert doc["textSha256"] != doc["sha256"]
    assert doc["textChars"] > 0


# --------------------------------------------------------------------
# Hashing primitives
# --------------------------------------------------------------------


def test_canonical_json_is_order_independent() -> None:
    assert audit.canonical_json({"b": 1, "a": 2}) == audit.canonical_json(
        {"a": 2, "b": 1}
    )


def test_graph_hash_ignores_layout_but_not_behaviour() -> None:
    node = WorkflowNode(
        id="n1", type="validator", group="rules", label="V", config={"rules": []}
    )
    base = _workflow([node], [])
    moved = base.model_copy(deep=True)
    moved.nodes[0].position = NodePosition(x=999, y=999)
    assert audit.workflow_graph_hash(base) == audit.workflow_graph_hash(moved)

    retuned = base.model_copy(deep=True)
    retuned.nodes[0].config = {"rules": [{"type": "text_contains", "value": "x"}]}
    assert audit.workflow_graph_hash(base) != audit.workflow_graph_hash(retuned)


# --------------------------------------------------------------------
# Choosing what to chunk
# --------------------------------------------------------------------


def test_an_oversized_clause_set_is_chunked_not_sent_whole(
    captured_prompts,
) -> None:
    """The chunk trigger must follow the prompt, not one placeholder.

    It used to fire only when a template mentioned {document_text}. Once
    the clause extractor started returning a real prospectus's conditions,
    {clauses} rendered to well over a hundred thousand characters and went
    to the model in one piece.
    """
    clauses = "\n".join(
        f"- Condition {i} (Status of the Notes) (p. {80 + i}) [status]: "
        + "The Notes rank pari passu among themselves. " * 60
        for i in range(1, 20)
    )
    assert len(clauses) > 40_000
    workflow = _workflow([_ai_node(chunk_chars=10_000)], [])
    result = executor.execute_workflow(
        workflow,
        {"clauses": clauses},
        started_at=NOW,
        tasks={"t_demo": _task("Classify for MREL eligibility:\n{clauses}")},
    )
    entry = result.trace[0]
    assert entry.evidence["chunkedInput"] == "clauses"
    assert entry.evidence["chunkCount"] == len(captured_prompts) > 1
    assert all(len(p) < 20_000 for p in captured_prompts)


def test_chunks_break_between_clauses_not_through_them(captured_prompts) -> None:
    """Half a clause is not a clause."""
    clauses = "\n".join(
        f"- Condition {i} (Status) [status]: " + "operative wording. " * 40
        for i in range(1, 40)
    )
    workflow = _workflow([_ai_node(chunk_chars=4_000, chunk_overlap=0)], [])
    executor.execute_workflow(
        workflow,
        {"clauses": clauses},
        started_at=NOW,
        tasks={"t_demo": _task("Classify:\n{clauses}")},
    )
    assert len(captured_prompts) > 1
    for prompt in captured_prompts[:-1]:
        body = prompt.split("Classify:\n", 1)[1]
        assert body.endswith("\n"), "a chunk should end at a line boundary"


def test_a_prompt_that_fits_is_sent_in_one_piece(captured_prompts) -> None:
    workflow = _workflow([_ai_node(chunk_chars=10_000)], [])
    result = executor.execute_workflow(
        workflow,
        {"clauses": "- Condition 2 (Status) [status]: unsubordinated."},
        started_at=NOW,
        tasks={"t_demo": _task("Classify:\n{clauses}")},
    )
    assert len(captured_prompts) == 1
    assert result.trace[0].prompt == captured_prompts[0]
    assert (result.trace[0].evidence or {}).get("inference") == "ollama"


def test_a_long_template_with_no_large_input_is_not_chunked(
    captured_prompts,
) -> None:
    """Chunking a slot only helps when that slot is the problem."""
    workflow = _workflow([_ai_node(chunk_chars=2_000)], [])
    long_template = "Consider the following guidance. " * 200 + "{clauses}"
    result = executor.execute_workflow(
        workflow,
        {"clauses": "- Condition 2 (Status) [status]: unsubordinated."},
        started_at=NOW,
        tasks={"t_demo": _task(long_template)},
    )
    assert len(captured_prompts) == 1
    assert (result.trace[0].evidence or {}).get("inference") == "ollama"


def test_a_broken_binding_is_reported_once(captured_prompts) -> None:
    """One note per problem.

    Both the model resolver and the executor's main loop used to prepend
    "[binding broken: …]", so a real run's audit record carried the note
    twice on the same step.
    """
    node = _ai_node()
    node.adapter_id = "adp_deleted"
    workflow = _workflow([node], [])
    result = executor.execute_workflow(
        workflow,
        {},
        started_at=NOW,
        tasks={"t_demo": _task("Classify: {clauses}")},
        adapters={},
    )
    entry = result.trace[0]
    assert entry.summary.count("no longer in the registry") == 1
    assert entry.status == "error"
    assert entry.evidence["brokenAdapterBinding"] == "adp_deleted"
