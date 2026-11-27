#!/usr/bin/env python3
"""
reconcile_ledger.py: Zero-dependency multi-source bank/card CSV & invoice JSON/CSV reconciliation CLI.
Supports tolerance matching, date-window matching, duplicate bank charge detection,
multi-format dates, parenthetical negatives, and JSON/CSV/Markdown audit exports.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any


CURRENCY_CODE_RE = re.compile(r"^(?:USD|EUR|GBP|CNY|RMB)\s*|\s*(?:USD|EUR|GBP|CNY|RMB)$", re.IGNORECASE)
ISO_TS_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ]\d{2}:\d{2}")


@dataclass
class TxRecord:
    tx_id: str
    date: str
    merchant: str
    amount: Decimal
    currency: str
    source: str


def _read_text_auto(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _norm_merchant(name: str) -> str:
    return "".join(ch for ch in name.lower().strip() if ch.isalnum())


def _pick_field(row: dict[str, Any], aliases: tuple[str, ...], default: str = "") -> str:
    """Resolve a field using exact or case/punctuation-insensitive column aliases."""
    for alias in aliases:
        if alias in row and row[alias] not in (None, ""):
            return str(row[alias]).strip()
    lowered = {
        re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(k).lower()): v
        for k, v in row.items()
        if k is not None
    }
    for alias in aliases:
        norm_alias = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", alias.lower())
        if norm_alias in lowered and lowered[norm_alias] not in (None, ""):
            return str(lowered[norm_alias]).strip()
    return default


def _to_decimal(val: Any) -> Decimal:
    raw = str(val).strip()
    negative = False
    if raw.startswith("(") and raw.endswith(")"):
        negative = True
        raw = raw[1:-1].strip()
    elif raw.endswith("-") and len(raw) > 1:
        negative = True
        raw = raw[:-1].strip()
    cleaned = CURRENCY_CODE_RE.sub("", raw)
    cleaned = cleaned.replace(",", "").replace("$", "").replace("¥", "").replace("€", "").replace("£", "").strip()
    if not cleaned:
        raise ValueError(f"Empty numeric amount: {val!r}")
    try:
        dec = Decimal(cleaned).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric amount: {val!r}") from exc
    return -dec if negative and dec > 0 else dec


def _parse_date(date_str: str) -> dt.date | None:
    text = date_str.strip()
    if not text:
        return None
    m = ISO_TS_PREFIX_RE.match(text)
    if m:
        text = m.group(1)
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d-%m-%Y", "%b %d, %Y", "%d-%b-%Y", "%Y%m%d"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _days_apart(d1: str, d2: str) -> int:
    dt1 = _parse_date(d1)
    dt2 = _parse_date(d2)
    if dt1 is None or dt2 is None:
        return 9999
    return abs((dt1 - dt2).days)


def load_bank_csv(path: Path) -> list[TxRecord]:
    records: list[TxRecord] = []
    text = _read_text_auto(path)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    for row in reader:
        if not any(str(v or "").strip() for v in row.values()):
            continue
        records.append(
            TxRecord(
                tx_id=_pick_field(row, ("id", "tx_id", "transaction_id", "reference", "交易流水号")),
                date=_pick_field(row, ("date", "posting_date", "transaction_date", "tx_date", "交易日期")),
                merchant=_pick_field(row, ("merchant", "description", "payee", "vendor", "商户")),
                amount=_to_decimal(_pick_field(row, ("amount", "debit", "total", "金额"), "0")),
                currency=(_pick_field(row, ("currency", "ccy", "币种"), "USD") or "USD").upper(),
                source="bank_csv",
            )
        )
    return records


def load_invoices_json(path: Path) -> list[TxRecord]:
    raw = json.loads(_read_text_auto(path))
    items = raw if isinstance(raw, list) else raw.get("invoices", [])
    records: list[TxRecord] = []
    for item in items:
        records.append(
            TxRecord(
                tx_id=_pick_field(item, ("invoice_id", "id", "invoice_number", "invoice_no")),
                date=_pick_field(item, ("date", "invoice_date", "issued_at")),
                merchant=_pick_field(item, ("vendor", "merchant", "supplier", "payee")),
                amount=_to_decimal(_pick_field(item, ("total", "amount", "grand_total"), "0")),
                currency=(_pick_field(item, ("currency", "ccy"), "USD") or "USD").upper(),
                source="invoice_json",
            )
        )
    return records


def load_invoices_csv(path: Path) -> list[TxRecord]:
    records: list[TxRecord] = []
    text = _read_text_auto(path)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    for row in reader:
        if not any(str(v or "").strip() for v in row.values()):
            continue
        records.append(
            TxRecord(
                tx_id=_pick_field(row, ("invoice_id", "id", "invoice_number", "invoice_no", "发票号")),
                date=_pick_field(row, ("date", "invoice_date", "issued_at", "开票日期")),
                merchant=_pick_field(row, ("vendor", "merchant", "supplier", "payee", "供应商")),
                amount=_to_decimal(_pick_field(row, ("total", "amount", "grand_total", "金额"), "0")),
                currency=(_pick_field(row, ("currency", "ccy", "币种"), "USD") or "USD").upper(),
                source="invoice_csv",
            )
        )
    return records


def load_invoices_auto(path: Path) -> list[TxRecord]:
    if path.suffix.lower() == ".csv":
        return load_invoices_csv(path)
    return load_invoices_json(path)


def reconcile(
    bank_records: list[TxRecord],
    invoice_records: list[TxRecord],
    amount_tolerance: Decimal = Decimal("0.50"),
    date_window_days: int = 3,
) -> dict[str, Any]:
    seen_bank: dict[tuple[str, str, str, str], str] = {}
    duplicate_bank: list[dict[str, Any]] = []
    for rec in bank_records:
        parsed_d = _parse_date(rec.date)
        norm_date = parsed_d.isoformat() if parsed_d else rec.date[:10]
        sig = (norm_date, _norm_merchant(rec.merchant), str(rec.amount), rec.currency)
        if sig in seen_bank:
            duplicate_bank.append(
                {
                    "tx_id": rec.tx_id,
                    "duplicate_of": seen_bank[sig],
                    "date": rec.date,
                    "merchant": rec.merchant,
                    "amount": str(rec.amount),
                    "currency": rec.currency,
                }
            )
        else:
            seen_bank[sig] = rec.tx_id

    used_invoices: set[int] = set()
    matched: list[dict[str, Any]] = []
    unmatched_bank: list[dict[str, Any]] = []

    for b in bank_records:
        best_idx = -1
        best_key: tuple[Decimal, int] | None = None
        bm = _norm_merchant(b.merchant)
        for idx, inv in enumerate(invoice_records):
            if idx in used_invoices or b.currency != inv.currency:
                continue
            gap_days = _days_apart(b.date, inv.date)
            if gap_days > date_window_days:
                continue
            im = _norm_merchant(inv.merchant)
            if not bm or not im or not (bm in im or im in bm):
                continue
            diff = abs(b.amount - inv.amount)
            if diff <= amount_tolerance:
                rank = (diff, gap_days)
                if best_key is None or rank < best_key:
                    best_key = rank
                    best_idx = idx
        if best_idx >= 0:
            used_invoices.add(best_idx)
            inv = invoice_records[best_idx]
            matched.append(
                {
                    "bank_id": b.tx_id,
                    "invoice_id": inv.tx_id,
                    "bank_date": b.date,
                    "invoice_date": inv.date,
                    "merchant": b.merchant,
                    "bank_amount": str(b.amount),
                    "invoice_amount": str(inv.amount),
                    "delta": str((b.amount - inv.amount).quantize(Decimal("0.01"))),
                    "currency": b.currency,
                }
            )
        else:
            unmatched_bank.append({**asdict(b), "amount": str(b.amount)})

    unmatched_invoices = [
        {**asdict(inv), "amount": str(inv.amount)}
        for idx, inv in enumerate(invoice_records)
        if idx not in used_invoices
    ]

    matched_bank_total = sum((Decimal(m["bank_amount"]) for m in matched), Decimal("0.00"))
    unmatched_bank_total = sum((Decimal(u["amount"]) for u in unmatched_bank), Decimal("0.00"))
    unmatched_invoice_total = sum((Decimal(u["amount"]) for u in unmatched_invoices), Decimal("0.00"))
    match_rate_pct = round(len(matched) / len(bank_records) * 100, 1) if bank_records else 0.0

    return {
        "summary": {
            "bank_total_count": len(bank_records),
            "invoice_total_count": len(invoice_records),
            "matched_count": len(matched),
            "match_rate_pct": match_rate_pct,
            "unmatched_bank_count": len(unmatched_bank),
            "unmatched_invoice_count": len(unmatched_invoices),
            "duplicate_bank_count": len(duplicate_bank),
            "matched_bank_total": str(matched_bank_total.quantize(Decimal("0.01"))),
            "unmatched_bank_total": str(unmatched_bank_total.quantize(Decimal("0.01"))),
            "unmatched_invoice_total": str(unmatched_invoice_total.quantize(Decimal("0.01"))),
        },
        "matched": matched,
        "unmatched_bank": unmatched_bank,
        "unmatched_invoices": unmatched_invoices,
        "duplicate_bank": duplicate_bank,
    }


def render_markdown_summary(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# Bank & Invoice Reconciliation Audit Report",
        "",
        "## Summary",
        f"- Bank records processed: **{s['bank_total_count']}**",
        f"- Invoices processed: **{s['invoice_total_count']}**",
        f"- Matched pairs: **{s['matched_count']}** ({s.get('match_rate_pct', 0.0)}% match rate, Total: `{s['matched_bank_total']}`)",
        f"- Unmatched bank transactions: **{s['unmatched_bank_count']}** (Total: `{s['unmatched_bank_total']}`)",
        f"- Unmatched invoices: **{s['unmatched_invoice_count']}** (Total: `{s['unmatched_invoice_total']}`)",
        f"- Duplicate bank charge flags: **{s['duplicate_bank_count']}**",
        "",
    ]
    if report["duplicate_bank"]:
        lines.extend(["## Duplicate Bank Charges", "| Tx ID | Duplicate Of | Date | Merchant | Amount |", "| --- | --- | --- | --- | --- |"])
        for d in report["duplicate_bank"]:
            lines.append(f"| {d['tx_id']} | {d['duplicate_of']} | {d['date']} | {d['merchant']} | {d['amount']} {d['currency']} |")
        lines.append("")
    if report["unmatched_bank"] or report["unmatched_invoices"]:
        lines.extend(["## Unmatched Exceptions", "| Side | ID | Date | Merchant | Amount |", "| --- | --- | --- | --- | --- |"])
        for u in report["unmatched_bank"]:
            lines.append(f"| Bank | {u['tx_id']} | {u['date']} | {u['merchant']} | {u['amount']} {u['currency']} |")
        for u in report["unmatched_invoices"]:
            lines.append(f"| Invoice | {u['tx_id']} | {u['date']} | {u['merchant']} | {u['amount']} {u['currency']} |")
        lines.append("")
    return "\n".join(lines)


def write_exceptions_csv(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    dup_map = {d["tx_id"]: d["duplicate_of"] for d in report["duplicate_bank"]}
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["exception_type", "id", "date", "merchant", "amount", "currency", "note"],
        )
        writer.writeheader()
        for u in report["unmatched_bank"]:
            note = f"duplicate_of:{dup_map[u['tx_id']]}" if u["tx_id"] in dup_map else "no_matching_invoice"
            writer.writerow(
                {
                    "exception_type": "unmatched_bank",
                    "id": u["tx_id"],
                    "date": u["date"],
                    "merchant": u["merchant"],
                    "amount": u["amount"],
                    "currency": u["currency"],
                    "note": note,
                }
            )
        for u in report["unmatched_invoices"]:
            writer.writerow(
                {
                    "exception_type": "unmatched_invoice",
                    "id": u["tx_id"],
                    "date": u["date"],
                    "merchant": u["merchant"],
                    "amount": u["amount"],
                    "currency": u["currency"],
                    "note": "no_matching_bank_tx",
                }
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile bank CSV and invoice JSON/CSV records.")
    parser.add_argument("--bank", required=True, type=Path, help="Path to bank statement CSV")
    parser.add_argument("--invoices", required=True, type=Path, help="Path to invoices JSON or CSV")
    parser.add_argument("--tolerance", default="0.50", help="Max numeric amount difference (default 0.50)")
    parser.add_argument("--days", type=int, default=3, help="Max posting date window in days (default 3)")
    parser.add_argument("--out", type=Path, help="Optional JSON report output path")
    parser.add_argument("--md-out", type=Path, help="Optional Markdown audit report output path")
    parser.add_argument("--exceptions-csv", type=Path, help="Optional exceptions CSV output path")
    args = parser.parse_args()

    report = reconcile(
        load_bank_csv(args.bank),
        load_invoices_auto(args.invoices),
        amount_tolerance=Decimal(args.tolerance),
        date_window_days=args.days,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)

    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(render_markdown_summary(report), encoding="utf-8")
    if args.exceptions_csv:
        write_exceptions_csv(report, args.exceptions_csv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
