"""Run multi-arm extraction benchmarks directly from one editable TOML file.

Validates all inputs up front, executes extraction and deterministic evaluation
in-process with optional parallel workers and safe resuming, and exports paired
multi-arm statistics and tidy Source Data CSVs. No intermediate plan JSON files
or generated shell scripts are required.
"""

from __future__ import annotations

import hashlib
import json
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cyclopts
from pydantic import Field

from .artifacts import write_json_atomic
from .cli import _load_env
from .configuration import ExtractionConfig, parse_settings, resolve_config, tomllib
from .evaluation import (
    EvaluationReport,
    PredictionValidation,
    _study_digest,
    evaluate_study,
)
from .logging import configure_logging, logger
from .models import (
    EvidenceBlock,
    StrictModel,
    StudyExtraction,
)
from .multi_arm_comparison import compare_arms, export_source_data
from .reference_io import (
    load_reference,
    read_json,
    reference_content_digest,
)
from .resource_exports import (
    aggregate_stage_efficiency_rows,
    build_paper_complexity_rows,
    extract_physical_parity_rows,
    write_tidy_csv,
)
from .run_artifacts import load_run_efficiency, verify_run_manifest
from .validation import validate_study
from .workflow import run_extraction

_MANAGED_SETTINGS = {
    "pdf",
    "supplement",
    "output_dir",
    "document_cache_dir",
    "model_cache_dir",
    "dry_run",
    "refresh_document_cache",
}

DEFAULT_HUMAN_TEST_MANIFEST = (
    Path(__file__).resolve().parents[3]
    / "experiments/benchmark/cohorts/human_reviewed_15_test.json"
)


class PaperEntry(StrictModel):
    """One paper entry in a benchmark TOML file."""

    paper_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    pdf: str
    supplement: str | None = None
    reference: str | None = None


class BenchmarkSettings(StrictModel):
    """Declarative multi-arm benchmark specification loaded from a single TOML file."""

    output: str
    baseline: str | None = None
    repeats: int = Field(default=1, ge=1)
    order_seed: int = 42
    extraction: dict[str, Any] = Field(default_factory=dict)
    stages: dict[str, dict[str, Any]] = Field(default_factory=dict)
    tracing: dict[str, Any] = Field(default_factory=dict)
    arms: dict[str, dict[str, Any]] = Field(min_length=1)
    papers: list[PaperEntry] = Field(min_length=1)


@dataclass(frozen=True)
class ResolvedPaper:
    paper_id: str
    pdf: Path
    supplement: Path | None
    reference: Path | None


@dataclass(frozen=True)
class BenchmarkJob:
    paper: ResolvedPaper
    arm_id: str
    arm_label: str
    repeat: int
    config: ExtractionConfig

    @property
    def run_dir(self) -> Path:
        return self.config.output_dir

    @property
    def evaluation_path(self) -> Path:
        return self.config.output_dir / "evaluation.json"


@dataclass(frozen=True)
class PreparedBenchmark:
    source: Path
    output: Path
    baseline_arm_id: str
    arm_labels: dict[str, str]
    papers: list[ResolvedPaper]
    jobs: list[BenchmarkJob]
    split: str | None = None


def _resolve_path(directory: Path, value: str) -> Path:
    if not value.strip():
        raise ValueError("Input and output paths must not be empty")
    return (directory / value).resolve()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_heldout_test_identities(
    manifest_path: Path = DEFAULT_HUMAN_TEST_MANIFEST,
) -> tuple[set[str], set[str], dict[str, Path]]:
    """Return ``(paper_ids, source_sha256s, truth_dirs)`` for a frozen held-out test set."""

    paper_ids: set[str] = set()
    source_hashes: set[str] = set()
    truth_dirs: dict[str, Path] = {}
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Held-out test manifest not found: {manifest_path}"
        )
    repo_root = manifest_path.resolve().parents[3]
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in payload.get("papers", []):
        pid = str(entry["paper_id"])
        paper_ids.add(pid)
        for sha in entry.get("source_sha256", []):
            if isinstance(sha, str) and sha:
                source_hashes.add(sha)
        if "truth" in entry:
            truth_dirs[pid] = (repo_root / entry["truth"]).resolve()
    return paper_ids, source_hashes, truth_dirs


