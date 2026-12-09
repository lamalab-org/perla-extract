"""Tests for paired multi-arm comparison and TOML-driven in-process benchmarking."""

import json
import py_compile
from pathlib import Path

import pytest
from click.testing import CliRunner

from perla_extract.study_extraction import benchmark
from perla_extract.study_extraction.artifacts import write_json_atomic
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
from perla_extract.study_extraction.run_artifacts import write_run_manifest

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
        "gpt54_2pass": {},
        "hybrid_reader": {},
        "weak_arm": {},
    }
    for idx in range(6):
        pid = f"paper-{idx}"
        arm_reports["gpt54_2pass"][pid] = [
            evaluate_study(truth, truth, run_efficiency=_eff(1.50, 180_000)),
            evaluate_study(truth, truth, run_efficiency=_eff(1.50, 180_000)),
        ]
        arm_reports["hybrid_reader"][pid] = [
            evaluate_study(truth, truth, run_efficiency=_eff(0.30, 85_000)),
            evaluate_study(truth, truth, run_efficiency=_eff(0.30, 85_000)),
        ]
        arm_reports["weak_arm"][pid] = [
            evaluate_study(truth, wrong, run_efficiency=_eff(0.10, 60_000)),
            evaluate_study(truth, wrong, run_efficiency=_eff(0.10, 60_000)),
        ]

    result = compare_arms(
        arm_reports,
        baseline_arm_id="gpt54_2pass",
        arm_labels={
            "gpt54_2pass": "GPT-5.4 (2-pass)",
            "hybrid_reader": "Hybrid Reader",
            "weak_arm": "Weak Arm",
        },
        margin_macro_f1=0.01,
        bootstrap_samples=500,
        permutation_samples=1000,
        seed=7,
    )
    by_id = {arm.arm_id: arm for arm in result.arms}
    assert by_id["gpt54_2pass"].non_inferiority_verdict == "baseline"
    assert by_id["hybrid_reader"].non_inferiority_verdict == "pass"
    assert by_id["hybrid_reader"].pareto_optimal is True
    assert by_id["gpt54_2pass"].pareto_optimal is False
    assert by_id["hybrid_reader"].cost_reduction_pct == pytest.approx(80.0)
    assert by_id["weak_arm"].non_inferiority_verdict == "fail"
    weak_err = by_id["weak_arm"].error_decomposition
    assert weak_err.missing_or_value_errors == 6
    assert (
        weak_err.strict_matched
        + weak_err.attribution_only_errors
        + weak_err.missing_or_value_errors
        == weak_err.truth_facts
    )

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
    assert inc_arm.observed_mean_cost_usd == pytest.approx(0.05)
    assert inc_arm.pareto_optimal is False

    written = export_source_data(result, tmp_path / "source_data")
    assert {
        "comparison_report",
        "arm_summary",
        "group_radar_metrics",
        "per_paper_scores",
        "paired_deltas",
        "error_decomposition",
        "important_field_scores",
    } <= set(written)
    for path in written.values():
        assert path.exists() and path.stat().st_size > 0
    # Verify important-field and core PV4 metrics are populated on the baseline arm
    base_arm = by_id["gpt54_2pass"]
    assert base_arm.important_fields_strict_f1 == pytest.approx(1.0)
    assert base_arm.important_fields_recovery_f1 == pytest.approx(1.0)
    assert base_arm.pv_metrics_strict_f1 == pytest.approx(1.0)
    assert base_arm.pv_metrics_recovery_f1 == pytest.approx(1.0)
    assert any(item.field_key == "measurement:pce" for item in base_arm.important_fields)


