"""Format adapter / pipeline output into a downloadable artifact.

The Transformer node reads one slot off the run state and serialises it
to JSON, CSV, or Markdown. Output goes into the trace entry's `artifact`
field (for download + inline preview) and optionally to a file on disk.
"""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from typing import Any, Literal

Format = Literal["json", "csv", "markdown"]

_FORMAT_EXT: dict[Format, str] = {
    "json": "json",
    "csv": "csv",
    "markdown": "md",
}

_FORMAT_CONTENT_TYPE: dict[Format, str] = {
    "json": "application/json",
    "csv": "text/csv",
    "markdown": "text/markdown",
}


@dataclass
class Rendered:
    content: str
    content_type: str
    extension: str


def normalise_format(raw: Any) -> Format:
    """Coerce config input to a known format. Defaults to json."""
    value = str(raw or "json").strip().lower()
    if value in _FORMAT_EXT:
        return value  # type: ignore[return-value]
    return "json"


def render(value: Any, fmt: Format) -> Rendered:
    """Serialise an arbitrary state value into the requested format."""
    if fmt == "json":
        text = json.dumps(value, indent=2, default=str, ensure_ascii=False)
    elif fmt == "csv":
        text = _render_csv(value)
    else:
        text = _render_markdown(value)
    return Rendered(
        content=text,
        content_type=_FORMAT_CONTENT_TYPE[fmt],
        extension=_FORMAT_EXT[fmt],
    )


def _render_csv(value: Any) -> str:
    """Best-effort CSV rendering for the common state shapes.

    list[dict] becomes one row per dict with a unioned header; dicts
    collapse to a two-column key/value table; everything else flattens
    to a single-cell row so the artifact still downloads cleanly.
    """
    buf = io.StringIO()
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        keys: list[str] = []
        seen: set[str] = set()
        for row in value:
            for k in row.keys():
                if k not in seen:
                    seen.add(k)
                    keys.append(str(k))
        writer = csv.DictWriter(buf, fieldnames=keys, extrasaction="ignore")
        writer.writeheader()
        for row in value:
            writer.writerow({k: _csv_cell(row.get(k)) for k in keys})
    elif isinstance(value, dict):
        writer = csv.writer(buf)
        writer.writerow(["key", "value"])
        for k, v in value.items():
            writer.writerow([str(k), _csv_cell(v)])
    elif isinstance(value, list):
        writer = csv.writer(buf)
        writer.writerow(["value"])
        for item in value:
            writer.writerow([_csv_cell(item)])
    else:
        writer = csv.writer(buf)
        writer.writerow(["value"])
        writer.writerow([_csv_cell(value)])
    return buf.getvalue()


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return str(value)
    return json.dumps(value, default=str, ensure_ascii=False)


def _render_markdown(value: Any) -> str:
    """Render a state value as human-readable Markdown."""
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        keys: list[str] = []
        seen: set[str] = set()
        for row in value:
            for k in row.keys():
                if k not in seen:
                    seen.add(k)
                    keys.append(str(k))
        header = "| " + " | ".join(keys) + " |"
        sep = "| " + " | ".join("---" for _ in keys) + " |"
        rows = [
            "| " + " | ".join(_md_cell(row.get(k)) for k in keys) + " |"
            for row in value
        ]
        return "\n".join([header, sep, *rows])
    if isinstance(value, dict):
        return "\n".join(f"- **{k}**: {_md_cell(v)}" for k, v in value.items())
    if isinstance(value, list):
        return "\n".join(f"- {_md_cell(item)}" for item in value)
    if value is None:
        return "_(empty)_"
    return str(value)


def _md_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return "`" + json.dumps(value, default=str, ensure_ascii=False) + "`"
    text = str(value)
    return text.replace("|", "\\|").replace("\n", " ")
