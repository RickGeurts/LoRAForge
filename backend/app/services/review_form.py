"""Review gate forms: what a reviewer sees and must answer at a Human Review node.

A builder composes the form from ready-made blocks in the workflow editor;
it is stored as plain data in the Human Review node's config under
`review_form`, so it is frozen into the run's workflow snapshot like every
other setting. Nothing in it is code.

The same rules run in the browser (to guide the reviewer) and here (to
decide). The server is the one that counts: on Approve it checks again
that every visible required answer is there and every approval rule
holds, so a modified browser cannot skip a question.

Shape (camelCase, as the frontend writes it):

    {
      "id": "gate_mrel", "version": 1, "title": "...", "intro": "...",
      "layout": "form" | "document",
      "document": {"labels": [...], "allowRelabel": bool,
                   "allowAdd": bool, "requireAll": bool},
      "sections": [{"id", "title", "components": [
          {"id", "type", "label", "help", "required", "showIf", ...props}]}],
      "approveWhen": [{"source", "op", "value"}]
    }

A condition's `source` is "run:<dotted path into run state>" or
"answer:<id of an earlier question>". Operators are the Router's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.services import audit

SHOW_TYPES = {"summary", "confidence", "rules", "clauses", "output", "instruction"}
ASK_TYPES = {"checklist", "yesno", "choice", "override", "source", "rating", "note", "tags"}
COMPONENT_TYPES = SHOW_TYPES | ASK_TYPES
OPERATORS = {"equals", "not_equals", "contains", "gte", "lt", "is_true", "is_false", "exists"}
NO_VALUE_OPERATORS = {"is_true", "is_false", "exists"}
LAYOUTS = {"form", "document"}
CLAUSE_VERDICTS = {"correct", "relabel", "wrong_text"}
SOURCE_VERDICTS = {"correct", "wrong", "irrelevant"}
# A reviewer-added clause is a quotation, not a copy of the document.
MAX_ADDED_CLAUSE_CHARS = 5_000


def get_form(node_config: dict[str, Any] | None) -> dict[str, Any] | None:
    """The review form stored on a Human Review node, if it has one."""
    form = (node_config or {}).get("review_form")
    if isinstance(form, dict) and isinstance(form.get("sections"), list):
        return form
    return None


def form_hash(form: dict[str, Any]) -> str:
    return audit.sha256_text(audit.canonical_json(form))


def components(form: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for section in form.get("sections") or []:
        for comp in (section or {}).get("components") or []:
            if isinstance(comp, dict):
                out.append(comp)
    return out


def _lines(value: Any) -> list[str]:
    return [line.strip() for line in str(value or "").split("\n") if line.strip()]


# ---------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------


def validate_form(form: dict[str, Any]) -> list[str]:
    """Problems that make a form unusable. Empty when it is fine.

    Only hard errors: an unknown block type, a duplicate id, an unknown
    operator, or a block that depends on a question that is missing or
    comes later (which could never be shown, or would loop). Softer
    advice (empty sections, duplicate labels) is the builder's job.
    """
    problems: list[str] = []
    if form.get("layout", "form") not in LAYOUTS:
        problems.append(f"Unknown layout {form.get('layout')!r}.")
    seen: dict[str, int] = {}
    order: list[str] = []
    for comp in components(form):
        cid = str(comp.get("id") or "")
        ctype = comp.get("type")
        if not cid:
            problems.append("A block has no id.")
            continue
        if cid in seen:
            problems.append(f"Two blocks share the id {cid!r}.")
        seen[cid] = len(order)
        order.append(cid)
        if ctype not in COMPONENT_TYPES:
            problems.append(f"Block {cid!r} has an unknown type {ctype!r}.")
    by_id = {str(c.get("id")): c for c in components(form)}
    for comp in components(form):
        cid = str(comp.get("id") or "")
        cond = comp.get("showIf")
        if cond:
            problems.extend(
                _validate_condition(cond, f"Block {comp.get('label') or cid!r}", by_id, seen, before=seen.get(cid))
            )
    for i, cond in enumerate(form.get("approveWhen") or []):
        problems.extend(_validate_condition(cond, f"Approval rule {i + 1}", by_id, seen, before=None))
    return problems


def _validate_condition(
    cond: Any,
    where: str,
    by_id: dict[str, dict[str, Any]],
    position: dict[str, int],
    *,
    before: int | None,
) -> list[str]:
    if not isinstance(cond, dict):
        return [f"{where}: the condition is not readable."]
    source = str(cond.get("source") or "")
    if not source:
        return []  # no condition = always
    problems: list[str] = []
    if str(cond.get("op")) not in OPERATORS:
        problems.append(f"{where}: unknown check {cond.get('op')!r}.")
    kind, _, ref = source.partition(":")
    if kind == "answer":
        target = by_id.get(ref)
        if target is None:
            problems.append(f"{where} depends on a question that does not exist.")
        elif target.get("type") not in ASK_TYPES:
            problems.append(f"{where} depends on a block that asks nothing.")
        elif before is not None and position.get(ref, 0) >= before:
            problems.append(f"{where} depends on a question that comes after it.")
    elif kind != "run" or not ref:
        problems.append(f"{where}: unknown source {source!r}.")
    return problems


# ---------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------


def _read_path(state: dict[str, Any], path: str) -> tuple[bool, Any]:
    current: Any = state
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return False, None
    return True, current


def answer_value(comp: dict[str, Any], response: dict[str, Any] | None) -> Any:
    """An answer as a condition reads it: text or a number."""
    if not response:
        return None
    answer = response.get("answer")
    ctype = comp.get("type")
    if answer is None:
        return None
    if ctype in ("checklist", "choice"):
        options = _lines(comp.get("items") if ctype == "checklist" else comp.get("options"))
        picked = [options[i] for i in answer if isinstance(i, int) and 0 <= i < len(options)]
        return " ".join(picked) if picked else None
    if ctype == "source" and isinstance(answer, dict):
        return " ".join(str(v) for v in answer.values()) or None
    if ctype == "tags" and isinstance(answer, list):
        return " ".join(str(v) for v in answer) or None
    return answer


def holds(
    cond: dict[str, Any] | None,
    state: dict[str, Any],
    form: dict[str, Any],
    responses: dict[str, dict[str, Any]],
) -> bool:
    """True when the condition holds. A missing value never holds."""
    # Same operators, same meaning as the Router node.
    from app.services.executor import _evaluate  # local: executor imports this module's users

    if not cond or not cond.get("source"):
        return True
    kind, _, ref = str(cond["source"]).partition(":")
    if kind == "answer":
        comp = next((c for c in components(form) if str(c.get("id")) == ref), None)
        value = answer_value(comp, responses.get(ref)) if comp else None
        found = value is not None and value != ""
    else:
        found, value = _read_path(state, ref)
    op = str(cond.get("op") or "equals")
    if not found and op != "exists":
        return False
    result, _problem = _evaluate(op, value, str(cond.get("value") or ""))
    return bool(result)


def condition_text(cond: dict[str, Any], form: dict[str, Any]) -> str:
    from app.services.executor import ROUTER_OPERATORS

    kind, _, ref = str(cond.get("source") or "").partition(":")
    if kind == "answer":
        comp = next((c for c in components(form) if str(c.get("id")) == ref), None)
        subject = f'answer to "{comp.get("label")}"' if comp else "a removed question"
    else:
        subject = ref
    op = str(cond.get("op") or "")
    words = ROUTER_OPERATORS.get(op, op)
    if op in NO_VALUE_OPERATORS:
        return f"{subject} {words}"
    return f"{subject} {words} {cond.get('value')!r}"


@dataclass
class Check:
    component_id: str | None
    text: str
    done: bool


@dataclass
class Evaluation:
    visible: list[dict[str, Any]] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    shown_because: list[dict[str, str]] = field(default_factory=list)

    @property
    def missing(self) -> list[str]:
        return [c.text for c in self.checks if not c.done]


def highlighted_clauses(form: dict[str, Any], state: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    """(index, clause) for every clause the document pane highlights.

    Only clauses a step actually produced (state["clauses_list"]), and of
    those only the labels the builder chose; no labels = all of them.
    """
    clauses = state.get("clauses_list") or []
    labels = {str(x) for x in ((form.get("document") or {}).get("labels") or [])}
    out = []
    for i, clause in enumerate(clauses):
        if isinstance(clause, dict) and (not labels or str(clause.get("type")) in labels):
            out.append((i, clause))
    return out


def evaluate(
    form: dict[str, Any],
    state: dict[str, Any],
    responses: dict[str, dict[str, Any]],
    clause_judgements: dict[int, dict[str, Any]] | None = None,
) -> Evaluation:
    """Which blocks show, and what is still needed before Approve."""
    ev = Evaluation()
    for comp in components(form):
        cond = comp.get("showIf")
        if not holds(cond, state, form, responses):
            continue
        ev.visible.append(comp)
        if cond and cond.get("source"):
            ev.shown_because.append(
                {"componentId": str(comp.get("id")), "condition": condition_text(cond, form)}
            )
        if comp.get("type") not in ASK_TYPES:
            continue
        cid = str(comp.get("id"))
        label = str(comp.get("label") or cid)
        resp = responses.get(cid) or {}
        answer = resp.get("answer")
        ctype = comp.get("type")
        if comp.get("required"):
            if ctype == "checklist":
                need = len(_lines(comp.get("items")))
                done = isinstance(answer, list) and len({i for i in answer if isinstance(i, int)}) >= need
                ev.checks.append(Check(cid, f'Tick every item in "{label}"', done))
            elif ctype == "note":
                minimum = int(comp.get("min") or 0)
                done = len(str(answer or "").strip()) >= max(minimum, 1)
                ev.checks.append(Check(cid, f'Write at least {minimum} characters in "{label}"', done))
            elif ctype == "source":
                anchors = list(state.get("clause_sources") or [])
                done = isinstance(answer, dict) and all(answer.get(a) in SOURCE_VERDICTS for a in anchors)
                ev.checks.append(Check(cid, f'Judge every citation in "{label}"', done))
            else:
                done = answer not in (None, "", [], {})
                ev.checks.append(Check(cid, f'Answer "{label}"', done))
        if ctype == "yesno" and answer in ("yes", "no") and comp.get("reasonOn", "no") == answer:
            ev.checks.append(
                Check(cid, f'Give a reason for your answer to "{label}"', bool(str(resp.get("reason") or "").strip()))
            )
        if ctype == "override" and answer:
            ev.checks.append(
                Check(cid, "Justify the changed decision", bool(str(resp.get("justification") or "").strip()))
            )
    doc = form.get("document") or {}
    if form.get("layout") == "document" and doc.get("requireAll"):
        judged = clause_judgements or {}
        total = highlighted_clauses(form, state)
        done = all(i in judged for i, _ in total)
        ev.checks.append(Check(None, "Judge every highlighted clause in the document", done))
    for cond in form.get("approveWhen") or []:
        if cond and cond.get("source"):
            ev.checks.append(
                Check(None, f"Approval rule: {condition_text(cond, form)}", holds(cond, state, form, responses))
            )
    return ev


# ---------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------


def normalise_responses(
    form: dict[str, Any], raw: dict[str, Any], state: dict[str, Any]
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Keep only well-formed answers to questions that exist.

    Returns (responses, problems). A problem is an answer that does not
    fit its question (an option that isn't offered, a rating of 9).
    """
    by_id = {str(c.get("id")): c for c in components(form) if c.get("type") in ASK_TYPES}
    out: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    for cid, resp in (raw or {}).items():
        comp = by_id.get(str(cid))
        if comp is None:
            problems.append(f"There is no question {cid!r} on this form.")
            continue
        if not isinstance(resp, dict):
            resp = {"answer": resp}
        answer = resp.get("answer")
        ctype = comp.get("type")
        label = comp.get("label") or cid
        bad = False
        if answer in (None, "", [], {}):
            answer = None
        elif ctype in ("checklist", "choice"):
            n = len(_lines(comp.get("items") if ctype == "checklist" else comp.get("options")))
            if not isinstance(answer, list) or not all(isinstance(i, int) and 0 <= i < n for i in answer):
                bad = True
            else:
                answer = sorted(set(answer))
                if ctype == "choice" and not comp.get("multi") and len(answer) > 1:
                    bad = True
        elif ctype == "yesno":
            bad = answer not in ("yes", "no")
        elif ctype == "rating":
            bad = not (isinstance(answer, int) and 1 <= answer <= 5)
        elif ctype == "override":
            options = _lines(comp.get("options"))
            answer = str(answer).strip()
            bad = bool(options) and answer not in options
        elif ctype == "source":
            anchors = set(state.get("clause_sources") or [])
            bad = not isinstance(answer, dict) or not all(
                k in anchors and v in SOURCE_VERDICTS for k, v in answer.items()
            )
        elif ctype == "tags":
            bad = not isinstance(answer, list) or not all(isinstance(t, str) for t in answer)
        else:  # note
            answer = str(answer)
        if bad:
            problems.append(f'The answer to "{label}" is not one it accepts.')
            continue
        entry: dict[str, Any] = {"answer": answer}
        for key in ("reason", "justification"):
            text = str(resp.get(key) or "").strip()
            if text:
                entry[key] = text
        out[str(cid)] = entry
    return out, problems


