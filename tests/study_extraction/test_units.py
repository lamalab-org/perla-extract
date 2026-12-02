"""Regression tests for conservative handling of source-reported units."""

import pytest

from perla_extract.study_extraction.models import EvidenceCitation, ReportedValue
from perla_extract.study_extraction.units import (
    canonical_quantity,
    check_property_unit_dimension,
    convert_reported_value,
    equivalent_unit_spelling,
    is_concentration_unit,
)


def _reported_value(unit: str) -> ReportedValue:
    """Build the smallest source-backed value needed to exercise conversion."""

    return ReportedValue(
        name="illumination intensity",
        raw_value=f"70 {unit}",
        value_number=70.0,
        unit=unit,
        evidence=[EvidenceCitation(block_id="main-p1-b1", quote="70 mW cm-2")],
    )


def test_control_character_in_unit_is_unparseable_instead_of_fatal() -> None:
    """Malformed OCR is retained as raw data but must not abort a paper run."""

    malformed_unit = "mW , cm \x00 2"

    assert (
        convert_reported_value(_reported_value(malformed_unit), "watt / meter ** 2")
        is None
    )
    assert not is_concentration_unit(malformed_unit)


@pytest.mark.parametrize("unit", ["#", "#count", "mW # comment", "wt%#comment"])
def test_unit_labels_cannot_be_interpreted_as_parser_comments(unit):
    """Unknown labels remain literal; a comment cannot erase part of a unit."""

    assert canonical_quantity(70, unit) is None
    assert convert_reported_value(_reported_value(unit), "mW") is None
    assert convert_reported_value(_reported_value("mW"), unit) is None
    assert convert_reported_value(_reported_value(unit), "percent") is None
    assert not equivalent_unit_spelling(unit, unit)
    assert not is_concentration_unit(unit)


@pytest.mark.parametrize("unit", ["Ω/", "/", "()", "+"])
def test_incomplete_unit_expressions_remain_unparseable(unit):
    assert canonical_quantity(70, unit) is None
    assert convert_reported_value(_reported_value(unit), "ohm") is None
    assert not equivalent_unit_spelling(unit, "ohm")
    assert not is_concentration_unit(unit)


@pytest.mark.parametrize("unit", ["mA/cm^{2}", "mg/ml (~1M)"])
def test_unsupported_notation_has_the_same_result_across_pint_versions(unit):
    """Do not silently strip braces or secondary quantities from a unit label."""

    assert canonical_quantity(1, unit) is None
    assert not equivalent_unit_spelling(unit, "mA/cm2")


@pytest.mark.parametrize(
    ("ocr_unit", "canonical_unit"),
    [
        ("° C", "°C"),
        ("r.p.m.", "rpm"),
        ("r/min", "rpm"),
        ("\uf06dL", "uL"),
        ("u L", "uL"),
        ("Ohms", "ohm"),
        ("mW•cm-2", "mW/cm2"),
        ("Ω•cm 2", "Ω cm2"),
        ("Torr", "torr"),
        ("cm2/V·s", "cm2 V-1 s-1"),
        ("cm2/Vs", "cm2 V-1 s-1"),
    ],
)
def test_ocr_typography_variants_normalize_equivalently(
    ocr_unit: str, canonical_unit: str
) -> None:
    """Common PDF OCR artifacts normalize without altering physical dimensions."""

    assert canonical_quantity(10.0, ocr_unit) is not None
    assert equivalent_unit_spelling(ocr_unit, canonical_unit)


