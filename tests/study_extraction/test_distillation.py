"""Tests for lossless structural back-matter distillation and adaptive refinement gating."""

from pathlib import Path

import pytest

from perla_extract.study_extraction.configuration import ExtractionConfig
from perla_extract.study_extraction.distillation import (
    audit_jv_consistency,
    distill_evidence_blocks,
    should_run_refinement,
)
from perla_extract.study_extraction.models import (
    DeviceFamily,
    EvidenceBlock,
    EvidenceCitation,
    IndividualDevice,
    PaperMetadata,
    PerformanceObservation,
    ReportedValue,
    StudyExtraction,
)
from perla_extract.study_extraction.workflow import run_extraction

EVIDENCE = [EvidenceCitation(block_id="b1", quote="reported")]
FIXTURE = Path(__file__).parents[1] / "test_files" / "nat_comm_7139.pdf"


def _block(
    block_id: str,
    text: str,
    *,
    section_path: list[str] | None = None,
    kind: str = "text",
    source: str = "main",
) -> EvidenceBlock:
    return EvidenceBlock(
        block_id=block_id,
        source=source,
        page=1,
        section_path=section_path or [],
        kind=kind,
        text=text,
    )


def _jv_study(
    *,
    pce: float = 22.0,
    voc: float = 1.15,
    jsc: float = 24.0,
    ff: float = 80.0,
    label: str = "champion single-junction cell",
) -> StudyExtraction:
    fam = DeviceFamily(
        family_id="f1",
        label=label,
        variant="target",
        architecture="ITO/MeO-2PACz/PVK/C60/Ag",
        polarity="p-i-n",
        full_stack_raw="ITO/MeO-2PACz/PVK/C60/Ag",
        layers=[],
        absorbers=[],
        processing_steps=[],
        evidence=EVIDENCE,
    )
    dev = IndividualDevice(
        device_id="d1",
        family_id="f1",
        label=label,
        variant="target",
        champion_status="yes",
        selection_basis="champion",
        evidence=EVIDENCE,
    )
    obs = PerformanceObservation(
        observation_id="obs1",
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
            ),
            ReportedValue(
                name="Voc",
                raw_value=f"{voc} V",
                value_number=voc,
                unit="V",
                evidence=EVIDENCE,
            ),
            ReportedValue(
                name="Jsc",
                raw_value=f"{jsc} mA cm-2",
                value_number=jsc,
                unit="mA cm-2",
                evidence=EVIDENCE,
            ),
            ReportedValue(
                name="FF",
                raw_value=f"{ff}%",
                value_number=ff,
                unit="%",
                evidence=EVIDENCE,
            ),
        ],
        evidence=EVIDENCE,
    )
    return StudyExtraction(
        paper=PaperMetadata(title="Perovskite solar cell", doi=None),
        device_families=[fam],
        individual_devices=[dev],
        performance_observations=[obs],
        population_statistics=[],
        stability_tests=[],
        unresolved_notes=[],
    )


def test_distill_drops_backmatter_but_preserves_nature_methods_after_references() -> None:
    blocks = [
        _block("b1", "Champion device reached 25.1% PCE.", section_path=["Results"]),
        _block("b2", "References", kind="heading", section_path=["References"]),
        _block(
            "b3",
            "1. Kojima, A. et al. JACS 131, 6050 (2009).",
            section_path=["References"],
        ),
        _block(
            "b4",
            "Acknowledgements",
            kind="heading",
            section_path=["Acknowledgements"],
        ),
        _block(
            "b5",
            "We thank the national funding agency.",
            section_path=["Acknowledgements"],
        ),
        _block("b6", "Methods", kind="heading", section_path=["Methods"]),
        _block(
            "b7",
            "Perovskite film was annealed at 100 °C for 30 min.",
            section_path=["Methods", "Device fabrication"],
        ),
        _block(
            "b8",
            "Author contributions",
            kind="heading",
            section_path=["Author contributions"],
        ),
        _block(
            "b9", "A.B. fabricated devices.", section_path=["Author contributions"]
        ),
        _block(
            "b10",
            "Extended Data Table 1: Summary of PV parameters.",
            kind="table",
            section_path=["Extended Data"],
        ),
    ]

    kept, report = distill_evidence_blocks(blocks)
    kept_ids = [b.block_id for b in kept]
    assert kept_ids == ["b1", "b6", "b7", "b10"]
    assert report.dropped_blocks == 6
    assert report.character_reduction_pct > 0
    assert not report.fallback_used


def test_distill_handles_pymupdf_blocks_without_section_paths() -> None:
    blocks = [
        _block("p1", "Introduction and Results showing 23.4% PCE."),
        _block("p2", "References"),
        _block("p3", "[1] Smith, J. et al. J. Photovoltaics 8, 100 (2023)."),
        _block("p4", "Methods"),
        _block("p5", "Spin coating at 4000 rpm for 30 s."),
        _block("p6", "Competing interests"),
        _block("p7", "The authors declare no competing interests."),
    ]
    kept, report = distill_evidence_blocks(blocks)
    assert [b.block_id for b in kept] == ["p1", "p4", "p5"]
    assert report.dropped_blocks == 4


