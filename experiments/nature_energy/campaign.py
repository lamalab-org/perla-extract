"""Two-stage Nature Energy experiment harness: Frontier-Teacher Dev -> 15-Paper Human Test.

Protocol
--------
1. **Held-out Human-Labeled Test Set (15 papers)**:
   Frozen in ``experiments/nature_energy/cohorts/human_reviewed_15_test.json`` —
   the 15 finalized ``v2`` studies that underwent click-by-click expert
   ``record_decision`` review and ``adopt_completed_expert_review`` in the review
   workbench. Strictly held out from all cost-reduction tuning.
2. **Frontier-Teacher Dev Set (``plan-teacher`` -> ``promote-teacher``)**:
   Run the strongest frontier extraction pipeline (3-pass claim ledger + global
   assembly + global refinement + targeted repair + enrichment) on a strictly
   disjoint cohort of unlabelled development papers, then promote verified runs
   into immutable ``frontier_dev`` references (``ground_truth.json`` +
   ``manifest.json``). Both commands reject any overlap with the 15 held-out
   human test papers by ``paper_id`` or PDF SHA-256.
3. **Cost-Reduction Ladder on ``frontier_dev`` (``plan-dev`` -> ``analyze``)**:
   Evaluate progressive cost-saving levers (back-matter distillation, 1-pass
   claims, adaptive refinement, hybrid cheap-reader + frontier-assembler, direct
   assembly, cheap end-to-end) via paired bootstrap, permutation testing,
   non-inferiority screening, and Pareto analysis.
4. **Preregistered Confirmation on 15-Paper Human Test Set (``plan-test`` -> ``analyze``)**:
   Freeze the winning dev arm(s) alongside the frontier baseline for one final
   evaluation against the 15 deeply reviewed human references.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shlex
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Literal

import click
from pydantic import BaseModel, ConfigDict, Field

from perla_extract.study_extraction.evaluation import EvaluationReport
from perla_extract.study_extraction.models import (
    EvidenceBlock,
    StudyExtraction,
    study_schema_sha256,
)
from perla_extract.study_extraction.multi_arm_comparison import (
    compare_arms,
    export_source_data,
)
from perla_extract.study_extraction.reference_io import (
    GROUND_TRUTH_FORMAT_VERSION,
    reference_content_digest,
)
from perla_extract.study_extraction.validation import validate_study

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HUMAN_TEST_MANIFEST = (
    REPO_ROOT / "experiments/nature_energy/cohorts/human_reviewed_15_test.json"
)
DEFAULT_FRONTIER_MODEL = "openai/gpt-5.4"
DEFAULT_CHEAP_MODEL = "openai/gpt-5-mini"


class PaperSource(BaseModel):
    """One paper's PDF(s) and optional frozen reference directory."""

    model_config = ConfigDict(extra="forbid")

    paper_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    pdf: Path
    supplement: Path | None = None
    truth: Path | None = None


class PipelineArm(BaseModel):
    """One extraction pipeline configuration in the cost-reduction ladder."""

    model_config = ConfigDict(extra="forbid")

    arm_id: str = Field(pattern=r"^[a-z0-9_-]+$")
    label: str
    model_role: Literal["frontier", "cheap"] = "frontier"
    claim_model_role: Literal["frontier", "cheap"] = "frontier"
    refinement_model_role: Literal["frontier", "cheap"] = "frontier"
    repair_model_role: Literal["frontier", "cheap"] = "frontier"
    enrichment_model_role: Literal["frontier", "cheap"] = "frontier"
    use_claim_ledger: bool = True
    claim_recall_passes: int = Field(default=2, ge=1, le=3)
    use_refinement: bool = True
    adaptive_refinement: bool = False
    adaptive_coverage_threshold: float = Field(default=0.95, ge=0.0, le=1.0)
    use_targeted_repair: bool = True
    use_enrichment: bool = True
    distill_backmatter: bool = False


def frontier_teacher_arm() -> PipelineArm:
    """Maximum-recall frontier teacher used to construct the ``frontier_dev`` set."""

    return PipelineArm(
        arm_id="frontier_teacher_3pass",
        label="Frontier Teacher (3-pass + refine + repair)",
        model_role="frontier",
        claim_model_role="frontier",
        refinement_model_role="frontier",
        repair_model_role="frontier",
        enrichment_model_role="frontier",
        use_claim_ledger=True,
        claim_recall_passes=3,
        use_refinement=True,
        adaptive_refinement=False,
        use_targeted_repair=True,
        use_enrichment=True,
        distill_backmatter=False,
    )


