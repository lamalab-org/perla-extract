"""Tests for paired multi-arm comparison, non-inferiority screening, and Nature Energy campaign."""

import json
import py_compile
from pathlib import Path

import pytest
from click.testing import CliRunner

from experiments.nature_energy.campaign import (
    analyze_campaign,
    default_cost_reduction_ladder,
    plan_campaign,
    plan_teacher_extraction,
    promote_teacher_runs,
    run_campaign,
)
from perla_extract.study_extraction.configuration import load_settings
from perla_extract.study_extraction.evaluation import (
    EvaluationConfig,
    EvaluationReport,
    RunEfficiency,
    evaluate_study,
)
from perla_extract.study_extraction.evaluation_cli import main as evaluate_cli_main
from perla_extract.study_extraction.models import (
    DeviceFamily,
    EvidenceCitation,
    IndividualDevice,
    PaperMetadata,
    PerformanceObservation,
    ReportedValue,
    StudyExtraction,
)
from perla_extract.study_extraction.multi_arm_comparison import (
    compare_arms,
    export_source_data,
)

EVIDENCE = [EvidenceCitation(block_id="b1", quote="reported")]


def _study(pce: float) -> StudyExtraction:
    return StudyExtraction(
        paper=PaperMetadata(title="Paper", doi=None),
        device_families=[
            DeviceFamily(
                family_id="f1",
                label="control",
                variant="control",
                architecture="ITO/PVK/Ag",
                polarity="p-i-n",
                full_stack_raw="ITO/PVK/Ag",
                layers=[],
                absorbers=[],
                processing_steps=[],
                evidence=EVIDENCE,
            )
        ],
        individual_devices=[
            IndividualDevice(
                device_id="d1",
                family_id="f1",
                label="cell",
                variant="control",
                champion_status="yes",
                selection_basis="champion",
                evidence=EVIDENCE,
            )
        ],
        performance_observations=[
            PerformanceObservation(
                observation_id="o1",
                device_id="d1",
                measurement_type="jv_scan",
                scan_direction="reverse",
                metrics=[
                    ReportedValue(
                        name="PCE",
                        raw_value=f"{pce}%",
                        value_number=pce,
                        unit="%",
                        evidence=EVIDENCE,
                    )
                ],
                evidence=EVIDENCE,
            )
        ],
        population_statistics=[],
        stability_tests=[],
        unresolved_notes=[],
    )


def _eff(cost: float, tokens: int) -> RunEfficiency:
    return RunEfficiency(
        status="complete",
        live_calls=4,
        cache_hits=0,
        prompt_tokens=int(tokens * 0.8),
        completion_tokens=int(tokens * 0.2),
        total_tokens=tokens,
        cost_usd=cost,
        provider_requests=4,
        cost_tracking_complete=True,
        elapsed_seconds=40.0,
    )


def test_compare_arms_paired_noninferiority_pareto_and_csv_export(
    tmp_path: Path,
) -> None:
    truth = _study(22.0)
    wrong = _study(19.0)

    arm_reports: dict[str, dict[str, list[EvaluationReport]]] = {
        "frontier": {},
        "hybrid": {},
        "weak": {},
    }
    for idx in range(6):
        pid = f"paper-{idx}"
        # Two repeats per paper verify within-paper averaging
        arm_reports["frontier"][pid] = [
            evaluate_study(truth, truth, run_efficiency=_eff(1.50, 180_000)),
            evaluate_study(truth, truth, run_efficiency=_eff(1.50, 180_000)),
        ]
        arm_reports["hybrid"][pid] = [
            evaluate_study(truth, truth, run_efficiency=_eff(0.30, 85_000)),
            evaluate_study(truth, truth, run_efficiency=_eff(0.30, 85_000)),
        ]
        arm_reports["weak"][pid] = [
            evaluate_study(truth, wrong, run_efficiency=_eff(0.10, 60_000)),
            evaluate_study(truth, wrong, run_efficiency=_eff(0.10, 60_000)),
        ]

    result = compare_arms(
        arm_reports,
        baseline_arm_id="frontier",
        arm_labels={
            "frontier": "Frontier Teacher",
            "hybrid": "Hybrid Cheap Reader",
            "weak": "Weak Baseline",
        },
        margin_macro_f1=0.01,
        bootstrap_samples=500,
        permutation_samples=1000,
        seed=7,
    )
    by_id = {arm.arm_id: arm for arm in result.arms}
    assert by_id["frontier"].non_inferiority_verdict == "baseline"
    assert by_id["hybrid"].non_inferiority_verdict == "pass"
    assert by_id["hybrid"].pareto_optimal is True
    assert by_id["frontier"].pareto_optimal is False
    assert by_id["hybrid"].cost_reduction_pct == pytest.approx(80.0)
    assert by_id["weak"].non_inferiority_verdict == "fail"
    weak_err = by_id["weak"].error_decomposition
    assert weak_err.missing_or_value_errors == 6
    assert (
        weak_err.strict_matched
        + weak_err.attribution_only_errors
        + weak_err.missing_or_value_errors
        == weak_err.truth_facts
    )

    # Verify compare_arms rejects incompatible truth or config across arms
    bad_config_rep = evaluate_study(
        truth, truth, config=EvaluationConfig(numeric_relative_tolerance=1e-3)
    )
    with pytest.raises(ValueError, match="incompatible evaluation config"):
        compare_arms(
            {
                "a": {"p1": [evaluate_study(truth, truth)]},
                "b": {"p1": [bad_config_rep]},
            },
            baseline_arm_id="a",
            bootstrap_samples=10,
            permutation_samples=10,
        )
    with pytest.raises(ValueError, match="different truth_content_sha256"):
        compare_arms(
            {
                "a": {"p1": [evaluate_study(truth, truth)]},
                "b": {"p1": [evaluate_study(wrong, wrong)]},
            },
            baseline_arm_id="a",
            bootstrap_samples=10,
            permutation_samples=10,
        )

    # Verify incomplete cost accounting withholds cost_reduction and Pareto claims
    incomplete_eff = _eff(0.05, 50_000).model_copy(
        update={"cost_tracking_complete": False}
    )
    inc_res = compare_arms(
        {
            "base": {
                "p1": [evaluate_study(truth, truth, run_efficiency=_eff(1.0, 100_000))]
            },
            "inc": {
                "p1": [evaluate_study(truth, truth, run_efficiency=incomplete_eff)]
            },
        },
        baseline_arm_id="base",
        bootstrap_samples=10,
        permutation_samples=10,
    )
    inc_arm = {a.arm_id: a for a in inc_res.arms}["inc"]
    assert inc_arm.cost_tracking_complete is False
    assert inc_arm.mean_cost_usd is None
    assert inc_arm.pareto_optimal is False

    written = export_source_data(result, tmp_path / "source_data")
    assert {
        "comparison_report",
        "arm_summary",
        "group_radar_metrics",
        "per_paper_scores",
        "paired_deltas",
        "error_decomposition",
    } <= set(written)
    for path in written.values():
        assert path.exists() and path.stat().st_size > 0