def _arm_options(
    settings: BenchmarkSettings,
    arm_id: str,
    raw_arm: dict[str, Any],
    directory: Path,
) -> tuple[str, bool, dict[str, Any]]:
    overrides = dict(raw_arm)
    label = str(overrides.pop("label", arm_id))
    raw_include_supp = overrides.pop(
        "include_supplement",
        settings.extraction.get("include_supplement", True),
    )
    if not isinstance(raw_include_supp, bool):
        raise ValueError(f"arms.{arm_id}.include_supplement must be a boolean")
    arm_stages = overrides.pop("stages", {})
    if not isinstance(arm_stages, dict):
        raise ValueError(f"arms.{arm_id}.stages must contain stage tables")
    base_extraction = {
        k: v for k, v in settings.extraction.items() if k != "include_supplement"
    }
    options = base_extraction | overrides
    if forbidden := _MANAGED_SETTINGS & options.keys():
        raise ValueError(
            f"Put sources in [[papers]]; run paths and caches are automatic: {', '.join(sorted(forbidden))}"
        )
    stage_names = set(settings.stages) | set(arm_stages)
    stages: dict[str, dict[str, Any]] = {}
    for stage in stage_names:
        override = arm_stages.get(stage, {})
        if not isinstance(override, dict):
            raise ValueError(f"arms.{arm_id}.stages.{stage} must be a table")
        stages[stage] = (
            {} if "model" in override else dict(settings.stages.get(stage, {}))
        ) | override
    parsed = parse_settings(
        {"extraction": options, "stages": stages, "tracing": settings.tracing},
        directory,
    )
    return label, raw_include_supp, parsed


