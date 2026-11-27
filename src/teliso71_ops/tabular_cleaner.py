#!/usr/bin/env python3
"""
tabular_cleaner.py: Zero-dependency structured tabular ETL, schema validation,
HTML table extraction, deduplication, PII masking, and QA report CLI.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import io
import json
import re
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


NULL_MARKERS = {"", "n/a", "na", "null", "none", "nan", "-"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
INT_RE = re.compile(r"^[+-]?\d+$")
URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)


class _HtmlTableExtractor(HTMLParser):
    """Extract tables as lists of rows using Python stdlib HTMLParser."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._in_table = 0
        self._current_table: list[list[str]] = []
        self._current_row: list[str] | None = None
        self._current_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "table":
            self._in_table += 1
            if self._in_table == 1:
                self._current_table = []
        elif self._in_table == 1:
            if tag == "tr":
                self._current_row = []
            elif tag in ("td", "th") and self._current_row is not None:
                self._current_cell = []
            elif tag == "br" and self._current_cell is not None:
                self._current_cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "table" and self._in_table > 0:
            if self._in_table == 1 and self._current_table:
                self.tables.append(self._current_table)
                self._current_table = []
            self._in_table -= 1
        elif self._in_table == 1:
            if tag in ("td", "th") and self._current_cell is not None and self._current_row is not None:
                text = html.unescape("".join(self._current_cell))
                self._current_row.append(re.sub(r"\s+", " ", text).strip())
                self._current_cell = None
            elif tag == "tr" and self._current_row is not None:
                if any(cell != "" for cell in self._current_row):
                    self._current_table.append(self._current_row)
                self._current_row = None

    def handle_data(self, data: str) -> None:
        if self._current_cell is not None:
            self._current_cell.append(data)


def read_text_with_encoding(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def normalize_header(name: str, index: int = 0) -> str:
    cleaned = name.strip().lstrip("\ufeff")
    cleaned = re.sub(r"[\s\-\./\\]+", "_", cleaned)
    cleaned = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]+", "", cleaned)
    cleaned = cleaned.strip("_").lower()
    return cleaned or f"col_{index + 1}"


def _dedupe_headers(raw_headers: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    result: list[str] = []
    for idx, h in enumerate(raw_headers):
        base = normalize_header(h, idx)
        count = seen.get(base, 0) + 1
        seen[base] = count
        result.append(base if count == 1 else f"{base}_{count}")
    return result


def sanitize_cell(value: Any, normalize_nulls: bool = True) -> str:
    if value is None:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if normalize_nulls and text.lower() in NULL_MARKERS:
        return ""
    return text


def mask_pii_value(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    if "@" in text:
        local, _, domain = text.partition("@")
        prefix = local[:2] if len(local) > 2 else local[:1]
        return f"{prefix}***@{domain}"
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 7:
        return f"{digits[:3]}****{digits[-4:]}"
    if len(text) <= 2:
        return "*" * len(text)
    return f"{text[0]}***{text[-1]}"


def _parse_iso_or_common_date(value: str) -> str | None:
    text = value.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_decimal(value: str) -> Decimal | None:
    cleaned = value.replace(",", "").replace("$", "").replace("¥", "").replace("€", "").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1].strip()
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _sniff_csv_delimiter(text: str, delimiter: str = "auto") -> str:
    if delimiter != "auto":
        return "\t" if delimiter == "\\t" else delimiter
    first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
    if ";" in first_line and "," not in first_line:
        return ";"
    return ","


def _objects_to_tabular(
    parsed_objs: list[dict[str, Any]],
    normalize_headers: bool,
) -> tuple[list[str], list[dict[str, str]]]:
    key_order: list[str] = []
    seen_keys: set[str] = set()
    for obj in parsed_objs:
        for k in obj.keys():
            if k not in seen_keys:
                seen_keys.add(k)
                key_order.append(k)
    headers = _dedupe_headers(key_order) if normalize_headers else key_order
    key_map = dict(zip(key_order, headers))
    rows = [
        {key_map[k]: "" if obj.get(k) is None else str(obj.get(k)) for k in key_order}
        for obj in parsed_objs
    ]
    return headers, rows


def load_tabular_file(
    path: Path,
    file_format: str = "auto",
    table_index: int = 0,
    normalize_headers: bool = True,
    delimiter: str = "auto",
) -> tuple[list[str], list[dict[str, str]], dict[str, Any]]:
    text, encoding = read_text_with_encoding(path)
    fmt = file_format.lower()
    if fmt == "auto":
        ext = path.suffix.lower()
        if ext in (".tsv", ".tab"):
            fmt = "tsv"
        elif ext in (".jsonl", ".ndjson"):
            fmt = "jsonl"
        elif ext == ".json":
            fmt = "json"
        elif ext in (".html", ".htm"):
            fmt = "html"
        else:
            fmt = "csv"

    rows: list[dict[str, str]] = []
    headers: list[str] = []
    used_delimiter: str | None = None

    if fmt in ("csv", "tsv"):
        used_delimiter = "\t" if fmt == "tsv" and delimiter == "auto" else _sniff_csv_delimiter(text, delimiter)
        raw_rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=used_delimiter))
        if not raw_rows:
            return [], [], {"format": fmt, "encoding": encoding, "delimiter": used_delimiter}
        raw_headers = raw_rows[0]
        headers = _dedupe_headers(raw_headers) if normalize_headers else [h.strip() for h in raw_headers]
        for raw_row in raw_rows[1:]:
            if not any(cell.strip() for cell in raw_row):
                continue
            padded = list(raw_row) + [""] * max(0, len(headers) - len(raw_row))
            rows.append({headers[i]: padded[i] for i in range(len(headers))})
    elif fmt == "jsonl":
        parsed_objs: list[dict[str, Any]] = []
        for line_no, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            obj = json.loads(stripped)
            if not isinstance(obj, dict):
                raise ValueError(f"JSONL line {line_no} must be a JSON object")
            parsed_objs.append(obj)
        headers, rows = _objects_to_tabular(parsed_objs, normalize_headers=normalize_headers)
    elif fmt == "json":
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("rows"), list):
            parsed = parsed["rows"]
        if not isinstance(parsed, list) or any(not isinstance(item, dict) for item in parsed):
            raise ValueError("JSON input must be an array of objects or {'rows': [...]}")
        headers, rows = _objects_to_tabular(parsed, normalize_headers=normalize_headers)
    elif fmt == "html":
        extractor = _HtmlTableExtractor()
        extractor.feed(text)
        if not extractor.tables:
            raise ValueError("No <table> elements found in HTML input")
        if table_index < 0 or table_index >= len(extractor.tables):
            raise ValueError(f"table_index={table_index} out of range (found {len(extractor.tables)} tables)")
        table = extractor.tables[table_index]
        raw_headers = table[0]
        headers = _dedupe_headers(raw_headers) if normalize_headers else [h.strip() for h in raw_headers]
        for raw_row in table[1:]:
            padded = list(raw_row) + [""] * max(0, len(headers) - len(raw_row))
            rows.append({headers[i]: padded[i] for i in range(len(headers))})
    else:
        raise ValueError(f"Unsupported input format: {file_format}")

    meta: dict[str, Any] = {"format": fmt, "encoding": encoding}
    if used_delimiter is not None:
        meta["delimiter"] = used_delimiter
    return headers, rows, meta