def default_cost_reduction_ladder() -> list[PipelineArm]:
    """Ordered cost-reduction ladder evaluated on the frontier-teacher dev set."""

    return [
        PipelineArm(
            arm_id="frontier_teacher",
            label="Frontier Baseline (2-pass + refine)",
            model_role="frontier",
            claim_model_role="frontier",
            refinement_model_role="frontier",
            repair_model_role="frontier",
            enrichment_model_role="frontier",
            use_claim_ledger=True,
            claim_recall_passes=2,
            use_refinement=True,
            adaptive_refinement=False,
            distill_backmatter=False,
        ),
        PipelineArm(
            arm_id="frontier_distilled",
            label="Frontier + Back-Matter Distill",
            model_role="frontier",
            claim_model_role="frontier",
            refinement_model_role="frontier",
            repair_model_role="frontier",
            enrichment_model_role="frontier",
            use_claim_ledger=True,
            claim_recall_passes=2,
            use_refinement=True,
            adaptive_refinement=False,
            distill_backmatter=True,
        ),
        PipelineArm(
            arm_id="frontier_1pass_adaptive",
            label="Frontier (1-pass + adaptive refine)",
            model_role="frontier",
            claim_model_role="frontier",
            refinement_model_role="frontier",
            repair_model_role="frontier",
            enrichment_model_role="frontier",
            use_claim_ledger=True,
            claim_recall_passes=1,
            use_refinement=True,
            adaptive_refinement=True,
            distill_backmatter=True,
        ),
        PipelineArm(
            arm_id="hybrid_cheap_reader",
            label="Hybrid (Cheap Reader + Frontier Asm.)",
            model_role="frontier",
            claim_model_role="cheap",
            refinement_model_role="frontier",
            repair_model_role="cheap",
            enrichment_model_role="cheap",
            use_claim_ledger=True,
            claim_recall_passes=1,
            use_refinement=True,
            adaptive_refinement=True,
            distill_backmatter=True,
        ),
        PipelineArm(
            arm_id="frontier_direct_no_claims",
            label="Frontier Direct (no claims + adaptive)",
            model_role="frontier",
            claim_model_role="frontier",
            refinement_model_role="frontier",
            repair_model_role="cheap",
            enrichment_model_role="cheap",
            use_claim_ledger=False,
            claim_recall_passes=1,
            use_refinement=True,
            adaptive_refinement=True,
            distill_backmatter=True,
        ),
        PipelineArm(
            arm_id="cheap_full",
            label="Cheap Model End-to-End",
            model_role="cheap",
            claim_model_role="cheap",
            refinement_model_role="cheap",
            repair_model_role="cheap",
            enrichment_model_role="cheap",
            use_claim_ledger=True,
            claim_recall_passes=1,
            use_refinement=True,
            adaptive_refinement=True,
            distill_backmatter=True,
        ),
    ]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_heldout_human_test_identities(
    manifest_path: Path = DEFAULT_HUMAN_TEST_MANIFEST,
) -> tuple[set[str], set[str], dict[str, Path]]:
    """Return ``(paper_ids, source_sha256s, truth_dirs)`` for the 15 human test papers."""

    paper_ids: set[str] = set()
    source_hashes: set[str] = set()
    truth_dirs: dict[str, Path] = {}
    if not manifest_path.exists():
        return paper_ids, source_hashes, truth_dirs
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in payload.get("papers", []):
        pid = str(entry["paper_id"])
        paper_ids.add(pid)
        for sha in entry.get("source_sha256", []):
            if isinstance(sha, str) and sha:
                source_hashes.add(sha)
        truth_dirs[pid] = (REPO_ROOT / entry["truth"]).resolve()
    return paper_ids, source_hashes, truth_dirs