def test_campaign_promote_teacher_blocks_leakage_and_passes_perla_evaluate(
    tmp_path: Path,
) -> None:
    pdf_a = tmp_path / "dev_paper_a.pdf"
    pdf_a.write_bytes(b"%PDF-1.4 dev paper a")
    teacher_runs = tmp_path / "teacher_runs"
    (teacher_runs / "dev-paper-a").mkdir(parents=True)
    (teacher_runs / "dev-paper-a" / "extraction.json").write_text(
        _study(23.1).model_dump_json(), encoding="utf-8"
    )
    cohort_file = tmp_path / "raw_dev_cohort.json"
    cohort_file.write_text(
        json.dumps([{"paper_id": "dev-paper-a", "pdf": str(pdf_a)}]),
        encoding="utf-8",
    )

    # First verify leakage guard rejects overlap with the 15-paper held-out human test manifest
    fake_manifest = tmp_path / "human_test_15.json"
    fake_manifest.write_text(
        json.dumps(
            {
                "papers": [
                    {
                        "paper_id": "dev-paper-a",
                        "truth": "data/study_extraction/ground_truth/v2/dev/dev-paper-a",
                        "source_sha256": [],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="overlaps with the 15-paper held-out"):
        plan_teacher_extraction(
            cohort_file,
            tmp_path / "teacher_blocked",
            human_test_manifest=fake_manifest,
        )
    with pytest.raises(ValueError, match="overlaps with the 15-paper held-out"):
        promote_teacher_runs(
            teacher_runs,
            cohort_file,
            tmp_path / "frontier_dev_blocked",
            human_test_manifest=fake_manifest,
            require_verified=False,
        )

    # Now plan teacher and promote with a disjoint held-out test set
    empty_manifest = tmp_path / "empty_test.json"
    empty_manifest.write_text(json.dumps({"papers": []}), encoding="utf-8")
    teacher_plan = plan_teacher_extraction(
        cohort_file,
        tmp_path / "teacher_ok",
        human_test_manifest=empty_manifest,
    )
    assert teacher_plan["paper_count"] == 1
    assert (tmp_path / "teacher_ok" / "extract_teacher.sh").exists()
    # Verify generated TOML parses cleanly through load_settings
    teacher_cfg = load_settings(Path(str(teacher_plan["jobs"][0]["config_path"])))
    assert teacher_cfg["claim_recall_passes"] == 3

    summary = promote_teacher_runs(
        teacher_runs,
        cohort_file,
        tmp_path / "frontier_dev",
        human_test_manifest=empty_manifest,
        require_verified=False,
    )
    assert summary["paper_count"] == 1
    dev_cohort = Path(str(summary["dev_cohort_path"]))
    assert dev_cohort.exists()

    # End-to-end check: promoted frontier_dev directory passes perla-evaluate CLI strictly
    promoted_item_dir = tmp_path / "frontier_dev" / "dev-paper-a"
    pred_json = tmp_path / "pred.json"
    pred_json.write_text(_study(23.1).model_dump_json(), encoding="utf-8")
    cli_eval_out = tmp_path / "cli_eval.json"
    cli_res = CliRunner().invoke(
        evaluate_cli_main,
        [
            "--truth",
            str(promoted_item_dir),
            "--prediction",
            str(pred_json),
            "--output",
            str(cli_eval_out),
            "--fail-on-scoring-issues",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_report = EvaluationReport.model_validate_json(
        cli_eval_out.read_text(encoding="utf-8")
    )
    assert cli_report.benchmark is not None
    assert cli_report.benchmark.split == "frontier_dev"
    assert cli_report.core_facts.micro.f1 == 1.0

    # Plan a full dev campaign and validate every generated TOML arm config
    arms = default_cost_reduction_ladder()
    plan = plan_campaign(
        dev_cohort,
        tmp_path / "dev_campaign",
        stage="frontier_dev",
        arms=arms,
        frontier_model="openai/gpt-5.4",
        cheap_model="openai/gpt-5-mini",
    )
    assert len(plan["jobs"]) == len(arms)
    for job in plan["jobs"]:
        cfg = load_settings(Path(str(job["config_path"])))
        assert "deployments" in cfg
    assert (tmp_path / "dev_campaign" / "extract.sh").exists()
    assert (tmp_path / "dev_campaign" / "score.sh").exists()

    # Write evaluation.json for each planned job and run analyze_campaign
    truth = _study(23.1)
    for job in plan["jobs"]:
        eval_path = Path(str(job["evaluation_path"]))
        eval_path.parent.mkdir(parents=True, exist_ok=True)
        cost = 1.4 if job["arm_id"] == "frontier_teacher" else 0.9
        rep = evaluate_study(truth, truth, run_efficiency=_eff(cost, 120_000))
        eval_path.write_text(rep.model_dump_json(), encoding="utf-8")

    exported = analyze_campaign(
        tmp_path / "dev_campaign" / "campaign_plan.json",
        tmp_path / "analyzed_out",
        bootstrap_samples=100,
        permutation_samples=200,
    )
    assert (exported["arm_summary"]).exists()

    # Verify lama-aesthetics Matplotlib script compiles cleanly
    py_compile.compile(
        "experiments/nature_energy/plot_perla_figures.py", doraise=True
    )


def test_run_campaign_supports_parallel_limit_and_resume(tmp_path: Path) -> None:
    import sys

    run_a = tmp_path / "runs" / "a"
    run_b = tmp_path / "runs" / "b"
    eval_a = run_a / "evaluation.json"
    eval_b = run_b / "evaluation.json"
    make_done = (
        "import json, pathlib, sys; "
        "d = pathlib.Path(sys.argv[1]); d.mkdir(parents=True, exist_ok=True); "
        "(d / 'extraction.json').write_text('{}'); "
        "(d / 'report.json').write_text(json.dumps({'status': 'complete'}))"
    )
    make_score = (
        "import pathlib, sys; "
        "p = pathlib.Path(sys.argv[1]); p.parent.mkdir(parents=True, exist_ok=True); "
        "p.write_text('{}')"
    )
    plan_path = tmp_path / "campaign_plan.json"
    plan_path.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "paper_id": "p1",
                        "arm_id": "arm1",
                        "repeat": 1,
                        "run_dir": str(run_a),
                        "evaluation_path": str(eval_a),
                        "extract": [sys.executable, "-c", make_done, str(run_a)],
                        "score": [sys.executable, "-c", make_score, str(eval_a)],
                    },
                    {
                        "paper_id": "p2",
                        "arm_id": "arm1",
                        "repeat": 1,
                        "run_dir": str(run_b),
                        "evaluation_path": str(eval_b),
                        "extract": [sys.executable, "-c", make_done, str(run_b)],
                        "score": [sys.executable, "-c", make_score, str(eval_b)],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    # 1. Pilot with limit=1 executes only the first job
    pilot = run_campaign(plan_path, phase="both", workers=1, resume=True, limit=1)
    assert pilot["steps"]["extract"]["succeeded"] == 1
    assert pilot["steps"]["score"]["succeeded"] == 1
    assert (run_a / "extraction.json").exists() and not (
        run_b / "extraction.json"
    ).exists()

    # 2. Full resumed run skips p1 and runs only p2 in parallel
    resumed = run_campaign(plan_path, phase="both", workers=2, resume=True)
    assert resumed["steps"]["extract"]["skipped"] == 1
    assert resumed["steps"]["extract"]["succeeded"] == 1
    assert resumed["steps"]["extract"]["failed"] == 0
    assert resumed["steps"]["score"]["skipped"] == 1
    assert resumed["steps"]["score"]["succeeded"] == 1
    assert (run_b / "evaluation.json").exists()
    assert (tmp_path / "run_status_both.json").exists()