def validate_row(
    row: dict[str, str],
    row_number: int,
    schema: dict[str, dict[str, Any]],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    cleaned = dict(row)
    errors: list[dict[str, Any]] = []

    for col, rules in schema.items():
        val = cleaned.get(col, "")
        required = bool(rules.get("required", False))
        if val == "":
            if required:
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "required",
                        "message": f"Missing required column '{col}'",
                    }
                )
            continue

        expected_type = rules.get("type", "string")
        numeric_val: Decimal | None = None

        if expected_type == "email":
            if not EMAIL_RE.match(val):
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "type:email",
                        "message": f"Invalid email '{val}'",
                    }
                )
            else:
                cleaned[col] = val.lower()
        elif expected_type == "int":
            if not INT_RE.match(val.replace(",", "")):
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "type:int",
                        "message": f"Invalid integer '{val}'",
                    }
                )
            else:
                numeric_val = Decimal(val.replace(",", ""))
                cleaned[col] = str(int(numeric_val))
        elif expected_type == "decimal":
            numeric_val = _parse_decimal(val)
            if numeric_val is None:
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "type:decimal",
                        "message": f"Invalid decimal '{val}'",
                    }
                )
            else:
                cleaned[col] = str(numeric_val.quantize(Decimal("0.01")))
        elif expected_type == "date":
            iso = _parse_iso_or_common_date(val)
            if iso is None:
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "type:date",
                        "message": f"Invalid date '{val}'",
                    }
                )
            else:
                cleaned[col] = iso
        elif expected_type == "bool":
            low = val.lower()
            if low in ("true", "1", "yes", "y"):
                cleaned[col] = "true"
            elif low in ("false", "0", "no", "n"):
                cleaned[col] = "false"
            else:
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "type:bool",
                        "message": f"Invalid boolean '{val}'",
                    }
                )
        elif expected_type == "url":
            if not URL_RE.match(val):
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "type:url",
                        "message": f"Invalid URL '{val}'",
                    }
                )

        if "min_length" in rules and len(cleaned[col]) < int(rules["min_length"]):
            errors.append(
                {
                    "row_number": row_number,
                    "column": col,
                    "value": val,
                    "rule": "min_length",
                    "message": f"Length {len(cleaned[col])} < min_length {rules['min_length']}",
                }
            )
        if "max_length" in rules and len(cleaned[col]) > int(rules["max_length"]):
            errors.append(
                {
                    "row_number": row_number,
                    "column": col,
                    "value": val,
                    "rule": "max_length",
                    "message": f"Length {len(cleaned[col])} > max_length {rules['max_length']}",
                }
            )

        if numeric_val is not None:
            if "min" in rules and numeric_val < Decimal(str(rules["min"])):
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "min",
                        "message": f"Value {numeric_val} < min {rules['min']}",
                    }
                )
            if "max" in rules and numeric_val > Decimal(str(rules["max"])):
                errors.append(
                    {
                        "row_number": row_number,
                        "column": col,
                        "value": val,
                        "rule": "max",
                        "message": f"Value {numeric_val} > max {rules['max']}",
                    }
                )

        if "enum" in rules and val not in rules["enum"] and cleaned[col] not in rules["enum"]:
            errors.append(
                {
                    "row_number": row_number,
                    "column": col,
                    "value": val,
                    "rule": "enum",
                    "message": f"Value '{val}' not in allowed set {rules['enum']}",
                }
            )

        if "pattern" in rules and not re.match(rules["pattern"], cleaned[col]):
            errors.append(
                {
                    "row_number": row_number,
                    "column": col,
                    "value": val,
                    "rule": "pattern",
                    "message": f"Value '{val}' failed pattern {rules['pattern']}",
                }
            )

    return cleaned, errors