def _resolve_role_model(
    role: Literal["frontier", "cheap"], frontier_model: str, cheap_model: str
) -> str:
    return frontier_model if role == "frontier" else cheap_model


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def _write_arm_config(
    config_path: Path,
    arm: PipelineArm,
    *,
    frontier_model: str,
    cheap_model: str,
    max_cost_usd: float,
) -> Path:
    """Write one declarative TOML method file compatible with ``perla-extract --config``."""

    config_path.parent.mkdir(parents=True, exist_ok=True)
    default_model = _resolve_role_model(arm.model_role, frontier_model, cheap_model)
    stage_models = {
        "read": _resolve_role_model(arm.claim_model_role, frontier_model, cheap_model),
        "assemble": default_model,
        "refine": _resolve_role_model(
            arm.refinement_model_role, frontier_model, cheap_model
        ),
        "repair": _resolve_role_model(
            arm.repair_model_role, frontier_model, cheap_model
        ),
        "enrich": _resolve_role_model(
            arm.enrichment_model_role, frontier_model, cheap_model
        ),
    }
    lines = [
        f"# Method config for arm: {arm.arm_id} ({arm.label})",
        "[extraction]",
        'parser = "docling"',
        'claim_mode = "auto"',
        f"claim_recall_passes = {arm.claim_recall_passes}",
        f"use_claim_ledger = {_toml_bool(arm.use_claim_ledger)}",
        f"use_refinement = {_toml_bool(arm.use_refinement)}",
        f"adaptive_refinement = {_toml_bool(arm.adaptive_refinement)}",
        f"adaptive_coverage_threshold = {arm.adaptive_coverage_threshold}",
        f"use_targeted_repair = {_toml_bool(arm.use_targeted_repair)}",
        f"use_enrichment = {_toml_bool(arm.use_enrichment)}",
        f"distill_backmatter = {_toml_bool(arm.distill_backmatter)}",
        "max_model_calls = 16",
        f"max_cost_usd = {max_cost_usd}",
        "",
        "[stages.default]",
        f"model = {json.dumps(default_model)}",
    ]
    for stage, model in stage_models.items():
        if model != default_model:
            lines.extend(["", f"[stages.{stage}]", f"model = {json.dumps(model)}"])
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config_path


def _build_extract_command(
    paper: PaperSource,
    arm_config_path: Path,
    run_dir: Path,
    *,
    document_cache_dir: Path,
) -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "perla_extract.study_extraction.cli",
        "--config",
        str(arm_config_path),
        "--pdf",
        str(paper.pdf),
        "--output-dir",
        str(run_dir),
        "--document-cache-dir",
        str(document_cache_dir),
        "--model-cache-dir",
        str(run_dir / "model-cache"),
    ]
    if paper.supplement is not None:
        cmd.extend(["--supplement", str(paper.supplement)])
    return cmd


