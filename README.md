# PERLA Extract

Turn photovoltaic papers and supporting information into source-linked device,
composition, processing, performance, and stability records.

## Install

Requires Python 3.10–3.12 (3.12 recommended):

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

Set a provider key (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, or
`OPENROUTER_API_KEY`) in your environment or `.env.local`.

## 1. Extract a paper

Validate parsing and token budgets first with `--dry-run`, then run live:

```bash
perla-extract --pdf paper.pdf --supplement paper_si.pdf \
  --model openai/gpt-5.4 --parser docling \
  --distill-backmatter --adaptive-refinement \
  --output-dir results/paper
```

- Works with OpenAI (`openai/...`), Anthropic (`anthropic/...`), Gemini (`gemini/...`),
  OpenRouter (`openrouter/...`), and OpenAI-compatible endpoints ([providers guide](docs/workflows/open-models.md)).
- Key outputs: `extraction.json` (source-linked records), `document.json` (parsed blocks),
  `validation.json` (grounding & dimensional checks), `report.json` (usage & cost).
- Omit `--supplement` when there is no SI; use a fresh `--output-dir` per run.

## 2. Run multi-arm cost/quality ablations

Define models, pipeline levers, and papers in one TOML file (see `experiments/benchmark/`):

```bash
perla-benchmark run study.toml --check
perla-benchmark run study.toml --workers 4
```

- Verifies reference `source_sha256` hashes, blocks duplicate PDFs, and guards held-out
  `split = "test"` runs unless `--allow-test-split` is explicitly passed.
- Exports paired Source Data CSVs (bootstrap CIs, Holm-Bonferroni permutation tests,
  non-inferiority, and cost/quality Pareto frontier).
- For simple 2-arm comparisons, `perla-experiment examples/experiment.toml --check` is also available ([benchmark guide](docs/workflows/extraction-ablations.md)).

## 3. Run the public blinded A/B study & live admin dashboard

Compare Perovskite DB records against LLM extractions — or compare multiple LLM models
head-to-head — in an aligned 5-section table viewer with no login required:

```bash
# Local preview (seeds both Perovskite DB vs. LLM and model-vs-model pairs)
PYTHONPATH=. python review_workbench/demo.py --public-ab --port 8765
```

- **Public viewer (`/compare`)**: Loginless participation (`PUBLIC_AB_MODE=1`, optional Turnstile CAPTCHA), randomized paper-diversified queue, clickable PDF citations on model-vs-model pairs, and per-vote timing/interaction telemetry.
- **Admin dashboard (`/compare-admin`)**: Auth-gated via staff admin or `AB_ADMIN_TOKEN`; shows live KPIs, Bradley-Terry ratings with 95% bootstrap CIs, Wilson 95% win-rate CIs, A-vs-B position-bias diagnostics, fast-click (`<15s`) filtering, CSV/JSON export, and an unblinded matchup inspector ([A/B guide](docs/workflows/expert-comparison.md)).

## Documentation map

| Goal | Guide |
| --- | --- |
| First extraction & output files | [Getting started](docs/getting-started.md) |
| Extraction stages, parsers & levers | [Extraction workflow](docs/workflows/extraction.md) |
| Anthropic, Gemini, OpenRouter & local models | [Models & providers](docs/workflows/open-models.md) |
| Multi-arm benchmarks & ablations | [Benchmarks & ablations](docs/workflows/extraction-ablations.md) |
| Blinded `/compare` & `/compare-admin` A/B study | [Blinded A/B study](docs/workflows/expert-comparison.md) |
| Deterministic scoring & offline example | [Scoring example](docs/workflows/scoring-example.md) · [Scoring spec](docs/methods/scientific-scoring.md) |
| CLI reference & Python API | [CLI reference](docs/reference/cli.md) · [Python API](docs/reference/python-api.md) |
| Deploy workbench / public A/B on Vercel | [Deployment guide](docs/deployment/review-workbench.md) |

## Scientific scope & citation

- Automated extraction reads PDF text and tables; passing schema/grounding checks does not certify scientific truth.
- The included 30-paper `dev` references are development data — reserve untouched held-out papers (`split = "test"`) and independent expert review for final accuracy claims.
- When citing this software, record the exact commit/release together with the reference hashes and scoring configuration.

**Authors:** Sherjeel Shabih (`sherjeel.shabih@hu-berlin.de`), Pepe Marquez (`jose.marquez@physik.hu-berlin.de`), Kevin Jablonka (`mail@kjablonka.com`), Sharat Patil (`sharat.patil@physik.hu-berlin.de`).