def clean_tabular_records(
    headers: list[str],
    rows: list[dict[str, str]],
    schema: dict[str, dict[str, Any]] | None = None,
    dedupe_by: list[str] | None = None,
    mask_pii_cols: list[str] | None = None,
    drop_invalid: bool = False,
    normalize_nulls: bool = True,
) -> dict[str, Any]:
    schema = schema or {}
    requested_dedupe = list(dedupe_by or [])
    requested_mask = list(mask_pii_cols or [])
    warnings: list[str] = []
    missing_dedupe = [c for c in requested_dedupe if c not in headers]
    if missing_dedupe:
        warnings.append(f"Ignored unknown dedupe_by columns: {', '.join(missing_dedupe)}")
    missing_mask = [c for c in requested_mask if c not in headers]
    if missing_mask:
        warnings.append(f"Ignored unknown mask_pii columns: {', '.join(missing_mask)}")

    dedupe_by = [c for c in requested_dedupe if c in headers]
    mask_pii_cols = [c for c in requested_mask if c in headers]

    sanitized_rows: list[dict[str, str]] = []
    rejected_rows: list[dict[str, Any]] = []
    validation_errors: list[dict[str, Any]] = []
    duplicate_rows: list[dict[str, Any]] = []
    seen_keys: dict[tuple[str, ...], int] = {}

    for idx, raw_row in enumerate(rows, start=1):
        row = {h: sanitize_cell(raw_row.get(h, ""), normalize_nulls=normalize_nulls) for h in headers}
        row, row_errors = validate_row(row, idx, schema)
        if row_errors:
            validation_errors.extend(row_errors)
            if drop_invalid:
                rejected_rows.append(
                    {
                        **row,
                        "_row_number": str(idx),
                        "_errors": "; ".join(e["message"] for e in row_errors),
                    }
                )
                continue

        if dedupe_by:
            key = tuple(row.get(col, "").lower() for col in dedupe_by)
            if any(key):
                if key in seen_keys:
                    duplicate_rows.append(
                        {
                            "row_number": idx,
                            "duplicate_of_row": seen_keys[key],
                            "key": dict(zip(dedupe_by, key)),
                        }
                    )
                    continue
                seen_keys[key] = idx

        for col in mask_pii_cols:
            row[col] = mask_pii_value(row.get(col, ""))

        sanitized_rows.append(row)

    error_by_column: dict[str, int] = {}
    for err in validation_errors:
        col = err["column"]
        error_by_column[col] = error_by_column.get(col, 0) + 1

    return {
        "headers": headers,
        "clean_rows": sanitized_rows,
        "rejected_rows": rejected_rows,
        "validation_errors": validation_errors,
        "duplicate_rows": duplicate_rows,
        "summary": {
            "input_row_count": len(rows),
            "clean_row_count": len(sanitized_rows),
            "rejected_row_count": len(rejected_rows),
            "duplicate_dropped_count": len(duplicate_rows),
            "validation_error_count": len(validation_errors),
            "error_by_column": error_by_column,
            "columns": headers,
            "warnings": warnings,
        },
    }


