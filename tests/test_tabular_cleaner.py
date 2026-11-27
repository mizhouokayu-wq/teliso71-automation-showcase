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

from teliso71_ops import tabular_cleaner as tc  # noqa: E402


class TestTabularCleaner(unittest.TestCase):
    def test_normalize_header_handles_bom_spaces_and_cjk(self) -> None:
        self.assertEqual(tc.normalize_header("\ufeffFull Name (Primary)", 0), "full_name_primary")
        self.assertEqual(tc.normalize_header("客户-Email/地址", 1), "客户_email_地址")
        self.assertEqual(tc.normalize_header("   ", 2), "col_3")

    def test_mask_pii_value_masks_email_phone_and_generic(self) -> None:
        self.assertEqual(tc.mask_pii_value("alice@example.com"), "al***@example.com")
        self.assertEqual(tc.mask_pii_value("a@b.co"), "a***@b.co")
        self.assertEqual(tc.mask_pii_value("13800138001"), "138****8001")
        self.assertEqual(tc.mask_pii_value("ZhangSan"), "Z***n")

    def test_load_gb18030_csv_and_dedupe_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "gbk.csv"
            p.write_bytes("姓名,金额,金额\n张三,100,200\n".encode("gb18030"))
            headers, rows, meta = tc.load_tabular_file(p)
            self.assertEqual(headers, ["姓名", "金额", "金额_2"])
            self.assertEqual(meta["encoding"], "gb18030")
            self.assertEqual(rows[0]["姓名"], "张三")

    def test_load_html_table_extracts_rows_and_entities(self) -> None:
        headers, rows, meta = tc.load_tabular_file(ROOT / "examples/tabular_clean/raw_orders.html", file_format="html")
        self.assertEqual(meta["format"], "html")
        self.assertEqual(headers, ["order_id", "customer_email", "order_date", "total_amount"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["order_id"], "ORD-901")

    def test_load_jsonl_preserves_key_order_and_rejects_non_object(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "data.jsonl"
            p.write_text('{"id": 1, "name": "A"}\n\n{"id": 2, "extra": "X"}\n', encoding="utf-8")
            headers, rows, meta = tc.load_tabular_file(p)
            self.assertEqual(meta["format"], "jsonl")
            self.assertEqual(headers, ["id", "name", "extra"])
            self.assertEqual(rows[1]["extra"], "X")

            bad = Path(tmp) / "bad.jsonl"
            bad.write_text("[1, 2, 3]\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                tc.load_tabular_file(bad)

    def test_clean_tabular_records_validates_dedupes_drops_invalid_and_masks_pii(self) -> None:
        headers, rows, _ = tc.load_tabular_file(ROOT / "examples/tabular_clean/raw_leads.csv")
        schema = json.loads((ROOT / "examples/tabular_clean/schema.json").read_text(encoding="utf-8"))
        res = tc.clean_tabular_records(
            headers=headers,
            rows=rows,
            schema=schema,
            dedupe_by=["email"],
            mask_pii_cols=["email", "phone"],
            drop_invalid=True,
        )
        s = res["summary"]
        self.assertEqual(s["input_row_count"], 5)
        self.assertEqual(s["clean_row_count"], 2)  # L-001 and L-002
        self.assertEqual(s["duplicate_dropped_count"], 1)  # L-003 same email
        self.assertEqual(s["rejected_row_count"], 2)  # L-004 invalid fields, L-005 missing email
        self.assertEqual(res["clean_rows"][0]["email"], "al***@example.com")
        self.assertEqual(res["clean_rows"][0]["phone"], "138****8001")
        self.assertEqual(res["clean_rows"][0]["signup_date"], "2026-11-20")
        self.assertEqual(res["clean_rows"][0]["monthly_budget"], "299.00")

    def test_validate_row_handles_int_bool_max_and_enum(self) -> None:
        schema = {
            "qty": {"required": True, "type": "int", "min": 1, "max": 10},
            "active": {"required": True, "type": "bool"},
            "role": {"enum": ["admin", "user"]},
        }
        cleaned, errs = tc.validate_row({"qty": "5", "active": "YES", "role": "admin"}, 1, schema)
        self.assertEqual(errs, [])
        self.assertEqual(cleaned["active"], "true")

        _, bad_errs = tc.validate_row({"qty": "12", "active": "maybe", "role": "guest"}, 2, schema)
        rules = {e["rule"] for e in bad_errs}
        self.assertEqual(rules, {"max", "type:bool", "enum"})

    def test_tsv_roundtrip_and_newline_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tsv = Path(tmp) / "notes.tsv"
            tsv.write_text('id\tnote\n1\t"line1\nline2"\n', encoding="utf-8")
            headers, rows, meta = tc.load_tabular_file(tsv)
            self.assertEqual(meta["format"], "tsv")
            res = tc.clean_tabular_records(headers, rows)
            self.assertEqual(res["clean_rows"][0]["note"], "line1 line2")

    def test_cli_exports_clean_csv_rejected_csv_and_qa_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            clean_csv = tmp_path / "clean.csv"
            rejected_csv = tmp_path / "rejected.csv"
            report_json = tmp_path / "qa.json"
            report_md = tmp_path / "qa.md"

            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "teliso71_ops.tabular_cleaner",
                    "--input",
                    str(ROOT / "examples/tabular_clean/raw_leads.csv"),
                    "--schema",
                    str(ROOT / "examples/tabular_clean/schema.json"),
                    "--dedupe-by",
                    "email",
                    "--mask-pii",
                    "email,phone",
                    "--drop-invalid",
                    "--out",
                    str(clean_csv),
                    "--rejected-out",
                    str(rejected_csv),
                    "--report-json",
                    str(report_json),
                    "--report-md",
                    str(report_md),
                ],
                check=True,
                env={**dict(subprocess.os.environ), "PYTHONPATH": str(SRC)},
            )
            with clean_csv.open("r", encoding="utf-8-sig", newline="") as f:
                clean_rows = list(csv.DictReader(f))
            self.assertEqual(len(clean_rows), 2)
            with rejected_csv.open("r", encoding="utf-8-sig", newline="") as f:
                rej_rows = list(csv.DictReader(f))
            self.assertEqual(len(rej_rows), 2)
            qa = json.loads(report_json.read_text(encoding="utf-8"))
            self.assertEqual(qa["summary"]["validation_error_count"], 4)
            self.assertIn("Errors by Column", report_md.read_text(encoding="utf-8"))

    def test_semicolon_csv_json_roundtrip_url_length_rules_and_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            semi_csv = tmp_path / "eu_export.csv"
            semi_csv.write_text(
                "Account Name;Website;Code\n"
                "Acme Corp;https://acme.example.com;A123\n"
                "B;ftp://bad.example.com;X\n",
                encoding="utf-8",
            )
            headers, rows, meta = tc.load_tabular_file(semi_csv)
            self.assertEqual(meta["delimiter"], ";")
            self.assertEqual(headers, ["account_name", "website", "code"])

            schema = {
                "account_name": {"required": True, "min_length": 2},
                "website": {"required": True, "type": "url"},
                "code": {"max_length": 4},
            }
            res = tc.clean_tabular_records(
                headers=headers,
                rows=rows,
                schema=schema,
                dedupe_by=["nonexistent_col"],
                mask_pii_cols=["missing_col"],
                drop_invalid=True,
            )
            self.assertEqual(res["summary"]["clean_row_count"], 1)
            self.assertEqual(res["summary"]["rejected_row_count"], 1)
            self.assertEqual(len(res["summary"]["warnings"]), 2)
            rules = {e["rule"] for e in res["validation_errors"]}
            self.assertEqual(rules, {"min_length", "type:url"})

            json_out = tmp_path / "clean.json"
            tc.write_clean_output(headers, res["clean_rows"], json_out)
            h2, r2, m2 = tc.load_tabular_file(json_out)
            self.assertEqual(m2["format"], "json")
            self.assertEqual(h2, headers)
            self.assertEqual(r2[0]["website"], "https://acme.example.com")
            self.assertIn("## Warnings", tc.render_qa_markdown(res, meta))


if __name__ == "__main__":
    unittest.main()