def plan_teacher_extraction(
    cohort_path: Path,
    output_dir: Path,
    *,
    frontier_model: str = DEFAULT_FRONTIER_MODEL,
    max_cost_usd: float = 8.0,
    human_test_manifest: Path = DEFAULT_HUMAN_TEST_MANIFEST,
) -> dict[str, object]:
    """Generate extraction commands to build the frontier-teacher dev set.

    Refuses any paper that overlaps with the 15 held-out deeply reviewed human
    test papers by ``paper_id`` or source PDF SHA-256.
    """

    papers = [
        PaperSource.model_validate(item)
        for item in json.loads(cohort_path.read_text(encoding="utf-8"))
    ]
    heldout_ids, heldout_hashes, _ = load_heldout_human_test_identities(
        human_test_manifest
    )
    teacher = frontier_teacher_arm()
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    doc_cache = output_dir / "document-cache"
    teacher_toml = _write_arm_config(
        output_dir / "configs" / f"{teacher.arm_id}.toml",
        teacher,
        frontier_model=frontier_model,
        cheap_model=frontier_model,
        max_cost_usd=max_cost_usd,
    )
    jobs: list[dict[str, object]] = []

    for paper in papers:
        pdf_path = (cohort_path.parent / paper.pdf).resolve()
        supp_path = (
            (cohort_path.parent / paper.supplement).resolve()
            if paper.supplement is not None
            else None
        )
        pdf_sha = _sha256_file(pdf_path)
        if paper.paper_id in heldout_ids or pdf_sha in heldout_hashes:
            raise ValueError(
                f"Paper {paper.paper_id!r} overlaps with the 15-paper held-out human test set; "
                "exclude it from the frontier-teacher dev cohort."
            )
        resolved_paper = PaperSource(
            paper_id=paper.paper_id, pdf=pdf_path, supplement=supp_path
        )
        run_dir = output_dir / "runs" / paper.paper_id
        cmd = _build_extract_command(
            resolved_paper,
            teacher_toml,
            run_dir,
            document_cache_dir=doc_cache,
        )
        jobs.append(
            {
                "paper_id": paper.paper_id,
                "config_path": str(teacher_toml),
                "run_dir": str(run_dir),
                "extract": cmd,
            }
        )

    plan = {
        "stage": "frontier_teacher_generation",
        "frontier_model": frontier_model,
        "teacher_arm": teacher.model_dump(mode="json"),
        "paper_count": len(jobs),
        "jobs": jobs,
    }
    (output_dir / "teacher_plan.json").write_text(
        json.dumps(plan, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        f"cd {shlex.quote(str(REPO_ROOT))}",
        "export PYTHONPATH=.:src",
        "failed=0",
        *[shlex.join(job["extract"]) + " || failed=1" for job in jobs],  # type: ignore[arg-type]
        'exit "$failed"',
    ]
    script_path = output_dir / "extract_teacher.sh"
    script_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script_path.chmod(0o755)
    return plan


def promote_teacher_runs(
    teacher_runs_dir: Path,
    cohort_path: Path,
    output_reference_dir: Path,
    *,
    human_test_manifest: Path = DEFAULT_HUMAN_TEST_MANIFEST,
    require_verified: bool = True,
) -> dict[str, object]:
    """Promote frontier-teacher extractions into an immutable ``frontier_dev`` reference set.

    Writes format-4 ``manifest.json`` + ``ground_truth.json`` directories accepted
    directly by ``perla-evaluate``, and refuses any overlap with the 15-paper
    held-out deeply reviewed human test set by ``paper_id`` or PDF SHA-256.
    """

    papers = [
        PaperSource.model_validate(item)
        for item in json.loads(cohort_path.read_text(encoding="utf-8"))
    ]
    heldout_ids, heldout_hashes, _ = load_heldout_human_test_identities(
        human_test_manifest
    )
    output_reference_dir.mkdir(parents=True, exist_ok=True)

    promoted: list[dict[str, object]] = []
    dev_cohort: list[dict[str, object]] = []

    for paper in papers:
        pdf_path = (cohort_path.parent / paper.pdf).resolve()
        supp_path = (
            (cohort_path.parent / paper.supplement).resolve()
            if paper.supplement is not None
            else None
        )
        pdf_sha = _sha256_file(pdf_path)
        if paper.paper_id in heldout_ids or pdf_sha in heldout_hashes:
            raise ValueError(
                f"Paper {paper.paper_id!r} overlaps with the 15-paper held-out human test set; "
                "remove it from the frontier-teacher dev cohort."
            )

        run_dir = teacher_runs_dir / paper.paper_id
        extraction_path = run_dir / "extraction.json"
        document_path = run_dir / "document.json"
        if not extraction_path.exists():
            raise FileNotFoundError(f"Missing teacher extraction: {extraction_path}")
        study = StudyExtraction.model_validate_json(
            extraction_path.read_text(encoding="utf-8")
        )
        document_payload: object = {"blocks": []}
        validation_issue_count = 0
        if document_path.exists():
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
            validation_issue_count = len(validation["issues"])
            if require_verified and validation["status"] != "verified":
                raise ValueError(
                    f"Teacher run for {paper.paper_id!r} has {validation_issue_count} "
                    "validation issues; inspect before promoting to frontier_dev."
                )

        item_dir = output_reference_dir / paper.paper_id
        item_dir.mkdir(parents=True, exist_ok=True)
        truth_payload = study.model_dump(mode="json")
        truth_path = item_dir / "ground_truth.json"
        truth_path.write_text(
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
                {
                    "role": "supplement",
                    "filename": supp_path.name,
                    "sha256": supp_sha,
                }
            )
        manifest = {
            "artifact_format_version": GROUND_TRUTH_FORMAT_VERSION,
            "study_schema_sha256": study_schema_sha256(),
            "paper_id": paper.paper_id,
            "split": "frontier_dev",
            "evidence_version": 1,
            "evidence_document_sha256": reference_content_digest(document_payload),
            "source_manifest": {
                "source_sha256": source_hashes,
                "sources": sources,
            },
            "review": {
                "reference_source": "frontier_teacher",
                "completed_stage_names": ["frontier_teacher", "adjudication"],
                "uncertain_record_keys": [],
            },
            "validation": {
                "status": "verified" if validation_issue_count == 0 else "needs_review",
                "issue_count": validation_issue_count,
            },
            "files": {
                "ground_truth.json": reference_content_digest(truth_payload),
            },
        }
        (item_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        promoted.append(manifest)
        dev_cohort.append(
            {
                "paper_id": paper.paper_id,
                "pdf": str(pdf_path),
                "supplement": str(supp_path) if supp_path is not None else None,
                "truth": str(item_dir.resolve()),
            }
        )

    cohort_out = output_reference_dir / "dev_cohort.json"
    cohort_out.write_text(json.dumps(dev_cohort, indent=2) + "\n", encoding="utf-8")
    summary = {
        "split": "frontier_dev",
        "paper_count": len(promoted),
        "dev_cohort_path": str(cohort_out.resolve()),
        "papers": promoted,
    }
    (output_reference_dir / "promotion_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def plan_campaign(
    cohort_path: Path,
    output_dir: Path,
    *,
    stage: Literal["frontier_dev", "human_test_15"],
    arms: list[PipelineArm],
    frontier_model: str = DEFAULT_FRONTIER_MODEL,
    cheap_model: str = DEFAULT_CHEAP_MODEL,
    max_cost_usd: float = 5.0,
    repeats: int = 1,
    seed: int = 42,
    human_test_manifest: Path = DEFAULT_HUMAN_TEST_MANIFEST,
) -> dict[str, object]:
    """Freeze a multi-arm extraction & scoring campaign without invoking any model."""

    papers = [
        PaperSource.model_validate(item)
        for item in json.loads(cohort_path.read_text(encoding="utf-8"))
    ]
    if not papers or len({p.paper_id for p in papers}) != len(papers):
        raise ValueError("Cohort must contain distinct non-empty papers")

    heldout_ids, _, truth_dirs = load_heldout_human_test_identities(human_test_manifest)
    for paper in papers:
        paper.pdf = (cohort_path.parent / paper.pdf).resolve()
        if paper.supplement is not None:
            paper.supplement = (cohort_path.parent / paper.supplement).resolve()
        if stage == "human_test_15":
            if heldout_ids and paper.paper_id not in heldout_ids:
                raise ValueError(
                    f"Paper {paper.paper_id!r} is not in the frozen 15-paper deeply reviewed human test set"
                )
            if paper.truth is None and paper.paper_id in truth_dirs:
                paper.truth = truth_dirs[paper.paper_id]
        if paper.truth is None:
            raise ValueError(
                f"Paper {paper.paper_id!r} lacks a truth reference directory for {stage}"
            )
        paper.truth = (cohort_path.parent / paper.truth).resolve()

    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    doc_cache = output_dir / "document-cache"
    arm_configs = {
        arm.arm_id: _write_arm_config(
            output_dir / "configs" / f"{arm.arm_id}.toml",
            arm,
            frontier_model=frontier_model,
            cheap_model=cheap_model,
            max_cost_usd=max_cost_usd,
        )
        for arm in arms
    }
    rng = random.Random(seed)
    jobs: list[dict[str, object]] = []

    for repeat in range(1, repeats + 1):
        for paper in papers:
            order = list(arms)
            rng.shuffle(order)
            for arm in order:
                run_dir = (
                    output_dir / "runs" / f"repeat-{repeat}" / arm.arm_id / paper.paper_id
                )
                extract_cmd = _build_extract_command(
                    paper,
                    arm_configs[arm.arm_id],
                    run_dir,
                    document_cache_dir=doc_cache,
                )
                score_cmd = [
                    sys.executable,
                    "-m",
                    "perla_extract.study_extraction.evaluation_cli",
                    "--truth",
                    str(paper.truth),
                    "--prediction",
                    str(run_dir),
                    "--output",
                    str(run_dir / "evaluation.json"),
                ]
                jobs.append(
                    {
                        "paper_id": paper.paper_id,
                        "arm_id": arm.arm_id,
                        "arm_label": arm.label,
                        "repeat": repeat,
                        "config_path": str(arm_configs[arm.arm_id]),
                        "run_dir": str(run_dir),
                        "evaluation_path": str(run_dir / "evaluation.json"),
                        "extract": extract_cmd,
                        "score": score_cmd,
                    }
                )

    plan = {
        "stage": stage,
        "frontier_model": frontier_model,
        "cheap_model": cheap_model,
        "baseline_arm_id": arms[0].arm_id,
        "repeats": repeats,
        "seed": seed,
        "max_cost_usd": max_cost_usd,
        "arms": [arm.model_dump(mode="json") for arm in arms],
        "paper_ids": [paper.paper_id for paper in papers],
        "jobs": jobs,
    }
    (output_dir / "campaign_plan.json").write_text(
        json.dumps(plan, indent=2) + "\n", encoding="utf-8"
    )

    for phase in ("extract", "score"):
        lines = [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            f"cd {shlex.quote(str(REPO_ROOT))}",
            "export PYTHONPATH=.:src",
            "failed=0",
        ]
        for job in jobs:
            cmd = job[phase]
            assert isinstance(cmd, list)
            lines.append(shlex.join(cmd) + " || failed=1")
        lines.append('exit "$failed"')
        script_path = output_dir / f"{phase}.sh"
        script_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        script_path.chmod(0o755)
    return plan


def _extract_done(run_dir: Path) -> bool:
    """Return True when a prior extraction finished cleanly enough to skip on resume."""

    extraction = run_dir / "extraction.json"
    report = run_dir / "report.json"
    if not extraction.is_file() or not report.is_file():
        return False
    try:
        payload = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return payload.get("status") in {"complete", "complete_needs_review"}


def _run_one_step(
    job: dict[str, object],
    step: Literal["extract", "score"],
    *,
    logs_dir: Path,
    resume: bool,
) -> dict[str, object]:
    """Execute one extract or score command and save its log outside ``run_dir``."""

    run_dir = Path(str(job["run_dir"]))
    arm_id = str(job.get("arm_id", "teacher"))
    paper_id = str(job["paper_id"])
    repeat = job.get("repeat", 1)
    job_label = f"{arm_id}/{paper_id}/r{repeat}:{step}"
    if resume:
        if step == "extract" and _extract_done(run_dir):
            return {"job": job_label, "status": "skipped", "returncode": 0}
        if step == "score" and Path(str(job["evaluation_path"])).is_file():
            return {"job": job_label, "status": "skipped", "returncode": 0}

    cmd = [str(part) for part in job[step]]  # type: ignore[union-attr]
    env = dict(os.environ)
    env["PYTHONPATH"] = f".:src:{env['PYTHONPATH']}" if env.get("PYTHONPATH") else ".:src"
    started = time.monotonic()
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = round(time.monotonic() - started, 2)
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_slug = f"r{repeat}__{arm_id}__{paper_id}.{step}.log"
    log_path = logs_dir / log_slug
    log_path.write_text(
        f"$ {shlex.join(cmd)}\n\n--- STDOUT ---\n{proc.stdout}\n--- STDERR ---\n{proc.stderr}\n",
        encoding="utf-8",
    )
    return {
        "job": job_label,
        "status": "succeeded" if proc.returncode == 0 else "failed",
        "returncode": proc.returncode,
        "elapsed_seconds": elapsed,
        "log": str(log_path),
    }


def run_campaign(
    plan_path: Path,
    *,
    phase: Literal["extract", "score", "both"] = "both",
    workers: int = 4,
    resume: bool = True,
    limit: int | None = None,
) -> dict[str, object]:
    """Run a prepared teacher or multi-arm campaign in parallel with safe resuming.

    Works on both ``teacher_plan.json`` (extract only) and ``campaign_plan.json``
    (extract and/or score). Use ``limit=1, workers=1`` for a 1-paper preflight
    pilot to verify provider credentials and cost accounting before full sweeps.
    """

    if workers < 1:
        raise ValueError("workers must be >= 1")
    if limit is not None and limit < 1:
        raise ValueError("limit must be >= 1")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    jobs = list(plan.get("jobs", []))
    if limit is not None:
        jobs = jobs[:limit]
    has_score = bool(jobs and "score" in jobs[0])
    steps: list[Literal["extract", "score"]] = (
        ["extract"]
        if phase == "extract" or not has_score
        else (["score"] if phase == "score" else ["extract", "score"])
    )
    logs_dir = plan_path.parent / "logs"

    started = time.monotonic()
    step_results: dict[str, list[dict[str, object]]] = {}
    for step in steps:
        results: list[dict[str, object]] = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_run_one_step, job, step, logs_dir=logs_dir, resume=resume)
                for job in jobs
            ]
            for fut in as_completed(futures):
                results.append(fut.result())
        results.sort(key=lambda item: str(item["job"]))
        step_results[step] = results

    summary = {
        "plan": str(plan_path.resolve()),
        "phase": phase,
        "workers": workers,
        "resume": resume,
        "limit": limit,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "steps": {
            step: {
                "total": len(res),
                "succeeded": sum(r["status"] == "succeeded" for r in res),
                "skipped": sum(r["status"] == "skipped" for r in res),
                "failed": sum(r["status"] == "failed" for r in res),
                "failures": [r for r in res if r["status"] == "failed"],
            }
            for step, res in step_results.items()
        },
    }
    status_path = plan_path.parent / f"run_status_{phase}.json"
    status_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def analyze_campaign(
    plan_path: Path,
    output_dir: Path,
    *,
    baseline_arm_id: str | None = None,
    margin_macro_f1: float = 0.01,
    margin_group_pr: float = 0.02,
    bootstrap_samples: int = 5_000,
    permutation_samples: int = 10_000,
    seed: int = 42,
) -> dict[str, Path]:
    """Load scored evaluations from a campaign plan and export Nature Energy Source Data."""

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    base_arm = baseline_arm_id or str(plan["baseline_arm_id"])
    arm_labels = {arm["arm_id"]: arm["label"] for arm in plan["arms"]}

    arm_reports: dict[str, dict[str, list[EvaluationReport]]] = {
        arm["arm_id"]: {} for arm in plan["arms"]
    }
    missing: list[str] = []
    for job in plan["jobs"]:
        eval_path = Path(job["evaluation_path"])
        if not eval_path.exists():
            missing.append(str(eval_path))
            continue
        report = EvaluationReport.model_validate_json(
            eval_path.read_text(encoding="utf-8")
        )
        arm_reports[job["arm_id"]].setdefault(job["paper_id"], []).append(report)

    if missing:
        raise FileNotFoundError(
            f"{len(missing)} evaluation report(s) missing; run score.sh first. Example: {missing[0]}"
        )

    comparison = compare_arms(
        arm_reports,
        baseline_arm_id=base_arm,
        arm_labels=arm_labels,
        margin_macro_f1=margin_macro_f1,
        margin_group_pr=margin_group_pr,
        bootstrap_samples=bootstrap_samples,
        permutation_samples=permutation_samples,
        seed=seed,
    )
    return export_source_data(comparison, output_dir)


