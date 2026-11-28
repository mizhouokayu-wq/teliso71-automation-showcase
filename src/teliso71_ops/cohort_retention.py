#!/usr/bin/env python3
"""
cohort_retention.py: Zero-dependency e-commerce / Shopify order cohort & repeat-purchase analytics CLI.

Handles multi-line-item order deduplication, refund/cancellation filtering, first-purchase
cohort assignment (monthly or weekly), retention matrix generation, LTV/AOV metrics,
and JSON / Markdown / Cohort-CSV reporting.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

from teliso71_ops.reconcile_ledger import _parse_date, _to_decimal
from teliso71_ops.tabular_cleaner import load_tabular_file, read_text_with_encoding


CUSTOMER_ALIASES = ("customer_id", "customer_email", "email", "buyer_email", "buyer_id", "client_id")
ORDER_ID_ALIASES = ("order_id", "name", "order_number", "invoice_id", "id")
DATE_ALIASES = ("order_date", "created_at", "paid_at", "date", "timestamp")
AMOUNT_ALIASES = ("total_amount", "total", "subtotal", "amount", "gross_sales", "net_sales")
STATUS_ALIASES = ("financial_status", "status", "order_status", "state")


def _pick_alias(row: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    lower_map = {str(k).strip().lower(): v for k, v in row.items()}
    for alias in aliases:
        if alias in lower_map and lower_map[alias] not in (None, ""):
            return lower_map[alias]
    return None


def load_orders(path: Path) -> list[dict[str, Any]]:
    """Load orders from CSV/TSV/JSON/JSONL."""
    suffix = path.suffix.lower()
    if suffix == ".json":
        text, _ = read_text_with_encoding(path)
        payload = json.loads(text)
        if not isinstance(payload, list) or not all(isinstance(r, dict) for r in payload):
            raise ValueError(f"Expected JSON array of objects in {path}")
        return payload
    if suffix == ".jsonl":
        text, _ = read_text_with_encoding(path)
        rows: list[dict[str, Any]] = []
        for idx, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            obj = json.loads(stripped)
            if not isinstance(obj, dict):
                raise ValueError(f"Expected JSON object at line {idx} in {path}")
            rows.append(obj)
        return rows
    _, rows, _ = load_tabular_file(path)
    return rows


def _period_key(d: dt.date, granularity: str) -> str:
    if granularity == "week":
        iso_year, iso_week, _ = d.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    return f"{d.year:04d}-{d.month:02d}"


def _period_index(d: dt.date, granularity: str) -> int:
    if granularity == "week":
        # Anchor to Monday of ISO week for exact integer week offsets.
        monday = d - dt.timedelta(days=d.weekday())
        return monday.toordinal() // 7
    return d.year * 12 + (d.month - 1)


def _median(sorted_vals: list[int | float]) -> float | None:
    if not sorted_vals:
        return None
    n = len(sorted_vals)
    mid = n // 2
    if n % 2 == 1:
        return round(float(sorted_vals[mid]), 2)
    return round((float(sorted_vals[mid - 1]) + float(sorted_vals[mid])) / 2.0, 2)


def _percentile(sorted_vals: list[int | float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(float(sorted_vals[0]), 2)
    rank = (len(sorted_vals) - 1) * pct
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return round(float(sorted_vals[low]), 2)
    frac = rank - low
    return round(float(sorted_vals[low]) + (float(sorted_vals[high]) - float(sorted_vals[low])) * frac, 2)


def analyze_cohorts(
    raw_rows: list[dict[str, Any]],
    *,
    granularity: str = "month",
    order_agg: str = "first",
    exclude_statuses: set[str] | None = None,
    max_periods: int | None = None,
) -> dict[str, Any]:
    """Build cohort retention matrix and repeat-purchase summary from order rows."""
    if granularity not in ("month", "week"):
        raise ValueError(f"Unsupported granularity: {granularity}")
    if order_agg not in ("first", "sum"):
        raise ValueError(f"Unsupported order_agg: {order_agg}")

    excluded = (
        {s.strip().lower() for s in exclude_statuses}
        if exclude_statuses is not None
        else {"cancelled", "canceled", "voided", "refunded"}
    )

    excluded_status_count = 0
    excluded_non_positive_count = 0
    invalid_row_count = 0

    orders_by_id: dict[str, dict[str, Any]] = {}
    anonymous_seq = 0

    for row in raw_rows:
        status_raw = _pick_alias(row, STATUS_ALIASES)
        status = str(status_raw).strip().lower() if status_raw is not None else ""
        if status in excluded:
            excluded_status_count += 1
            continue

        cust_raw = _pick_alias(row, CUSTOMER_ALIASES)
        date_raw = _pick_alias(row, DATE_ALIASES)
        amt_raw = _pick_alias(row, AMOUNT_ALIASES)
        if cust_raw is None or date_raw is None or amt_raw is None:
            invalid_row_count += 1
            continue

        order_date = _parse_date(str(date_raw))
        if order_date is None:
            invalid_row_count += 1
            continue
        try:
            amount = _to_decimal(str(amt_raw))
        except ValueError:
            invalid_row_count += 1
            continue

        if amount <= Decimal("0.00"):
            excluded_non_positive_count += 1
            continue

        customer = str(cust_raw).strip().lower()
        order_id_raw = _pick_alias(row, ORDER_ID_ALIASES)
        if order_id_raw is not None:
            order_id = str(order_id_raw).strip()
        else:
            anonymous_seq += 1
            order_id = f"_anon_{anonymous_seq}"

        if order_id not in orders_by_id:
            orders_by_id[order_id] = {
                "order_id": order_id,
                "customer": customer,
                "date": order_date,
                "amount": amount,
            }
        elif order_agg == "sum":
            orders_by_id[order_id]["amount"] += amount
            if order_date < orders_by_id[order_id]["date"]:
                orders_by_id[order_id]["date"] = order_date

    customer_orders: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for order in orders_by_id.values():
        customer_orders[order["customer"]].append(order)

    for orders in customer_orders.values():
        orders.sort(key=lambda o: (o["date"], o["order_id"]))

    unique_customers = len(customer_orders)
    valid_orders = len(orders_by_id)
    total_revenue = sum((o["amount"] for o in orders_by_id.values()), Decimal("0.00"))

    repeat_customers = 0
    days_to_second: list[int] = []
    freq_buckets: dict[str, dict[str, Any]] = {
        "1_order": {"customers": 0, "revenue": Decimal("0.00")},
        "2_orders": {"customers": 0, "revenue": Decimal("0.00")},
        "3_plus_orders": {"customers": 0, "revenue": Decimal("0.00")},
    }

    # Cohort aggregation structures.
    cohort_customers: dict[str, set[str]] = defaultdict(set)
    cohort_period_customers: dict[str, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
    cohort_revenue: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    cohort_repeat_customers: dict[str, int] = defaultdict(int)
    max_observed_offset = 0

    for cust, orders in customer_orders.items():
        first_date = orders[0]["date"]
        cohort_key = _period_key(first_date, granularity)
        cohort_idx = _period_index(first_date, granularity)
        cohort_customers[cohort_key].add(cust)

        cust_rev = sum((o["amount"] for o in orders), Decimal("0.00"))
        cohort_revenue[cohort_key] += cust_rev

        if len(orders) == 1:
            freq_buckets["1_order"]["customers"] += 1
            freq_buckets["1_order"]["revenue"] += cust_rev
        elif len(orders) == 2:
            freq_buckets["2_orders"]["customers"] += 1
            freq_buckets["2_orders"]["revenue"] += cust_rev
        else:
            freq_buckets["3_plus_orders"]["customers"] += 1
            freq_buckets["3_plus_orders"]["revenue"] += cust_rev

        if len(orders) >= 2:
            repeat_customers += 1
            cohort_repeat_customers[cohort_key] += 1
            days_to_second.append((orders[1]["date"] - orders[0]["date"]).days)

        for o in orders:
            offset = _period_index(o["date"], granularity) - cohort_idx
            if max_periods is not None and offset > max_periods:
                continue
            if offset > max_observed_offset:
                max_observed_offset = offset
            cohort_period_customers[cohort_key][offset].add(cust)

    if max_periods is not None:
        max_observed_offset = min(max_observed_offset, max_periods)

    cohorts_table: list[dict[str, Any]] = []
    for cohort_key in sorted(cohort_customers.keys()):
        size = len(cohort_customers[cohort_key])
        rev = cohort_revenue[cohort_key]
        rep = cohort_repeat_customers[cohort_key]
        periods: dict[str, dict[str, Any]] = {}
        for off in range(max_observed_offset + 1):
            active = len(cohort_period_customers[cohort_key].get(off, set()))
            pct = round((active / size) * 100.0, 2) if size > 0 else 0.0
            periods[f"P{off}"] = {"active_customers": active, "retention_pct": pct}
        cohorts_table.append(
            {
                "cohort": cohort_key,
                "cohort_size": size,
                "repeat_customers": rep,
                "repeat_rate_pct": round((rep / size) * 100.0, 2) if size > 0 else 0.0,
                "total_revenue": float(round(rev, 2)),
                "avg_ltv": float(round(rev / size, 2)) if size > 0 else 0.0,
                "periods": periods,
            }
        )

    days_sorted = sorted(days_to_second)
    frequency_distribution = {
        k: {
            "customers": v["customers"],
            "customer_share_pct": round((v["customers"] / unique_customers) * 100.0, 2)
            if unique_customers
            else 0.0,
            "revenue": float(round(v["revenue"], 2)),
            "revenue_share_pct": round((float(v["revenue"]) / float(total_revenue)) * 100.0, 2)
            if total_revenue > 0
            else 0.0,
        }
        for k, v in freq_buckets.items()
    }

    summary = {
        "granularity": granularity,
        "order_aggregation": order_agg,
        "input_row_count": len(raw_rows),
        "excluded_status_count": excluded_status_count,
        "excluded_non_positive_count": excluded_non_positive_count,
        "invalid_row_count": invalid_row_count,
        "valid_orders": valid_orders,
        "unique_customers": unique_customers,
        "repeat_customers": repeat_customers,
        "repeat_purchase_rate_pct": round((repeat_customers / unique_customers) * 100.0, 2)
        if unique_customers
        else 0.0,
        "total_revenue": float(round(total_revenue, 2)),
        "aov": float(round(total_revenue / valid_orders, 2)) if valid_orders else 0.0,
        "avg_ltv": float(round(total_revenue / unique_customers, 2)) if unique_customers else 0.0,
        "avg_orders_per_customer": round(valid_orders / unique_customers, 3) if unique_customers else 0.0,
        "median_days_to_second_order": _median(days_sorted),
        "p90_days_to_second_order": _percentile(days_sorted, 0.90),
        "max_period_offset": max_observed_offset,
    }

    return {
        "summary": summary,
        "frequency_distribution": frequency_distribution,
        "cohorts": cohorts_table,
    }


def render_markdown_report(result: dict[str, Any]) -> str:
    s = result["summary"]
    prefix = "W" if s["granularity"] == "week" else "M"
    lines = [
        "# Cohort & Repeat-Purchase Analysis Report",
        "",
        "## Executive KPIs",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Valid Orders (after deduplication & refund filter) | {s['valid_orders']} |",
        f"| Unique Customers | {s['unique_customers']} |",
        f"| Repeat Customers (2+ orders) | {s['repeat_customers']} ({s['repeat_purchase_rate_pct']:.2f}%) |",
        f"| Total Revenue | ${s['total_revenue']:,.2f} |",
        f"| Average Order Value (AOV) | ${s['aov']:,.2f} |",
        f"| Average Customer LTV | ${s['avg_ltv']:,.2f} |",
        f"| Avg Orders / Customer | {s['avg_orders_per_customer']:.3f} |",
        f"| Median / P90 Days to 2nd Order | {s['median_days_to_second_order']} / {s['p90_days_to_second_order']} |",
        "",
        "## Customer Order Frequency Distribution",
        "",
        "| Segment | Customers | Customer Share | Revenue | Revenue Share |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for seg, data in result["frequency_distribution"].items():
        lines.append(
            f"| `{seg}` | {data['customers']} | {data['customer_share_pct']:.2f}% | "
            f"${data['revenue']:,.2f} | {data['revenue_share_pct']:.2f}% |"
        )

    max_off = s["max_period_offset"]
    period_headers = [f"{prefix}{i}" for i in range(max_off + 1)]
    lines.extend(["", "## Cohort Retention Matrix (%)", ""])
    lines.append(
        "| Cohort | Size | Repeat % | Cohort LTV | " + " | ".join(period_headers) + " |"
    )
    lines.append(
        "| --- | ---: | ---: | ---: | " + " | ".join("---:" for _ in period_headers) + " |"
    )
    for row in result["cohorts"]:
        cells = []
        for i in range(max_off + 1):
            p = row["periods"][f"P{i}"]
            cells.append(f"{p['retention_pct']:.1f}% ({p['active_customers']})")
        lines.append(
            f"| `{row['cohort']}` | {row['cohort_size']} | {row['repeat_rate_pct']:.1f}% | "
            f"${row['avg_ltv']:,.2f} | " + " | ".join(cells) + " |"
        )

    lines.append("")
    return "\n".join(lines)


def write_cohort_csv(path: Path, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    max_off = result["summary"]["max_period_offset"]
    prefix = "W" if result["summary"]["granularity"] == "week" else "M"
    period_cols = [f"{prefix}{i}_pct" for i in range(max_off + 1)]
    fieldnames = ["cohort", "cohort_size", "repeat_customers", "repeat_rate_pct", "total_revenue", "avg_ltv"] + period_cols
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in result["cohorts"]:
            out_row: dict[str, Any] = {
                "cohort": row["cohort"],
                "cohort_size": row["cohort_size"],
                "repeat_customers": row["repeat_customers"],
                "repeat_rate_pct": row["repeat_rate_pct"],
                "total_revenue": row["total_revenue"],
                "avg_ltv": row["avg_ltv"],
            }
            for i in range(max_off + 1):
                out_row[f"{prefix}{i}_pct"] = row["periods"][f"P{i}"]["retention_pct"]
            writer.writerow(out_row)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="teliso-cohort",
        description="Zero-dependency e-commerce / Shopify cohort & repeat-purchase analytics CLI.",
    )
    parser.add_argument("--orders", required=True, help="Order export path (.csv, .tsv, .json, .jsonl)")
    parser.add_argument("--granularity", choices=("month", "week"), default="month", help="Cohort bucket granularity")
    parser.add_argument(
        "--order-agg",
        choices=("first", "sum"),
        default="first",
        help="How to aggregate duplicate order_id rows (Shopify line-item exports use 'first')",
    )
    parser.add_argument(
        "--exclude-statuses",
        default="cancelled,canceled,voided,refunded",
        help="Comma-separated order statuses to exclude",
    )
    parser.add_argument("--max-periods", type=int, default=None, help="Optional maximum retention period offset")
    parser.add_argument("--out", default=None, help="Write JSON analytics report path")
    parser.add_argument("--md-out", default=None, help="Write Markdown executive report path")
    parser.add_argument("--cohort-csv", default=None, help="Write cohort retention CSV path")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    rows = load_orders(Path(args.orders))
    statuses = {s.strip().lower() for s in args.exclude_statuses.split(",") if s.strip()}

    result = analyze_cohorts(
        rows,
        granularity=args.granularity,
        order_agg=args.order_agg,
        exclude_statuses=statuses,
        max_periods=args.max_periods,
    )

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.md_out:
        md_path = Path(args.md_out)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_markdown_report(result), encoding="utf-8")
    if args.cohort_csv:
        write_cohort_csv(Path(args.cohort_csv), result)

    print(json.dumps(result["summary"], indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
