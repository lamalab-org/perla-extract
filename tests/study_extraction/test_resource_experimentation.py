"""Tests for OFAT supplement ablation, resource-level Source Data exports, cohort builder, and Tufte/Doumont plots."""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from perla_extract.study_extraction import benchmark
from perla_extract.study_extraction.artifacts import write_json_atomic
from perla_extract.study_extraction.models import (
    DeviceFamily,
    EvidenceCitation,
    IndividualDevice,
    PaperMetadata,
    PerformanceObservation,
    ReportedValue,
    StudyExtraction,
)
from perla_extract.study_extraction.run_artifacts import write_run_manifest

EVIDENCE = [EvidenceCitation(block_id="b1", quote="reported")]


def _rich_study(pce: float, voc: float = 1.15, jsc: float = 24.5, ff: float = 80.0, extra_devices: int = 0) -> StudyExtraction:
    devices = [
        IndividualDevice(
            device_id="d1",
            family_id="f1",
            label="champion",
            variant="control",
            champion_status="yes",
            selection_basis="champion",
            evidence=EVIDENCE,
        )
    ]
    obs = [
        PerformanceObservation(
            observation_id="o1",
            device_id="d1",
            measurement_type="jv_scan",
            scan_direction="reverse",
            metrics=[
                ReportedValue(name="PCE", raw_value=f"{pce}%", value_number=pce, unit="%", evidence=EVIDENCE),
                ReportedValue(name="Voc", raw_value=f"{voc} V", value_number=voc, unit="V", evidence=EVIDENCE),
                ReportedValue(name="Jsc", raw_value=f"{jsc} mA cm-2", value_number=jsc, unit="mA cm-2", evidence=EVIDENCE),
                ReportedValue(name="FF", raw_value=f"{ff}%", value_number=ff, unit="%", evidence=EVIDENCE),
            ],
            evidence=EVIDENCE,
        )
    ]
    for i in range(extra_devices):
        did = f"d{i + 2}"
        devices.append(
            IndividualDevice(
                device_id=did,
                family_id="f1",
                label=f"cell-{i + 2}",
                variant=f"var-{i + 2}",
                champion_status="no",
                selection_basis="representative",
                evidence=EVIDENCE,
            )
        )
        obs.append(
            PerformanceObservation(
                observation_id=f"o{i + 2}",
                device_id=did,
                measurement_type="jv_scan",
                scan_direction="reverse",
                metrics=[
                    ReportedValue(
                        name="PCE",
                        raw_value=f"{pce - 1.0 - i:.1f}%",
                        value_number=round(pce - 1.0 - i, 1),
                        unit="%",
                        evidence=EVIDENCE,
                    )
                ],
                evidence=EVIDENCE,
            )
        )
    return StudyExtraction(
        paper=PaperMetadata(title="Perovskite Cell", doi=None),
        device_families=[
            DeviceFamily(
                family_id="f1",
                label="control",
                variant="control",
                architecture="ITO/MeO-2PACz/PVK/C60/Ag",
                polarity="p-i-n",
                full_stack_raw="ITO/MeO-2PACz/PVK/C60/Ag",
                layers=[],
                absorbers=[],
                processing_steps=[],
                evidence=EVIDENCE,
            )
        ],
        individual_devices=devices,
        performance_observations=obs,
        population_statistics=[],
        stability_tests=[],
        unresolved_notes=[],
    )


