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

from teliso71_ops import eval_scorer as es  # noqa: E402


class TestEvalScorer(unittest.TestCase):
    def test_single_label_scoring_metrics_confusion_and_latency(self) -> None:
        golden = es.load_eval_records(ROOT / "examples/eval_score/golden.jsonl")
        preds = es.load_eval_records(ROOT / "examples/eval_score/predictions.jsonl")
        res = es.score_predictions(
            golden,
            preds,
            allowed_labels=["urgent_bug", "feature_request", "billing", "spam"],
        )
        s = res["summary"]
        self.assertEqual(s["golden_count"], 6)
        self.assertEqual(s["matched_count"], 6)
        self.assertEqual(s["exact_correct_count"], 5)
        self.assertEqual(s["mismatch_count"], 1)
        self.assertAlmostEqual(s["accuracy_pct"], 83.33, places=2)
        self.assertEqual(s["invalid_label_count"], 0)
        self.assertEqual(res["confusion_matrix"]["urgent_bug"]["billing"], 1)
        self.assertAlmostEqual(res["per_class"]["urgent_bug"]["recall"], 0.5, places=4)
        self.assertAlmostEqual(res["per_class"]["billing"]["precision"], 0.5, places=4)
        self.assertIn("p95_latency_ms", s)
        self.assertAlmostEqual(s["total_cost_usd"], 0.002, places=6)

    def test_multi_label_and_missing_extra_invalid_tracking(self) -> None:
        golden = [
            {"id": "1", "expected": ["python", "etl"]},
            {"id": "2", "expected": "sql|analytics"},
            {"id": "3", "expected": "python"},
        ]
        preds = [
            {"id": "1", "predicted": "etl,python"},
            {"id": "2", "predicted": "sql,unknown_tag"},
            {"id": "99", "predicted": "python"},
        ]
        res = es.score_predictions(
            golden,
            preds,
            allowed_labels=["python", "etl", "sql", "analytics"],
            multi_label=True,
        )
        s = res["summary"]
        self.assertEqual(s["matched_count"], 2)
        self.assertEqual(s["exact_correct_count"], 1)
        self.assertEqual(s["missing_prediction_count"], 1)
        self.assertEqual(s["extra_prediction_count"], 1)
        self.assertEqual(s["invalid_label_count"], 1)
        self.assertEqual(res["missing_predictions"], ["3"])
        self.assertEqual(res["extra_predictions"], ["99"])
        self.assertAlmostEqual(s["mean_jaccard"], 0.6667, places=4)

    def test_cli_exports_reports_and_enforces_threshold_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_json = tmp_dir / "eval.json"
            out_md = tmp_dir / "eval.md"
            err_csv = tmp_dir / "errors.csv"

            proc_ok = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "teliso71_ops.eval_scorer",
                    "--golden",
                    str(ROOT / "examples/eval_score/golden.jsonl"),
                    "--predictions",
                    str(ROOT / "examples/eval_score/predictions.jsonl"),
                    "--min-accuracy",
                    "0.80",
                    "--out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--errors-csv",
                    str(err_csv),
                ],
                cwd=ROOT,
                env={"PYTHONPATH": str(SRC)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_ok.returncode, 0, msg=proc_ok.stderr)
            payload = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(payload["summary"]["exact_correct_count"], 5)
            md_text = out_md.read_text(encoding="utf-8")
            self.assertIn("Confusion Matrix", md_text)
            with err_csv.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["id"], "T-004")

            proc_fail = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "teliso71_ops.eval_scorer",
                    "--golden",
                    str(ROOT / "examples/eval_score/golden.jsonl"),
                    "--predictions",
                    str(ROOT / "examples/eval_score/predictions.jsonl"),
                    "--min-accuracy",
                    "0.95",
                ],
                cwd=ROOT,
                env={"PYTHONPATH": str(SRC)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_fail.returncode, 2)


if __name__ == "__main__":
    unittest.main()
