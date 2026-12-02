"""Regression tests for conservative handling of source-reported units."""

import pytest

from perla_extract.study_extraction.models import EvidenceCitation, ReportedValue
from perla_extract.study_extraction.units import (
    canonical_quantity,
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