def _load_script_module(rel_path: str, module_name: str):
    path = Path(__file__).resolve().parents[2] / rel_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_ofat_include_supplement_and_resource_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Prepare 3 papers of distinct complexity (simple, moderate, complex) with PDF + SI
    papers_cfg: list[tuple[str, Path, Path, StudyExtraction]] = []
    for idx, extra_devs in enumerate((0, 2, 5)):
        pid = f"10.1002--test.{202400 + idx}"
        pdf = tmp_path / f"{pid}.pdf"
        supp = tmp_path / f"{pid}-supp.pdf"
        pdf.write_bytes(f"%PDF-1.4 main {idx}".encode())
        supp.write_bytes(f"%PDF-1.4 supp {idx}".encode())
        papers_cfg.append((pid, pdf, supp, _rich_study(23.0 + idx, extra_devices=extra_devs)))

    teacher_dir = tmp_path / "teacher_runs"
    cohort_lines: list[str] = []
    for pid, pdf, supp, truth_study in papers_cfg:
        (teacher_dir / pid).mkdir(parents=True)
        (teacher_dir / pid / "extraction.json").write_text(
            truth_study.model_dump_json(), encoding="utf-8"
        )
        cohort_lines.extend(
            [
                "[[papers]]",
                f"paper_id = {json.dumps(pid)}",
                f"pdf = {json.dumps(str(pdf))}",
                f"supplement = {json.dumps(str(supp))}",
                "",
            ]
        )
    cohort_toml = tmp_path / "cohort.toml"
    cohort_toml.write_text("\n".join(cohort_lines), encoding="utf-8")
    empty_heldout = tmp_path / "heldout.json"
    empty_heldout.write_text(json.dumps({"papers": []}), encoding="utf-8")
    promoted = benchmark.promote_teacher_runs(
        teacher_dir,
        cohort_toml,
        tmp_path / "refs",
        heldout_manifest=empty_heldout,
        require_verified=False,
    )
    papers_block = Path(str(promoted["papers_toml"])).read_text(encoding="utf-8")

    sweep_toml = tmp_path / "ofat.toml"
    sweep_toml.write_text(
        f"""
output = "ofat_out"
baseline = "full_frontier"
repeats = 1
order_seed = 42

[extraction]
parser = "pymupdf"
include_supplement = true

[stages.default]
model = "openai/gpt-5.4"

[arms.full_frontier]
label = "Full pipeline"

[arms.no_si]
label = "− Supporting Information"
include_supplement = false

[arms.cheap_arm]
label = "Cheap model"
[arms.cheap_arm.stages.default]
model = "openai/gpt-5-mini"

{papers_block}
""",
        encoding="utf-8",
    )

    prepared = benchmark.prepare_benchmark(sweep_toml)
    supp_by_arm = {
        (job.arm_id, job.paper.paper_id): job.config.supplement
        for job in prepared.jobs
    }
    for pid, _, supp, _ in papers_cfg:
        assert supp_by_arm[("full_frontier", pid)] == supp
        assert supp_by_arm[("no_si", pid)] is None
        assert supp_by_arm[("cheap_arm", pid)] == supp

    truth_by_pid = {pid: study for pid, _, _, study in papers_cfg}

    def fake_extract(config):
        out = config.output_dir
        out.mkdir(parents=True, exist_ok=True)
        pid = out.name
        arm = out.parent.name
        truth = truth_by_pid[pid]
        if arm == "full_frontier":
            pred = truth
            cost = 1.20
            sec = 45.0
        elif arm == "no_si":
            # Slightly lower PCE on champion -> tests honest off-diagonal value_mismatch!
            base_pce = truth.performance_observations[0].metrics[0].value_number
            assert base_pce is not None
            pred = _rich_study(
                base_pce - 1.8,
                extra_devices=max(0, len(truth.individual_devices) - 1),
            )
            cost = 0.85
            sec = 32.0
        else:
            pred = truth
            cost = 0.25
            sec = 18.0
        write_json_atomic(out / "extraction.json", pred.model_dump(mode="json"))
        write_json_atomic(out / "document.json", {"blocks": []})
        write_json_atomic(
            out / "run_configuration.json",
            {
                "scientific_settings": config.scientific_settings(),
                "source_sha256": [
                    benchmark._sha256_file(p)
                    for p in (config.pdf, config.supplement)
                    if p is not None
                ],
            },
        )
        write_json_atomic(
            out / "distillation.json",
            {
                "total_blocks": 100,
                "kept_blocks": 62,
                "original_characters": 80_000,
                "kept_characters": 52_000,
                "character_reduction_pct": 35.0,
            },
        )
        report = {
            "status": "complete",
            "errors": [],
            "elapsed_seconds": sec,
            "stages": [
                {"stage": "parse", "stage_id": "s1", "status": "complete", "elapsed_seconds": sec * 0.25},
                {"stage": "read", "stage_id": "s2", "status": "complete", "elapsed_seconds": sec * 0.45},
                {"stage": "assemble", "stage_id": "s3", "status": "complete", "elapsed_seconds": sec * 0.30},
            ],
            "calls": [
                {
                    "stage": "read",
                    "cache_hit": False,
                    "usage": {"cost": cost * 0.55, "prompt_tokens": 40_000, "completion_tokens": 4_000, "total_tokens": 44_000},
                },
                {
                    "stage": "assemble",
                    "cache_hit": False,
                    "usage": {"cost": cost * 0.45, "prompt_tokens": 25_000, "completion_tokens": 6_000, "total_tokens": 31_000},
                },
            ],
            "usage": {
                "live_calls": 2,
                "cache_hits": 0,
                "prompt_tokens": 65_000,
                "completion_tokens": 10_000,
                "total_tokens": 75_000,
                "cost": cost,
            },
            "budget": {"provider_requests": 2, "cost_tracking_complete": True},
        }
        write_json_atomic(out / "report.json", report)
        write_run_manifest(out)
        return report

    monkeypatch.setattr(benchmark, "run_extraction", fake_extract)
    res = benchmark.run_benchmark(sweep_toml, workers=2, resume=True, bootstrap_samples=100)
    assert res["status"] == "complete"

    # Second resumed run must verify no_si hashes cleanly without raising!
    res2 = benchmark.run_benchmark(sweep_toml, workers=2, resume=True, bootstrap_samples=100)
    assert res2["status"] == "complete"

    analysis = res["analysis"]
    assert isinstance(analysis, dict)
    for key in (
        "arm_summary",
        "group_radar_metrics",
        "per_paper_scores",
        "per_repeat_scores",
        "error_decomposition",
        "physical_parity",
        "paper_complexity",
        "stage_efficiency",
        "distillation_summary",
    ):
        assert key in analysis and Path(analysis[key]).is_file(), f"Missing {key}"

    # Verify honest off-diagonal value_mismatch captured in physical_parity.csv
    with Path(analysis["physical_parity"]).open("r", encoding="utf-8") as handle:
        parity_rows = list(csv.DictReader(handle))
    no_si_pce = [r for r in parity_rows if r["arm_id"] == "no_si" and r["observable"] == "PCE"]
    assert any(r["match_mode"] == "value_mismatch" and abs(float(r["abs_error"]) - 1.8) < 1e-3 for r in no_si_pce)

    # Verify group-level 95% bootstrap CIs exported in group_radar_metrics.csv
    with Path(analysis["group_radar_metrics"]).open("r", encoding="utf-8") as handle:
        group_rows = list(csv.DictReader(handle))
    perf_row = next(r for r in group_rows if r["arm_id"] == "full_frontier" and r["group"] == "performance")
    assert perf_row["macro_precision_ci95_lower"] != ""
    assert perf_row["macro_recall_ci95_upper"] != ""

    # Verify complexity tiers assigned across simple / moderate / complex
    with Path(analysis["paper_complexity"]).open("r", encoding="utf-8") as handle:
        comp_rows = list(csv.DictReader(handle))
    assert {r["complexity_tier"] for r in comp_rows} == {"simple", "moderate", "complex"}


