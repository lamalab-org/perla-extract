"""Tests for scientific rigor upgrades: units, Docling coordinates, outcome-free identity, and benchmark guards."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pymupdf as fitz
import pytest

from perla_extract.study_extraction import benchmark
from perla_extract.study_extraction.identity_text import identity_text, identity_tokens
from perla_extract.study_extraction.models import (
    DeviceFamily,
    EvidenceCitation,
    IndividualDevice,
    PaperMetadata,
    PerformanceObservation,
    ReportedValue,
    StudyExtraction,
)
from perla_extract.study_extraction.reference_io import reference_content_digest
from perla_extract.study_extraction.scoring_vocabulary import processing_name
from perla_extract.study_extraction.source import _docling_bbox
from perla_extract.study_extraction.units import (
    canonical_quantity,
    is_concentration_unit,
)


def test_units_figure_dash_and_volt_not_concentration() -> None:
    # PDF figure dash U+2012 in exponent normalizes cleanly
    qty = canonical_quantity(23.5, "mA cm\u20122")
    assert qty is not None
    plain = canonical_quantity(23.5, "mA cm-2")
    assert plain is not None
    assert qty[1] == plain[1]
    assert qty[0] == pytest.approx(plain[0])

    # Volt must NEVER be misclassified as a concentration unit
    assert is_concentration_unit("V") is False
    assert is_concentration_unit("mV") is False
    assert is_concentration_unit("wt%") is True
    assert is_concentration_unit("vol%") is True
    assert is_concentration_unit("mg/mL") is True


def test_docling_bbox_converts_to_top_left_origin_and_avoids_synthetic_boxes() -> None:
    class FakeBBox:
        def __init__(self, left: float, top: float, right: float, bottom: float) -> None:
            self.l, self.t, self.r, self.b = left, top, right, bottom

        def to_top_left_origin(self, *, page_height: float) -> FakeBBox:
            return FakeBBox(self.l, page_height - self.t, self.r, page_height - self.b)

    doc = SimpleNamespace(pages={1: SimpleNamespace(size=SimpleNamespace(height=800.0))})
    item = SimpleNamespace(prov=[SimpleNamespace(page_no=1, bbox=FakeBBox(50, 700, 500, 600))])
    assert _docling_bbox(item, doc) == [50.0, 100.0, 500.0, 200.0]

    # Missing provenance stays None rather than fabricating fake geometry
    assert _docling_bbox(SimpleNamespace(prov=[]), doc) is None


def test_identity_text_strips_outcomes_and_counts_but_preserves_sample_codes() -> None:
    assert identity_text("Champion device (21.5% PCE)") == "Champion device"
    assert identity_text("Control cell 19.8% efficiency") == "Control cell"
    assert identity_text("Device 1 PCE distribution") == "Device 1 distribution"
    assert identity_text("Device PCE1") == "Device PCE1"
    assert identity_text("Device A20 PCE 20.1%") == "Device A20"
    assert identity_text("cell20% PCE") == "cell"
    assert identity_text("20 devices average") == "average"
    assert "21.5" not in identity_tokens("Control (21.5% PCE, Voc=1.15 V)")


def test_processing_name_equates_trailing_time_and_duration_only() -> None:
    assert processing_name("first spin time") == processing_name("first spin duration")
    assert processing_name("annealing_time") == processing_name("annealing_duration")
    assert processing_name("first spin time") != processing_name("second spin duration")
    assert processing_name("lifetime") != processing_name("lifeduration")


def _write_pdf(path: Path, text: str) -> None:
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((72, 72), text)
        pdf.save(path)


def _write_ref(ref_dir: Path, paper_id: str, split: str, sha: str) -> None:
    cit = [EvidenceCitation(block_id="b1", quote="PCE 20%")]
    study = StudyExtraction(
        paper=PaperMetadata(title=paper_id, doi=None),
        device_families=[
            DeviceFamily(
                family_id="f1",
                label="Control",
                variant=None,
                architecture="p-i-n",
                polarity="p-i-n",
                full_stack_raw="ITO/PVK/Ag",
                layers=[],
                absorbers=[],
                processing_steps=[],
                evidence=cit,
            )
        ],
        individual_devices=[
            IndividualDevice(
                device_id="d1",
                family_id="f1",
                label="Cell",
                variant=None,
                champion_status="yes",
                selection_basis="champion",
                evidence=cit,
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
                        raw_value="20%",
                        value_number=20.0,
                        unit="%",
                        evidence=cit,
                    )
                ],
                evidence=cit,
            )
        ],
        population_statistics=[],
        stability_tests=[],
        unresolved_notes=[],
    )
    ref_dir.mkdir(parents=True, exist_ok=True)
    gt_path = ref_dir / "ground_truth.json"
    gt_path.write_text(study.model_dump_json(indent=2), encoding="utf-8")
    (ref_dir / "manifest.json").write_text(
        json.dumps(
            {
                "paper_id": paper_id,
                "split": split,
                "files": {
                    "ground_truth.json": reference_content_digest(
                        study.model_dump(mode="json")
                    )
                },
                "review": {
                    "uncertain_record_keys": [],
                    "completed_stage_names": ["adjudication"],
                },
                "validation": {"status": "verified", "issue_count": 0},
                "source_manifest": {"source_sha256": [sha]},
            }
        ),
        encoding="utf-8",
    )


def test_benchmark_enforces_source_sha256_duplicate_pdf_and_test_split_guard(
    tmp_path: Path,
) -> None:
    pdf_a = tmp_path / "a.pdf"
    pdf_b = tmp_path / "b.pdf"
    _write_pdf(pdf_a, "Paper A contents")
    _write_pdf(pdf_b, "Paper B contents")
    sha_a = benchmark._sha256_file(pdf_a)

    # 1. Swapped PDF rejected by source_sha256 check
    ref_a = tmp_path / "ref_a"
    _write_ref(ref_a, "paper-a", "dev", sha_a)
    bad_toml = tmp_path / "swapped.toml"
    bad_toml.write_text(
        f"""
output = "out"
[stages.default]
model = "openai/gpt-5.4"
[arms.a]
label = "A"
[[papers]]
paper_id = "paper-a"
pdf = "{pdf_b.name}"
reference = "ref_a"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="do not match reference sources"):
        benchmark.prepare_benchmark(bad_toml)

    # 2. Duplicate PDF across two papers rejected
    dup_toml = tmp_path / "dup.toml"
    dup_toml.write_text(
        f"""
output = "out"
[stages.default]
model = "openai/gpt-5.4"
[arms.a]
label = "A"
[[papers]]
paper_id = "p1"
pdf = "{pdf_a.name}"
[[papers]]
paper_id = "p2"
pdf = "{pdf_a.name}"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="reused by another paper"):
        benchmark.prepare_benchmark(dup_toml)

    # 3. Held-out split='test' blocked on live run without allow_test_split=True
    ref_test = tmp_path / "ref_test"
    _write_ref(ref_test, "paper-test", "test", sha_a)
    test_toml = tmp_path / "test_split.toml"
    test_toml.write_text(
        f"""
output = "out"
[stages.default]
model = "openai/gpt-5.4"
[arms.a]
label = "A"
[[papers]]
paper_id = "paper-test"
pdf = "{pdf_a.name}"
reference = "ref_test"
""",
        encoding="utf-8",
    )
    # --check still succeeds for dry validation
    checked = benchmark.run_benchmark(test_toml, check=True)
    assert checked["status"] == "checked"
    # Live run without allow_test_split=True is refused
    with pytest.raises(ValueError, match="--allow-test-split"):
        benchmark.run_benchmark(test_toml, check=False)
