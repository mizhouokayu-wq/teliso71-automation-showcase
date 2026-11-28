import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from teliso71_ops import cohort_retention as cr  # noqa: E402


class TestCohortRetention(unittest.TestCase):
    def test_shopify_line_item_dedupe_refund_filter_and_monthly_cohorts(self) -> None:
        rows = cr.load_orders(ROOT / "examples/cohort_retention/shopify_orders.csv")
        res = cr.analyze_cohorts(rows, granularity="month", order_agg="first")
        s = res["summary"]
        # 9 rows total: #1003 refunded (excluded), #1001 appears twice (deduped) => 7 valid orders
        self.assertEqual(s["input_row_count"], 9)
        self.assertEqual(s["excluded_status_count"], 1)
        self.assertEqual(s["valid_orders"], 7)
        self.assertEqual(s["unique_customers"], 4)  # alice, bob, dave, eve
        self.assertEqual(s["repeat_customers"], 2)  # alice (3 orders), dave (2 orders)
        self.assertAlmostEqual(s["repeat_purchase_rate_pct"], 50.0, places=2)
        self.assertAlmostEqual(s["total_revenue"], 465.0, places=2)
        # Days to 2nd order: alice 2026-09-05 -> 2026-10-10 = 35d; dave 2026-10-18 -> 2026-11-21 = 34d
        self.assertAlmostEqual(s["median_days_to_second_order"], 34.5, places=2)

        cohorts = {c["cohort"]: c for c in res["cohorts"]}
        self.assertEqual(cohorts["2026-09"]["cohort_size"], 2)
        self.assertEqual(cohorts["2026-09"]["periods"]["P0"]["retention_pct"], 100.0)
        self.assertEqual(cohorts["2026-09"]["periods"]["P1"]["retention_pct"], 50.0)
        self.assertEqual(cohorts["2026-09"]["periods"]["P2"]["retention_pct"], 50.0)
        self.assertEqual(cohorts["2026-10"]["cohort_size"], 1)
        self.assertEqual(cohorts["2026-10"]["periods"]["P1"]["retention_pct"], 100.0)

    def test_weekly_granularity_and_sum_order_aggregation(self) -> None:
        rows = [
            {"order_id": "O1", "email": "a@x.com", "date": "2026-11-02", "amount": "10.00"},
            {"order_id": "O1", "email": "a@x.com", "date": "2026-11-02", "amount": "15.00"},
            {"order_id": "O2", "email": "a@x.com", "date": "2026-11-16", "amount": "25.00"},
            {"order_id": "O3", "email": "b@x.com", "date": "2026-11-03", "amount": "-5.00"},
        ]
        res = cr.analyze_cohorts(rows, granularity="week", order_agg="sum")
        s = res["summary"]
        self.assertEqual(s["excluded_non_positive_count"], 1)
        self.assertEqual(s["valid_orders"], 2)
        self.assertAlmostEqual(s["total_revenue"], 50.0, places=2)
        self.assertEqual(len(res["cohorts"]), 1)
        self.assertEqual(res["cohorts"][0]["periods"]["P2"]["active_customers"], 1)

    def test_cli_exports_json_markdown_and_cohort_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_json = tmp_dir / "cohort.json"
            out_md = tmp_dir / "cohort.md"
            out_csv = tmp_dir / "cohort.csv"

            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "teliso71_ops.cohort_retention",
                    "--orders",
                    str(ROOT / "examples/cohort_retention/shopify_orders.csv"),
                    "--out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--cohort-csv",
                    str(out_csv),
                ],
                cwd=ROOT,
                env={"PYTHONPATH": str(SRC)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            payload = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(payload["summary"]["valid_orders"], 7)
            md_text = out_md.read_text(encoding="utf-8")
            self.assertIn("Cohort Retention Matrix", md_text)
            with out_csv.open("r", encoding="utf-8", newline="") as fh:
                csv_rows = list(csv.DictReader(fh))
            self.assertEqual(len(csv_rows), 3)
            self.assertEqual(csv_rows[0]["cohort"], "2026-09")


if __name__ == "__main__":
    unittest.main()