def prepare_benchmark(path: Path) -> PreparedBenchmark:
    """Validate one multi-arm TOML benchmark and resolve all jobs before execution."""

    path = path.resolve()
    settings = BenchmarkSettings.model_validate(
        tomllib.loads(path.read_text(encoding="utf-8"))
    )
    output = _resolve_path(path.parent, settings.output)
    arm_ids = list(settings.arms.keys())
    baseline_arm_id = settings.baseline or arm_ids[0]
    if baseline_arm_id not in settings.arms:
        raise ValueError(
            f"baseline {baseline_arm_id!r} must name one of the declared arms: {arm_ids}"
        )

    arm_labels: dict[str, str] = {}
    arm_include_supp: dict[str, bool] = {}
    arm_methods: dict[str, dict[str, Any]] = {}
    for arm_id, raw_arm in settings.arms.items():
        label, include_supp, parsed = _arm_options(settings, arm_id, raw_arm, path.parent)
        arm_labels[arm_id] = label
        arm_include_supp[arm_id] = include_supp
        arm_methods[arm_id] = parsed

    resolved_papers: list[ResolvedPaper] = []
    seen_ids: set[str] = set()
    seen_sources: set[str] = set()
    splits: set[str] = set()
    for entry in settings.papers:
        pdf = _resolve_path(path.parent, entry.pdf)
        if not pdf.is_file():
            raise FileNotFoundError(f"Missing paper PDF: {pdf}")
        supplement = (
            _resolve_path(path.parent, entry.supplement)
            if entry.supplement is not None
            else None
        )
        if supplement is not None and not supplement.is_file():
            raise FileNotFoundError(f"Missing supplement PDF: {supplement}")
        hashes = [_sha256_file(src) for src in (pdf, supplement) if src is not None]
        if seen_sources.intersection(hashes):
            raise ValueError(
                f"{entry.paper_id or pdf.stem}: source PDF/SI reused by another paper in {path.name}"
            )
        seen_sources.update(hashes)
        reference = (
            _resolve_path(path.parent, entry.reference)
            if entry.reference is not None
            else None
        )
        paper_id = entry.paper_id
        if reference is not None:
            _, benchmark = load_reference(reference)
            if benchmark is not None:
                paper_id = paper_id or benchmark.paper_id
                splits.add(benchmark.split)
                if benchmark.source_sha256 and sorted(hashes) != sorted(
                    benchmark.source_sha256
                ):
                    raise ValueError(
                        f"{paper_id}: PDF/SI bytes do not match reference sources in {reference}. "
                        "Provide the exact main PDF (and SI if recorded) matching this reference."
                    )
        if paper_id is None:
            paper_id = pdf.stem
        if paper_id in seen_ids:
            raise ValueError(f"Duplicate paper_id in {path.name}: {paper_id!r}")
        seen_ids.add(paper_id)
        resolved_papers.append(ResolvedPaper(paper_id, pdf, supplement, reference))

    if len(splits) > 1:
        raise ValueError(
            f"Do not mix reference splits in one benchmark TOML: {sorted(splits)}"
        )
    resolved_split = next(iter(splits), None)

    rng = random.Random(settings.order_seed)
    doc_cache = output / "cache" / "documents"
    jobs: list[BenchmarkJob] = []
    for repeat in range(1, settings.repeats + 1):
        for paper in resolved_papers:
            order = list(arm_ids)
            rng.shuffle(order)
            for arm_id in order:
                run_dir = (
                    output / "runs" / f"repeat-{repeat}" / arm_id / paper.paper_id
                )
                config = resolve_config(
                    **arm_methods[arm_id],
                    pdf=paper.pdf,
                    supplement=(
                        paper.supplement if arm_include_supp[arm_id] else None
                    ),
                    output_dir=run_dir,
                    document_cache_dir=doc_cache,
                    model_cache_dir=run_dir / "model-cache",
                )
                jobs.append(
                    BenchmarkJob(
                        paper=paper,
                        arm_id=arm_id,
                        arm_label=arm_labels[arm_id],
                        repeat=repeat,
                        config=config,
                    )
                )

    return PreparedBenchmark(
        source=path,
        output=output,
        baseline_arm_id=baseline_arm_id,
        arm_labels=arm_labels,
        papers=resolved_papers,
        jobs=jobs,
        split=resolved_split,
    )


def _extract_done(run_dir: Path) -> bool:
    extraction = run_dir / "extraction.json"
    report = run_dir / "report.json"
    if not extraction.is_file() or not report.is_file():
        return False
    try:
        payload = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return payload.get("status") in {"complete", "complete_needs_review"}


def _score_run(job: BenchmarkJob) -> EvaluationReport:
    """Evaluate one completed extraction run directory in-process."""

    assert job.paper.reference is not None
    truth, provenance = load_reference(job.paper.reference)
    run_dir = job.run_dir
    pred_study = StudyExtraction.model_validate(read_json(run_dir / "extraction.json"))
    pred_validation: PredictionValidation | None = None
    doc_path = run_dir / "document.json"
    if doc_path.is_file():
        doc_payload = read_json(doc_path)
        raw_blocks = doc_payload.get("blocks", []) if isinstance(doc_payload, dict) else []
        blocks = [EvidenceBlock.model_validate(b) for b in raw_blocks]
        val = validate_study(pred_study, blocks)
        val.pop("verified_values", None)
        pred_validation = PredictionValidation.model_validate(val)
    report_path = run_dir / "report.json"
    efficiency = load_run_efficiency(report_path) if report_path.is_file() else None
    run_id: str | None = None
    manifest_sha: str | None = None
    if (run_dir / "run_manifest.json").is_file():
        manifest, manifest_sha = verify_run_manifest(run_dir)
        run_id = manifest.run_id
    report = evaluate_study(
        truth,
        pred_study,
        benchmark=provenance,
        prediction_validation=pred_validation,
        run_efficiency=efficiency,
        run_id=run_id,
        run_manifest_sha256=manifest_sha,
    )
    write_json_atomic(job.evaluation_path, report.model_dump(mode="json"))
    return report


