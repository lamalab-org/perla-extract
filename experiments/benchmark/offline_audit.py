"""Zero-API-cost offline empirical audits on the 15 deeply reviewed test papers & cached PDFs.

Writes strictly empirical Source Data CSVs (no synthetic model outputs):
1. ``human_test_15_corpus_profile.csv``: per-paper inventory & core-fact counts.
2. ``scorer_upgrade_audit.csv``: before-vs-after Pint canonical unit coverage
   across the 15 deeply reviewed test papers and all 30 ``v2`` studies.
3. ``distillation_study.csv``: lossless structural back-matter distillation on
   distinct cached parsed papers in ``.perla-cache/documents/``.
4. ``jv_audit_validation.csv``: deterministic J–V physics consistency on clean
   15-paper test truth vs. injected +3.5 pp PCE attribution swaps.
"""

from __future__ import annotations

import csv
import json
import math
import re
import time
from pathlib import Path

import cyclopts

from perla_extract.study_extraction.distillation import (
    audit_jv_consistency,
    distill_evidence_blocks,
)
from perla_extract.study_extraction.evaluation import _reported_values, evaluate_study
from perla_extract.study_extraction.models import (
    EvidenceBlock,
    ReportedValue,
    StudyExtraction,
)
from perla_extract.study_extraction.scoring_claims import is_plain_number
from perla_extract.study_extraction.scoring_coverage import FACT_GROUPS
from perla_extract.study_extraction.scoring_vocabulary import property_name
from perla_extract.study_extraction.units import (
    _unit_registry,
    canonical_reported_quantity,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
HUMAN_TEST_15_MANIFEST = (
    REPO_ROOT / "experiments/benchmark/cohorts/human_reviewed_15_test.json"
)
V2_ROOT = REPO_ROOT / "data/study_extraction/ground_truth/v2/dev"
DOC_CACHE = REPO_ROOT / ".perla-cache/documents"
DEFAULT_OUT = REPO_ROOT / "experiments/benchmark/data"


def _write_csv(path: Path, rows: list[dict[str, object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        return path
    fieldnames = list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def _macro_f1(groups: dict[str, object]) -> float | None:
    vals = [getattr(g, "f1") for g in groups.values() if getattr(g, "f1") is not None]
    return sum(vals) / len(vals) if vals else None


def load_human_test_15(
    manifest_path: Path = HUMAN_TEST_15_MANIFEST,
) -> list[tuple[str, StudyExtraction]]:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    corpus: list[tuple[str, StudyExtraction]] = []
    for entry in payload["papers"]:
        pid = str(entry["paper_id"])
        gt_path = REPO_ROOT / entry["truth"] / "ground_truth.json"
        corpus.append(
            (
                pid,
                StudyExtraction.model_validate_json(
                    gt_path.read_text(encoding="utf-8")
                ),
            )
        )
    return corpus


def load_v2_all_30(v2_root: Path = V2_ROOT) -> list[tuple[str, StudyExtraction]]:
    return [
        (
            p.parent.name,
            StudyExtraction.model_validate_json(p.read_text(encoding="utf-8")),
        )
        for p in sorted(v2_root.glob("*/ground_truth.json"))
    ]


def _legacy_canonical_unit_ok(value: ReportedValue) -> bool:
    """Pre-upgrade Pint unit parser check for empirical before/after diff."""

    from tokenize import TokenError

    from pint.errors import PintError

    if value.value_number is None or value.unit is None:
        return False
    unit = value.unit.strip()
    if unit.casefold() in {"percent", "percentage"}:
        unit = "%"
    superscript = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
    printable = "".join(" " if ord(c) < 32 else c for c in unit)
    expr = (
        printable.strip()
        .replace("℃", "degree_Celsius")
        .replace("°C", "degree_Celsius")
        .replace("·", " * ")
        .replace("−", "-")
        .replace("–", "-")
    )
    expr = re.sub(
        r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+",
        lambda m: "**" + m.group(0).translate(superscript),
        expr,
    )
    expr = expr.replace("^", "**")
    expr = re.sub(r"([+-])\s+(?=\d)", r"\1", expr)
    expr = re.sub(r"([A-Za-z]+)(\d+)(?=\s|$|[/)*])", r"\1**\2", expr)
    expr = re.sub(r"(?<=[A-Za-z])([+-]\d+)(?=\s|$|[/)*])", r"**\1", expr)
    expr = re.sub(r"(?<=[A-Za-z])\s+([+-]?\d+)(?=\s|$|[/)*])", r"**\1", expr)
    try:
        qty = _unit_registry().Quantity(float(value.value_number), expr).to_base_units()
        return math.isfinite(float(qty.magnitude))
    except (PintError, TokenError, TypeError, ValueError, OverflowError, AssertionError):
        return False


def _audit_corpus(
    cohort_name: str,
    corpus: list[tuple[str, StudyExtraction]],
) -> tuple[list[dict[str, object]], list[dict[str, object]], dict[str, object]]:
    profile_rows: list[dict[str, object]] = []
    total_vals = plain_with_unit = legacy_pint_ok = upgraded_pint_ok = 0

    t0 = time.perf_counter()
    for paper_id, study in corpus:
        self_report = evaluate_study(study, study)
        vals = _reported_values(study)
        total_vals += len(vals)
        for v in vals:
            if v.value_number is not None and is_plain_number(v) and v.unit is not None:
                plain_with_unit += 1
                if _legacy_canonical_unit_ok(v):
                    legacy_pint_ok += 1
                if canonical_reported_quantity(v) is not None:
                    upgraded_pint_ok += 1

        row: dict[str, object] = {
            "paper_id": paper_id,
            "device_families": len(study.device_families),
            "individual_devices": len(study.individual_devices),
            "performance_observations": len(study.performance_observations),
            "population_statistics": len(study.population_statistics),
            "stability_tests": len(study.stability_tests),
            "layers": sum(len(f.layers) for f in study.device_families),
            "processing_steps": sum(
                len(f.processing_steps) for f in study.device_families
            ),
            "reported_values": len(vals),
            "core_facts_total": self_report.core_facts.micro.truth,
            "self_score_f1": _macro_f1(self_report.core_facts.groups),
            "self_scoring_issues": len(self_report.core_facts.issues),
        }
        for group in FACT_GROUPS:
            row[f"facts_{group}"] = self_report.core_facts.groups[group].truth
        profile_rows.append(row)

    elapsed = time.perf_counter() - t0
    audit_rows = [
        {
            "cohort": cohort_name,
            "metric": "pint_canonical_unit_coverage",
            "denominator": plain_with_unit,
            "before_count": legacy_pint_ok,
            "after_count": upgraded_pint_ok,
            "delta_count": upgraded_pint_ok - legacy_pint_ok,
            "before_pct": round(legacy_pint_ok / plain_with_unit * 100.0, 2)
            if plain_with_unit
            else 0.0,
            "after_pct": round(upgraded_pint_ok / plain_with_unit * 100.0, 2)
            if plain_with_unit
            else 0.0,
        }
    ]
    summary = {
        "cohort": cohort_name,
        "papers": len(corpus),
        "total_reported_values": total_vals,
        "plain_with_unit": plain_with_unit,
        "pint_units_recovered": upgraded_pint_ok - legacy_pint_ok,
        "pint_coverage_pct": round(upgraded_pint_ok / plain_with_unit * 100.0, 2)
        if plain_with_unit
        else 0.0,
        "self_eval_seconds": round(elapsed, 3),
    }
    return profile_rows, audit_rows, summary


def run_distillation_study(
    out_dir: Path, *, doc_cache: Path = DOC_CACHE
) -> list[dict[str, object]]:
    """Measure lossless structural back-matter distillation on real parsed papers."""

    rows: list[dict[str, object]] = []
    seen_fingerprints: set[tuple[int, int]] = set()
    if doc_cache.exists():
        for path in sorted(doc_cache.glob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            blocks_data = raw.get("blocks", [])
            if not isinstance(blocks_data, list) or not blocks_data:
                continue
            blocks = [EvidenceBlock.model_validate(b) for b in blocks_data]
            _, report = distill_evidence_blocks(blocks)
            fp = (report.total_blocks, report.total_characters)
            if fp in seen_fingerprints:
                continue
            seen_fingerprints.add(fp)
            dropped_set = set(report.dropped_block_ids)
            methods_dropped = sum(
                1
                for b in blocks
                if b.block_id in dropped_set
                and any(
                    "method" in s.casefold() or "experimental" in s.casefold()
                    for s in b.section_path
                )
            )
            parser_name = str(raw.get("parser", "docling_cached"))
            doc_label = (
                "nat_comm_7139" if report.total_characters == 111100 else path.stem[:16]
            )
            rows.append(
                {
                    "document_id": doc_label,
                    "parser": parser_name,
                    "total_blocks": report.total_blocks,
                    "kept_blocks": report.kept_blocks,
                    "dropped_blocks": report.dropped_blocks,
                    "total_characters": report.total_characters,
                    "kept_characters": report.kept_characters,
                    "character_reduction_pct": report.character_reduction_pct,
                    "approx_tokens_saved": report.approx_tokens_saved,
                    "methods_blocks_dropped": methods_dropped,
                    "dropped_sections": "; ".join(
                        f"{k}:{v}"
                        for k, v in sorted(report.dropped_by_section.items())
                    ),
                }
            )
    csv_path = out_dir / "distillation_study.csv"
    if rows:
        _write_csv(csv_path, rows)
    else:
        if csv_path.exists():
            csv_path.unlink()
        print(f"No cached parsed documents found in {doc_cache}; skipped distillation_study.csv")
    return rows


def run_jv_audit_validation(
    corpus: list[tuple[str, StudyExtraction]], out_dir: Path
) -> dict[str, object]:
    """Validate J–V physics consistency on clean 15-paper test truth vs injected swaps."""

    clean_checked = clean_ok = clean_flagged = 0
    swap_tested = swap_caught = 0
    rows: list[dict[str, object]] = []
    auditable_types = {"jv_scan", "certified_measurement", "not_reported"}

    for paper_id, study in corpus:
        clean_audit = audit_jv_consistency(study)
        clean_checked += clean_audit.checked_records
        clean_ok += clean_audit.consistent_records
        clean_flagged += len(clean_audit.issues)
        clean_issue_ids = {issue.record_id for issue in clean_audit.issues}

        swapped = study.model_copy(deep=True)
        injected_obs_id: str | None = None
        for obs in swapped.performance_observations:
            if (
                obs.measurement_type not in auditable_types
                or obs.observation_id in clean_issue_ids
            ):
                continue
            metric_by_name = {
                property_name(m.name): m
                for m in obs.metrics
                if m.value_number is not None and is_plain_number(m)
            }
            if {"pce", "voc", "jsc", "ff"} <= set(metric_by_name):
                pce_metric = metric_by_name["pce"]
                assert pce_metric.value_number is not None
                unit_str = (pce_metric.unit or "").strip()
                pce_pct = (
                    pce_metric.value_number * 100.0
                    if "%" not in unit_str and pce_metric.value_number <= 1.0
                    else pce_metric.value_number
                )
                perturbed = round(pce_pct + 3.5, 2)
                pce_metric.value_number = perturbed
                pce_metric.raw_value = f"{perturbed}%"
                pce_metric.unit = "%"
                injected_obs_id = obs.observation_id
                break
        if injected_obs_id is not None:
            swap_tested += 1
            swap_audit = audit_jv_consistency(swapped)
            detected = any(
                issue.record_id == injected_obs_id for issue in swap_audit.issues
            )
            if detected:
                swap_caught += 1
            rows.append(
                {
                    "paper_id": paper_id,
                    "clean_checked": clean_audit.checked_records,
                    "clean_false_positives": len(clean_audit.issues),
                    "injected_swap_detected": int(detected),
                }
            )
    _write_csv(out_dir / "jv_audit_validation.csv", rows)
    return {
        "clean_checked": clean_checked,
        "clean_consistent": clean_ok,
        "clean_false_positives": clean_flagged,
        "swap_tested": swap_tested,
        "swap_caught": swap_caught,
    }


app = cyclopts.App(
    name="offline-audit",
    help="Run zero-API-cost offline empirical audits on the 15 human test papers and cached parses.",
)


@app.default
def main(*, output: Path = DEFAULT_OUT, doc_cache: Path = DOC_CACHE) -> None:
    output.mkdir(parents=True, exist_ok=True)
    test_15 = load_human_test_15()
    all_30 = load_v2_all_30()
    print(f"Loaded {len(test_15)} deeply expert-reviewed human test studies")

    prof_15, audit_15, sum_15 = _audit_corpus("human_test_15", test_15)
    _, audit_30, sum_30 = _audit_corpus("v2_all_30", all_30)
    _write_csv(output / "human_test_15_corpus_profile.csv", prof_15)
    _write_csv(output / "scorer_upgrade_audit.csv", [*audit_15, *audit_30])
    print("Human-test-15 audit:", json.dumps(sum_15, indent=2))
    print("All-30 v2 audit:", json.dumps(sum_30, indent=2))

    distill_rows = run_distillation_study(output, doc_cache=doc_cache)
    print(f"Distillation study completed on {len(distill_rows)} distinct parsed documents")

    jv_summary = run_jv_audit_validation(test_15, output)
    print("J-V consistency validation (human_test_15):", json.dumps(jv_summary, indent=2))


if __name__ == "__main__":
    app()
