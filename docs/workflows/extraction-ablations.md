# Multi-arm benchmarks & ablations

Use **`perla-benchmark`** to compare multiple models, parsers, or pipeline levers across
a cohort of papers from a single TOML file—with parallel execution, safe resuming,
source-hash verification, held-out test guards, and paired statistical Source Data CSVs.

## 1. Define a multi-arm TOML study

See ready-to-adapt templates under `experiments/benchmark/`. One TOML declares shared
defaults, named `[arms.<id>]` overrides, and explicit `[[papers]]` entries:

```toml
output = "results/ablation-sweep"
baseline = "teacher_full"
repeats = 1
order_seed = 42

[stages.default]
model = "openai/gpt-5.4"
reasoning_effort = "medium"
max_output_tokens = 40000

[extraction]
parser = "docling"
distill_backmatter = true
adaptive_refinement = true

[arms.teacher_full]
label = "GPT-5.4 full (2-pass)"
claim_recall_passes = 2

[arms.claude_sonnet]
label = "Claude Sonnet 4.6"
[arms.claude_sonnet.stages.default]
model = "anthropic/claude-sonnet-4-6"

[arms.gemini_flash]
label = "Gemini 2.5 Flash (1-pass)"
claim_recall_passes = 1
[arms.gemini_flash.stages.default]
model = "gemini/gemini-2.5-flash"

[[papers]]
pdf = "papers/10.1002--adfm.201904856.pdf"
supplement = "papers/10.1002--adfm.201904856-SI.pdf"
reference = "data/study_extraction/ground_truth/v2/dev/10.1002--adfm.201904856"
```

### Built-in scientific safeguards

- **Source-hash binding:** When `reference` points to a frozen reference directory, `perla-benchmark` verifies that the PDF/SI SHA-256 hashes match the reference manifest and rejects duplicate PDFs reused across papers.
- **No mixed splits:** A single TOML cannot mix `dev` and `test` references.
- **Held-out test guard:** Live runs against `split = "test"` fail closed unless `--allow-test-split` is passed explicitly, preventing accidental tuning on the 15 held-out human-reviewed papers.
- **Teacher-promotion leakage guard:** `perla-benchmark promote-teacher` checks `paper_id` and PDF SHA-256 against `experiments/benchmark/cohorts/human_reviewed_15_test.json` before creating teacher references.

## 2. Validate, run, and analyze

```bash
# Dry-check every PDF, SI, reference hash, and arm config (no model calls)
perla-benchmark run study.toml --check

# Execute in parallel with automatic resume and paired analysis
perla-benchmark run study.toml --workers 4

# Re-run statistical analysis on already-scored outputs
perla-benchmark analyze study.toml
```

### Key outputs (`<output>/analysis/`)

| File | Contents |
| --- | --- |
| `arm_summary.csv` | Attributed & recovery macro/micro F1, precision, recall, mean cost/paper, Pareto-frontier flag |
| `paired_contrasts.csv` | Paired deltas vs. baseline with 95% paper-bootstrap CIs, Holm-Bonferroni permutation p-values, and non-inferiority decisions |
| `group_scores.csv` | Breakdown by scientific fact group (`device_structure`, `composition`, `processing`, `performance`, `stability`) |
| `per_paper_scores.csv` | Per-paper, per-arm, per-repeat metrics and cost/token accounting |
| `benchmark_status.json` | Complete job status, failure log, and artifact paths |

## Two-arm `perla-experiment` (legacy compact runner)

For a quick 2-arm `[control]` vs. `[treatment]` test on a single paper or small cohort:

```bash
cp examples/experiment.toml my-experiment.toml
perla-experiment my-experiment.toml --check
perla-experiment my-experiment.toml
```

Open `<output>/summary.md` first for paired attributed fact F1 deltas, bootstrap intervals,
and cost projections. See [Experiment records](../reference/experiment-artifacts.md) for
manual `perla-compare` runs and [Validate before scaling](../methods/validation-and-scale.md)
for split discipline.