def _verify_reusable_run(job: BenchmarkJob) -> None:
    """Reject reusing a completed run whose method or source inputs changed."""

    manifest_path = job.run_dir / "run_manifest.json"
    if manifest_path.is_file():
        verify_run_manifest(job.run_dir)
    cfg_path = job.run_dir / "run_configuration.json"
    if cfg_path.is_file():
        saved_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        saved_settings = (
            saved_cfg.get("scientific_settings") if isinstance(saved_cfg, dict) else None
        )
        expected = job.config.scientific_settings()
        if isinstance(saved_settings, dict) and saved_settings != expected:
            raise ValueError(
                f"Existing completed run in {job.run_dir} has different scientific_settings "
                "from the current sweep config; use a new output directory."
            )
        recorded_hashes = (
            saved_cfg.get("source_sha256") if isinstance(saved_cfg, dict) else None
        )
        if isinstance(recorded_hashes, list) and recorded_hashes:
            expected_hashes = [_sha256_file(job.paper.pdf)]
            if (
                job.config.supplement is not None
                and job.config.supplement.is_file()
            ):
                expected_hashes.append(_sha256_file(job.config.supplement))
            if sorted(str(h) for h in recorded_hashes) != sorted(expected_hashes):
                raise ValueError(
                    f"Existing completed run in {job.run_dir} used different source PDF(s) "
                    "than the current sweep config; use a new output directory."
                )


def _preserve_failed_run_dir(run_dir: Path) -> None:
    """Move a partial/failed attempt directory aside so resume can retry cleanly."""

    if not run_dir.exists() or not any(run_dir.iterdir()):
        return
    attempt = 1
    while True:
        backup = run_dir.parent / f"{run_dir.name}.failed-{attempt}"
        if not backup.exists():
            run_dir.rename(backup)
            logger.info("Preserved incomplete attempt at {}", backup)
            return
        attempt += 1


def _evaluation_is_current(job: BenchmarkJob) -> bool:
    """Verify a cached evaluation matches the current reference and extraction."""

    if not job.evaluation_path.is_file() or job.paper.reference is None:
        return False
    try:
        rep = EvaluationReport.model_validate_json(
            job.evaluation_path.read_text(encoding="utf-8")
        )
        truth, _ = load_reference(job.paper.reference)
        if rep.truth_content_sha256 != _study_digest(truth):
            return False
        extraction_path = job.run_dir / "extraction.json"
        if extraction_path.is_file():
            pred_study = StudyExtraction.model_validate(read_json(extraction_path))
            if rep.prediction_content_sha256 != _study_digest(pred_study):
                return False
        return True
    except Exception:  # noqa: BLE001
        return False


def _execute_job(
    job: BenchmarkJob, *, resume: bool, score: bool
) -> dict[str, object]:
    label = f"{job.arm_id}/{job.paper.paper_id}/r{job.repeat}"
    extracted = "skipped"
    scored = "skipped"
    try:
        if resume and _extract_done(job.run_dir):
            _verify_reusable_run(job)
        else:
            _preserve_failed_run_dir(job.run_dir)
            run_extraction(job.config)
            extracted = "succeeded"
        if score and job.paper.reference is not None:
            if not (resume and _evaluation_is_current(job)):
                _score_run(job)
                scored = "succeeded"
        return {
            "job": label,
            "status": "ok",
            "extract": extracted,
            "score": scored,
        }
    except Exception as exc:  # noqa: BLE001 - isolate per-job failures in parallel sweeps
        logger.error("Benchmark job {} failed: {}", label, exc)
        return {
            "job": label,
            "status": "failed",
            "extract": extracted,
            "score": scored,
            "error": str(exc),
        }