def test_composition_and_sheet_resistance_units_preserve_physical_dimensions() -> None:
    """Prevent Pint from conflating at%/mol% with Pa/mole or Ω/sq with bulk Ω."""
    from perla_extract.study_extraction.scoring_claims import (
        equal_claims,
        normalize_claim,
    )

    def _claim(raw: str, num: float | None, unit: str | None) -> ReportedValue:
        return ReportedValue(
            name="x",
            raw_value=raw,
            value_number=num,
            unit=unit,
            evidence=[EvidenceCitation(block_id="main-p1-b1", quote=raw)],
        )

    assert not equal_claims(
        normalize_claim(_claim("5 at%", 5.0, "at%")),
        normalize_claim(_claim("4903.325 Pa", 4903.325, "Pa")),
        0.01,
        0.0,
    )
    assert not equal_claims(
        normalize_claim(_claim("5 mol%", 5.0, "mol%")),
        normalize_claim(_claim("50 mmol", 50.0, "mmol")),
        0.01,
        0.0,
    )
    assert not equal_claims(
        normalize_claim(_claim("5 wt%", 5.0, "wt%")),
        normalize_claim(_claim("5 vol%", 5.0, "vol%")),
        0.01,
        0.0,
    )
    assert not equal_claims(
        normalize_claim(_claim("10 Ω/sq", 10.0, "Ω/sq")),
        normalize_claim(_claim("10 ohm", 10.0, "ohm")),
        0.01,
        0.0,
    )
    assert equal_claims(
        normalize_claim(_claim("15 Ω/sq", 15.0, "Ω/sq")),
        normalize_claim(_claim("0.015 kΩ/sq", 0.015, "kΩ/sq")),
        0.01,
        0.0,
    )
    assert equal_claims(
        normalize_claim(_claim("5 ‰", 5.0, "‰")),
        normalize_claim(_claim("0.5 %", 0.5, "%")),
        0.01,
        0.0,
    )
    assert equal_claims(
        normalize_claim(_claim("3,000 rpm", 3000.0, "rpm")),
        normalize_claim(_claim("3000 r/min", 3000.0, "r/min")),
        0.01,
        0.0,
    )
    assert equal_claims(
        normalize_claim(_claim("80-nm", 80.0, "nm")),
        normalize_claim(_claim("80 nm", 80.0, "nm")),
        0.01,
        0.0,
    )
    assert equal_claims(
        normalize_claim(_claim("20.5% ± 0.3%", 20.5, "%")),
        normalize_claim(_claim("20.5 ± 0.3%", 20.5, "%")),
        0.01,
        0.0,
    )
    assert equal_claims(
        normalize_claim(_claim("10^-5 Torr", 1e-5, "Torr")),
        normalize_claim(_claim("1e-5 torr", 1e-5, "torr")),
        0.01,
        0.0,
    )
    for unit in ("wt%", "wt.%", "vol%", "v%", "mol%", "at%"):
        assert is_concentration_unit(unit)


@pytest.mark.parametrize("trap_unit", ["at", "b", "pt", "in", "c", "R", "a"])
def test_closed_registry_rejects_non_domain_pint_traps(trap_unit: str) -> None:
    """Unknown abbreviations must not silently become technical atmospheres, barns, etc."""

    assert canonical_quantity(5.0, trap_unit) is None


def test_countables_qualified_percents_and_temperature_rates() -> None:
    from perla_extract.study_extraction.scoring_claims import (
        equal_claims,
        normalize_claim,
    )

    def _claim(raw: str, num: float, unit: str) -> ReportedValue:
        return ReportedValue(
            name="x",
            raw_value=raw,
            value_number=num,
            unit=unit,
            evidence=[EvidenceCitation(block_id="main-p1-b1", quote=raw)],
        )

    # Countable nouns equate singular/plural without collapsing distinct nouns
    assert canonical_quantity(3, "times") == (3.0, "count:time")
    assert equal_claims(
        normalize_claim(_claim("3 times", 3.0, "times")),
        normalize_claim(_claim("3 time", 3.0, "time")),
        0.01,
        0.0,
    )
    assert not equal_claims(
        normalize_claim(_claim("10 devices", 10.0, "devices")),
        normalize_claim(_claim("10 cells", 10.0, "cells")),
        0.01,
        0.0,
    )

    # Qualified humidity & volume-ratio percentages keep distinct physical bases
    assert equal_claims(
        normalize_claim(_claim("50 % RH", 50.0, "% RH")),
        normalize_claim(_claim("50 % relative humidity", 50.0, "% relative humidity")),
        0.01,
        0.0,
    )
    assert not equal_claims(
        normalize_claim(_claim("50 % RH", 50.0, "% RH")),
        normalize_claim(_claim("50 %", 50.0, "%")),
        0.01,
        0.0,
    )
    assert equal_claims(
        normalize_claim(_claim("5 % volume ratio", 5.0, "% volume ratio")),
        normalize_claim(_claim("5 vol%", 5.0, "vol%")),
        0.01,
        0.0,
    )

    # Compound offset-temperature rates convert cleanly as K/s
    assert equal_claims(
        normalize_claim(_claim("5 °C min -1", 5.0, "°C min -1")),
        normalize_claim(_claim("5 K/min", 5.0, "K/min")),
        0.01,
        0.0,
    )