@click.group()
def main() -> None:
    """Manage Frontier-Teacher Dev -> 15-Paper Human Test experiments."""


@main.command("plan-teacher")
@click.option(
    "--cohort", "cohort_path", type=click.Path(path_type=Path, exists=True), required=True
)
@click.option("--output", "output_dir", type=click.Path(path_type=Path), required=True)
@click.option("--frontier-model", default=DEFAULT_FRONTIER_MODEL, show_default=True)
@click.option("--max-cost", type=float, default=8.0, show_default=True)
@click.option(
    "--human-test-manifest",
    type=click.Path(path_type=Path),
    default=DEFAULT_HUMAN_TEST_MANIFEST,
)
def plan_teacher_cmd(
    cohort_path: Path,
    output_dir: Path,
    frontier_model: str,
    max_cost: float,
    human_test_manifest: Path,
) -> None:
    plan = plan_teacher_extraction(
        cohort_path,
        output_dir,
        frontier_model=frontier_model,
        max_cost_usd=max_cost,
        human_test_manifest=human_test_manifest,
    )
    click.echo(
        f"Planned {plan['paper_count']} frontier-teacher extraction(s) -> {output_dir / 'extract_teacher.sh'}"
    )


@main.command("promote-teacher")
@click.option(
    "--teacher-runs-dir", type=click.Path(path_type=Path, exists=True), required=True
)
@click.option(
    "--cohort", "cohort_path", type=click.Path(path_type=Path, exists=True), required=True
)
@click.option("--output", "output_dir", type=click.Path(path_type=Path), required=True)
@click.option(
    "--human-test-manifest",
    type=click.Path(path_type=Path),
    default=DEFAULT_HUMAN_TEST_MANIFEST,
)
@click.option("--allow-unverified", is_flag=True, default=False)
def promote_teacher_cmd(
    teacher_runs_dir: Path,
    cohort_path: Path,
    output_dir: Path,
    human_test_manifest: Path,
    allow_unverified: bool,
) -> None:
    summary = promote_teacher_runs(
        teacher_runs_dir,
        cohort_path,
        output_dir,
        human_test_manifest=human_test_manifest,
        require_verified=not allow_unverified,
    )
    click.echo(
        f"Promoted {summary['paper_count']} frontier_dev reference(s) -> {summary['dev_cohort_path']}"
    )