def analyze_benchmark(
    prepared: PreparedBenchmark,
    *,
    output_dir: Path | None = None,
    margin_macro_f1: float = 0.01,
    margin_group_pr: float = 0.02,
    bootstrap_samples: int = 5_000,
    permutation_samples: int = 10_000,
    seed: int = 42,
) -> dict[str, Path]:
    """Aggregate scored runs into paired multi-arm statistics and Source Data CSVs."""

    arm_reports: dict[str, dict[str, list[EvaluationReport]]] = {
        arm_id: {} for arm_id in prepared.arm_labels
    }
    missing: list[str] = []
    stale: list[str] = []
    for job in prepared.jobs:
        if not job.evaluation_path.is_file():
            missing.append(str(job.evaluation_path))
            continue
        if job.paper.reference is not None and not _evaluation_is_current(job):
            stale.append(str(job.evaluation_path))
            continue
        rep = EvaluationReport.model_validate_json(
            job.evaluation_path.read_text(encoding="utf-8")
        )
        arm_reports[job.arm_id].setdefault(job.paper.paper_id, []).append(rep)
    if missing:
        raise FileNotFoundError(
            f"{len(missing)} evaluation report(s) missing; run the benchmark first. Example: {missing[0]}"
        )
    if stale:
        raise ValueError(
            f"{len(stale)} cached evaluation report(s) are stale relative to the current "
            f"reference or extraction; re-run scoring. Example: {stale[0]}"
        )
    comparison = compare_arms(
        arm_reports,
        baseline_arm_id=prepared.baseline_arm_id,
        arm_labels=prepared.arm_labels,
        margin_macro_f1=margin_macro_f1,
        margin_group_pr=margin_group_pr,
        bootstrap_samples=bootstrap_samples,
        permutation_samples=permutation_samples,
        seed=seed,
    )
    target = output_dir if output_dir is not None else (prepared.output / "analysis")
    written = export_source_data(comparison, target)

    # Resource-level exports: physical parity, paper complexity, stage efficiency, per-repeat scores.
    truth_cache: dict[str, StudyExtraction] = {}
    truth_fact_counts: dict[str, int] = {}
    parity_rows: list[dict[str, object]] = []
    per_repeat_rows: list[dict[str, object]] = []
    run_specs: list[tuple[str, str, str, int, Path]] = []

    for job in prepared.jobs:
        run_specs.append(
            (job.arm_id, job.arm_label, job.paper.paper_id, job.repeat, job.run_dir)
        )
        if job.paper.reference is None or not job.evaluation_path.is_file():
            continue
        pid = job.paper.paper_id
        if pid not in truth_cache:
            truth_study, _ = load_reference(job.paper.reference)
            truth_cache[pid] = truth_study
        rep = EvaluationReport.model_validate_json(
            job.evaluation_path.read_text(encoding="utf-8")
        )
        truth_fact_counts.setdefault(pid, rep.core_facts.micro.truth)
        group_f1s = [
            score.f1 for score in rep.core_facts.groups.values() if score.f1 is not None
        ]
        core_macro_f1 = (sum(group_f1s) / len(group_f1s)) if group_f1s else None
        per_repeat_rows.append(
            {
                "arm_id": job.arm_id,
                "arm_label": job.arm_label,
                "paper_id": pid,
                "repeat": job.repeat,
                "core_macro_f1": round(core_macro_f1, 6) if core_macro_f1 is not None else "",
                "core_micro_f1": round(rep.core_facts.micro.f1, 6),
            }
        )
        pred_path = job.run_dir / "extraction.json"
        if pred_path.is_file():
            pred_study = StudyExtraction.model_validate(read_json(pred_path))
            parity_rows.extend(
                extract_physical_parity_rows(
                    arm_id=job.arm_id,
                    arm_label=job.arm_label,
                    paper_id=pid,
                    repeat=job.repeat,
                    truth=truth_cache[pid],
                    prediction=pred_study,
                    report=rep,
                )
            )

    if parity_rows:
        written["physical_parity"] = write_tidy_csv(
            target / "physical_parity.csv", list(parity_rows[0].keys()), parity_rows
        )
    if per_repeat_rows:
        written["per_repeat_scores"] = write_tidy_csv(
            target / "per_repeat_scores.csv",
            list(per_repeat_rows[0].keys()),
            per_repeat_rows,
        )

    complexity_inputs = [
        (
            paper.paper_id,
            paper.supplement is not None,
            truth_cache[paper.paper_id],
            truth_fact_counts.get(paper.paper_id, 0),
        )
        for paper in prepared.papers
        if paper.paper_id in truth_cache
    ]
    complexity_rows = build_paper_complexity_rows(complexity_inputs)
    if complexity_rows:
        written["paper_complexity"] = write_tidy_csv(
            target / "paper_complexity.csv",
            list(complexity_rows[0].keys()),
            complexity_rows,
        )

    stage_rows, distill_rows = aggregate_stage_efficiency_rows(run_specs)
    if stage_rows:
        written["stage_efficiency"] = write_tidy_csv(
            target / "stage_efficiency.csv", list(stage_rows[0].keys()), stage_rows
        )
    if distill_rows:
        written["distillation_summary"] = write_tidy_csv(
            target / "distillation_summary.csv",
            list(distill_rows[0].keys()),
            distill_rows,
        )

    return written


