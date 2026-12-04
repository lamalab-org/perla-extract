<!-- generated-by: gsd-doc-writer -->
# PERLA Extract

PERLA Extract turns photovoltaic papers and supporting information into source-linked
records for device structure, composition, processing, performance, population statistics,
and stability.

## End-to-end architecture

```mermaid
flowchart LR
    A[Paper + SI PDFs] --> B[Parse: Docling / PyMuPDF / VLM]
    B --> C[Optional back-matter distillation & claim reading]
    C --> D[Global study assembly]
    D --> E[Adaptive refinement & targeted repair]
    E --> F[Grounding & PV unit checks]
    F --> G[perla-benchmark multi-arm evaluation]
    F --> H[Blinded /compare A/B study & /compare-admin]
    F --> I[NOMAD / reduced-schema export]
```

- **Strict provenance:** Parsers preserve page numbers and top-left PDF bounding boxes; models cite span IDs and exact source quotes are restored deterministically.
- **Physical sanity checks:** Closed PV unit registry validates property-unit dimensions (e.g., Voc in `V`, Jsc in `mA/cm²`, sheet resistance in `Ω/sq`) without silently rewriting ambiguous quantities.
- **Outcome-free scoring:** Deterministic evaluation pairs families, devices, and cohorts strictly by structure and preparation context—never by measured efficiency—separating attributed accuracy from paper-wide recovery.

## Choose a workflow

| Workflow | Start here |
| --- | --- |
| Run your first extraction (OpenAI, Anthropic, Gemini, open models) | [Getting started](getting-started.md) · [Models & providers](workflows/open-models.md) |
| Run multi-arm cost/quality ablations & Pareto sweeps | [Benchmarks & ablations](workflows/extraction-ablations.md) |
| Run a public loginless A/B study & inspect live results | [Blinded A/B study](workflows/expert-comparison.md) |
| Try deterministic scoring offline (no API keys or PDFs) | [Worked scoring example](workflows/scoring-example.md) |
| Annotate & adjudicate ground truth in the workbench | [Build ground truth](workflows/ground-truth-review.md) |
| Export to NOMAD or historical reduced PERLA schema | [NOMAD export](workflows/nomad-export.md) · [Reduced schema](compatibility/reduced-schema.md) |
| Discover & acquire papers automatically | [PapersBot](workflows/papersbot.md) |
| Understand the codebase & tests | [Maintainer guide](development/maintaining.md) |
