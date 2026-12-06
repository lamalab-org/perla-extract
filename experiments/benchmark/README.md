# Multi-Arm Benchmark & Publication Plotting Suite

Runs controlled one-factor-at-a-time (OFAT) pipeline ablations, cross-family model/routing sweeps, stochastic repeatability checks, zero-cost human-annotation audits, and relational photovoltaic insights directly from editable TOML files via `perla-benchmark`, and renders publication figures styled to Tufte & Jean-Luc Doumont principles with [`lamalab-org/lama-aesthetics`](https://github.com/lamalab-org/lama-aesthetics).

## Templates & scripts

- [build_cohort.py](build_cohort.py): Builds a leakage-guarded, publisher-stratified `[[papers]]` teacher TOML from a local PDF corpus (automatically excludes `human_reviewed_15_test.json` and `v2/dev` by `paper_id` and PDF SHA-256).
- [ofat_ablation.toml](ofat_ablation.toml): Controlled **one-factor-at-a-time** ablation holding the frontier model fixed (`full_frontier` vs `no_si` via `include_supplement = false`, `no_docling`, `no_adaptive_refinement`, `no_distill_backmatter`, `no_targeted_repair`, `no_enrichment`, `three_pass`).
- [model_routing_sweep.toml](model_routing_sweep.toml): Cross-family frontier (`openai/gpt-5.4`, `anthropic/claude-sonnet-4-6`, `gemini/gemini-3.1-pro-preview`), hybrid stage routing (cheap reader + frontier assembler), and low-cost end-to-end arms on a fixed pipeline.
- [repeatability_10x3.toml](repeatability_10x3.toml): 10 stratified papers × 3 repeats to bound run-to-run LLM variance against paper-to-paper variance and lever effects.
- [audit_human_extractions.py](audit_human_extractions.py): Zero-cost Human–Human IAA matrix across the 11 domain annotators + `Human (from scratch)` vs. `Human + LLM (adjudicated)` v2 gold audit (exports CSV/JSON + Extended Data Fig. 3).
- [plot_fig1_and_ed1.py](plot_fig1_and_ed1.py): Vector publication diagrams for Fig. 1 (living-archive ribbon + study-graph anatomy + capability & Human–AI frontier) and Extended Data Fig. 1 (full 6-stage claim-first pipeline + relational Pydantic v2 schema).
- [plot_pv_insights.py](plot_pv_insights.py): Extracts and renders Fig. 5 (within-paper paired $\Delta\mathrm{PCE}$, same-cell measurement-integrity gaps, champion-vs.-batch reproducibility, and `link_status`-attributed stability) and Extended Data Figs. 7–9 (evolution & SQ $V_{\mathrm{oc}}$ deficit, layer-scoped tandems & active-area scaling, SI annealing corridors & ISOS protocols) directly from any directory of v2 `StudyExtraction` JSONs.
- [plot.py](plot.py): Renders Figs. 2–4 and Extended Data Figs. 2, 4, 5a/5b, and 6 from benchmark Source Data CSVs and `/compare-admin` JSON exports (supports separate `--model-arms-dir` and `--ofat-arms-dir` to keep Fig. 4a and 4b strictly separated).
- [cohorts/human_reviewed_15_test.json](cohorts/human_reviewed_15_test.json): Frozen 15-paper held-out human test set (guarded by `--allow-test-split`).

## End-to-end figure generation workflow

```bash
# 0. Zero-cost Human-Human IAA & Human-from-scratch vs. v2 gold audit (ED Fig. 3 + IAA band)
python experiments/benchmark/audit_human_extractions.py \
  --output-dir runs/human_audit

# 1. Build a leakage-guarded stratified N = 50 cohort of unseen paired main+SI PDFs
python experiments/benchmark/build_cohort.py \
  ~/perla-data/perla/PaperPdfDls/"Paper PDFs" \
  runs/teacher_cohort_n50.toml \
  --metadata-csv ~/perla-data/perla/open_alex_papers_downloaded_updated.csv \
  --count 50

# 2. Validate without API calls, then run the frontier teacher
perla-benchmark run runs/teacher_cohort_n50.toml --check
perla-benchmark run runs/teacher_cohort_n50.toml --workers 4

# 3. Promote verified teacher runs into format-4 references (emits papers.toml)
perla-benchmark promote-teacher \
  runs/teacher_cohort_n50/runs/repeat-1/teacher_frontier \
  runs/teacher_cohort_n50.toml \
  runs/teacher_refs_n50

# 4. Run separated Pillar 3 sweeps (model/routing Pareto + controlled OFAT + 10x3 repeatability)
perla-benchmark run runs/model_routing_sweep_n50.toml --workers 4
perla-benchmark run runs/ofat_ablation_n50.toml --workers 4
perla-benchmark run runs/repeatability_10x3.toml --workers 3

# 5. Render all publication figures (PDF, PNG, SVG)
python experiments/benchmark/plot_fig1_and_ed1.py --output-dir runs/figures

python experiments/benchmark/plot.py \
  --arms-dir runs/gold_eval/analysis \
  --model-arms-dir runs/model_routing_sweep_n50/analysis \
  --ofat-arms-dir runs/ofat_ablation_n50/analysis \
  --repeatability-dir runs/repeatability_10x3/analysis \
  --human-iaa-summary runs/human_audit/human_audit_summary.json \
  --ab-overview runs/ab_overview.json \
  --ab-filtered-overview runs/ab_overview_15s.json \
  --output-dir runs/figures

python experiments/benchmark/plot_pv_insights.py \
  --studies-dir runs/teacher_cohort_n50/runs/repeat-1/teacher_frontier \
  --output-dir runs/figures
```

## Exported Source Data tables (`analysis/`)

`perla-benchmark run` / `analyze` exports: `arm_summary.csv`, `group_radar_metrics.csv` (with 95% bootstrap CIs), `per_paper_scores.csv`, `per_repeat_scores.csv`, `paired_deltas.csv`, `error_decomposition.csv`, `physical_parity.csv` (`PCE`, `Voc`, `Jsc`, `FF`, `Bandgap`, `T80` in canonical units including honest off-diagonal value errors), `paper_complexity.csv`, `stage_efficiency.csv`, and `distillation_summary.csv`.
