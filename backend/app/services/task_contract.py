"""A task's governed content: what a published version freezes and hashes.

Pure functions, no database. `task_versions.py` stores and reads versions;
this module says what a version *is*, renders the label values a prompt
can use, and matches a model's answer against the label set.

Governed (a change needs a new version): kind, labels, their definitions
and accepted spellings, the positive label, what to do with an unmatched
answer, and the prompt template. Not governed (edited in place): name,
description, expected-output wording, default base model, node group.
Those say how the task is shown or trained by default, not what an AI
step is asked or allowed to answer.
"""
from __future__ import annotations

import re
import string
from typing import Any

from app.models.task import Task
from app.services import audit

TASK_HASH_SCHEME = "task-v1"

# Prompt values a task fills in itself, from its own label table, so the
# model reads the same definitions the reviewer sees.
TASK_PROVIDED_FIELDS = ("labels", "label_definitions")

# Values a workflow run provides to a prompt. `document` always has a
# value; the others exist when an upstream step produced them.
RUN_PROVIDED_FIELDS = ("document", "document_text", "clauses", "instrument_type")


def clean_labels(labels: list[str] | None) -> list[str]:
    out: list[str] = []
    for label in labels or []:
        text = str(label).strip()
        if text and text not in out:
            out.append(text)
    return out


def governed_content(task: Task) -> dict[str, Any]:
    labels = clean_labels(task.labels) if task.kind == "classifier" else []
    definitions = {
        label: (task.label_definitions or {}).get(label, "").strip()
        for label in labels
        if (task.label_definitions or {}).get(label, "").strip()
    }
    aliases: dict[str, list[str]] = {}
    for label in labels:
        spellings = clean_labels((task.label_aliases or {}).get(label))
        if spellings:
            aliases[label] = spellings
    positive = task.positive_label if task.positive_label in labels else None
    return {
        "scheme": TASK_HASH_SCHEME,
        "kind": task.kind,
        "labels": labels,
        "labelDefinitions": definitions,
        "labelAliases": aliases,
        "positiveLabel": positive,
        "unmatchedAnswer": task.unmatched_answer if task.kind == "classifier" else None,
        "promptTemplate": task.prompt_template or "",
    }


def content_hash(content: dict[str, Any]) -> str:
    return audit.sha256_text(audit.canonical_json(content))


def task_hash(task: Task) -> str:
    return content_hash(governed_content(task))


def apply_content(task: Task, content: dict[str, Any]) -> Task:
    """`task` with its governed fields replaced by a version's content."""
    return task.model_copy(
        update={
            "kind": content.get("kind", task.kind),
            "labels": list(content.get("labels") or []),
            "label_definitions": dict(content.get("labelDefinitions") or {}),
            "label_aliases": {
                k: list(v) for k, v in (content.get("labelAliases") or {}).items()
            },
            "positive_label": content.get("positiveLabel"),
            "unmatched_answer": content.get("unmatchedAnswer") or "review",
            "prompt_template": content.get("promptTemplate") or "",
        }
    )


def diff(old: dict[str, Any] | None, new: dict[str, Any]) -> list[dict[str, Any]]:
    """What changed between two governed contents, in plain terms."""
    old = old or {}
    changes: list[dict[str, Any]] = []
    if old.get("kind") != new.get("kind"):
        changes.append({"change": "changed", "field": "kind", "before": old.get("kind"), "after": new.get("kind")})
    before_labels = list(old.get("labels") or [])
    after_labels = list(new.get("labels") or [])
    for label in after_labels:
        if label not in before_labels:
            changes.append({"change": "added", "field": "label", "label": label})
    for label in before_labels:
        if label not in after_labels:
            changes.append({"change": "removed", "field": "label", "label": label})
    for field, key in (("definition", "labelDefinitions"), ("accepted spellings", "labelAliases")):
        b, a = old.get(key) or {}, new.get(key) or {}
        for label in after_labels:
            if label in before_labels and b.get(label) != a.get(label):
                changes.append({"change": "changed", "field": field, "label": label, "before": b.get(label), "after": a.get(label)})
    for field, key in (("positive label", "positiveLabel"), ("unmatched answer", "unmatchedAnswer"), ("prompt", "promptTemplate")):
        if old.get(key) != new.get(key):
            changes.append({"change": "changed", "field": field, "before": old.get(key), "after": new.get(key)})
    return changes


# ── Prompt values ────────────────────────────────────────────────────────


def template_fields(template: str) -> list[str]:
    names: list[str] = []
    try:
        parsed = list(string.Formatter().parse(template or ""))
    except ValueError:
        return names
    for _, name, _, _ in parsed:
        if name:
            base = name.split(".", 1)[0].split("[", 1)[0]
            if base not in names:
                names.append(base)
    return names


def prompt_values(task: Task | None) -> dict[str, str]:
    """{labels} and {label_definitions} as the prompt shows them."""
    if task is None or task.kind != "classifier":
        return {}
    labels = clean_labels(task.labels)
    defs = task.label_definitions or {}
    lines = [f"{label}: {defs[label].strip()}" for label in labels if (defs.get(label) or "").strip()]
    return {"labels": ", ".join(labels), "label_definitions": "\n".join(lines)}


# ── Answer matching ──────────────────────────────────────────────────────


def _norm(text: str) -> str:
    text = text.lower().replace("_", " ").replace("-", " ")
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _head(answer: str) -> str:
    first = next((line for line in answer.strip().splitlines() if line.strip()), "")
    for sep in ("—", " - ", ":", "."):
        if sep in first:
            candidate = first.split(sep, 1)[0]
            if candidate.strip():
                return candidate
    return first


def match_label(task: Task, answer: str | None) -> str | None:
    """The label a model's answer gives, or None when it names none.

    Looks at the answer's lead (before a dash, colon or full stop) first,
    then its first line. Longer spellings win, so "not eligible" is never
    read as "eligible".
    """
    if not answer or task.kind != "classifier":
        return None
    labels = clean_labels(task.labels)
    spellings: list[tuple[str, str]] = []
    for label in labels:
        for s in [label, *clean_labels((task.label_aliases or {}).get(label))]:
            n = _norm(s)
            if n:
                spellings.append((n, label))
    spellings.sort(key=lambda p: len(p[0]), reverse=True)

    head = _norm(_head(answer))
    for spelling, label in spellings:
        if head == spelling or head.startswith(spelling + " "):
            return label
    first = _norm(next((l for l in answer.strip().splitlines() if l.strip()), ""))
    best: tuple[int, int, str] | None = None
    for spelling, label in spellings:
        m = re.search(rf"(?<!\w){re.escape(spelling)}(?!\w)", first)
        if m:
            key = (m.start(), -len(spelling), label)
            # A shorter spelling inside a longer one that also matched at
            # an earlier or equal start (eligible inside not eligible) loses.
            if best is None or key < best:
                best = key
    return best[2] if best else None
