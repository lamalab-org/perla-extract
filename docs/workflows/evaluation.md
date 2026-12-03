# Scoring reference

`perla-evaluate` scores a rich `StudyExtraction` deterministically against a frozen
reference without calling a model. For formal matching and equivalence proofs, see the
[Scientific scoring specification](../methods/scientific-scoring.md).

## Single-paper evaluation

```bash
perla-evaluate \
  --truth data/study_extraction/ground_truth/v2/dev/10.1002--adfm.201904856 \
  --prediction results/paper \
  --output results/paper/evaluation.json
```

- `--truth` accepts either a frozen reference directory (`ground_truth.json` +
  `manifest.json`, hash-verified) or a bare `StudyExtraction` JSON.
- `--prediction` accepts either an extraction run directory or `extraction.json`.
- Add `--fail-on-scoring-issues` to exit nonzero if attribution ambiguity needs review.

### Explain any scored field

Trace exactly why a field received or lost credit without changing the score:

```bash
perla-evaluate \
  --truth path/to/reference \
  --prediction path/to/run \
  --output path/to/evaluation.json \
  --explain-truth /performance_observations/0/metrics/0 \
  --explain-view strict \
  --explanation-output path/to/explanation.json
```

`--explain-view` accepts `strict` (default), `value`, or `attribution`. See
[Explain and maintain scoring](../development/scoring.md).

## Dataset aggregation

Aggregate compatible per-paper evaluation reports with micro counts, macro rates, and
paper-bootstrap 95% confidence intervals:

```bash
perla-evaluate-dataset \
  --report results/p1/evaluation.json \
  --report results/p2/evaluation.json \
  --release data/study_extraction/ground_truth/v2/release.json \
  --output results/dataset_evaluation.json
```

Supplying `--release` enforces the exact paper roster, split, and reference content hashes.
For multi-arm model comparisons with paired contrasts, Holm-Bonferroni permutation tests,
and cost/quality Pareto frontiers, use [`perla-benchmark`](extraction-ablations.md).

## What is scored

Every study is projected into atomic scientific facts across five groups:

| Fact group | What it covers |
| --- | --- |
| `device_structure` | Polarity, architecture, ordered layer materials/roles/physical forms, active area, encapsulation |
| `composition` | Absorber formulas, bandgaps, dimensionality, constituents, additives, concentrations |
| `processing` | Deposition operations, target layers, solvents/antisolvents, temperatures, spin speeds, durations |
| `performance` | Individual J–V scans (PCE, Voc, Jsc, FF), stabilized output, certified measurements, EQE, and population statistics |
| `stability` | Aging protocols, test conditions, checkpoints, retention, and T80/T90/T95 outcomes |

### Two complementary score views

1. **Attributed score (`strict`, primary):** Requires both the scientific value **and** its
   parent/protocol context (right family, device, scan direction, irradiance, measurement type,
   or stability checkpoint) to agree.
2. **Paper-wide recovery (`value`, diagnostic):** Scores whether the scientific value was
   recovered anywhere in the paper regardless of owner/context attribution.

The difference decomposes cleanly on the same fact inventory:
`strict_matched + attribution_only_errors + missing_or_value_errors == truth_facts`.

### Scientific equivalence & outcome-free pairing

- **Outcome-free identity matching (`identity_text.py`):** Device families, specimens, and
  cohorts are paired strictly by layer stack, sample codes, and preparation context—measured
  outcomes (e.g., `"21.5% PCE"`) and specimen counts are stripped before identity comparison
  so performance values can never cause circular matching.
- **Physical unit normalization (`units.py`):** Uses a closed PV unit registry (`UnitRegistry(None)`)
  that converts compatible SI/PV units (e.g., `1130 mV == 1.13 V`, `mA cm‒2 == mA/cm²`,
  `10 min == 600 s`) while keeping distinct composition bases (`wt%`, `vol%`, `mol%`, `at%`,
  `% RH`, `Ω/sq`) strictly incompatible.
- **Fabrication duration normalization (`processing_name`):** Equates trailing `time` and
  `duration` in fabrication and treatment parameters (e.g., `first spin time == first spin duration`)
  without conflating unrelated qualifiers or measurement/stability names.
- **Numeric tolerances:** Default `1%` relative tolerance (`--numeric-relative-tolerance 0.01`)
  and `0` absolute tolerance (`--numeric-absolute-tolerance 0.0`) in canonical base units.
  Percentage-point and relative-fraction differences are never conflated.
- **Ambiguous ties stay unresolved:** Tied parent alignments do not propagate arbitrary owner
  assignments to child records.

## Key report fields

| Field in `evaluation.json` | Meaning |
| --- | --- |
| `attributed_facts` / `recovered_facts` | Overall strict and value-only precision, recall, F1, and TP/FP/FN counts |
| `groups.<name>` | Per-group attributed and recovery metrics |
| `core_facts.fields` | Per-metric breakdown (`measurement:pce`, `voc`, `jsc`, `ff`, area, bandgap, etc.) |
| `inventory.<record_kind>` | Record-level pairing counts across all 5 entity collections |
| `scoring_issues` | Attribution ambiguities or coverage caveats (`quality_status`) |
| `run_efficiency` | Recorded tokens, live calls, cache hits, elapsed time, and adapter-reported cost |