def test_toml_benchmark_promote_teacher_and_inprocess_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_a = tmp_path / "dev_paper_a.pdf"
    pdf_a.write_bytes(b"%PDF-1.4 dev paper a")
    teacher_runs = tmp_path / "teacher_runs"
    (teacher_runs / "dev-paper-a").mkdir(parents=True)
    (teacher_runs / "dev-paper-a" / "extraction.json").write_text(
        _study(23.1).model_dump_json(), encoding="utf-8"
    )
    cohort_toml = tmp_path / "raw_dev.toml"
    cohort_toml.write_text(
        f'[[papers]]\npaper_id = "dev-paper-a"\npdf = {json.dumps(pdf_a.name)}\n',
        encoding="utf-8",
    )

    # Leakage guard rejects overlap with the held-out human test manifest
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
    with pytest.raises(ValueError, match="overlaps with the held-out human test set"):
        benchmark.promote_teacher_runs(
            teacher_runs,
            cohort_toml,
            tmp_path / "blocked_dev",
            heldout_manifest=fake_manifest,
            require_verified=False,
        )

    # Promote with a disjoint held-out set and verify perla-evaluate accepts it strictly
    empty_manifest = tmp_path / "empty_test.json"
    empty_manifest.write_text(json.dumps({"papers": []}), encoding="utf-8")
    summary = benchmark.promote_teacher_runs(
        teacher_runs,
        cohort_toml,
        tmp_path / "teacher_dev",
        heldout_manifest=empty_manifest,
        require_verified=False,
    )
    assert summary["paper_count"] == 1
    papers_toml = Path(str(summary["papers_toml"]))
    assert papers_toml.is_file()

    promoted_dir = tmp_path / "teacher_dev" / "dev-paper-a"
    pred_json = tmp_path / "pred.json"
    pred_json.write_text(_study(23.1).model_dump_json(), encoding="utf-8")
    cli_eval_out = tmp_path / "cli_eval.json"
    cli_res = CliRunner().invoke(
        evaluate_cli_main,
        [
            "--truth",
            str(promoted_dir),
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
    assert cli_report.benchmark.split == "teacher_dev"
    assert cli_report.core_facts.micro.f1 == 1.0

    # Write ONE TOML multi-arm sweep with explicit model/stage configs (zero JSON plans!)
    sweep_toml = tmp_path / "sweep.toml"
    sweep_toml.write_text(
        f"""
output = "sweep_out"
baseline = "gpt54_2pass"
repeats = 1
order_seed = 7

[extraction]
parser = "pymupdf"

[stages.default]
model = "openai/gpt-5.4"

[arms.gpt54_2pass]
label = "GPT-5.4 (2-pass)"
claim_recall_passes = 2
distill_backmatter = false

[arms.hybrid_reader]
label = "GPT-5-mini Reader + GPT-5.4 Asm."
claim_recall_passes = 1
distill_backmatter = true
adaptive_refinement = true

[arms.hybrid_reader.stages.read]
model = "openai/gpt-5-mini"

{papers_toml.read_text(encoding="utf-8")}
""",
        encoding="utf-8",
    )

    # 1. Check via Cyclopts CLI without invoking any model
    called_configs: list[object] = []

    def fake_extract(config):
        called_configs.append(config)
        out = config.output_dir
        out.mkdir(parents=True, exist_ok=True)
        cost = 1.4 if "gpt54_2pass" in str(out) else 0.45
        write_json_atomic(out / "extraction.json", _study(23.1).model_dump(mode="json"))
        write_json_atomic(out / "document.json", {"blocks": []})
        write_json_atomic(
            out / "run_configuration.json",
            {"scientific_settings": config.scientific_settings()},
        )
        report = {
            "status": "complete",
            "errors": [],
            "elapsed_seconds": 12.0,
            "usage": {
                "live_calls": 3,
                "cache_hits": 0,
                "prompt_tokens": 80_000,
                "completion_tokens": 10_000,
                "total_tokens": 90_000,
                "cost": cost,
            },
            "budget": {"provider_requests": 3, "cost_tracking_complete": True},
        }
        write_json_atomic(out / "report.json", report)
        write_run_manifest(out)
        return report

    monkeypatch.setattr(benchmark, "run_extraction", fake_extract)

    benchmark.app(
        ["run", str(sweep_toml), "--check"],
        result_action="return_value",
        exit_on_error=False,
    )
    assert called_configs == []

    # 2. Pilot with --limit 1 runs exactly 1 job
    pilot = benchmark.run_benchmark(sweep_toml, workers=1, resume=True, limit=1)
    assert pilot["status"] == "complete"
    assert pilot["total_jobs"] == 1
    assert len(called_configs) == 1

    # 3. Full resumed run skips the completed pilot job, finishes the 2nd arm, and exports CSVs
    full = benchmark.run_benchmark(
        sweep_toml, workers=2, resume=True, bootstrap_samples=100
    )
    assert full["status"] == "complete"
    assert len(called_configs) == 2
    assert Path(str(full["analysis"]["arm_summary"])).is_file()

    # Verify Cyclopts plotting & offline audit scripts compile cleanly
    py_compile.compile("experiments/benchmark/plot.py", doraise=True)
    py_compile.compile("experiments/benchmark/offline_audit.py", doraise=True)


def test_observed_cost_excludes_incomplete_zero_runs_and_tracks_tokens():
    from perla_extract.study_extraction.evaluation import RunEfficiency, evaluate_study
    from perla_extract.study_extraction.multi_arm_comparison import compare_arms
    from tests.study_extraction.test_evaluation import study

    truth = study()
    pred = truth.model_copy(deep=True)
    eff_complete = RunEfficiency(
        status="complete",
        live_calls=2,
        cache_hits=0,
        prompt_tokens=1000,
        completion_tokens=200,
        total_tokens=1200,
        cost_usd=0.20,
        provider_requests=2,
        cost_tracking_complete=True,
        token_tracking_complete=True,
        elapsed_seconds=5.0,
    )
    eff_incomplete_zero = RunEfficiency(
        status="complete",
        live_calls=2,
        cache_hits=0,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        cost_usd=0.0,
        provider_requests=2,
        cost_tracking_complete=False,
        token_tracking_complete=False,
        elapsed_seconds=4.0,
    )
    r_base_1 = evaluate_study(truth, pred, run_efficiency=eff_complete)
    r_base_2 = evaluate_study(truth, pred, run_efficiency=eff_complete)
    r_cand_1 = evaluate_study(truth, pred, run_efficiency=eff_complete)
    r_cand_2 = evaluate_study(truth, pred, run_efficiency=eff_incomplete_zero)

    report = compare_arms(
        {
            "base": {"p1": [r_base_1], "p2": [r_base_2]},
            "cand": {"p1": [r_cand_1], "p2": [r_cand_2]},
        },
        baseline_arm_id="base",
        bootstrap_samples=50,
        permutation_samples=50,
    )
    cand = next(a for a in report.arms if a.arm_id == "cand")
    assert cand.cost_tracking_complete is False
    assert cand.mean_cost_usd is None
    # $0.00 incomplete run must NOT dilute observed_mean_cost_usd down to $0.10
    assert cand.observed_mean_cost_usd == pytest.approx(0.20)
    assert cand.token_tracking_complete is False
    assert cand.mean_total_tokens is None