def run_benchmark(
    study_path: Path,
    *,
    workers: int = 4,
    resume: bool = True,
    limit: int | None = None,
    check: bool = False,
    analyze: bool = True,
    allow_test_split: bool = False,
    env_file: Path | None = None,
    margin_macro_f1: float = 0.01,
    margin_group_pr: float = 0.02,
    bootstrap_samples: int = 5_000,
) -> dict[str, object]:
    """Validate and execute a multi-arm TOML benchmark in-process."""

    if workers < 1:
        raise ValueError("workers must be >= 1")
    if limit is not None and limit < 1:
        raise ValueError("limit must be >= 1")
    discovered = Path(".env.local")
    _load_env(env_file if env_file else discovered if discovered.is_file() else None)
    prepared = prepare_benchmark(study_path)
    if prepared.split == "test" and not check and not allow_test_split:
        raise ValueError(
            "Refusing to execute live benchmark against held-out split='test' without "
            "--allow-test-split (reserve held-out test papers for final frozen evaluations)."
        )
    jobs = prepared.jobs[:limit] if limit is not None else prepared.jobs
    if check:
        return {
            "status": "checked",
            "output": str(prepared.output),
            "baseline_arm_id": prepared.baseline_arm_id,
            "arms": prepared.arm_labels,
            "paper_count": len(prepared.papers),
            "job_count": len(jobs),
        }

    prepared.output.mkdir(parents=True, exist_ok=True)
    has_references = all(p.reference is not None for p in prepared.papers)
    results: list[dict[str, object]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_execute_job, job, resume=resume, score=has_references)
            for job in jobs
        ]
        for fut in as_completed(futures):
            results.append(fut.result())
    results.sort(key=lambda item: str(item["job"]))
    failures = [r for r in results if r["status"] == "failed"]

    exported: dict[str, str] = {}
    if analyze and has_references and not failures and limit is None:
        written = analyze_benchmark(
            prepared,
            margin_macro_f1=margin_macro_f1,
            margin_group_pr=margin_group_pr,
            bootstrap_samples=bootstrap_samples,
        )
        exported = {k: str(v) for k, v in written.items()}

    summary: dict[str, object] = {
        "status": "failed" if failures else "complete",
        "output": str(prepared.output),
        "total_jobs": len(results),
        "failed_jobs": len(failures),
        "results": results,
        "analysis": exported,
    }
    write_json_atomic(prepared.output / "benchmark_status.json", summary)
    return summary


