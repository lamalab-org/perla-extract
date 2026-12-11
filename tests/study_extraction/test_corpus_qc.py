"""Unit tests for live corpus monitoring, scientific QC audits, drift checks, and HTML/CSV export."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from click.testing import CliRunner

from perla_extract.study_extraction.corpus_qc import (
    QCThresholds,
    export_audit_sample_csv,
    format_qc_terminal_summary,
    inspect_extraction_qc,
    render_qc_html,
    run_corpus_qc,
)
from perla_extract.study_extraction.corpus_runner import main as corpus_cli
from perla_extract.study_extraction.corpus_store import CorpusStore
from perla_extract.study_extraction.preflight import PreflightRecord


def _write_extraction(
    run_dir: Path,
    *,
    pce: float = 24.5,
    voc: float = 1.18,
    jsc: float = 25.0,
    ff: float = 83.0,
    empty: bool = False,
    with_stability: bool = True,
    architecture: str = "inverted p-i-n",
    citation_repairs: int = 1,
) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    obs = (
        []
        if empty
        else [
            {
                "observation_id": "obs_1",
                "metrics": [
                    {"name": "PCE", "value_number": pce, "unit": "%"},
                    {"name": "Voc", "value_number": voc, "unit": "V"},
                    {"name": "Jsc", "value_number": jsc, "unit": "mA/cm2"},
                    {"name": "FF", "value_number": ff, "unit": "%"},
                ],
            }
        ]
    )
    payload = {
        "paper": {"title": "Demo Perovskite Study"},
        "device_families": [{"family_id": "f1", "architecture": architecture}],
        "individual_devices": [{"device_id": "d1"}],
        "performance_observations": obs,
        "population_statistics": [],
        "stability_tests": [{"test_id": "s1"}] if with_stability else [],
        "unresolved_notes": [],
    }
    (run_dir / "extraction.json").write_text(json.dumps(payload), encoding="utf-8")
    (run_dir / "report.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "citation_repair_count": citation_repairs,
                "conservative_removal_count": 0,
            }
        ),
        encoding="utf-8",
    )
    return run_dir


def _make_record(
    tmp_path: Path,
    paper_id: str,
    *,
    publisher: str = "Nature Portfolio",
    status: str = "preflight_ok",
    si_match_status: str = "verified_doi",
    quarantine_reason: str | None = None,
) -> PreflightRecord:
    return PreflightRecord(
        paper_id=paper_id,
        doi=paper_id.replace("--", "/"),
        main_pdf=tmp_path / f"{paper_id}.pdf",
        main_sha256=f"sha_{paper_id}",
        main_pages=10,
        supplement_pdfs=(),
        merged_supplement_pdf=None,
        supplement_sha256=None,
        si_match_status=si_match_status,  # type: ignore[arg-type]
        si_match_score=1.0 if si_match_status.startswith("verified_") else 0.0,
        title_fingerprint=f"fp_{paper_id}",
        publisher=publisher,
        status=status,  # type: ignore[arg-type]
        quarantine_reason=quarantine_reason,
    )


def test_inspect_extraction_qc_flags_unphysical_and_respects_tandem_bounds(
    tmp_path: Path,
) -> None:
    # Single-junction PCE=42% & Voc=3.1V -> flagged as unphysical
    bad_dir = _write_extraction(
        tmp_path / "bad_sj", pce=42.0, voc=3.1, jsc=55.0, ff=99.0
    )
    qc_bad = inspect_extraction_qc(bad_dir)
    assert qc_bad["extraction_exists"] is True
    assert not qc_bad["empty_extraction"]
    flagged_metrics = {f["metric"] for f in qc_bad["unphysical_flags"]}
    assert flagged_metrics == {"PCE", "Voc", "Jsc", "FF"}

    # Tandem 2-terminal device with PCE=33.5%, Voc=2.05V -> physically valid!
    tandem_dir = _write_extraction(
        tmp_path / "tandem",
        pce=33.5,
        voc=2.05,
        jsc=19.8,
        ff=82.5,
        architecture="perovskite/silicon 2-terminal tandem",
    )
    qc_tandem = inspect_extraction_qc(tandem_dir)
    assert qc_tandem["unphysical_flags"] == []

    # Empty extraction (0 observations, 0 pop stats) -> flagged
    empty_dir = _write_extraction(tmp_path / "empty", empty=True, with_stability=False)
    qc_empty = inspect_extraction_qc(empty_dir)
    assert qc_empty["empty_extraction"] is True
    assert qc_empty["n_stability_tests"] == 0


def test_corpus_qc_healthy_drift_audit_sample_and_exports(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus.sqlite")
    recs = []
    publishers = ["Nature Portfolio", "Elsevier", "Wiley", "ACS"]
    for i in range(12):
        pub = publishers[i % len(publishers)]
        recs.append(_make_record(tmp_path, f"10.1038--p{i:02d}", publisher=pub))
    store.upsert_preflight(recs)

    for i in range(12):
        pid = f"10.1038--p{i:02d}"
        rdir = _write_extraction(
            tmp_path / "runs" / pid,
            pce=24.5,
            voc=1.18,
            jsc=25.0,
            ff=83.0,
            with_stability=(i % 2 == 0),
        )
        store.update_paper(
            pid,
            status="verified",
            add_cost_usd=0.04,
            validation_issues=0,
            physics_max_err_pp=0.03 + 0.01 * (i % 4),
            run_dir=rdir,
        )

    report = run_corpus_qc(store, audit_sample_size=8, audit_seed=42, budget_usd=50.0)
    assert report["overall_health"] == "healthy"
    assert report["alerts"] == []
    ops = report["operations"]
    assert ops["completed_papers"] == 12
    assert ops["completion_pct"] == pytest.approx(100.0)
    assert ops["total_cost_usd"] == pytest.approx(0.48)

    sci = report["scientific_qc"]
    assert sci["inspected_extractions"] == 12
    assert sci["zero_issue_rate"] == pytest.approx(1.0)
    assert sci["physics_pass_rate"] == pytest.approx(1.0)
    assert sci["stability_yield_rate"] == pytest.approx(0.5)
    assert sci["rolling_drift"] is not None
    assert sci["rolling_drift"]["window_size"] == 6

    # Stratified audit sample covers all 4 publishers deterministically
    sample = report["audit_sample"]
    assert len(sample) == 8
    assert {s["publisher"] for s in sample} == set(publishers)
    report2 = run_corpus_qc(store, audit_sample_size=8, audit_seed=42, budget_usd=50.0)
    assert [s["paper_id"] for s in report2["audit_sample"]] == [
        s["paper_id"] for s in sample
    ]

    # Export CSV & HTML & terminal summary
    csv_path = tmp_path / "audit.csv"
    export_audit_sample_csv(sample, csv_path)
    with csv_path.open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 8
    assert "expert_verdict" in rows[0] and rows[0]["expert_verdict"] == ""

    html_doc = render_qc_html(report, auto_refresh_seconds=60)
    assert "PERLA Production Corpus Monitor" in html_doc
    assert 'http-equiv="refresh" content="60"' in html_doc
    assert "Nature Portfolio" in html_doc

    digest = format_qc_terminal_summary(report)
    assert "HEALTHY" in digest and "12/12" in digest


def test_corpus_qc_triggers_alerts_on_stalled_batch_publisher_quarantine_and_outliers(
    tmp_path: Path,
) -> None:
    store = CorpusStore(tmp_path / "corpus.sqlite")
    recs = []
    # 6 Elsevier papers, 4 quarantined -> triggers publisher_quarantine_spike (>30%)
    for i in range(6):
        recs.append(
            _make_record(
                tmp_path,
                f"10.1016--els-{i}",
                publisher="Elsevier",
                status="quarantined" if i < 4 else "preflight_ok",
                si_match_status="mismatch_quarantined" if i < 4 else "verified_doi",
                quarantine_reason="paywall stub" if i < 4 else None,
            )
        )
    # 10 Nature papers: 8 completed (2 with bad physics + unphysical PCE, 2 empty), 2 failed
    for i in range(10):
        recs.append(
            _make_record(tmp_path, f"10.1038--nat-{i}", publisher="Nature Portfolio")
        )
    store.upsert_preflight(recs)

    for i in range(8):
        pid = f"10.1038--nat-{i}"
        if i < 2:
            rdir = _write_extraction(
                tmp_path / "runs" / pid, pce=44.0, voc=1.1, jsc=25.0, ff=80.0
            )
            store.update_paper(
                pid,
                status="escalated",
                tier="escalated",
                add_cost_usd=0.30,
                validation_issues=2,
                physics_max_err_pp=12.5,
                run_dir=rdir,
            )
        elif i < 4:
            rdir = _write_extraction(tmp_path / "runs" / pid, empty=True)
            store.update_paper(
                pid,
                status="verified",
                add_cost_usd=0.04,
                validation_issues=0,
                physics_max_err_pp=None,
                run_dir=rdir,
            )
        else:
            rdir = _write_extraction(tmp_path / "runs" / pid)
            store.update_paper(
                pid,
                status="verified",
                add_cost_usd=0.04,
                validation_issues=0,
                physics_max_err_pp=0.05,
                run_dir=rdir,
            )
    for i in (8, 9):
        store.update_paper(
            f"10.1038--nat-{i}",
            status="failed",
            error_class="pipeline_error",
            last_error="assembly failed",
        )

    # Register an active OpenAI batch that is 20 hours old -> triggers critical stalled_openai_batch!
    store.register_batch(
        batch_id="batch_stalled_001",
        wave=2,
        tier="primary",
        model="gpt-5.6-luna",
        jsonl_path=tmp_path / "w2.jsonl",
        input_file_id="file_1",
        items=[
            {
                "custom_id": "c1",
                "paper_id": "10.1016--els-4",
                "cache_key": "ck1",
                "cache_path": str(tmp_path / "ck1.json"),
                "slug": "assemble",
                "stage": "assemble",
            }
        ],
    )
    future_now = datetime.now(timezone.utc) + timedelta(hours=20)
    report = run_corpus_qc(
        store,
        audit_sample_size=5,
        budget_usd=0.50,
        thresholds=QCThresholds(min_completed_for_rate_alerts=5),
        now=future_now,
    )
    assert report["overall_health"] == "critical"
    alert_codes = {a["code"] for a in report["alerts"]}
    assert "stalled_openai_batch" in alert_codes
    assert "publisher_quarantine_spike" in alert_codes
    assert "physics_consistency_drift" in alert_codes
    assert "empty_extraction_spike" in alert_codes
    assert "unphysical_values_spike" in alert_codes
    assert "projected_budget_overrun" in alert_codes
    assert len(report["diagnostics"]["worst_physics_outliers"]) == 2

    # High-risk papers are prioritized in the stratified audit sample
    strata = [s["stratum"] for s in report["audit_sample"]]
    assert "high_risk_edge_case" in strata

    # Verify CLI `perla-corpus qc` writes JSON/HTML/CSV and honors --fail-on-alert
    runner = CliRunner()
    res = runner.invoke(
        corpus_cli,
        [
            "qc",
            "--db",
            str(tmp_path / "corpus.sqlite"),
            "--json-out",
            str(tmp_path / "out_qc.json"),
            "--html-out",
            str(tmp_path / "out_qc.html"),
            "--audit-csv",
            str(tmp_path / "out_audit.csv"),
            "--budget-usd",
            "0.50",
            "--fail-on-alert",
            "warning",
            "--compact",
        ],
    )
    assert res.exit_code == 2
    assert (tmp_path / "out_qc.json").is_file()
    assert (tmp_path / "out_qc.html").is_file()
    assert (tmp_path / "out_audit.csv").is_file()