def test_distill_fallback_never_returns_empty_document() -> None:
    blocks = [
        _block("r1", "References", kind="heading", section_path=["References"]),
        _block("r2", "1. Author et al. (2024).", section_path=["References"]),
    ]
    kept, report = distill_evidence_blocks(blocks)
    assert len(kept) == 2
    assert report.fallback_used is True


def test_jv_audit_accepts_consistent_cell_and_series_module_and_flags_mismatch() -> None:
    # 1.15 * 24.0 * 0.80 = 22.08% vs 22.0% -> consistent
    clean = _jv_study(pce=22.0, voc=1.15, jsc=24.0, ff=80.0)
    audit = audit_jv_consistency(clean)
    assert audit.checked_records == 1
    assert audit.consistent_records == 1
    assert not audit.issues

    # 7-cell series-connected mini-module (Voc=7.7 V, subcell Jsc=22 mA/cm2, FF=78%, PCE=18.9%)
    module = _jv_study(
        pce=18.9, voc=7.7, jsc=22.0, ff=78.0, label="7-cell mini-module"
    )
    mod_audit = audit_jv_consistency(module)
    assert mod_audit.consistent_records == 1
    assert not mod_audit.issues

    # Swapped PCE (26.5% vs implied 22.08%) -> flagged!
    swapped = _jv_study(pce=26.5, voc=1.15, jsc=24.0, ff=80.0)
    bad_audit = audit_jv_consistency(swapped)
    assert len(bad_audit.issues) == 1
    assert "J-V mismatch" in bad_audit.issues[0].reason


def test_adaptive_refinement_skips_clean_draft_and_triggers_on_risk() -> None:
    clean = _jv_study(pce=22.0, voc=1.15, jsc=24.0, ff=80.0)
    decision_skip = should_run_refinement(
        clean,
        validation={"issues": []},
        coverage={"counts": {"target_claims": 20, "covered_target_claims": 20}},
        coverage_threshold=0.95,
    )
    assert decision_skip.run_refinement is False

    decision_cov = should_run_refinement(
        clean,
        validation={"issues": []},
        coverage={"counts": {"covered": 15, "possible_match": 2, "unmatched": 3}},
        coverage_threshold=0.95,
    )
    assert decision_cov.run_refinement is True
    assert decision_cov.claim_coverage_rate == pytest.approx(0.75)
    assert any("coverage" in r for r in decision_cov.reasons)

    decision_failed_read = should_run_refinement(
        clean,
        validation={"issues": []},
        coverage=None,
        require_coverage=True,
    )
    assert decision_failed_read.run_refinement is True

    swapped = _jv_study(pce=26.5, voc=1.15, jsc=24.0, ff=80.0)
    decision_jv = should_run_refinement(
        swapped,
        validation={"issues": []},
        coverage={"counts": {"covered": 20, "possible_match": 0, "unmatched": 0}},
    )
    assert decision_jv.run_refinement is True
    assert decision_jv.jv_issue_count == 1


def test_distill_clears_backmatter_on_peer_section_and_keeps_typography() -> None:
    blocks = [
        _block("r1", "References", kind="heading", section_path=["References"]),
        _block("r2", "1. Author et al. (2024).", section_path=["References"]),
        _block(
            "p1",
            "Photovoltaic performance",
            kind="heading",
            section_path=["Photovoltaic performance"],
        ),
        _block(
            "p2",
            "PCE reached 25.4%.",
            section_path=["Photovoltaic performance"],
        ),
        _block("a1", "Acknowledgements", kind="heading", section_path=["Acknowledgements"]),
        _block("a2", "We thank funding agency X.", section_path=["Acknowledgements"]),
        EvidenceBlock(
            block_id="t1",
            source="main",
            page=2,
            section_path=[],
            kind="typography",
            text="Cs0.05FA0.85MA0.10PbI3",
            metadata={"native_typography": True},
        ),
    ]
    kept, _ = distill_evidence_blocks(blocks)
    assert [b.block_id for b in kept] == ["p1", "p2", "t1"]


def test_workflow_dry_run_with_distill_backmatter_writes_audit(tmp_path: Path) -> None:
    report = run_extraction(
        ExtractionConfig(
            pdf=FIXTURE,
            output_dir=tmp_path / "distilled",
            parser="pymupdf",
            document_cache_dir=tmp_path / "doc-cache",
            model_cache_dir=tmp_path / "model-cache",
            distill_backmatter=True,
            adaptive_refinement=True,
            dry_run=True,
        )
    )
    assert report["status"] == "dry_run"
    assert (tmp_path / "distilled" / "distillation.json").is_file()
    assert "distillation" in report
    assert report["selected_evidence_blocks"] <= report["evidence_blocks"]