def recorded_responses(
    form: dict[str, Any], ev: Evaluation, responses: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Answers as they go on record: with the question as it was shown.

    Only visible questions count. A later edit to the form cannot change
    what the reviewer is on record as having answered.
    """
    out = []
    for comp in ev.visible:
        if comp.get("type") not in ASK_TYPES:
            continue
        cid = str(comp.get("id"))
        resp = responses.get(cid) or {}
        entry: dict[str, Any] = {
            "componentId": cid,
            "label": str(comp.get("label") or cid),
            "type": comp.get("type"),
            "answer": resp.get("answer"),
        }
        if comp.get("type") in ("checklist", "choice") and isinstance(resp.get("answer"), list):
            options = _lines(comp.get("items") if comp.get("type") == "checklist" else comp.get("options"))
            entry["answerText"] = [options[i] for i in resp["answer"] if 0 <= i < len(options)]
        for key in ("reason", "justification"):
            if resp.get(key):
                entry[key] = resp[key]
        out.append(entry)
    return out


def override_from(form: dict[str, Any], ev: Evaluation, responses: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """The reviewer's changed decision, if a visible override block has one."""
    for comp in ev.visible:
        if comp.get("type") != "override":
            continue
        resp = responses.get(str(comp.get("id"))) or {}
        if resp.get("answer"):
            return {
                "componentId": str(comp.get("id")),
                "decision": str(resp["answer"]),
                "justification": str(resp.get("justification") or ""),
            }
    return None
