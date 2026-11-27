import csv
import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from teliso71_ops import reconcile_ledger as rl  # noqa: E402


class TestReconcileLedger(unittest.TestCase):
    def test_matches_within_tolerance_date_window_and_flags_duplicates_and_orphans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bank_csv = tmp_path / "bank.csv"
            bank_csv.write_text(
                "id,date,merchant,amount,currency\n"
                "B1,2026-11-20,AWS Cloud Services,$120.40,USD\n"
                "B2,2026-11-21,GitHub Inc,19.00,USD\n"
                "B3,2026-11-21,GitHub Inc,19.00,USD\n"
                "B4,2026-11-22,Unknown Coffee,8.50,USD\n",
                encoding="utf-8",
            )
            inv_json = tmp_path / "invoices.json"
            inv_json.write_text(
                json.dumps(
                    [
                        {"invoice_id": "INV-1", "date": "2026-11-19", "vendor": "AWS Cloud", "total": "120.00", "currency": "USD"},
                        {"invoice_id": "INV-2", "date": "2026-11-21", "vendor": "GitHub", "total": 19.0, "currency": "USD"},
                        {"invoice_id": "INV-3", "date": "2026-11-22", "vendor": "Figma", "total": "15.00", "currency": "USD"},
                    ]
                ),
                encoding="utf-8",
            )

            report = rl.reconcile(
                rl.load_bank_csv(bank_csv),
                rl.load_invoices_json(inv_json),
                amount_tolerance=Decimal("0.50"),
                date_window_days=3,
            )
            self.assertEqual(report["summary"]["matched_count"], 2)
            self.assertEqual(report["summary"]["duplicate_bank_count"], 1)
            self.assertEqual(report["summary"]["unmatched_bank_count"], 2)
            self.assertEqual(report["summary"]["unmatched_invoice_count"], 1)
            self.assertEqual(report["summary"]["matched_bank_total"], "139.40")

    def test_supports_csv_invoices_slash_dates_and_parenthetical_negatives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bank_csv = tmp_path / "bank.csv"
            bank_csv.write_text(
                "id,date,merchant,amount,currency\n"
                "B1,11/20/2026,Figma Pro,(45.00),USD\n"
                "B2,2026/11/21,Notion Labs,10.00,EUR\n",
                encoding="utf-8",
            )
            inv_csv = tmp_path / "invoices.csv"
            inv_csv.write_text(
                "invoice_id,date,vendor,total,currency\n"
                "I1,2026-11-20,Figma,-45.00,USD\n"
                "I2,2026-11-21,Notion,10.00,USD\n",
                encoding="utf-8",
            )

            report = rl.reconcile(
                rl.load_bank_csv(bank_csv),
                rl.load_invoices_auto(inv_csv),
            )
            # B1 matches I1; B2 currency EUR must NOT match I2 currency USD
            self.assertEqual(report["summary"]["matched_count"], 1)
            self.assertEqual(report["matched"][0]["bank_amount"], "-45.00")
            self.assertEqual(report["summary"]["unmatched_bank_count"], 1)
            self.assertEqual(report["summary"]["unmatched_invoice_count"], 1)

    def test_selects_closest_amount_and_date_when_multiple_invoices_qualify(self) -> None:
        bank = [rl.TxRecord("B1", "2026-11-20", "Stripe", Decimal("100.10"), "USD", "bank_csv")]
        invoices = [
            rl.TxRecord("I-FAR", "2026-11-18", "Stripe", Decimal("100.40"), "USD", "invoice_json"),
            rl.TxRecord("I-CLOSE", "2026-11-20", "Stripe", Decimal("100.00"), "USD", "invoice_json"),
        ]
        report = rl.reconcile(bank, invoices, amount_tolerance=Decimal("0.50"), date_window_days=3)
        self.assertEqual(report["matched"][0]["invoice_id"], "I-CLOSE")

    def test_empty_merchant_does_not_false_match(self) -> None:
        bank = [rl.TxRecord("B1", "2026-11-20", "", Decimal("10.00"), "USD", "bank_csv")]
        invoices = [rl.TxRecord("I1", "2026-11-20", "Some Vendor", Decimal("10.00"), "USD", "invoice_json")]
        report = rl.reconcile(bank, invoices)
        self.assertEqual(report["summary"]["matched_count"], 0)

    def test_cli_generates_json_markdown_and_exceptions_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_json = tmp_path / "report.json"
            out_md = tmp_path / "report.md"
            out_exc = tmp_path / "exceptions.csv"
            env = {"PYTHONPATH": str(SRC)}
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "teliso71_ops.reconcile_ledger",
                    "--bank",
                    str(ROOT / "examples/reconcile/bank_statement.csv"),
                    "--invoices",
                    str(ROOT / "examples/reconcile/invoices.json"),
                    "--out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--exceptions-csv",
                    str(out_exc),
                ],
                check=True,
                env={**dict(subprocess.os.environ), **env},
            )
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["matched_count"], 3)
            self.assertEqual(data["summary"]["duplicate_bank_count"], 1)
            self.assertIn("Duplicate Bank Charges", out_md.read_text(encoding="utf-8"))
            with out_exc.open("r", encoding="utf-8-sig", newline="") as f:
                exc_rows = list(csv.DictReader(f))
            self.assertEqual(len(exc_rows), 3)  # BK-103 dup + BK-105 unmatched bank + INV-2026-04 unmatched invoice

    def test_invalid_amount_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            rl._to_decimal("not-a-number")

    def test_header_aliases_currency_prefixes_trailing_minus_and_extended_dates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bank_csv = tmp_path / "bank_aliases.csv"
            bank_csv.write_text(
                "Transaction ID,Posting Date,Description,Debit,CCY\n"
                'TX-1,2026-11-20T14:30:00Z,Cloudflare Pro,GBP 20.00,GBP\n'
                'TX-2,"Nov 21, 2026",Refund Stripe,15.50-,USD\n'
                ",,,,\n",
                encoding="utf-8",
            )
            inv_csv = tmp_path / "inv_aliases.csv"
            inv_csv.write_text(
                "Invoice #,Invoice Date,Supplier,Grand Total,Currency\n"
                "INV-A,20-Nov-2026,Cloudflare,£20.00,GBP\n"
                "INV-B,20261121,Stripe,-15.50,USD\n",
                encoding="utf-8",
            )
            report = rl.reconcile(
                rl.load_bank_csv(bank_csv),
                rl.load_invoices_auto(inv_csv),
            )
            self.assertEqual(report["summary"]["bank_total_count"], 2)
            self.assertEqual(report["summary"]["matched_count"], 2)
            self.assertEqual(report["summary"]["match_rate_pct"], 100.0)
            self.assertEqual(report["matched"][1]["bank_amount"], "-15.50")
            self.assertIn("100.0% match rate", rl.render_markdown_summary(report))


if __name__ == "__main__":
    unittest.main()
