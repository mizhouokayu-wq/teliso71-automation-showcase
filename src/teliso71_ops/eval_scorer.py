#!/usr/bin/env python3
"""
eval_scorer.py: Zero-dependency LLM / classification evaluation harness and scoring CLI.

Validates golden evaluation datasets against model predictions, computes accuracy,
per-class precision/recall/F1, macro/weighted F1, confusion matrix, latency/cost stats,
and exports JSON, Markdown, and mismatch-audit CSV deliverables.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from teliso71_ops.tabular_cleaner import load_tabular_file, read_text_with_encoding


DEFAULT_ID_ALIASES = ("id", "case_id", "sample_id", "item_id", "job_id")
DEFAULT_GOLD_ALIASES = ("expected", "gold", "ground_truth", "label", "target", "expected_label")
DEFAULT_PRED_ALIASES = ("predicted", "pred", "prediction", "output", "predicted_label", "model_label")
DEFAULT_LATENCY_ALIASES = ("latency_ms", "duration_ms", "elapsed_ms")
DEFAULT_COST_ALIASES = ("cost_usd", "cost", "usd_cost")
DEFAULT_CONF_ALIASES = ("confidence", "score", "prob", "probability")


def _pick_field(row: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    lower_map = {str(k).strip().lower(): v for k, v in row.items()}
    for alias in aliases:
        if alias in lower_map and lower_map[alias] not in (None, ""):
            return lower_map[alias]
    return None


def load_eval_records(path: Path) -> list[dict[str, Any]]:
    """Load evaluation rows from JSON, JSONL, or CSV/TSV into normalized dictionaries."""
    suffix = path.suffix.lower()
    if suffix == ".json":
        text, _ = read_text_with_encoding(path)
        payload = json.loads(text)
        if not isinstance(payload, list) or not all(isinstance(r, dict) for r in payload):
            raise ValueError(f"Expected JSON array of objects in {path}")
        return payload
    if suffix == ".jsonl":
        text, _ = read_text_with_encoding(path)
        records: list[dict[str, Any]] = []
        for idx, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            obj = json.loads(stripped)
            if not isinstance(obj, dict):
                raise ValueError(f"Expected JSON object at line {idx} in {path}")
            records.append(obj)
        return records
    _, rows, _ = load_tabular_file(path)
    return rows


def _normalize_single_label(value: Any, case_sensitive: bool) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text if case_sensitive else text.lower()


def _normalize_multi_label(value: Any, case_sensitive: bool) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, (list, tuple, set)):
        items = [str(v).strip() for v in value if str(v).strip()]
    else:
        raw = str(value).strip()
        if not raw:
            return frozenset()
        if raw.startswith("[") and raw.endswith("]"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    items = [str(v).strip() for v in parsed if str(v).strip()]
                else:
                    items = [raw]
            except json.JSONDecodeError:
                items = [part.strip() for part in raw.split(",") if part.strip()]
        else:
            sep = "|" if "|" in raw else ","
            items = [part.strip() for part in raw.split(sep) if part.strip()]
    if not case_sensitive:
        items = [item.lower() for item in items]
    return frozenset(items)


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        num = float(str(value).strip())
    except ValueError:
        return None
    return num if math.isfinite(num) else None


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 4)
    rank = (len(sorted_vals) - 1) * pct
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return round(sorted_vals[low], 4)
    frac = rank - low
    return round(sorted_vals[low] + (sorted_vals[high] - sorted_vals[low]) * frac, 4)


def score_predictions(
    golden_rows: list[dict[str, Any]],
    prediction_rows: list[dict[str, Any]] | None = None,
    *,
    allowed_labels: list[str] | None = None,
    case_sensitive: bool = False,
    multi_label: bool = False,
) -> dict[str, Any]:
    """Score predictions against golden labels.

    If `prediction_rows` is None, predictions are read from the same records in `golden_rows`.
    """
    allowed_set = (
        {_normalize_single_label(lbl, case_sensitive) for lbl in allowed_labels}
        if allowed_labels
        else None
    )

    pred_by_id: dict[str, dict[str, Any]] = {}
    duplicate_pred_ids: list[str] = []
    if prediction_rows is not None:
        for idx, row in enumerate(prediction_rows, start=1):
            rec_id = _pick_field(row, DEFAULT_ID_ALIASES)
            key = str(rec_id).strip() if rec_id is not None else str(idx)
            if key in pred_by_id:
                duplicate_pred_ids.append(key)
            pred_by_id[key] = row

    golden_ids: set[str] = set()
    missing_predictions: list[str] = []
    invalid_pred_labels: list[dict[str, str]] = []
    mismatches: list[dict[str, Any]] = []
    latencies: list[float] = []
    costs: list[float] = []
    correct_confs: list[float] = []
    incorrect_confs: list[float] = []

    matched_count = 0
    exact_correct = 0
    jaccard_sum = 0.0

    # Per-label binary counters (works identically for single-label and multi-label).
    tp: Counter[str] = Counter()
    fp: Counter[str] = Counter()
    fn: Counter[str] = Counter()
    support: Counter[str] = Counter()
    confusion: dict[str, Counter[str]] = defaultdict(Counter)

    for idx, g_row in enumerate(golden_rows, start=1):
        raw_id = _pick_field(g_row, DEFAULT_ID_ALIASES)
        rec_id = str(raw_id).strip() if raw_id is not None else str(idx)
        golden_ids.add(rec_id)

        if prediction_rows is None:
            p_row = g_row
        else:
            p_row = pred_by_id.get(rec_id)
            if p_row is None:
                missing_predictions.append(rec_id)
                continue

        raw_gold = _pick_field(g_row, DEFAULT_GOLD_ALIASES)
        raw_pred = _pick_field(p_row, DEFAULT_PRED_ALIASES)
        if raw_gold is None:
            raise ValueError(f"Record '{rec_id}' is missing golden label field")

        lat = _to_float(_pick_field(p_row, DEFAULT_LATENCY_ALIASES))
        if lat is not None:
            latencies.append(lat)
        cost = _to_float(_pick_field(p_row, DEFAULT_COST_ALIASES))
        if cost is not None:
            costs.append(cost)
        conf = _to_float(_pick_field(p_row, DEFAULT_CONF_ALIASES))

        matched_count += 1

        if multi_label:
            gold_set = _normalize_multi_label(raw_gold, case_sensitive)
            pred_set = _normalize_multi_label(raw_pred, case_sensitive)
            if allowed_set is not None:
                bad = sorted(pred_set - allowed_set)
                if bad:
                    invalid_pred_labels.append({"id": rec_id, "invalid_label": ",".join(bad)})
            for lbl in gold_set:
                support[lbl] += 1
            for lbl in gold_set & pred_set:
                tp[lbl] += 1
            for lbl in pred_set - gold_set:
                fp[lbl] += 1
            for lbl in gold_set - pred_set:
                fn[lbl] += 1

            union = gold_set | pred_set
            jaccard = (len(gold_set & pred_set) / len(union)) if union else 1.0
            jaccard_sum += jaccard
            is_correct = gold_set == pred_set
            expected_repr = "|".join(sorted(gold_set))
            predicted_repr = "|".join(sorted(pred_set))
        else:
            gold_lbl = _normalize_single_label(raw_gold, case_sensitive)
            pred_lbl = _normalize_single_label(raw_pred, case_sensitive) or "<MISSING>"
            if allowed_set is not None and pred_lbl not in allowed_set:
                invalid_pred_labels.append({"id": rec_id, "invalid_label": pred_lbl})
            support[gold_lbl] += 1
            confusion[gold_lbl][pred_lbl] += 1
            if pred_lbl == gold_lbl:
                tp[gold_lbl] += 1
                is_correct = True
            else:
                fp[pred_lbl] += 1
                fn[gold_lbl] += 1
                is_correct = False
            expected_repr = gold_lbl
            predicted_repr = pred_lbl

        if is_correct:
            exact_correct += 1
            if conf is not None:
                correct_confs.append(conf)
        else:
            if conf is not None:
                incorrect_confs.append(conf)
            mismatches.append(
                {
                    "id": rec_id,
                    "expected": expected_repr,
                    "predicted": predicted_repr,
                    "confidence": conf if conf is not None else "",
                    "latency_ms": lat if lat is not None else "",
                    "notes": str(_pick_field(p_row, ("reason", "rationale", "notes", "input", "text")) or "")[:160],
                }
            )

    extra_predictions = (
        sorted(set(pred_by_id.keys()) - golden_ids) if prediction_rows is not None else []
    )

    all_labels = sorted(set(support.keys()) | set(tp.keys()) | set(fp.keys()) | set(fn.keys()))
    per_class: dict[str, dict[str, Any]] = {}
    f1_values: list[float] = []
    weighted_f1_num = 0.0
    total_support = sum(support.values())

    for lbl in all_labels:
        if lbl == "<MISSING>":
            continue
        t_pos = tp[lbl]
        f_pos = fp[lbl]
        f_neg = fn[lbl]
        prec = t_pos / (t_pos + f_pos) if (t_pos + f_pos) > 0 else 0.0
        rec = t_pos / (t_pos + f_neg) if (t_pos + f_neg) > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        sup = support[lbl]
        per_class[lbl] = {
            "support": sup,
            "tp": t_pos,
            "fp": f_pos,
            "fn": f_neg,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
        }
        if sup > 0:
            f1_values.append(f1)
            weighted_f1_num += f1 * sup

    accuracy = (exact_correct / matched_count) if matched_count > 0 else 0.0
    macro_f1 = (sum(f1_values) / len(f1_values)) if f1_values else 0.0
    weighted_f1 = (weighted_f1_num / total_support) if total_support > 0 else 0.0

    latencies_sorted = sorted(latencies)
    summary: dict[str, Any] = {
        "mode": "multi_label" if multi_label else "single_label",
        "golden_count": len(golden_rows),
        "matched_count": matched_count,
        "exact_correct_count": exact_correct,
        "mismatch_count": len(mismatches),
        "accuracy": round(accuracy, 4),
        "accuracy_pct": round(accuracy * 100, 2),
        "macro_f1": round(macro_f1, 4),
        "weighted_f1": round(weighted_f1, 4),
        "missing_prediction_count": len(missing_predictions),
        "extra_prediction_count": len(extra_predictions),
        "duplicate_prediction_id_count": len(duplicate_pred_ids),
        "invalid_label_count": len(invalid_pred_labels),
    }
    if multi_label:
        summary["mean_jaccard"] = round(jaccard_sum / matched_count, 4) if matched_count else 0.0
    if latencies_sorted:
        summary["avg_latency_ms"] = round(sum(latencies_sorted) / len(latencies_sorted), 2)
        summary["p50_latency_ms"] = _percentile(latencies_sorted, 0.50)
        summary["p95_latency_ms"] = _percentile(latencies_sorted, 0.95)
    if costs:
        summary["total_cost_usd"] = round(sum(costs), 6)
        summary["avg_cost_usd"] = round(sum(costs) / len(costs), 6)
    if correct_confs:
        summary["avg_confidence_correct"] = round(sum(correct_confs) / len(correct_confs), 4)
    if incorrect_confs:
        summary["avg_confidence_incorrect"] = round(sum(incorrect_confs) / len(incorrect_confs), 4)

    confusion_dict = {gold: dict(sorted(preds.items())) for gold, preds in sorted(confusion.items())}

    return {
        "summary": summary,
        "per_class": per_class,
        "confusion_matrix": confusion_dict,
        "missing_predictions": missing_predictions,
        "extra_predictions": extra_predictions,
        "duplicate_prediction_ids": duplicate_pred_ids,
        "invalid_labels": invalid_pred_labels,
        "mismatches": mismatches,
    }


def render_markdown_report(result: dict[str, Any]) -> str:
    s = result["summary"]
    lines = [
        "# LLM / Classifier Evaluation Report",
        "",
        "## Summary KPIs",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Mode | `{s['mode']}` |",
        f"| Golden Samples | {s['golden_count']} |",
        f"| Matched Scored Samples | {s['matched_count']} |",
        f"| Exact Accuracy | {s['accuracy_pct']:.2f}% ({s['exact_correct_count']}/{s['matched_count']}) |",
        f"| Macro F1 | {s['macro_f1']:.4f} |",
        f"| Weighted F1 | {s['weighted_f1']:.4f} |",
        f"| Mismatches | {s['mismatch_count']} |",
        f"| Missing / Extra / Invalid Labels | {s['missing_prediction_count']} / {s['extra_prediction_count']} / {s['invalid_label_count']} |",
    ]
    if "mean_jaccard" in s:
        lines.append(f"| Mean Jaccard | {s['mean_jaccard']:.4f} |")
    if "p50_latency_ms" in s:
        lines.append(
            f"| Latency (avg / p50 / p95 ms) | {s['avg_latency_ms']} / {s['p50_latency_ms']} / {s['p95_latency_ms']} |"
        )
    if "total_cost_usd" in s:
        lines.append(f"| Cost USD (total / avg) | ${s['total_cost_usd']:.6f} / ${s['avg_cost_usd']:.6f} |")

    lines.extend(
        [
            "",
            "## Per-Class Metrics",
            "",
            "| Label | Support | TP | FP | FN | Precision | Recall | F1 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for lbl, m in result["per_class"].items():
        lines.append(
            f"| `{lbl}` | {m['support']} | {m['tp']} | {m['fp']} | {m['fn']} | "
            f"{m['precision']:.4f} | {m['recall']:.4f} | {m['f1']:.4f} |"
        )

    if result["confusion_matrix"]:
        preds = sorted({p for row in result["confusion_matrix"].values() for p in row.keys()})
        lines.extend(["", "## Confusion Matrix (Rows = Expected, Cols = Predicted)", ""])
        header = "| Expected \\ Predicted | " + " | ".join(f"`{p}`" for p in preds) + " |"
        sep = "| --- | " + " | ".join("---:" for _ in preds) + " |"
        lines.extend([header, sep])
        for gold, counts in result["confusion_matrix"].items():
            row_cells = " | ".join(str(counts.get(p, 0)) for p in preds)
            lines.append(f"| `{gold}` | {row_cells} |")

    if result["mismatches"]:
        lines.extend(
            [
                "",
                "## Mismatch Audit (First 20)",
                "",
                "| ID | Expected | Predicted | Confidence | Notes |",
                "| --- | --- | --- | ---: | --- |",
            ]
        )
        for item in result["mismatches"][:20]:
            notes = str(item["notes"]).replace("|", "/")
            lines.append(
                f"| `{item['id']}` | `{item['expected']}` | `{item['predicted']}` | {item['confidence']} | {notes} |"
            )

    lines.append("")
    return "\n".join(lines)


def write_mismatches_csv(path: Path, mismatches: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["id", "expected", "predicted", "confidence", "latency_ms", "notes"]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in mismatches:
            writer.writerow(row)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="teliso-eval",
        description="Deterministic LLM / classifier evaluation scoring CLI (stdlib only).",
    )
    parser.add_argument("--golden", required=True, help="Golden dataset path (.jsonl, .json, .csv, .tsv)")
    parser.add_argument("--predictions", default=None, help="Optional predictions path (defaults to --golden)")
    parser.add_argument("--labels", default=None, help="Optional comma-separated allowed label vocabulary")
    parser.add_argument("--case-sensitive", action="store_true", help="Preserve label case sensitivity")
    parser.add_argument("--multi-label", action="store_true", help="Score comma/pipe/JSON-list label sets")
    parser.add_argument("--min-accuracy", type=float, default=None, help="Fail (exit 2) if accuracy < threshold (0..1)")
    parser.add_argument("--min-macro-f1", type=float, default=None, help="Fail (exit 2) if macro_f1 < threshold (0..1)")
    parser.add_argument("--out", default=None, help="Write JSON evaluation report path")
    parser.add_argument("--md-out", default=None, help="Write Markdown evaluation report path")
    parser.add_argument("--errors-csv", default=None, help="Write mismatches audit CSV path")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    golden_rows = load_eval_records(Path(args.golden))
    pred_rows = load_eval_records(Path(args.predictions)) if args.predictions else None
    allowed = [lbl.strip() for lbl in args.labels.split(",") if lbl.strip()] if args.labels else None

    result = score_predictions(
        golden_rows,
        pred_rows,
        allowed_labels=allowed,
        case_sensitive=args.case_sensitive,
        multi_label=args.multi_label,
    )

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.md_out:
        md_path = Path(args.md_out)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_markdown_report(result), encoding="utf-8")
    if args.errors_csv:
        write_mismatches_csv(Path(args.errors_csv), result["mismatches"])

    print(json.dumps(result["summary"], indent=2, ensure_ascii=False))

    s = result["summary"]
    if args.min_accuracy is not None and s["accuracy"] < args.min_accuracy:
        print(f"FAIL: accuracy {s['accuracy']} < min-accuracy {args.min_accuracy}", file=sys.stderr)
        return 2
    if args.min_macro_f1 is not None and s["macro_f1"] < args.min_macro_f1:
        print(f"FAIL: macro_f1 {s['macro_f1']} < min-macro-f1 {args.min_macro_f1}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