def write_clean_output(headers: list[str], rows: list[dict[str, str]], out_path: Path, out_format: str = "auto") -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fmt = out_format.lower()
    if fmt == "auto":
        ext = out_path.suffix.lower()
        if ext in (".jsonl", ".ndjson"):
            fmt = "jsonl"
        elif ext == ".json":
            fmt = "json"
        else:
            fmt = "csv"

    if fmt == "jsonl":
        lines = [json.dumps(r, ensure_ascii=False) for r in rows]
        out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    elif fmt == "json":
        out_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    elif fmt == "csv":
        with out_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            for r in rows:
                writer.writerow(r)
    else:
        raise ValueError(f"Unsupported output format: {out_format}")


def render_qa_markdown(result: dict[str, Any], meta: dict[str, Any]) -> str:
    s = result["summary"]
    lines = [
        "# Tabular Data Cleaning & Validation QA Report",
        "",
        "## Overview",
        f"- Source format: `{meta.get('format')}` | Detected encoding: `{meta.get('encoding')}`",
        f"- Input rows: **{s['input_row_count']}**",
        f"- Clean rows exported: **{s['clean_row_count']}**",
        f"- Rejected invalid rows: **{s['rejected_row_count']}**",
        f"- Duplicates dropped: **{s['duplicate_dropped_count']}**",
        f"- Validation errors found: **{s['validation_error_count']}**",
        "",
    ]
    if s.get("warnings"):
        lines.extend(["## Warnings"])
        for w in s["warnings"]:
            lines.append(f"- {w}")
        lines.append("")
    if s["error_by_column"]:
        lines.extend(["## Errors by Column", "| Column | Error Count |", "| --- | --- |"])
        for col, cnt in sorted(s["error_by_column"].items()):
            lines.append(f"| `{col}` | {cnt} |")
        lines.append("")
    if result["validation_errors"]:
        lines.extend(["## Sample Validation Issues (up to 10)", "| Row | Column | Rule | Message |", "| --- | --- | --- | --- |"])
        for err in result["validation_errors"][:10]:
            lines.append(f"| {err['row_number']} | `{err['column']}` | `{err['rule']}` | {err['message']} |")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean, validate, deduplicate, and mask tabular datasets.")
    parser.add_argument("--input", required=True, type=Path, help="Input CSV/TSV/JSON/JSONL/HTML file")
    parser.add_argument("--format", default="auto", choices=["auto", "csv", "tsv", "json", "jsonl", "html"])
    parser.add_argument("--delimiter", default="auto", help="CSV delimiter override (default auto-sniffs ',' or ';')")
    parser.add_argument("--table-index", type=int, default=0, help="HTML table index (default 0)")
    parser.add_argument("--schema", type=Path, help="Optional JSON schema validation file")
    parser.add_argument("--dedupe-by", default="", help="Comma-separated normalized columns to deduplicate on")
    parser.add_argument("--mask-pii", default="", help="Comma-separated normalized columns to mask")
    parser.add_argument("--drop-invalid", action="store_true", help="Drop rows failing schema validation")
    parser.add_argument("--keep-raw-headers", action="store_true", help="Do not normalize headers to snake_case")
    parser.add_argument("--out", required=True, type=Path, help="Cleaned CSV, JSON, or JSONL output path")
    parser.add_argument("--out-format", default="auto", choices=["auto", "csv", "json", "jsonl"])
    parser.add_argument("--rejected-out", type=Path, help="Optional CSV path for rejected invalid rows")
    parser.add_argument("--report-json", type=Path, help="Optional JSON QA report path")
    parser.add_argument("--report-md", type=Path, help="Optional Markdown QA report path")
    args = parser.parse_args()

    headers, rows, meta = load_tabular_file(
        args.input,
        file_format=args.format,
        table_index=args.table_index,
        normalize_headers=not args.keep_raw_headers,
        delimiter=args.delimiter,
    )
    schema = json.loads(args.schema.read_text(encoding="utf-8")) if args.schema else {}
    dedupe_cols = [c.strip() for c in args.dedupe_by.split(",") if c.strip()]
    mask_cols = [c.strip() for c in args.mask_pii.split(",") if c.strip()]

    result = clean_tabular_records(
        headers=headers,
        rows=rows,
        schema=schema,
        dedupe_by=dedupe_cols,
        mask_pii_cols=mask_cols,
        drop_invalid=args.drop_invalid,
    )
    write_clean_output(headers, result["clean_rows"], args.out, out_format=args.out_format)

    if args.rejected_out:
        rej_headers = headers + ["_row_number", "_errors"]
        write_clean_output(rej_headers, result["rejected_rows"], args.rejected_out, out_format="csv")

    if args.report_json:
        args.report_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {"meta": meta, "summary": result["summary"], "validation_errors": result["validation_errors"], "duplicate_rows": result["duplicate_rows"]}
        args.report_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.report_md:
        args.report_md.parent.mkdir(parents=True, exist_ok=True)
        args.report_md.write_text(render_qa_markdown(result, meta), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
