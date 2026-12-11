# Large-Scale Production Corpus Extraction (`perla-corpus`)

Run PERLA safely across thousands of paired Main + Supporting Information PDFs using
content-verified SI matching, 3-level deduplication, subprocess-isolated Docling parsing,
SQLite WAL checkpointing, provider circuit breakers, and **wave-synchronized OpenAI Batch API**
execution (50% token discount) with automatic validation + PV-physics escalation.

## 4-Step Production Runbook

### 1. Pre-flight verification & deduplication (milliseconds/paper, `$0` API spend)
Validates PDF integrity, filters out peer-review/cover clutter, content-verifies Main ↔ SI
pairing (DOI / title / author overlap), merges multi-part SI PDFs, and deduplicates by DOI,
SHA-256, and normalized title:

```bash
perla-corpus preflight \
  --pdf-root /path/to/pdfs \
  --db runs/big_corpus/corpus.sqlite \
  --require-si
```

### 2. Isolated Docling parsing pool (CPU/GPU node, `$0` API spend)
Runs Docling in killable spawned subprocesses with a hard per-PDF timeout so pathological
or OOM PDFs are terminated and quarantined cleanly without affecting healthy papers or LLM workers:

```bash
perla-corpus parse \
  --db runs/big_corpus/corpus.sqlite \
  --doc-cache-dir runs/big_corpus/doc_cache \
  --workers 4 \
  --pdf-timeout 300
```

### 3. Wave-synchronized OpenAI Batch API extraction with 2-tier escalation (50% off)
Runs `GPT-5.6 Luna` across all parsed papers via OpenAI `/v1/batches` (`~$0.035/paper`),
checks deterministic zero-issue validation and the model-free PV identity
`PCE = Voc * Jsc * FF / 100` (`<= 0.5 pp`), and automatically escalates only flagged papers
to `Hybrid (Luna -> GPT-5.4)` (`~$0.29/paper` via Batch API):

```bash
perla-corpus run \
  --db runs/big_corpus/corpus.sqlite \
  --config experiments/corpus/luna_batch_primary.toml \
  --escalate-config experiments/corpus/hybrid_luna_54_escalation.toml \
  --output-dir runs/big_corpus/extractions \
  --doc-cache-dir runs/big_corpus/doc_cache \
  --model-cache-dir runs/big_corpus/model_cache \
  --mode batch \
  --max-corpus-cost-usd 500 \
  --env-file .env.local
```

Use `--submit-only` for cron/SLURM-friendly non-blocking submission, or `--shard-index 0 --shard-count 4` to split across multiple machines.

### 4. Live monitoring, scientific QC & stratified human-audit export
Inspect throughput, ETA, spend projection, publisher-level quarantine spikes, PV physics
error quantiles (`median`, `p95`, outliers), physical-bound flags (`PCE`/`Voc`/`Jsc`/`FF`),
rolling-window drift, stalled OpenAI batches, and export a standalone HTML dashboard plus
a deterministic stratified domain-expert audit checklist:

```bash
perla-corpus qc \
  --db runs/big_corpus/corpus.sqlite \
  --budget-usd 500 \
  --json-out runs/big_corpus/qc_report.json \
  --html-out runs/big_corpus/qc_dashboard.html \
  --audit-csv runs/big_corpus/human_audit_sample.csv \
  --audit-size 30 \
  --compact
```

Add `--watch 60` for continuous live dashboard refreshes or `--fail-on-alert critical` inside
cron / CI supervision jobs. For quick JSON counts only:

```bash
perla-corpus status --db runs/big_corpus/corpus.sqlite
```