def test_tufte_doumont_plots_render_with_matplotlib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    # Generate real Source Data CSVs via a quick 3-paper benchmark run
    papers_cfg: list[tuple[str, Path, StudyExtraction]] = []
    for idx, extra_devs in enumerate((0, 2, 5)):
        pid = f"10.1002--plot.{202400 + idx}"
        pdf = tmp_path / f"{pid}.pdf"
        pdf.write_bytes(f"%PDF-1.4 plot {idx}".encode())
        papers_cfg.append((pid, pdf, _rich_study(22.0 + idx, extra_devices=extra_devs)))

    teacher_dir = tmp_path / "t_runs"
    lines: list[str] = []
    for pid, pdf, truth_study in papers_cfg:
        (teacher_dir / pid).mkdir(parents=True)
        (teacher_dir / pid / "extraction.json").write_text(
            truth_study.model_dump_json(), encoding="utf-8"
        )
        lines.extend(["[[papers]]", f"paper_id = {json.dumps(pid)}", f"pdf = {json.dumps(str(pdf))}", ""])
    cohort_toml = tmp_path / "cohort.toml"
    cohort_toml.write_text("\n".join(lines), encoding="utf-8")
    empty_heldout = tmp_path / "heldout.json"
    empty_heldout.write_text(json.dumps({"papers": []}), encoding="utf-8")
    promoted = benchmark.promote_teacher_runs(
        teacher_dir, cohort_toml, tmp_path / "refs", heldout_manifest=empty_heldout, require_verified=False
    )
    sweep_toml = tmp_path / "sweep.toml"
    sweep_toml.write_text(
        f"""
output = "out"
baseline = "full_frontier"
repeats = 1
order_seed = 42

[extraction]
parser = "pymupdf"

[stages.default]
model = "openai/gpt-5.4"

[arms.full_frontier]
label = "Full pipeline"

[arms.no_si]
label = "− Supporting Information"

[arms.cheap_arm]
label = "Cheap model"
[arms.cheap_arm.stages.default]
model = "openai/gpt-5-mini"

{Path(str(promoted["papers_toml"])).read_text(encoding="utf-8")}
""",
        encoding="utf-8",
    )
    truth_by_pid = {pid: study for pid, _, study in papers_cfg}

    def fake_extract(config):
        out = config.output_dir
        out.mkdir(parents=True, exist_ok=True)
        pid = out.name
        arm = out.parent.name
        truth = truth_by_pid[pid]
        pred = (
            _rich_study(
                (truth.performance_observations[0].metrics[0].value_number or 22.0) - 1.5,
                extra_devices=max(0, len(truth.individual_devices) - 1),
            )
            if arm == "no_si"
            else truth
        )
        cost = 1.2 if arm == "full_frontier" else (0.85 if arm == "no_si" else 0.25)
        write_json_atomic(out / "extraction.json", pred.model_dump(mode="json"))
        write_json_atomic(out / "document.json", {"blocks": []})
        write_json_atomic(out / "run_configuration.json", {"scientific_settings": config.scientific_settings()})
        write_json_atomic(
            out / "distillation.json",
            {"total_blocks": 100, "kept_blocks": 62, "original_characters": 80_000, "kept_characters": 52_000, "character_reduction_pct": 35.0},
        )
        rep = {
            "status": "complete",
            "errors": [],
            "elapsed_seconds": 30.0,
            "stages": [
                {"stage": "parse", "stage_id": "s1", "status": "complete", "elapsed_seconds": 8.0},
                {"stage": "read", "stage_id": "s2", "status": "complete", "elapsed_seconds": 14.0},
                {"stage": "assemble", "stage_id": "s3", "status": "complete", "elapsed_seconds": 8.0},
            ],
            "calls": [
                {"stage": "read", "cache_hit": False, "usage": {"cost": cost * 0.5, "prompt_tokens": 30_000, "completion_tokens": 3_000, "total_tokens": 33_000}},
                {"stage": "assemble", "cache_hit": False, "usage": {"cost": cost * 0.5, "prompt_tokens": 20_000, "completion_tokens": 5_000, "total_tokens": 25_000}},
            ],
            "usage": {"live_calls": 2, "cache_hits": 0, "prompt_tokens": 50_000, "completion_tokens": 8_000, "total_tokens": 58_000, "cost": cost},
            "budget": {"provider_requests": 2, "cost_tracking_complete": True},
        }
        write_json_atomic(out / "report.json", rep)
        write_run_manifest(out)
        return rep

    monkeypatch.setattr(benchmark, "run_extraction", fake_extract)
    res = benchmark.run_benchmark(sweep_toml, workers=2, resume=True, bootstrap_samples=100)
    analysis = res["analysis"]
    assert isinstance(analysis, dict)

    plot_mod = _load_script_module("experiments/benchmark/plot.py", "perla_plot_test")
    lama_stub = SimpleNamespace(
        TWO_COL_WIDTH=7.2,
        ylabel_top=lambda label, ax: ax.set_ylabel(label),
    )

    ab_overview = tmp_path / "ab_overview.json"
    ab_overview.write_text(
        json.dumps(
            {
                "totals": {
                    "total_votes": 42,
                    "unique_participants": 7,
                    "median_elapsed_seconds": 38.5,
                },
                "position_bias": {"binomial_p": 0.74},
                "leaderboard": [
                    {"model": "GPT-5.4 (full)", "wins": 22, "losses": 6, "ties": 2, "bradley_terry": 1140.0, "bradley_terry_ci": [1060.0, 1225.0]},
                    {"model": "GPT-5-mini", "wins": 12, "losses": 14, "ties": 2, "bradley_terry": 985.0, "bradley_terry_ci": [910.0, 1055.0]},
                    {"model": "Perovskite DB", "wins": 6, "losses": 20, "ties": 2, "bradley_terry": 875.0, "bradley_terry_ci": [790.0, 955.0]},
                ],
                "pairwise_matrix": [
                    {
                        "left_model": "GPT-5.4 (full)",
                        "right_model": "Perovskite DB",
                        "left_wins": 15,
                        "right_wins": 3,
                        "ties": 1,
                        "total_votes": 19,
                        "left_win_rate": 0.8333,
                        "left_win_rate_ci": [0.6078, 0.9416],
                    },
                    {
                        "left_model": "GPT-5.4 (full)",
                        "right_model": "GPT-5-mini",
                        "left_wins": 7,
                        "right_wins": 3,
                        "ties": 1,
                        "total_votes": 11,
                        "left_win_rate": 0.70,
                        "left_win_rate_ci": [0.3968, 0.8922],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    analysis_dir = Path(analysis["arm_summary"]).parent
    fig_dir = tmp_path / "figs"
    written = []
    written.extend(
        plot_mod.plot_fig2_physical_fidelity(
            analysis_dir / "group_radar_metrics.csv",
            analysis_dir / "physical_parity.csv",
            fig_dir,
            plt=plt,
            np=np,
            lama=lama_stub,
            focus_arm="no_si",
        )
    )
    written.extend(
        plot_mod.plot_fig3_expert_ab(
            ab_overview, fig_dir, plt=plt, np=np, lama=lama_stub
        )
    )
    written.extend(
        plot_mod.plot_fig4_cost_quality_and_ofat(
            analysis_dir / "arm_summary.csv",
            fig_dir,
            plt=plt,
            np=np,
            lama=lama_stub,
        )
    )
    written.extend(
        plot_mod.plot_ed_fig1_per_paper_and_complexity(
            analysis_dir / "arm_summary.csv",
            analysis_dir / "per_paper_scores.csv",
            analysis_dir / "paper_complexity.csv",
            fig_dir,
            plt=plt,
            np=np,
            lama=lama_stub,
        )
    )
    written.extend(
        plot_mod.plot_ed_fig2_errors_and_grounding(
            analysis_dir / "arm_summary.csv",
            analysis_dir / "error_decomposition.csv",
            fig_dir,
            plt=plt,
            np=np,
            lama=lama_stub,
        )
    )
    written.extend(
        plot_mod.plot_ed_fig3_stage_efficiency(
            analysis_dir / "stage_efficiency.csv",
            analysis_dir / "distillation_summary.csv",
            fig_dir,
            plt=plt,
            np=np,
            lama=lama_stub,
        )
    )
    assert len(written) == 18  # 6 figures x (pdf, png, svg)
    for fig_path in written:
        assert fig_path.is_file() and fig_path.stat().st_size > 0


def test_build_cohort_excludes_heldout_and_emits_valid_toml(tmp_path: Path) -> None:
    mod = _load_script_module("experiments/benchmark/build_cohort.py", "build_cohort_test")
    corpus = tmp_path / "corpus"
    # Create 2 folder-layout papers (one overlapping heldout by ID, one clean)
    for name in ("10.1002_adfm.201500335", "10.1002_adfm.202599999"):
        d = corpus / name
        d.mkdir(parents=True)
        (d / "full-text.pdf").write_bytes(f"%PDF-1.4 {name}".encode())
        (d / "supporting-information-01.pdf").write_bytes(f"%PDF-1.4 si {name}".encode())

    out_toml = tmp_path / "teacher.toml"
    mod.build(
        corpus,
        out_toml,
        count=5,
        require_supplement=True,
        min_year=None,
        only_positive_llm_label=False,
        exclude_dev=True,
    )
    prepared = benchmark.prepare_benchmark(out_toml)
    pids = [p.paper_id for p in prepared.papers]
    assert pids == ["10.1002--adfm.202599999"]
    assert prepared.papers[0].supplement is not None
    # DOI-prefix publisher inference & review exclusion guards
    assert mod._infer_publisher("10.1002--adma.202501588", {"publisher": ""}) == "Wiley"
    assert mod._infer_publisher("10.1039--d1ta01061a", {}) == "Royal Society of Chemistry"
    assert mod._is_non_experimental_review({"title": "A Review of Perovskite Interfaces", "llm_reason": "Literature review"})
    assert not mod._is_non_experimental_review({"title": "Interface Review & Study", "llm_reason": "Experimental passivation study"})


def test_audit_human_extractions_computes_iaa_and_gold_gap(tmp_path: Path) -> None:
    mod = _load_script_module(
        "experiments/benchmark/audit_human_extractions.py", "audit_human_test"
    )
    humans_dir = tmp_path / "humans"
    for ann, cells in (
        ("Alice", [{"pce": {"value": 22.0, "unit": "%"}, "voc": {"value": 1.15, "unit": "V"}, "jsc": {"value": 24.5, "unit": "mA cm^-2"}, "ff": {"value": 78.0}}]),
        ("Bob", [{"pce": {"value": 22.1, "unit": "%"}, "voc": {"value": 1.14, "unit": "V"}, "jsc": {"value": 24.4, "unit": "mA cm^-2"}, "ff": {"value": 78.5}}]),
    ):
        d = humans_dir / ann
        d.mkdir(parents=True)
        (d / "10.1000--p1.json").write_text(json.dumps({"doi": "10.1000/p1", "cells": cells}), encoding="utf-8")

    v2_dir = tmp_path / "v2" / "10.1000--p1"
    v2_dir.mkdir(parents=True)
    v2_payload = {
        "device_families": [{"family_id": "f1", "polarity": "p-i-n", "absorbers": []}],
        "individual_devices": [{"device_id": "d1", "family_id": "f1"}, {"device_id": "d2", "family_id": "f1"}],
        "performance_observations": [
            {"observation_id": "o1", "device_id": "d1", "measurement_type": "jv_scan", "scan_direction": "reverse", "metrics": [{"name": "PCE", "value_number": 22.0, "unit": "%"}, {"name": "Voc", "value_number": 1.15, "unit": "V"}, {"name": "Jsc", "value_number": 24.5, "unit": "mA cm^-2"}, {"name": "FF", "value_number": 78.0, "unit": "%"}]},
            {"observation_id": "o2", "device_id": "d2", "measurement_type": "jv_scan", "scan_direction": "reverse", "metrics": [{"name": "PCE", "value_number": 19.5, "unit": "%"}, {"name": "Voc", "value_number": 1.08, "unit": "V"}]},
        ],
        "population_statistics": [],
        "stability_tests": [],
    }
    (v2_dir / "ground_truth.json").write_text(json.dumps(v2_payload), encoding="utf-8")

    summary = mod.run_human_audit(humans_dir, tmp_path / "v2", tmp_path / "out", render_figure=False)
    assert summary["n_annotators"] == 2
    assert summary["iaa_median_f1"] == 1.0
    assert summary["overlap_v2_papers"] == 1
    assert summary["human_individual_vs_v2"]["mean_precision"] == 1.0
    assert summary["human_individual_vs_v2"]["mean_recall"] < 0.75
    assert summary["negative_data_recovery"]["perla_v2_devices"]["devices_per_paper"] == 2.0
    assert (tmp_path / "out" / "human_human_iaa_matrix.csv").is_file()
    assert (tmp_path / "out" / "human_vs_v2_gold.csv").is_file()
    assert (tmp_path / "out" / "negative_data_recovery.csv").is_file()


def test_stage_efficiency_amortizes_conditional_stages_across_all_runs(tmp_path: Path) -> None:
    from perla_extract.study_extraction import resource_exports

    run1 = tmp_path / "r1"
    run2 = tmp_path / "r2"
    run1.mkdir()
    run2.mkdir()
    # Run 1 triggers repair ($0.20, 10s); Run 2 does not trigger repair at all.
    (run1 / "report.json").write_text(
        json.dumps(
            {
                "stages": [{"stage": "assemble", "elapsed_seconds": 4.0}, {"stage": "repair", "elapsed_seconds": 10.0}],
                "calls": [
                    {"stage": "assemble", "cache_hit": False, "usage": {"cost": 0.40, "prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}},
                    {"stage": "repair", "cache_hit": False, "usage": {"cost": 0.20, "prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70}},
                ],
            }
        ),
        encoding="utf-8",
    )
    (run2 / "report.json").write_text(
        json.dumps(
            {
                "stages": [{"stage": "assemble", "elapsed_seconds": 6.0}],
                "calls": [
                    {"stage": "assemble", "cache_hit": False, "usage": {"cost": 0.60, "prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180}},
                ],
            }
        ),
        encoding="utf-8",
    )
    stage_rows, _ = resource_exports.aggregate_stage_efficiency_rows(
        [("arm", "Arm", "p1", 1, run1), ("arm", "Arm", "p2", 1, run2)]
    )
    by_stage = {r["stage"]: r for r in stage_rows}
    assert by_stage["assemble"]["mean_cost_usd"] == pytest.approx(0.50)
    # Repair amortized across ALL 2 runs ($0.20 / 2 = $0.10, 10s / 2 = 5.0s), NOT $0.20!
    assert by_stage["repair"]["run_count"] == 2
    assert by_stage["repair"]["triggered_runs"] == 1
    assert by_stage["repair"]["mean_cost_usd"] == pytest.approx(0.10)
    assert by_stage["repair"]["mean_elapsed_seconds"] == pytest.approx(5.0)


def test_plot_pv_insights_extracts_all_four_relational_tables(tmp_path: Path) -> None:
    mod = _load_script_module(
        "experiments/benchmark/plot_pv_insights.py", "pv_insights_test"
    )
    study_dir = tmp_path / "studies" / "10.1000--demo"
    study_dir.mkdir(parents=True)
    study = {
        "device_families": [
            {"family_id": "f_ctrl", "label": "Control PTAA", "polarity": "p-i-n"},
            {"family_id": "f_sam", "label": "Me-4PACz SAM buried interface", "polarity": "p-i-n"},
        ],
        "individual_devices": [
            {"device_id": "d_ctrl", "family_id": "f_ctrl", "label": "Control device", "champion_status": "no"},
            {"device_id": "d_sam", "family_id": "f_sam", "label": "SAM champion", "champion_status": "yes"},
        ],
        "performance_observations": [
            {"observation_id": "o1", "device_id": "d_ctrl", "measurement_type": "jv_scan", "scan_direction": "reverse", "metrics": [{"name": "PCE", "value_number": 22.0, "unit": "%"}, {"name": "Voc", "value_number": 1.12, "unit": "V"}]},
            {"observation_id": "o2", "device_id": "d_sam", "measurement_type": "jv_scan", "scan_direction": "reverse", "metrics": [{"name": "PCE", "value_number": 24.5, "unit": "%"}, {"name": "Voc", "value_number": 1.18, "unit": "V"}, {"name": "Jsc", "value_number": 25.6, "unit": "mA cm^-2"}]},
            {"observation_id": "o3", "device_id": "d_sam", "measurement_type": "jv_scan", "scan_direction": "forward", "metrics": [{"name": "PCE", "value_number": 24.0, "unit": "%"}]},
            {"observation_id": "o4", "device_id": "d_sam", "measurement_type": "stabilized_power_output", "scan_direction": "not_applicable", "metrics": [{"name": "PCE", "value_number": 24.1, "unit": "%"}]},
            {"observation_id": "o5", "device_id": "d_sam", "measurement_type": "eqe_integrated_current", "scan_direction": "not_applicable", "metrics": [{"name": "Jsc", "value_number": 25.0, "unit": "mA cm^-2"}]},
        ],
        "population_statistics": [
            {"population_id": "pop1", "family_id": "f_sam", "statistic_type": "mean", "sample_size": 24, "metrics": [{"name": "PCE", "value_number": 23.7, "unit": "%"}]},
            # Unlinked population and suboptimal sweep batch must NOT inflate champion gap
            {"population_id": "pop_unlinked", "family_id": None, "statistic_type": "mean", "sample_size": 10, "metrics": [{"name": "PCE", "value_number": 12.0, "unit": "%"}]},
            {"population_id": "pop_sweep_low", "family_id": "f_sam", "statistic_type": "mean", "sample_size": 10, "metrics": [{"name": "PCE", "value_number": 15.0, "unit": "%"}]},
        ],
        "stability_tests": [
            {"test_id": "st1", "family_id": "f_sam", "device_id": "d_sam", "link_status": "explicit_device_link", "checkpoints": [{"checkpoint_id": "c1", "time": {"name": "time", "value_number": 1000, "unit": "h"}, "outcomes": [{"name": "T80", "value_number": 1000, "unit": "h"}]}]},
        ],
    }
    (study_dir / "extraction.json").write_text(json.dumps(study), encoding="utf-8")

    out_dir = tmp_path / "out"
    datasets = mod.extract_pv_insights(tmp_path / "studies", out_dir)
    assert len(datasets["paired_intervention_gains"]) == 1
    assert datasets["paired_intervention_gains"][0]["delta_pce"] == 2.5
    assert len(datasets["measurement_integrity_gaps"]) == 3  # rev-fwd, jv-spo, jsc-eqe
    assert len(datasets["champion_vs_batch"]) == 1
    assert datasets["champion_vs_batch"][0]["champion_gap_pp"] == 0.8
    assert len(datasets["stability_attribution"]) == 1
    assert datasets["stability_attribution"][0]["duration_hours"] == 1000.0

    pytest.importorskip("matplotlib")
    written = mod.plot_fig5_pv_insights(datasets, out_dir)
    assert len(written) == 3
    for p in written:
        assert p.is_file() and p.stat().st_size > 0


def test_plot_ed_fig6_and_fig1_overview_render(tmp_path: Path) -> None:
    import types

    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    plot_mod = _load_script_module("experiments/benchmark/plot.py", "plot_ed6_test")
    fig1_mod = _load_script_module("experiments/benchmark/plot_fig1_and_ed1.py", "fig1_test")

    ab_json = tmp_path / "ab.json"
    ab_json.write_text(
        json.dumps(
            {
                "totals": {"raw_total_votes": 40, "total_votes": 40, "fast_votes_under_15s": 2},
                "leaderboard": [
                    {"model": "GPT-5.4", "bradley_terry": 1120.0},
                    {"model": "Human", "bradley_terry": 880.0},
                ],
                "position_bias": {
                    "a_rate": 0.525,
                    "a_rate_ci": [0.37, 0.67],
                    "binomial_p": 0.87,
                },
            }
        ),
        encoding="utf-8",
    )
    lama_stub = types.SimpleNamespace(TWO_COL_WIDTH=7.2)
    ed6_files = plot_mod.plot_ed_fig6_ab_telemetry_and_bias(
        ab_json, tmp_path / "figs", plt=plt, np=np, lama=lama_stub
    )
    assert len(ed6_files) == 3
    f1_files = fig1_mod.render_fig1_living_resource(tmp_path / "figs")
    ed1_files = fig1_mod.render_ed_fig1_method_and_schema(tmp_path / "figs")
    assert len(f1_files) == 3 and len(ed1_files) == 3
    for p in (*ed6_files, *f1_files, *ed1_files):
        assert p.is_file() and p.stat().st_size > 0


def test_all_benchmark_toml_templates_validate_strict_schema(tmp_path: Path) -> None:
    """Every shipped TOML template must pass BenchmarkSettings (extra='forbid')."""
    repo_root = Path(__file__).resolve().parents[2]
    dummy_pdf = tmp_path / "dummy.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4 dummy")
    dummy_ref = tmp_path / "ground_truth.json"
    dummy_ref.write_text(_rich_study(24.0).model_dump_json(), encoding="utf-8")

    paper_block = (
        '\n[[papers]]\n'
        'paper_id = "10.1000--dummy.2025"\n'
        f'pdf = {json.dumps(str(dummy_pdf))}\n'
        f'reference = {json.dumps(str(dummy_ref))}\n'
    )

    for rel in (
        "experiments/benchmark/ofat_ablation.toml",
        "experiments/benchmark/model_routing_sweep.toml",
        "experiments/benchmark/repeatability_10x3.toml",
    ):
        raw = (repo_root / rel).read_text(encoding="utf-8")
        rendered = tmp_path / Path(rel).name
        rendered.write_text(raw + paper_block, encoding="utf-8")
        prepared = benchmark.prepare_benchmark(rendered)
        assert len(prepared.arm_labels) >= 1, rel
        assert len(prepared.jobs) >= 1, rel
        if rel.endswith("ofat_ablation.toml"):
            by_arm = {j.arm_id: j.config for j in prepared.jobs}
            assert by_arm["full_frontier"].use_claim_ledger is True
            assert by_arm["no_claim_ledger"].use_claim_ledger is False
            assert by_arm["full_frontier"].use_refinement is True
            assert by_arm["no_refinement"].use_refinement is False
        elif rel.endswith("model_routing_sweep.toml"):
            by_arm = {j.arm_id: j.config for j in prepared.jobs}
            assert by_arm["gemini_pro_full"].deployments["default"].model.startswith("openrouter/google/")
            assert by_arm["gemini_flash_e2e"].deployments["default"].model.startswith("openrouter/google/")


def test_common_pv_normalization_and_unit_edge_cases() -> None:
    common = _load_script_module("experiments/benchmark/_common.py", "perla_common_test")

    # Thousands separator & scientific notation parsing
    assert common.to_float("1,240 h") == pytest.approx(1240.0)
    assert common.to_float("2.5e-2") == pytest.approx(0.025)
    assert common.to_float(True) is None

    # Qualified Fill Factor must match; unrelated 'concentration_factor' must NOT
    assert common.match_canonical_metric("reverse_scan_fill_factor") == "FF"
    assert common.match_canonical_metric("Fill Factor (forward)") == "FF"
    assert common.match_canonical_metric("concentration_factor") is None
    assert common.match_canonical_metric("ideality_factor") is None
    # Integrated EQE current density must match Jsc ('rate' in 'integrated' must not block it),
    # while relative deviation/discrepancy/mismatch (%) must NEVER be treated as Jsc or Voc.
    assert common.match_canonical_metric("integrated current density") == "Jsc"
    assert common.match_canonical_metric("relative deviation from corresponding JSC") is None
    assert common.match_canonical_metric("retained PCE") is None
    assert common.match_canonical_metric("remaining efficiency") is None
    assert common.match_canonical_metric("PCE peak timing") is None
    assert common.normalize_pv_metric("PCE", 80.0, "h") is None
    assert common.normalize_pv_metric("Jsc", 0.8, "%") is None
    assert common.normalize_pv_metric("Jsc", 0.05, "uA cm-2") == pytest.approx(0.00005)
    assert common.normalize_pv_metric("Jsc", 250.0, "A m-2") == pytest.approx(25.0)
    assert common.normalize_pv_metric("Jsc", 250.0, "mA") is None
    assert common.hours_from_value({"raw_value": "1000 h (ISOS-D-1)"}) == pytest.approx(1000.0)
    assert common.hours_from_value({"raw_value": "minimum 500 h"}) == pytest.approx(500.0)
    assert common.normalize_pv_metric("Voc", 2.5, "%") is None
    # Multi-value range strings with value_number=None must be skipped rather than truncated
    assert common.extract_pv_metrics(
            [
                {"name": "JEQE SC", "raw_value": "24.9 to 25.3 mA cm-2", "value_number": None, "unit": "mA cm-2"},
                {"name": "integrated current density", "raw_value": "24.81", "value_number": 24.81, "unit": "mA cm-2"},
            ]
        ) == {"Jsc": pytest.approx(24.81)}

    # Split plot.py modules must import cleanly without matplotlib installed
    plot_mod = _load_script_module("experiments/benchmark/plot.py", "perla_plot_import_test")
    for fn_name in (
        "plot_fig2_physical_fidelity",
        "plot_fig3_expert_ab",
        "plot_fig4_cost_quality_and_ofat",
        "plot_ed_fig1_per_paper_and_complexity",
        "plot_ed_fig2_errors_and_grounding",
        "plot_ed_fig2_teacher_and_repeatability",
        "plot_ed_fig3_stage_efficiency",
        "plot_ed_fig6_ab_telemetry_and_bias",
    ):
        assert callable(getattr(plot_mod, fn_name))

    # Dead/low-efficiency cells (bare PCE <= 1.0) must NOT be rescaled x100 to 50-80%!
    assert common.normalize_pv_metric("PCE", 0.8, "") == pytest.approx(0.8)
    assert common.normalize_pv_metric("PCE", 0.8, "%") == pytest.approx(0.8)
    assert common.normalize_pv_metric("PCE", 0.24, "fraction") == pytest.approx(24.0)
    # Multi-cell modules (>10 V with explicit V) must NOT be divided by 1000 as mV
    assert common.normalize_pv_metric("Voc", 12.4, "V") == pytest.approx(12.4)
    assert common.normalize_pv_metric("Voc", 1180.0, "mV") == pytest.approx(1.18)

    # Temperature parser must reject annealing_time/speed and require explicit C/K unit
    assert common.temp_c_from_value({"name": "annealing_time", "value_number": 30, "unit": "min"}) is None
    assert common.temp_c_from_value({"name": "spin_speed", "value_number": 3000, "unit": "rpm"}) is None
    assert common.temp_c_from_value({"name": "temperature", "value_number": 100, "unit": "°C"}) == pytest.approx(100.0)
    assert common.temp_c_from_value({"name": "temperature", "value_number": 373.15, "unit": "K"}) == pytest.approx(100.0)

    # Area parser must reject um2/nm2
    assert common.area_cm2_from_value({"name": "active_area", "value_number": 100, "unit": "um2"}) is None
    assert common.area_cm2_from_value({"name": "active_area", "value_number": 9.0, "unit": "mm^2"}) == pytest.approx(0.09)

    # Rühle 2016 SQ Voc deficit check at 1.55 eV (~0.27-0.30 V)
    sq_def = common.sq_voc_deficit(1.55)
    assert 0.25 < sq_def < 0.32


def test_pv_insights_scientific_invariants(tmp_path: Path) -> None:
    mod = _load_script_module("experiments/benchmark/plot_pv_insights.py", "pv_invariants_test")
    study_dir = tmp_path / "studies" / "10.1000--invariants.2024"
    study_dir.mkdir(parents=True)
    study = {
        "device_families": [
            {
                "family_id": "f_tandem",
                "label": "Perovskite/Si 2T tandem",
                "polarity": "tandem",
                "absorbers": [
                    {"formula": "FA0.8Cs0.2Pb(I0.8Br0.2)3", "properties": [{"name": "bandgap", "value_number": 1.68, "unit": "eV"}]},
                    {"formula": "Si", "properties": [{"name": "bandgap", "value_number": 1.12, "unit": "eV"}]},
                ],
                "layers": [
                    {"layer_id": "l_etl", "role": "etl", "material": "TiO2"},
                    {"layer_id": "l_abs", "role": "absorber", "material": "Perovskite"},
                ],
                "processing_steps": [
                    # Non-absorber 500 C TiO2 sintering must be excluded from absorber annealing corridors
                    {"step_id": "s1", "target_layer_ids": ["l_etl"], "operation": "annealing", "conditions": [{"name": "temperature", "value_number": 500, "unit": "°C"}, {"name": "duration", "value_number": 30, "unit": "min"}]},
                    {"step_id": "s2", "target_layer_ids": ["l_abs"], "operation": "annealing", "conditions": [{"name": "temperature", "value_number": 100, "unit": "°C"}, {"name": "duration", "value_number": 20, "unit": "min"}]},
                ],
            }
        ],
        "individual_devices": [
            {"device_id": "d_t", "family_id": "f_tandem", "label": "2T champion", "champion_status": "yes"},
        ],
        "performance_observations": [
            {"observation_id": "o1", "device_id": "d_t", "measurement_type": "jv_scan", "scan_direction": "reverse", "metrics": [{"name": "PCE", "value_number": 31.2, "unit": "%"}, {"name": "Voc", "value_number": 1.92, "unit": "V"}]},
        ],
        "population_statistics": [],
        "stability_tests": [
            # Test with checkpoint time (500 h) and T90 only -> explicit_t80_hours must be empty, protocol 'Unreported protocol'
            {"test_id": "st_chk", "family_id": "f_tandem", "device_id": "d_t", "link_status": "explicit_device_link", "checkpoints": [{"checkpoint_id": "c1", "time": {"name": "time", "value_number": 500, "unit": "h"}, "outcomes": [{"name": "T90", "value_number": 420, "unit": "h"}]}]},
        ],
    }
    (study_dir / "extraction.json").write_text(json.dumps(study), encoding="utf-8")

    out_dir = tmp_path / "out"
    ds = mod.extract_pv_insights(tmp_path / "studies", out_dir)
    ext = mod.extract_scientific_extended_datasets(tmp_path / "studies", out_dir)
    # Tandem must enter tandem_subcell_pairs and have blank single-junction voc_deficit_v
    assert len(ext["tandem_subcell_pairs"]) == 1
    assert ext["tandem_subcell_pairs"][0]["eg_bottom_ev"] == pytest.approx(1.12)
    assert ext["tandem_subcell_pairs"][0]["eg_top_ev"] == pytest.approx(1.68)
    assert ext["pv_bandgap_voc_ff"][0]["polarity"] == "tandem"
    assert ext["pv_bandgap_voc_ff"][0]["voc_deficit_v"] == ""
    # Only absorber annealing (100 C, 20 min) enters annealing_corridors; 500 C TiO2 sintering excluded
    assert len(ext["annealing_corridors"]) == 1
    assert ext["annealing_corridors"][0]["temp_c"] == pytest.approx(100.0)
    # T90 must NOT be mislabeled as explicit T80; blank conditions -> Unreported protocol
    assert ds["stability_attribution"][0]["is_explicit_t80"] == 0
    assert ds["stability_attribution"][0]["duration_hours"] == pytest.approx(500.0)
    assert ext["isos_stability_regimes"][0]["isos_regime"] == "Unreported protocol"


def test_plot_ed_fig2_repeatability_anova_renders(tmp_path: Path) -> None:
    import types

    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    plot_mod = _load_script_module("experiments/benchmark/plot.py", "plot_ed2_test")
    rep_dir = tmp_path / "rep_analysis"
    rep_dir.mkdir()
    with (rep_dir / "per_repeat_scores.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["arm_id", "arm_label", "paper_id", "repeat", "core_macro_f1", "core_micro_f1"],
        )
        writer.writeheader()
        for pid, base in (("p1", 0.90), ("p2", 0.80), ("p3", 0.72)):
            for r, delta in ((1, 0.0), (2, 0.01), (3, -0.01)):
                writer.writerow(
                    {
                        "arm_id": "full_frontier",
                        "arm_label": "Full",
                        "paper_id": pid,
                        "repeat": r,
                        "core_macro_f1": round(base + delta, 4),
                        "core_micro_f1": round(base + delta, 4),
                    }
                )
    lama_stub = types.SimpleNamespace(TWO_COL_WIDTH=7.2)
    written = plot_mod.plot_ed_fig2_teacher_and_repeatability(
        tmp_path / "figs",
        repeatability_scores_csv=rep_dir / "per_repeat_scores.csv",
        plt=plt,
        np=np,
        lama=lama_stub,
    )
    assert len(written) == 3
    for p in written:
        assert p.is_file() and p.stat().st_size > 0


def test_pv_insights_classification_certified_and_stability_regressions(tmp_path: Path) -> None:
    """Guard against red-team findings in _is_control_label, _classify_isos, encapsulation,
    certified PCE plotting, and Fig. 5d stability attribution confound."""

    mod = _load_script_module("experiments/benchmark/plot_pv_insights.py", "pv_reg_test")

    # 1. _is_control_label must not classify environment/encapsulation phrases as controls
    assert mod._is_control_label("BHC-treated cell without air exposure") is False
    assert mod._is_control_label("OAI-passivated device without encapsulation") is False
    assert mod._is_control_label("Device w/o hysteresis") is False
    assert mod._is_control_label("Device without OAI passivation") is True
    assert mod._is_control_label("Control device") is True

    # 2. _classify_isos must not mistake 60% RH for 60 C heat stress, and _is_encapsulated must respect negation
    assert mod._classify_isos("1-sun MPP tracking at 25 C, 60% RH") == "ISOS-L-1 (1-sun MPP)"
    assert mod._classify_isos("1-sun MPP tracking at 65 °C in N2") == "ISOS-L-2/3 (light+heat)"
    assert mod._classify_isos("dark storage 85 °C / 85% RH") == "ISOS-D-2/3 (heat/RH)"
    assert mod._is_encapsulated("aged without encapsulation in ambient air") is False
    assert mod._is_encapsulated("non-encapsulated device under 1 sun") is False
    assert mod._is_encapsulated("unencapsulated control cell") is False
    assert mod._is_encapsulated("glass-encapsulated device in air") is True

    # 3. Certified diamond must plot actual certified PCE (24.6%), not higher uncertified lab PCE (25.3%),
    #    and stability_attribution must retain device-linked tests without direct JV metrics while keeping
    #    study_best_pce unconfounded across tiers.
    study_dir = tmp_path / "studies" / "10.1000--reg-test"
    study_dir.mkdir(parents=True)
    study_payload = {
        "device_families": [{"family_id": "F1", "label": "OAI", "polarity": "p-i-n", "layers": [], "absorbers": [], "processing_steps": []}],
        "individual_devices": [
            {"device_id": "D_cert", "family_id": "F1", "label": "Champion"},
            {"device_id": "D_stab_only", "family_id": "F1", "label": "Aging cell"},
        ],
        "performance_observations": [
            {
                "observation_id": "O_lab",
                "device_id": "D_cert",
                "measurement_type": "jv_scan",
                "metrics": [{"name": "PCE", "raw_value": "25.3%", "value_number": 25.3, "unit": "%"}],
                "measurement_conditions": [{"name": "active area", "raw_value": "0.09 cm2", "value_number": 0.09, "unit": "cm2"}],
            },
            {
                "observation_id": "O_cert",
                "device_id": "D_cert",
                "measurement_type": "certified_measurement",
                "metrics": [{"name": "PCE", "raw_value": "24.6%", "value_number": 24.6, "unit": "%"}],
                "measurement_conditions": [{"name": "aperture area", "raw_value": "0.08 cm2", "value_number": 0.08, "unit": "cm2"}],
            },
        ],
        "population_statistics": [],
        "stability_tests": [
            {
                "test_id": "S1",
                "device_id": "D_stab_only",
                "family_id": None,
                "link_status": "explicit_device_link",
                "conditions": [{"name": "encapsulation", "raw_value": "without encapsulation"}],
                "checkpoints": [{"time": {"name": "time", "raw_value": "1200 h", "value_number": 1200, "unit": "h"}, "outcomes": []}],
            },
            {
                "test_id": "S2",
                "device_id": None,
                "family_id": None,
                "link_status": "stability_specimen_only",
                "conditions": [{"name": "ambient", "raw_value": "1-sun MPP at 25 C, 60% RH, encapsulated"}],
                "checkpoints": [{"time": {"name": "time", "raw_value": "600 h", "value_number": 600, "unit": "h"}, "outcomes": []}],
            },
        ],
    }
    (study_dir / "extraction.json").write_text(json.dumps(study_payload), encoding="utf-8")
    out_dir = tmp_path / "out"
    ds = mod.extract_pv_insights(tmp_path / "studies", out_dir)
    ext = mod.extract_scientific_extended_datasets(tmp_path / "studies", out_dir)

    # Certified area row uses certified PCE (24.6) and certified aperture area (0.08)
    assert len(ext["active_area_scaling"]) == 1
    assert ext["active_area_scaling"][0]["is_certified"] == 1
    assert ext["active_area_scaling"][0]["champion_pce"] == pytest.approx(24.6)
    assert ext["active_area_scaling"][0]["active_area_cm2"] == pytest.approx(0.08)

    # Both stability tests retained (including D_stab_only with no JV) with consistent study_best_pce
    assert len(ds["stability_attribution"]) == 2
    by_tid = {r["test_id"]: r for r in ds["stability_attribution"]}
    assert by_tid["S1"]["study_best_pce"] == pytest.approx(25.3)
    assert by_tid["S1"]["linked_pce"] == ""
    assert by_tid["S2"]["study_best_pce"] == pytest.approx(25.3)
    assert by_tid["S2"]["linked_pce"] == ""

    # Encapsulation & ISOS regimes parsed accurately
    isos_by_tid = {r["test_id"]: r for r in ext["isos_stability_regimes"]}
    assert isos_by_tid["S1"]["encapsulated"] == 0
    assert isos_by_tid["S2"]["encapsulated"] == 1
    assert isos_by_tid["S2"]["isos_regime"] == "ISOS-L-1 (1-sun MPP)"

