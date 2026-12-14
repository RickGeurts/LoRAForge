"""Read an uploaded table into rows.

Formats: CSV / TSV (delimiter sniffed), JSON Lines, JSON (a list of
objects, or {"rows": [...]}), Excel (.xlsx) and Parquet. Every format ends
as the same thing: a list of column names in source order and a list of
row dicts with JSON-safe values. The sha256 of the uploaded bytes is the
dataset version's source fingerprint.
"""
from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import PurePath
from typing import Any

from app.services import audit

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_ROWS = 200_000


class IngestError(ValueError):
    pass


@dataclass
class Ingested:
    columns: list[str]
    rows: list[dict[str, Any]]
    fingerprint: str
    format: str
    sheet: str | None = None


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return str(value)


def _clean_headers(raw: list[Any]) -> list[str]:
    out: list[str] = []
    seen: dict[str, int] = {}
    for i, h in enumerate(raw):
        name = str(h).strip() if h is not None else ""
        name = name or f"column_{i + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        out.append(name)
    return out


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def parse_delimited(text: str, header_row: int = 1) -> tuple[list[str], list[dict[str, Any]]]:
    lines = text.splitlines(keepends=True)[max(0, header_row - 1):]
    body = "".join(lines)
    if not body.strip():
        raise IngestError("The file has no rows.")
    sample = body[:20_000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if "\t" in sample.splitlines()[0] else csv.excel
    reader = csv.reader(io.StringIO(body), dialect)
    header = next(reader, None)
    if not header:
        raise IngestError("The file has no header row.")
    columns = _clean_headers(header)
    rows: list[dict[str, Any]] = []
    for record in reader:
        if not any(cell.strip() for cell in record):
            continue
        row = {
            col: (record[i] if i < len(record) and record[i] != "" else None)
            for i, col in enumerate(columns)
        }
        rows.append(row)
    return columns, rows


def _parse_json_lines(text: str) -> list[dict[str, Any]]:
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise IngestError(f"Line {n} is not valid JSON: {exc.msg}.") from exc
        if not isinstance(obj, dict):
            raise IngestError(f"Line {n} is not a JSON object.")
        rows.append(obj)
    return rows


def _parse_json(text: str) -> list[dict[str, Any]]:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IngestError(f"Not valid JSON: {exc.msg}.") from exc
    if isinstance(obj, dict) and isinstance(obj.get("rows"), list):
        obj = obj["rows"]
    if not isinstance(obj, list) or not all(isinstance(r, dict) for r in obj):
        raise IngestError("JSON must be a list of objects, or {\"rows\": [...]}.")
    return obj


def _columns_of(rows: list[dict[str, Any]]) -> list[str]:
    seen: dict[str, None] = {}
    for r in rows:
        for k in r:
            seen.setdefault(str(k), None)
    return list(seen)


def _parse_xlsx(data: bytes, sheet: str | None, header_row: int) -> tuple[str, list[str], list[dict[str, Any]]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency is in requirements
        raise IngestError("Excel support needs openpyxl (pip install openpyxl).") from exc
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl raises many types
        raise IngestError(f"Could not open the workbook: {exc}") from exc
    if sheet:
        if sheet not in wb.sheetnames:
            raise IngestError(f"No sheet named {sheet!r}; sheets: {', '.join(wb.sheetnames)}.")
        ws = wb[sheet]
    else:
        ws = wb.worksheets[0]
    it = ws.iter_rows(values_only=True)
    header = None
    for _ in range(max(1, header_row)):
        header = next(it, None)
    if header is None:
        raise IngestError("The sheet has no header row.")
    columns = _clean_headers(list(header))
    rows = []
    for record in it:
        if record is None or all(v is None or (isinstance(v, str) and not v.strip()) for v in record):
            continue
        rows.append({col: (record[i] if i < len(record) else None) for i, col in enumerate(columns)})
    return ws.title, columns, rows


def _parse_parquet(data: bytes) -> list[dict[str, Any]]:
    try:
        import pyarrow.parquet as pq
    except ImportError as exc:  # pragma: no cover - dependency is in requirements
        raise IngestError("Parquet support needs pyarrow (pip install pyarrow).") from exc
    try:
        return pq.read_table(io.BytesIO(data)).to_pylist()
    except Exception as exc:  # noqa: BLE001
        raise IngestError(f"Could not read the Parquet file: {exc}") from exc


def ingest(filename: str, data: bytes, *, sheet: str | None = None, header_row: int = 1) -> Ingested:
    if len(data) > MAX_UPLOAD_BYTES:
        raise IngestError(f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    if not data:
        raise IngestError("The file is empty.")
    suffix = PurePath(filename).suffix.lower()
    used_sheet = None
    if suffix in {".csv", ".tsv", ".txt"}:
        fmt = "csv"
        columns, rows = parse_delimited(_decode(data), header_row)
    elif suffix in {".jsonl", ".ndjson"}:
        fmt = "jsonl"
        rows = _parse_json_lines(_decode(data))
        columns = _columns_of(rows)
    elif suffix == ".json":
        fmt = "json"
        rows = _parse_json(_decode(data))
        columns = _columns_of(rows)
    elif suffix in {".xlsx", ".xlsm"}:
        fmt = "xlsx"
        used_sheet, columns, rows = _parse_xlsx(data, sheet, header_row)
    elif suffix == ".parquet":
        fmt = "parquet"
        rows = _parse_parquet(data)
        columns = _columns_of(rows)
    else:
        raise IngestError(
            f"Unsupported file type {suffix or '(none)'}: use CSV, TSV, JSONL, JSON, XLSX or Parquet."
        )
    if not rows:
        raise IngestError("The file has a header but no rows.")
    if len(rows) > MAX_ROWS:
        raise IngestError(f"The file has {len(rows):,} rows; the limit is {MAX_ROWS:,}.")
    rows = [{str(k): _jsonable(v) for k, v in r.items()} for r in rows]
    return Ingested(
        columns=columns,
        rows=rows,
        fingerprint=audit.sha256_bytes(data),
        format=fmt,
        sheet=used_sheet,
    )


def ingest_pasted(text: str) -> Ingested:
    if not text.strip():
        raise IngestError("Nothing was pasted.")
    columns, rows = parse_delimited(text)
    if not rows:
        raise IngestError("The pasted text has a header but no rows.")
    return Ingested(
        columns=columns,
        rows=rows,
        fingerprint=audit.sha256_text(text),
        format="paste",
    )