def promote_teacher_runs(
    teacher_runs_dir: Path,
    cohort_toml: Path,
    output_reference_dir: Path,
    *,
    split: str = "teacher_dev",
    heldout_manifest: Path = DEFAULT_HUMAN_TEST_MANIFEST,
    require_verified: bool = True,
) -> dict[str, object]:
    """Promote verified teacher extractions into format-4 reference directories.

    Rejects any paper overlapping with ``heldout_manifest`` by ``paper_id`` or PDF
    SHA-256, writes ``perla-evaluate``-compatible format-4 manifests, and generates
    a ready-to-paste ``papers.toml`` block for downstream multi-arm sweeps.
    """

    cohort_toml = cohort_toml.resolve()
    raw = tomllib.loads(cohort_toml.read_text(encoding="utf-8"))
    papers = [PaperEntry.model_validate(item) for item in raw.get("papers", [])]
    if not papers:
        raise ValueError(f"{cohort_toml} must declare at least one [[papers]] entry")
    heldout_ids, heldout_hashes, _ = load_heldout_test_identities(heldout_manifest)
    output_reference_dir = output_reference_dir.resolve()
    output_reference_dir.mkdir(parents=True, exist_ok=True)

    promoted: list[dict[str, object]] = []
    toml_lines: list[str] = [
        f"# Auto-generated [[papers]] entries for split = {split!r}",
        "",
    ]

    for entry in papers:
        pdf_path = _resolve_path(cohort_toml.parent, entry.pdf)
        supp_path = (
            _resolve_path(cohort_toml.parent, entry.supplement)
            if entry.supplement is not None
            else None
        )
        paper_id = entry.paper_id or pdf_path.stem
        pdf_sha = _sha256_file(pdf_path)
        if paper_id in heldout_ids or pdf_sha in heldout_hashes:
            raise ValueError(
                f"Paper {paper_id!r} overlaps with the held-out human test set; "
                "exclude it from the teacher-dev cohort."
            )
        run_dir = teacher_runs_dir / paper_id
        extraction_path = run_dir / "extraction.json"
        document_path = run_dir / "document.json"
        if not extraction_path.is_file():
            raise FileNotFoundError(f"Missing teacher extraction: {extraction_path}")
        study = StudyExtraction.model_validate_json(
            extraction_path.read_text(encoding="utf-8")
        )
        document_payload: object = {"blocks": []}
        issue_count = 0
        if document_path.is_file():
            document_payload = json.loads(document_path.read_text(encoding="utf-8"))
            blocks = [
                EvidenceBlock.model_validate(b)
                for b in (
                    document_payload.get("blocks", [])
                    if isinstance(document_payload, dict)
                    else []
                )
            ]
            validation = validate_study(study, blocks)
            issue_count = len(validation["issues"])
            if require_verified and validation["status"] != "verified":
                raise ValueError(
                    f"Teacher run for {paper_id!r} has {issue_count} validation issue(s); "
                    "inspect before promoting."
                )

        item_dir = output_reference_dir / paper_id
        item_dir.mkdir(parents=True, exist_ok=True)
        truth_payload = study.model_dump(mode="json")
        (item_dir / "ground_truth.json").write_text(
            json.dumps(truth_payload, indent=2, ensure_ascii=False, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        source_hashes = [pdf_sha]
        sources = [{"role": "main", "filename": pdf_path.name, "sha256": pdf_sha}]
        if supp_path is not None:
            supp_sha = _sha256_file(supp_path)
            source_hashes.append(supp_sha)
            sources.append(
                {"role": "supplement", "filename": supp_path.name, "sha256": supp_sha}
            )
        manifest = {
            "paper_id": paper_id,
            "split": split,
            "evidence_document_sha256": reference_content_digest(document_payload),
            "source_manifest": {"source_sha256": source_hashes, "sources": sources},
            "review": {
                "reference_source": "teacher_pipeline",
                "completed_stage_names": ["teacher_pipeline", "adjudication"],
                "uncertain_record_keys": [],
            },
            "validation": {
                "status": "verified" if issue_count == 0 else "needs_review",
                "issue_count": issue_count,
            },
            "files": {"ground_truth.json": reference_content_digest(truth_payload)},
        }
        (item_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        promoted.append(manifest)
        toml_lines.extend(
            [
                "[[papers]]",
                f"paper_id = {json.dumps(paper_id)}",
                f"pdf = {json.dumps(str(pdf_path))}",
                *(
                    [f"supplement = {json.dumps(str(supp_path))}"]
                    if supp_path is not None
                    else []
                ),
                f"reference = {json.dumps(str(item_dir))}",
                "",
            ]
        )

    papers_toml = output_reference_dir / "papers.toml"
    papers_toml.write_text("\n".join(toml_lines), encoding="utf-8")
    return {
        "split": split,
        "paper_count": len(promoted),
        "papers_toml": str(papers_toml),
    }


app = cyclopts.App(
    name="perla-benchmark",
    help="Run TOML-configured multi-arm extraction benchmarks and paired statistical analyses.",
)


@app.command
def run(
    study: Path,
    *,
    workers: int = 4,
    resume: bool = True,
    limit: int | None = None,
    check: bool = False,
    analyze: bool = True,
    allow_test_split: bool = False,
    env_file: Path | None = None,
    margin_macro_f1: float = 0.01,
    margin_group_pr: float = 0.02,
    bootstrap_samples: int = 5_000,
) -> None:
    """Execute a multi-arm TOML benchmark in-process and export paired Source Data CSVs."""
    configure_logging()
    summary = run_benchmark(
        study,
        workers=workers,
        resume=resume,
        limit=limit,
        check=check,
        analyze=analyze,
        allow_test_split=allow_test_split,
        env_file=env_file,
        margin_macro_f1=margin_macro_f1,
        margin_group_pr=margin_group_pr,
        bootstrap_samples=bootstrap_samples,
    )
    print(json.dumps(summary, indent=2))
    if summary.get("status") == "failed":
        raise SystemExit(1)


@app.command
def analyze(
    study: Path,
    *,
    output: Path | None = None,
    margin_macro_f1: float = 0.01,
    margin_group_pr: float = 0.02,
    bootstrap_samples: int = 5_000,
    permutation_samples: int = 10_000,
    seed: int = 42,
) -> None:
    """Re-run paired statistical comparison and CSV export on scored benchmark outputs."""
    prepared = prepare_benchmark(study)
    written = analyze_benchmark(
        prepared,
        output_dir=output,
        margin_macro_f1=margin_macro_f1,
        margin_group_pr=margin_group_pr,
        bootstrap_samples=bootstrap_samples,
        permutation_samples=permutation_samples,
        seed=seed,
    )
    print(json.dumps({k: str(v) for k, v in written.items()}, indent=2))


@app.command
def promote_teacher(
    teacher_runs_dir: Path,
    cohort_toml: Path,
    output_dir: Path,
    *,
    split: str = "teacher_dev",
    heldout_manifest: Path = DEFAULT_HUMAN_TEST_MANIFEST,
    allow_unverified: bool = False,
) -> None:
    """Promote verified teacher runs into format-4 references with held-out leakage guards."""
    summary = promote_teacher_runs(
        teacher_runs_dir,
        cohort_toml,
        output_dir,
        split=split,
        heldout_manifest=heldout_manifest,
        require_verified=not allow_unverified,
    )
    print(json.dumps(summary, indent=2))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
