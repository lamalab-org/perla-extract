# Getting started

## Install

From a repository checkout (Python 3.10–3.12; 3.12 recommended):

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

For development, docs, or reviewer UI tests (Node.js 20+ required for JS tests):

```bash
python -m pip install -e '.[dev,docs]'
```

Configure one provider key in your environment or `.env.local`:
`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, or `OPENROUTER_API_KEY`
(see [Models & providers](workflows/open-models.md)).

## 1. Dry-run check (no model calls)

Verify PDF parsing, token budgets, and planned calls before spending anything:

```bash
perla-extract --pdf paper.pdf --supplement paper_si.pdf \
  --model openai/gpt-5.4 --parser docling \
  --distill-backmatter --adaptive-refinement \
  --output-dir results/paper-check --dry-run
```

Omit `--supplement` if the paper has no SI. Use `--parser pymupdf` to skip Docling
layout-model downloads on first use, or `--parser vlm` for scanned/complex visual pages.

## 2. Run a live extraction

Re-run without `--dry-run` using a fresh `--output-dir`:

```bash
perla-extract --pdf paper.pdf --supplement paper_si.pdf \
  --model openai/gpt-5.4 --parser docling \
  --distill-backmatter --adaptive-refinement \
  --output-dir results/paper
```

Anthropic and Gemini work with the exact same CLI (`--model anthropic/claude-sonnet-4-6`
or `--model gemini/gemini-2.5-pro`); provider-specific token caps, thinking parameters,
and structured-output quirks are handled automatically.

## 3. Read the outputs

| File | Contents |
| --- | --- |
| `extraction.json` | Validated `StudyExtraction` records and source citations |
| `document.json` | Parsed `EvidenceBlock` text, tables, pages, and bounding boxes |
| `validation.json` | Grounding, link-integrity, and PV unit-dimension diagnostics |
| `report.json` | Run status (`complete`, `complete_needs_review`, `partial`, `failed`), token usage, and cost |
| `run_configuration.json` | Exact applied settings and input SHA-256 fingerprints |

## Next steps

- Understand every pipeline stage: [Extract a study](workflows/extraction.md)
- Compare models or cost-saving levers across papers: [Multi-arm benchmarks & ablations](workflows/extraction-ablations.md)
- Evaluate extractions with domain experts or the community: [Blinded A/B study](workflows/expert-comparison.md)
- Rehearse deterministic scoring offline: [Worked scoring example](workflows/scoring-example.md)
