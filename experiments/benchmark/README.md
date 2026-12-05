# Multi-Arm Benchmark & Publication Plotting Suite

Runs controlled one-factor-at-a-time (OFAT) pipeline ablations and cross-family model/routing sweeps directly from editable TOML files via `perla-benchmark`, and renders Resource publication figures styled to Tufte & Jean-Luc Doumont principles with [`lamalab-org/lama-aesthetics`](https://github.com/lamalab-org/lama-aesthetics).

## Experimental templates

- [build_cohort.py](build_cohort.py): Builds a leakage-guarded, publisher-stratified `[[papers]]` teacher TOML from a local PDF corpus (automatically excludes `human_reviewed_15_test.json` and `v2/dev` by `paper_id` and PDF SHA-256).
- [ofat_ablation.toml](ofat_ablation.toml): Controlled **one-factor-at-a-time** ablation holding the frontier model fixed (`full_frontier` vs `no_si` via `include_supplement = false`, `no_docling`, `no_adaptive_refinement`, `no_distill_backmatter`, `no_targeted_repair`, `no_enrichment`, `three_pass`).
- [model_routing_sweep.toml](model_routing_sweep.toml): Cross-family frontier (`openai/gpt-5.4`, `anthropic/claude-sonnet-4-6`, `gemini/gemini-3.1-pro-preview`), hybrid stage routing (cheap reader + frontier assembler), and low-cost end-to-end arms on a fixed pipeline.
- [cohorts/human_reviewed_15_test.json](cohorts/human_reviewed_15_test.json): Frozen 15-paper held-out human test set (guarded by `--allow-test-split`).

## Workflow

```bash
# 1. Build a leakage-guarded stratified cohort of new paired main+SI PDFs
python experiments/benchmark/build_cohort.py \
  ~/perla-data/perla/PaperPdfDls/"Paper PDFs" \
  runs/teacher_cohort.toml \
  --metadata-csv ~/perla-data/perla/open_alex_papers_downloaded_updated.csv \
  --count 30

# 2. Validate without API calls, then run the frontier teacher
perla-benchmark run runs/teacher_cohort.toml --check
perla-benchmark run runs/teacher_cohort.toml --workers 4

# 3. Promote verified teacher runs into format-4 references (emits papers.toml)
perla-benchmark promote-teacher \
  runs/teacher_cohort/runs/repeat-1/teacher_frontier \
  runs/teacher_cohort.toml \
  runs/teacher_refs

# 4. Paste runs/teacher_refs/papers.toml into ofat_ablation.toml or model_routing_sweep.toml
perla-benchmark run experiments/benchmark/ofat_ablation.toml --check
perla-benchmark run experiments/benchmark/ofat_ablation.toml --workers 4

# 5. Render Tufte / Doumont figures (PDF, PNG, SVG) from benchmark + optional /compare-admin export
python experiments/benchmark/plot.py \
  --arms-dir runs/ofat_ablation/analysis \
  --ab-overview runs/ab_overview.json \
  --output-dir runs/figures
```

## Exported Source Data tables (`analysis/`)

`perla-benchmark run` / `analyze` exports: `arm_summary.csv`, `group_radar_metrics.csv` (with 95% bootstrap CIs), `per_paper_scores.csv`, `paired_deltas.csv`, `error_decomposition.csv`, `physical_parity.csv` (`PCE`, `Voc`, `Jsc`, `FF`, `Bandgap`, `T80` in canonical units including honest off-diagonal value errors), `paper_complexity.csv`, `stage_efficiency.csv`, and `distillation_summary.csv`.
