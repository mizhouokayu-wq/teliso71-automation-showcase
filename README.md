# teliso71-automation-showcase

[![CI](https://github.com/mizhouokayu-wq/teliso71-automation-showcase/actions/workflows/ci.yml/badge.svg)](https://github.com/mizhouokayu-wq/teliso71-automation-showcase/actions/workflows/ci.yml)

Zero-dependency, production-tested Python 3.10+ CLI automation kits built by **`teliso_71`** for deterministic finance reconciliation and tabular ETL/QA workflows.

> 零第三方依赖、纯 Python 标准库打造的确定性数据自动化与对账交付样板库（作者：`teliso_71`），覆盖跨境电商/SaaS 对账审计与结构化表格清洗校验两类高频固定价交付场景。

---

## Included Kits / 包含工具套件

### 1. `teliso-reconcile` — Bank & Invoice Reconciliation CLI (`reconcile_ledger.py`)
Reconciles bank/card CSV statements against invoice JSON or CSV exports using deterministic Decimal arithmetic.
- **Tolerance & Date Window Matching**: Configurable `--tolerance` (e.g. `$0.50` FX/rounding variance) and `--days` posting window, selecting the closest amount + nearest date match.
- **Duplicate Charge Detection**: Flags identical `(date, normalized_merchant, amount, currency)` bank charges before matching.
- **Multi-Format & Encoding Safe**: Handles UTF-8 BOM, GB18030, `$`/`¥`/`€` symbols, parenthetical negatives `($45.00)`, and `YYYY-MM-DD` / `YYYY/MM/DD` / `MM/DD/YYYY` dates.
- **Deliverable Exports**: Generates structured JSON (`--out`), executive Markdown summary (`--md-out`), and exception audit CSV (`--exceptions-csv`).

```bash
PYTHONPATH=src python -m teliso71_ops.reconcile_ledger \
  --bank examples/reconcile/bank_statement.csv \
  --invoices examples/reconcile/invoices.json \
  --tolerance 0.50 \
  --days 3 \
  --out artifacts/reconcile_report.json \
  --md-out artifacts/reconcile_report.md \
  --exceptions-csv artifacts/exceptions.csv
```

### 2. `teliso-clean` — Structured Tabular ETL & Schema QA CLI (`tabular_cleaner.py`)
Cleans, normalizes, validates, deduplicates, and masks CSV / TSV / JSONL / HTML `<table>` datasets with zero third-party dependencies.
- **Encoding Auto-Detection**: UTF-8-SIG, UTF-8, GB18030, Latin-1.
- **HTML Table & JSONL Extraction**: Pure stdlib `HTMLParser` extracts `<table>` reports directly into normalized CSV/JSONL.
- **Schema Validation & Quarantine**: Validates `required`, `type` (`email`, `int`, `decimal`, `date`, `bool`), `min`/`max`, `enum`, and `pattern`; optionally exports invalid rows to `--rejected-out` with per-row error reasons.
- **Deduplication & PII Masking**: Key-based deduplication (`--dedupe-by`) and safe email/phone masking (`--mask-pii`).
- **QA Reporting**: Outputs clean CSV/JSONL plus JSON (`--report-json`) and Markdown (`--report-md`) audit reports.

```bash
PYTHONPATH=src python -m teliso71_ops.tabular_cleaner \
  --input examples/tabular_clean/raw_leads.csv \
  --schema examples/tabular_clean/schema.json \
  --dedupe-by email \
  --mask-pii email,phone \
  --drop-invalid \
  --out artifacts/clean_leads.csv \
  --rejected-out artifacts/rejected_leads.csv \
  --report-json artifacts/clean_report.json \
  --report-md artifacts/clean_report.md
```

---

## Verification / 本地自动化测试

```bash
python -m unittest discover -s tests -v
```

All unit and CLI integration tests run with Python 3.10–3.12 standard library only (`0` external packages required).
