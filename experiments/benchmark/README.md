# Multi-Arm Benchmark & Publication Plotting Suite

Runs paired multi-arm extraction comparisons directly from one editable TOML file (via `perla-benchmark`, powered by `cyclopts`) and renders publication figures styled with [`lamalab-org/lama-aesthetics`](https://github.com/lamalab-org/lama-aesthetics).

## Protocol

- **Scope (no figure extraction)**: All benchmark baselines and arms evaluate **text + table extraction** (`parser = "docling"` with `TableFormerMode.ACCURATE`). Extracting data from figures/plots is explicitly a non-goal for now.
- **Model-agnostic arms (OpenAI, Anthropic, Gemini, OpenRouter)**: Model IDs live only in your sweep TOML (never hardcoded in Python), so you can plug in your strongest available models and compare empirically:
  - OpenAI (`OPENAI_API_KEY`): e.g. `openai/gpt-5.6`, `openai/gpt-5-mini`
  - Anthropic (`ANTHROPIC_API_KEY`): e.g. `anthropic/claude-opus-4-6`, `anthropic/claude-sonnet-4-6`, `anthropic/claude-haiku-4-5-20251001` (omit `temperature` when setting `reasoning_effort`; stage output defaults automatically clamp to 64k on Sonnet/Haiku)
  - Gemini (`GEMINI_API_KEY` for `gemini/*`, or GCP ADC for `vertex_ai/*`): e.g. `gemini/gemini-3.1-pro-preview`, `gemini/gemini-3-flash-preview`, `gemini/gemini-2.5-pro`, `gemini/gemini-2.5-flash` (stage output defaults automatically clamp to 65,535/65,536; `gemini-2.5-pro` does not allow `reasoning_effort = "none"`)

1. **Held-out human test set (15 papers)**: [cohorts/human_reviewed_15_test.json](cohorts/human_reviewed_15_test.json) freezes the 15 click-by-click expert-reviewed `v2` papers. Never tune on these.
2. **Teacher-extracted dev set (`teacher_dev`)**: Run your strongest extraction arm on a strictly disjoint unlabelled PDF roster, then promote verified runs with `perla-benchmark promote-teacher` (blocks any overlap with the 15 test papers by `paper_id` or PDF SHA-256 and emits ready-to-use `papers.toml`).
3. **Multi-arm sweep on `teacher_dev`**: Declare explicit named arms under `[arms.<name>]` in one TOML file (see [example_sweep.toml](example_sweep.toml)) — no role classes, no intermediate JSON plans, no generated shell scripts. `perla-benchmark run` executes extraction and scoring in-process and exports paired bootstrap 95% CIs, sign-flip permutation $p$-values, non-inferiority verdicts, Pareto status, and Source Data CSVs.
4. **One confirmation on the 15 human test papers**: Freeze the selected arm(s) in a test TOML pointing to the 15 held-out references and run once.

## Commands

```bash
# 1. Validate a sweep TOML without making any API call
perla-benchmark run experiments/benchmark/example_sweep.toml --check

# 2. Preflight 1 paper, then finish the full sweep in parallel with safe resuming
perla-benchmark run experiments/benchmark/example_sweep.toml --limit 1 --workers 1
perla-benchmark run experiments/benchmark/example_sweep.toml --workers 4 --resume

# 3. Promote verified teacher runs into format-4 references (leakage-guarded)
perla-benchmark promote-teacher runs/teacher/runs/repeat-1/teacher_3pass \
  cohorts/unlabelled_dev.toml data/study_extraction/teacher_dev

# 4. Zero-API-cost offline audits on the 15 human test papers & cached parses
PYTHONPATH=src python experiments/benchmark/offline_audit.py

# 5. Render lama-aesthetics figures from real scored runs (`pip install -e '.[analysis]'`)
python experiments/benchmark/plot.py \
  --data-dir experiments/benchmark/data \
  --arms-dir runs/human_test_15/analysis \
  --style main \
  --output-dir experiments/benchmark/figures
```
