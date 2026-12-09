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

`perla-benchmark run` / `analyze` exports: `arm_summary.csv`, `important_field_scores.csv`, `group_radar_metrics.csv` (with 95% bootstrap CIs), `per_paper_scores.csv`, `per_repeat_scores.csv`, `paired_deltas.csv`, `error_decomposition.csv`, `physical_parity.csv` (`PCE`, `Voc`, `Jsc`, `FF`, `Bandgap`, `T80` in canonical units including honest off-diagonal value errors), `paper_complexity.csv`, `stage_efficiency.csv`, and `distillation_summary.csv`.

## Score & Metric Definitions

Every predicted `StudyExtraction` is projected into canonical atomic **scientific facts** (one fact per reported observable, material constituent, layer property, processing parameter, or stability outcome) and matched one-to-one against the reference study by maximum-cardinality bipartite assignment (`_maximum_assignment`) inside each semantic concept bucket:

- **Precision, Recall, and F1:**
  $$\mathrm{Precision} = \frac{M}{P}, \qquad \mathrm{Recall} = \frac{M}{T}, \qquad F_1 = \frac{2 M}{P + T}$$
  where **$M$** is the number of predicted facts that match a reference fact (matched one-to-one within each concept), **$P$** is the total number of facts predicted by the model, and **$T$** is the total number of true facts in the reference answer. Numeric quantities are converted to canonical units and match within a conservative **1% relative tolerance** (`numeric_relative_tolerance = 0.01`, `numeric_absolute_tolerance = 0.0`).
- **Strict (Attributed) F1 vs. Value-Recovery F1:**
  - **Strict F1 (`attributed` mode):** A predicted fact matches a reference fact *only* if both the normalized value **and** its relational parent identity (matched `DeviceFamily` / `IndividualDevice` / measurement scope, similarity $\ge 0.35$) agree without ambiguity.
  - **Value-Recovery F1 (`recovery` mode):** Uses the exact same denominator ($P, T$) and 1% numeric tolerance, but relaxes cross-record parent attribution—measuring whether the model extracted the right scientific value for that concept in the paper even if it partitioned or linked device families differently.
- **Error Decomposition (mutually exclusive partition of reference facts $T$):**
  1. **Strict match:** value and parent device/family attribution both match.
  2. **Attribution-only error:** the exact value was recovered in `recovery` mode, but attached to a different or unmatched device/family record.
  3. **Missing / value error:** the reference fact was not recovered within tolerance.
- **Metric Scopes:**
  - **All-Facts (`core_macro_f1` / `recovery_macro_f1`):** Unweighted macro average across the 4 scientific domains (`performance`, `material_device_identity`, `processing`, `stability`), computed per paper and averaged across papers.
  - **Important-20 (`important_fields_*`):** The 19 canonical PV fields in `IMPORTANT_FIELDS` (merging `processing:spinspeed` with `processing:speed`) plus `stability_outcomes` (`PCE`, `FF`, `Voc`, `Jsc`, active/masked area, absorber formula, constituents, layer materials, polarity, stack, bandgap, thickness, irradiance, illumination spectrum, processing operation, temperature, duration, spin speed, and stability outcomes).
  - **Core PV4 (`pv_metrics_*`):** The four headline photovoltaic figures of merit (`PCE`, `Voc`, `Jsc`, `FF`).
- **Paper-Mean ± 95% CI vs. Pooled Micro F1:**
  - **Paper-mean (`*_mean_*_f1`):** Computed per paper first and averaged across the shared cohort ($N$ papers), with 95% confidence intervals via 5,000 paper-level bootstrap resamples and two-sided paired sign-flip permutation p-values (Holm–Bonferroni adjusted).
  - **Pooled micro (`important_field_scores.csv`, per-field cells):** Sums $P, T, M$ across all papers before computing $2M/(P+T)$, weighting each fact equally and avoiding undefined per-paper ratios for sparse fields (e.g., bandgap or active area).
- **Cost & Pareto Frontier:** Mean API spend per paper (USD) aggregated across all live provider attempts (`read`, `assemble`, `refine`, `repair`, `enrich`; local parsing/validation = \$0). An arm is Pareto-optimal if no other arm achieves strictly higher quality at equal or lower cost (or lower cost at equal or higher quality).

## Cross-Provider Schema-Fallback & Evaluation Caveats

- **Native strict JSON Schema vs. schema-prompted fallback (`provider_compat.py`):** OpenAI models compile and enforce the full 58-union `StudyExtraction` / `StudyRepair` JSON schemas natively via `response_format={"type": "json_schema", "strict": true}`. Google Gemini (FSM grammar state cap) and Anthropic Claude (16-union parameter cap) reject schemas of this complexity with HTTP 400; `provider_compat.py` therefore downgrades oversized schemas (>15 unions) upfront to **schema-prompted JSON** (`json_object` on Gemini/OpenRouter; omitted `response_format` on Anthropic, with the minified JSON Schema appended to the system prompt and client-side Pydantic validation + preamble-tolerant JSON extraction as of `09d5082`). Benchmark comparisons across providers must disclose this transport asymmetry.
- **Reasoning effort & provider defaults (must be reported per arm):** Omitting `reasoning_effort` invokes each model's native API default, which differs substantially across families (verified from wire `.request.json` and `completion_tokens_details.reasoning_tokens`):
  - `openai/gpt-5.4`: omitted → `0` reasoning tokens (pure non-reasoning structured output).
  - `openai/gpt-5.6-luna`: omitted → light default reasoning (`~300–1,350` tokens/stage).
  - `openai/gpt-5-mini`: omitted → heavy default reasoning (`~3,400–6,900` tokens/stage, `35–60%` of completion tokens).
  - `openrouter/google/gemini-3.1-pro-preview`: explicit `reasoning_effort = "medium"` (active reasoning).
  - `openrouter/google/gemini-3-flash-preview`: explicit `reasoning_effort = "low"` (`0` reported reasoning tokens).
  - `anthropic/claude-*`: explicit `reasoning_effort = "omit"` (`0` reasoning tokens) so non-streaming HTTP calls stay within timeout and output-token ceilings.
- **Teacher-reference vs. human-gold evaluation:** Verified teacher cohorts (`promote-teacher`) enable large-scale paired routing and ablation sweeps, but the teacher family acts as an upper-bound reference anchor; primary cross-family frontier claims must be anchored on human-adjudicated ground truth (`v2/dev` / `human_reviewed_15_test.json`).
- **Observed vs. complete cost tracking:** `arm_summary.csv` separates strict `mean_cost_usd` (populated only when `cost_tracking_complete = True` across every attempt of every paper) from `observed_mean_cost_usd` (lower-bound observed spend when transient retried HTTP errors lacked an upstream cost field).
