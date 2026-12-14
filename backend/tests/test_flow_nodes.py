"""Router, Decision Output and Report Generator do what they say.

They used to be placeholders that reported "ok" and did nothing, so a
workflow that drew a branch ran every branch, and the decision node
decided nothing.
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.models.workflow import Workflow, WorkflowEdge, WorkflowNode
from app.services import audit, executor

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _node(nid: str, kind: str, group: str = "output", **config) -> WorkflowNode:
    return WorkflowNode(id=nid, type=kind, group=group, label=nid, config=config)


def _wf(nodes: list[WorkflowNode], edges: list[tuple[str, str]]) -> Workflow:
    return Workflow(
        id="wf_flow",
        name="Flow test",
        version="1.0.0",
        nodes=nodes,
        edges=[WorkflowEdge(id=f"e_{s}_{t}", source=s, target=t) for s, t in edges],
        createdAt=NOW,
        updatedAt=NOW,
    )


def _run(workflow: Workflow, **inputs):
    return executor.execute_workflow(
        workflow, inputs, started_at=NOW, use_ollama=False, run_id="run_test"
    )


def _branching(**router_config) -> Workflow:
    """router → yes → yes_after ; router → no."""
    config = {"true_target": "yes", "false_target": "no", **router_config}
    return _wf(
        [
            _node("router", "router", "logic", **config),
            _node("yes", "decision_output"),
            _node("yes_after", "decision_output"),
            _node("no", "decision_output"),
        ],
        [("router", "yes"), ("yes", "yes_after"), ("router", "no")],
    )


# --------------------------------------------------------------------
# Router
# --------------------------------------------------------------------


def test_router_runs_only_the_branch_it_chose() -> None:
    result = _run(_branching(field="score", operator="gte", value="0.8"), score=0.9)
    ran = [e.node_id for e in result.trace]
    assert ran == ["router", "yes", "yes_after"]
    router = result.trace[0]
    assert router.status == "ok"
    assert router.evidence["result"] is True
    assert router.evidence["chosenTarget"] == "yes"
    assert router.evidence["deadEdgeIds"] == ["e_router_no"]

    result = _run(_branching(field="score", operator="gte", value="0.8"), score=0.5)
    assert [e.node_id for e in result.trace] == ["router", "no"]


def test_router_reads_nested_values_and_words() -> None:
    wf = _branching(field="validation.passed", operator="is_true")
    assert [e.node_id for e in _run(wf, validation={"passed": "yes"}).trace][1] == "yes"
    wf = _branching(field="verdict", operator="contains", value="not eligible")
    assert _run(wf, verdict="Not eligible: secured").trace[1].node_id == "yes"


def test_a_value_the_router_cannot_check_is_flagged_not_guessed() -> None:
    result = _run(_branching(field="score", operator="gte", value="0.8"))
    router = result.trace[0]
    assert router.status == "warn"
    assert "no value" in router.evidence["problem"]
    assert [e.node_id for e in result.trace] == ["router", "no"]
    assert result.status == "needs_review"


def test_an_empty_no_branch_ends_the_path() -> None:
    wf = _wf(
        [
            _node("router", "router", "logic", field="ok", operator="is_true", true_target="next"),
            _node("next", "decision_output"),
        ],
        [("router", "next")],
    )
    assert [e.node_id for e in _run(wf, ok=False).trace] == ["router"]
    assert [e.node_id for e in _run(wf, ok=True).trace] == ["router", "next"]


def test_a_misconfigured_router_stops_the_run() -> None:
    for config in (
        {"operator": "gte", "value": "1"},  # no field
        {"field": "x", "operator": "between", "value": "1"},
        {"field": "x", "operator": "gte"},  # no value
        {"field": "x", "operator": "exists", "true_target": "elsewhere"},
    ):
        wf = _wf(
            [
                _node("router", "router", "logic", **{"true_target": "yes", "false_target": "no", **config}),
                _node("yes", "decision_output"),
                _node("no", "decision_output"),
            ],
            [("router", "yes"), ("router", "no")],
        )
        result = _run(wf, x=1)
        assert result.status == "failed", config
        assert "not set up correctly" in result.trace[0].evidence["blocked"]


def test_a_node_fed_by_both_branches_still_runs() -> None:
    wf = _wf(
        [
            _node("router", "router", "logic", field="ok", operator="is_true", true_target="a", false_target="b"),
            _node("a", "decision_output"),
            _node("b", "decision_output"),
            _node("join", "decision_output"),
        ],
        [("router", "a"), ("router", "b"), ("a", "join"), ("b", "join")],
    )
    assert [e.node_id for e in _run(wf, ok=True).trace] == ["router", "a", "join"]


# --------------------------------------------------------------------
# Decision Output
# --------------------------------------------------------------------


def _validated(rules_pass: bool) -> dict:
    return {
        "rules": [{"name": "r"}],
        "score": 1.0 if rules_pass else 0.5,
        "failed": 0 if rules_pass else 1,
        "errored": 0,
    }


def test_decision_output_names_its_source_and_the_run_uses_it() -> None:
    wf = _wf([_node("d", "decision_output", decision_from="validation")], [])
    result = _run(wf, validation_result=_validated(True))
    step = result.trace[0]
    assert step.status == "ok"
    assert step.evidence["decisionFrom"] == "validation"
    assert result.output.decision == "Validation passed"
    assert result.output.confidence == 1.0


def test_a_source_with_nothing_to_offer_gives_no_decision() -> None:
    """It must not fall through to some other source."""
    wf = _wf([_node("d", "decision_output", decision_from="ai_confidence")], [])
    result = _run(wf, validation_result=_validated(True))
    assert result.trace[0].status == "warn"
    assert result.output.decision == "No decision produced"
    assert result.output.confidence is None


def test_placeholder_ai_text_is_never_a_decision() -> None:
    ai = WorkflowNode(
        id="ai", type="classifier", group="ai", label="Classifier",
        config={"output_slot": "verdict"},
    )
    wf = _wf(
        [ai, _node("d", "decision_output", decision_from="ai_output", slot="verdict")],
        [("ai", "d")],
    )
    result = _run(wf)
    assert result.trace[0].synthetic is True  # no model ran
    assert result.trace[1].status == "warn"
    assert "placeholder" in result.trace[1].evidence["problem"]
    assert result.output.decision == "No decision produced"


# --------------------------------------------------------------------
# Report Generator
# --------------------------------------------------------------------


def test_report_generator_writes_a_hashed_markdown_report(tmp_path) -> None:
    wf = _wf(
        [
            _node("d", "decision_output", decision_from="validation"),
            _node("r", "report_generator", title="MREL check", output_path=str(tmp_path)),
        ],
        [("d", "r")],
    )
    result = _run(wf, validation_result=_validated(False), clause_sources=["p.12 §4.2"])
    report = result.trace[1]
    assert report.status == "ok"
    md = report.artifact.content
    assert md.startswith("# MREL check")
    assert "**Validation failed**" in md
    assert "p.12 §4.2" in md
    assert "| 1 | d | decision_output | ok |" in md
    assert report.evidence["artifactSha256"] == audit.sha256_text(md)
    saved = list(tmp_path.iterdir())
    assert len(saved) == 1 and saved[0].read_text(encoding="utf-8") == md


def test_report_lists_what_weakens_the_result() -> None:
    ai = WorkflowNode(id="ai", type="classifier", group="ai", label="Classifier", config={})
    wf = _wf([ai, _node("r", "report_generator")], [("ai", "r")])
    md = _run(wf).trace[1].artifact.content
    assert "Placeholder output" in md
    assert "not a completed assessment" in md


def test_the_branch_choice_survives_a_human_review_pause() -> None:
    from app.models.run import ReviewRecord
    from app.services.executor import ResumeState

    wf = _wf(
        [
            _node("router", "router", "logic", field="ok", operator="is_true", true_target="hr", false_target="no"),
            _node("hr", "human_review", "logic"),
            _node("after", "decision_output"),
            _node("no", "decision_output"),
        ],
        [("router", "hr"), ("hr", "after"), ("router", "no")],
    )
    parked = _run(wf, ok=True)
    assert parked.status == "awaiting_review"
    review = ReviewRecord(
        nodeId="hr", nodeLabel="hr", decision="approved", reviewer="checker",
        reviewedAt=NOW,
    )
    resumed = executor.execute_workflow(
        wf, {"ok": True}, started_at=NOW, use_ollama=False,
        resume=ResumeState(pending=parked.pending, trace=parked.trace, review=review),
    )
    assert [e.node_id for e in resumed.trace] == ["router", "hr", "after"]