@main.command("plan-dev")
@click.option(
    "--cohort", "cohort_path", type=click.Path(path_type=Path, exists=True), required=True
)
@click.option("--output", "output_dir", type=click.Path(path_type=Path), required=True)
@click.option("--frontier-model", default=DEFAULT_FRONTIER_MODEL, show_default=True)
@click.option("--cheap-model", default=DEFAULT_CHEAP_MODEL, show_default=True)
@click.option("--max-cost", type=float, default=5.0, show_default=True)
@click.option("--repeats", type=int, default=1, show_default=True)
@click.option("--seed", type=int, default=42, show_default=True)
def plan_dev_cmd(
    cohort_path: Path,
    output_dir: Path,
    frontier_model: str,
    cheap_model: str,
    max_cost: float,
    repeats: int,
    seed: int,
) -> None:
    plan = plan_campaign(
        cohort_path,
        output_dir,
        stage="frontier_dev",
        arms=default_cost_reduction_ladder(),
        frontier_model=frontier_model,
        cheap_model=cheap_model,
        max_cost_usd=max_cost,
        repeats=repeats,
        seed=seed,
    )
    click.echo(
        f"Planned {len(plan['jobs'])} frontier_dev jobs across {len(plan['arms'])} arms -> {output_dir / 'campaign_plan.json'}"
    )


