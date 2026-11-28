# teliso71-automation-showcase

[![CI](https://github.com/mizhouokayu-wq/teliso71-automation-showcase/actions/workflows/ci.yml/badge.svg)](https://github.com/mizhouokayu-wq/teliso71-automation-showcase/actions/workflows/ci.yml)

Zero-dependency, production-tested Python 3.10+ CLI automation kits built by **`teliso_71`** for deterministic finance reconciliation, tabular ETL/QA, LLM evaluation scoring, and e-commerce cohort analytics.

> 零第三方依赖、纯 Python 标准库打造的确定性数据自动化与对账交付样板库（作者：`teliso_71`），覆盖跨境电商/SaaS 对账审计、结构化表格清洗校验、LLM 评测打分与 Shopify 留存复购分析四类高频固定价交付场景。

---

## Included Kits / 包含工具套件

### 1. `teliso-reconcile` — Bank & Invoice Reconciliation CLI (`reconcile_ledger.py`)
Reconciles bank/card CSV statements against invoice JSON or CSV exports using deterministic Decimal arithmetic.
- **Tolerance & Date Window Matching**: Configurable `--tolerance` (e.g. `$0.50` FX/rounding variance) and `--days` posting window, selecting the closest amount + nearest date match and computing `match_rate_pct`.
- **Duplicate Charge Detection**: Flags identical `(date, normalized_merchant, amount, currency)` bank charges before matching.
- **Multi-Format & Encoding Safe**: Handles UTF-8 BOM, GB18030, `$`/`¥`/`€`/`£` & `USD`/`EUR`/`GBP`/`CNY` prefixes, parenthetical/trailing negatives (`($45.00)`, `15.50-`), header aliases (`Posting Date`, `Grand Total`, etc.), ISO timestamps, and `YYYY-MM-DD` / `YYYY/MM/DD` / `MM/DD/YYYY` / `Nov 20, 2026` dates.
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
Cleans, normalizes, validates, deduplicates, and masks CSV / TSV / JSON / JSONL / HTML `<table>` datasets with zero third-party dependencies.
- **Encoding & Delimiter Auto-Detection**: UTF-8-SIG, UTF-8, GB18030, Latin-1, plus automatic `;` vs `,` CSV delimiter sniffing (or explicit `--delimiter`).
- **HTML Table, JSON & JSONL Extraction**: Pure stdlib `HTMLParser` extracts `<table>` reports and supports JSON array (`.json`) and JSONL round-trips.
- **Schema Validation & Quarantine**: Validates `required`, `type` (`email`, `int`, `decimal`, `date`, `bool`, `url`), `min`/`max`, `min_length`/`max_length`, `enum`, and `pattern`; optionally exports invalid rows to `--rejected-out` with per-row error reasons.
- **Deduplication, PII Masking & Warnings**: Key-based deduplication (`--dedupe-by`), safe email/phone masking (`--mask-pii`), and explicit warnings if a specified column does not exist.
- **QA Reporting**: Outputs clean CSV/JSON/JSONL plus JSON (`--report-json`) and Markdown (`--report-md`) audit reports.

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

### 3. `teliso-eval` — LLM / Classifier Evaluation & Scoring Harness (`eval_scorer.py`)
Validates golden evaluation sets against model outputs (JSONL / JSON / CSV), computes accuracy, per-class precision/recall/F1, macro/weighted F1, confusion matrix, p50/p95 latency, cost stats, and enforces CI regression gates (`--min-accuracy` / `--min-macro-f1`).
- **Single-Label & Multi-Label Support**: Handles label vocabulary validation (`--labels`), missing/extra/duplicate ID detection, and Jaccard scoring.
- **Deliverable Exports**: Generates JSON report (`--out`), Markdown summary + confusion matrix (`--md-out`), and mismatch audit CSV (`--errors-csv`).

```bash
PYTHONPATH=src python -m teliso71_ops.eval_scorer \
  --golden examples/eval_score/golden.jsonl \
  --predictions examples/eval_score/predictions.jsonl \
  --min-accuracy 0.80 \
  --out artifacts/eval_report.json \
  --md-out artifacts/eval_report.md \
  --errors-csv artifacts/eval_errors.csv
```

### 4. `teliso-cohort` — E-Commerce / Shopify Cohort & Repeat-Purchase Analytics (`cohort_retention.py`)
Analyzes Shopify/Stripe/WooCommerce order exports (CSV / TSV / JSON / JSONL) with automatic multi-line-item order deduplication, refund/cancellation filtering, and monthly or weekly cohort retention tracking.
- **Shopify Line-Item Safe**: Supports `--order-agg first` (prevents double-counting order totals across multi-SKU rows) and `--order-agg sum`.
- **Executive KPIs**: Computes repeat purchase rate, AOV, cohort LTV, order frequency buckets (`1`, `2`, `3+`), and median/p90 days to 2nd order.
- **Deliverable Exports**: Generates JSON report (`--out`), Markdown executive retention matrix (`--md-out`), and BI-ready cohort CSV (`--cohort-csv`).

```bash
PYTHONPATH=src python -m teliso71_ops.cohort_retention \
  --orders examples/cohort_retention/shopify_orders.csv \
  --out artifacts/cohort_report.json \
  --md-out artifacts/cohort_report.md \
  --cohort-csv artifacts/cohort_matrix.csv
```

---

## Verification / 本地自动化测试

```bash
python -m unittest discover -s tests -v
```

All unit and CLI integration tests run with Python 3.10–3.12 standard library only (`0` external packages required).