def test_property_unit_dimension_validation() -> None:
    assert check_property_unit_dimension("Voc", "V") == "compatible"
    assert check_property_unit_dimension("Voc", "mV") == "compatible"
    assert check_property_unit_dimension("Voc", "mA/cm2") == "incompatible"
    assert check_property_unit_dimension("active area", "cm2") == "compatible"
    assert check_property_unit_dimension("active area", "cm -2") == "incompatible"
    assert check_property_unit_dimension("temperature", "°C") == "compatible"
    assert check_property_unit_dimension("temperature", "C") == "incompatible"
    assert check_property_unit_dimension("relative humidity", "% RH") == "compatible"
    assert check_property_unit_dimension("Voc loss", "mV") == "unchecked"
    assert check_property_unit_dimension("PCE retention", "%") == "unchecked"


def test_property_unit_dimension_gracefully_skips_when_pint_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    monkeypatch.setitem(sys.modules, "pint", None)
    monkeypatch.setitem(sys.modules, "pint.errors", None)
    assert check_property_unit_dimension("Voc", "mA/cm2") == "unchecked"


def test_property_unit_dimension_validation_in_study() -> None:
    from perla_extract.study_extraction.models import (
        DeviceFamily,
        EvidenceBlock,
        IndividualDevice,
        PaperMetadata,
        PerformanceObservation,
        StudyExtraction,
    )
    from perla_extract.study_extraction.validation import validate_study

    block = EvidenceBlock(
        block_id="main-p1-b1",
        source="main",
        page=1,
        section_path=["Results"],
        kind="text",
        text="Device Voc was 1.1 mA/cm2.",
    )
    cite = EvidenceCitation(block_id="main-p1-b1", quote="Device Voc was 1.1 mA/cm2.")
    study = StudyExtraction(
        paper=PaperMetadata(title="Dim test", doi=None),
        device_families=[
            DeviceFamily(
                family_id="f1",
                label="Control",
                variant=None,
                architecture=None,
                polarity="n-i-p",
                full_stack_raw="FTO/TiO2/MAPbI3/Spiro/Au",
                layers=[],
                absorbers=[],
                processing_steps=[],
                evidence=[cite],
            )
        ],
        individual_devices=[
            IndividualDevice(
                device_id="d1",
                family_id="f1",
                label="Cell 1",
                variant=None,
                champion_status="yes",
                selection_basis="champion",
                evidence=[cite],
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
                        name="Voc",
                        raw_value="1.1 mA/cm2",
                        value_number=1.1,
                        unit="mA/cm2",
                        evidence=[cite],
                    )
                ],
                evidence=[cite],
            )
        ],
        population_statistics=[],
        stability_tests=[],
        unresolved_notes=[],
    )
    report = validate_study(study, [block])
    assert report["status"] == "needs_review"
    assert any(
        issue["reason"] == "unit dimension incompatible with property"
        for issue in report["issues"]
    )