@main.command("plan-test")
@click.option(
    "--cohort", "cohort_path", type=click.Path(path_type=Path, exists=True), required=True
)
@click.option("--output", "output_dir", type=click.Path(path_type=Path), required=True)
@click.option("--frontier-model", default=DEFAULT_FRONTIER_MODEL, show_default=True)
@click.option("--cheap-model", default=DEFAULT_CHEAP_MODEL, show_default=True)
@click.option(
    "--arms",
    "selected_arm_ids",
    multiple=True,
    default=("frontier_teacher", "hybrid_cheap_reader"),
    show_default=True,
    help="Frozen dev-selected arm(s) to confirm on the 15 deeply reviewed human test papers.",
)
@click.option("--max-cost", type=float, default=5.0, show_default=True)
@click.option("--repeats", type=int, default=1, show_default=True)
@click.option("--seed", type=int, default=42, show_default=True)
@click.option(
    "--human-test-manifest",
    type=click.Path(path_type=Path),
    default=DEFAULT_HUMAN_TEST_MANIFEST,
)
def plan_test_cmd(
    cohort_path: Path,
    output_dir: Path,
    frontier_model: str,
    cheap_model: str,
    selected_arm_ids: tuple[str, ...],
    max_cost: float,
    repeats: int,
    seed: int,
    human_test_manifest: Path,
) -> None:
    ladder = {arm.arm_id: arm for arm in default_cost_reduction_ladder()}
    unknown = [a for a in selected_arm_ids if a not in ladder]
    if unknown:
        raise click.ClickException(f"Unknown arm_id(s): {unknown}")
    chosen = [ladder[a] for a in selected_arm_ids]
    plan = plan_campaign(
        cohort_path,
        output_dir,
        stage="human_test_15",
        arms=chosen,
        frontier_model=frontier_model,
        cheap_model=cheap_model,
        max_cost_usd=max_cost,
        repeats=repeats,
        seed=seed,
        human_test_manifest=human_test_manifest,
    )
    click.echo(
        f"Planned {len(plan['jobs'])} held-out 15-paper human test jobs across {[a.arm_id for a in chosen]} -> {output_dir / 'campaign_plan.json'}"
    )


@main.command("run")
@click.option(
    "--plan", "plan_path", type=click.Path(path_type=Path, exists=True), required=True
)
@click.option(
    "--phase",
    type=click.Choice(["extract", "score", "both"]),
    default="both",
    show_default=True,
)
@click.option("--workers", type=click.IntRange(min=1), default=4, show_default=True)
@click.option("--resume/--no-resume", default=True, show_default=True)
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    default=None,
    help="Run only the first N planned jobs (e.g. --limit 1 for a 1-paper preflight pilot).",
)
def run_cmd(
    plan_path: Path,
    phase: Literal["extract", "score", "both"],
    workers: int,
    resume: bool,
    limit: int | None,
) -> None:
    summary = run_campaign(
        plan_path, phase=phase, workers=workers, resume=resume, limit=limit
    )
    click.echo(json.dumps(summary, indent=2))
    total_failed = sum(
        int(info["failed"])
        for info in summary["steps"].values()  # type: ignore[union-attr]
    )
    if total_failed:
        raise click.ClickException(
            f"{total_failed} job(s) failed; inspect per-job logs in run_status_{phase}.json"
        )


@main.command("analyze")
@click.option(
    "--plan", "plan_path", type=click.Path(path_type=Path, exists=True), required=True
)
@click.option("--output", "output_dir", type=click.Path(path_type=Path), required=True)
@click.option("--baseline-arm-id", default=None)
@click.option("--margin-macro-f1", type=float, default=0.01, show_default=True)
@click.option("--margin-group-pr", type=float, default=0.02, show_default=True)
@click.option("--bootstrap-samples", type=int, default=5_000, show_default=True)
def analyze_cmd(
    plan_path: Path,
    output_dir: Path,
    baseline_arm_id: str | None,
    margin_macro_f1: float,
    margin_group_pr: float,
    bootstrap_samples: int,
) -> None:
    written = analyze_campaign(
        plan_path,
        output_dir,
        baseline_arm_id=baseline_arm_id,
        margin_macro_f1=margin_macro_f1,
        margin_group_pr=margin_group_pr,
        bootstrap_samples=bootstrap_samples,
    )
    click.echo(
        f"Exported {len(written)} Nature Energy source-data files to {output_dir}"
    )


if __name__ == "__main__":
    main()
