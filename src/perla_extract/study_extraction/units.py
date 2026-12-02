"""Conservative unit conversion shared by downstream projections.

Pint versions supported on older Python releases can raise AssertionError for
malformed expressions such as ``Ω/``. Catch it only at these conversion boundaries,
like other parser errors, so callers retain the source label instead of aborting.
"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from tokenize import TokenError

from .models import ReportedValue


def _unit_key(unit: str) -> str:
    """Normalize a percentage label without interpreting other unit semantics."""

    return re.sub(r"[^a-z0-9]+", "", unit.casefold())


@lru_cache(maxsize=1)
def _unit_registry():
    """Create Pint lazily so importing schemas has no registry side effects."""

    from pint import UnitRegistry

    registry = UnitRegistry()
    registry.define("sun = 1000 * watt / meter ** 2")
    registry.define("permille = 1e-3 * dimensionless")
    # Distinct composition-basis dimensions so wt%, vol%, mol%, and at% never
    # collapse into each other, extensive moles, or technical atmospheres (Pa).
    registry.define("wt_percent = [mass_fraction]")
    registry.define("vol_percent = [volume_fraction]")
    registry.define("mol_percent = [mole_fraction]")
    registry.define("at_percent = [atomic_fraction]")
    # Distinct sheet-resistance dimension (with SI prefixes) so Ω/sq never
    # collapses into bulk resistance (Ω) or area resistivity (Ω/m²).
    registry.define("ohm_per_square = [sheet_resistance]")
    return registry


def _pint_unit(unit: str) -> str:
    """Translate OCR typography, not scientific meaning, before unit parsing.

    PDF text occasionally contains C0 control characters where a mathematical glyph
    failed to decode. They carry no safely recoverable unit meaning, so replacing them
    with spaces lets Pint reject the unit without allowing malformed OCR to crash the
    extraction run.
    """

    superscript = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
    printable_unit = "".join(
        " " if ord(character) < 32 else character for character in unit
    )
    value = (
        printable_unit.strip()
        .replace("\uf06d", "u")
        .replace("\uf02d", "-")
        .replace("Ω", "Ω")
        .replace("℃", "degree_Celsius")
        .replace("°C", "degree_Celsius")
        .replace("° C", "degree_Celsius")
        .replace("‰", "permille")
        .replace("·", " * ")
        .replace("•", " * ")
        .replace("−", "-")
        .replace("–", "-")
    )
    # Composition-basis percentages must be matched before Pint tokenizes
    # "mol%" as mol*% (moles) or "at%" as at*% (technical atmospheres, Pa).
    comp_map = {
        r"wt\.?\s*%": "wt_percent",
        r"(?:vol\.?|v)\s*%": "vol_percent",
        r"mol\.?\s*%": "mol_percent",
        r"at\.?\s*%": "at_percent",
    }
    for pattern, replacement in comp_map.items():
        if re.fullmatch(pattern, value, flags=re.IGNORECASE):
            return replacement
    # OCR often renders °C as "o C" / "º C" / "◦ C" and rpm as "r.p.m." / "r/min".
    value = re.sub(r"[°º◦]\s*C\b", "degree_Celsius", value)
    value = re.sub(r"(?<!\w)o\s*C\b", "degree_Celsius", value)
    value = re.sub(r"\br\.?\s*p\.?\s*m\.?(?!\w)", "rpm", value, flags=re.IGNORECASE)
    value = re.sub(r"\br\s*/\s*min\b", "rpm", value, flags=re.IGNORECASE)
    value = re.sub(r"\bsuns?\b", "sun", value, flags=re.IGNORECASE)
    value = re.sub(r"\bTorr\b", "torr", value)
    value = re.sub(r"\bsccm\b", "cm**3 / min", value, flags=re.IGNORECASE)
    value = re.sub(r"\bOhms?\b", "ohm", value)
    value = re.sub(r"\bCm\b", "cm", value)
    value = re.sub(r"\bKV\b", "kV", value)
    value = re.sub(r"\bKDa\b", "kDa", value)
    value = re.sub(r"\bMl\b", "mL", value)
    value = re.sub(r"\b([µμu])\s+([LlmgsA])\b", r"\1\2", value)
    # Carrier mobility shorthand "cm2/Vs" -> "cm2 / (V * s)".
    value = re.sub(r"/\s*Vs\b", "/ (V * s)", value)
    value = re.sub(
        r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+",
        lambda match: "**" + match.group(0).translate(superscript),
        value,
    )
    if value.casefold() in {"percent", "percentage"}:
        value = "%"
    value = value.replace("^", "**")
    value = re.sub(r"([+-])\s+(?=\d)", r"\1", value)
    # Plain-text exports often lose superscripting: cm2 and mm3 are unit powers.
    value = re.sub(r"([A-Za-z]+)(\d+)(?=\s|$|[/)*])", r"\1**\2", value)
    value = re.sub(r"(?<=[A-Za-z])([+-]\d+)(?=\s|$|[/)*])", r"**\1", value)
    value = re.sub(r"(?<=[A-Za-z])\s+([+-]?\d+)(?=\s|$|[/)*])", r"**\1", value)
    # Sheet resistance uses a dedicated dimension (ohm_per_square) with SI
    # prefixes so Ω/sq never collapses into bulk resistance (Ω) or Ω/m².
    sheet = re.fullmatch(
        r"([kMmµμu]?)(?:Ω|ohms?)\s*"
        r"(?:(?:/|per)\s*(?:sq|square|□)|(?:sq|square)\s*\*\*-1)",
        value,
    )
    if sheet:
        return f"{sheet[1]}ohm_per_square"
    # In scientific notation like "cm2/V·s" or "W/m·K", everything after a single
    # solidus belongs to the denominator (not "(cm2/V)*s"). Parenthesize only
    # when there is one "/" and no explicit parentheses.
    if value.count("/") == 1 and "(" not in value and ")" not in value:
        num, den = value.split("/", 1)
        if num.strip() and den.strip() and ("*" in den or " " in den.strip()):
            value = f"{num.strip()} / ({den.strip()})"
    # Accept unit names and arithmetic only. Pint releases differ in whether they
    # ignore comments, braces and other punctuation. Unsupported notation must
    # remain literal, not acquire a meaning that depends on the installed parser.
    if not value or re.fullmatch(r"[\w\s%°/()*+.^-]+", value) is None:
        raise ValueError("Unsupported unit notation")
    return value


def convert_reported_value(value: ReportedValue, target_unit: str) -> float | None:
    """Convert only an explicit number carrying an explicit compatible unit."""

    from pint.errors import PintError

    if value.value_number is None or value.unit is None:
        return None
    unit = value.unit.strip()
    if not unit or not target_unit.strip():
        return None
    try:
        source, target = _pint_unit(unit), _pint_unit(target_unit)
        if target_unit == "percent":
            return (
                value.value_number
                if _unit_key(unit) in {"percent", "percentage"} or unit == "%"
                else None
            )
        quantity = _unit_registry().Quantity(value.value_number, source)
        return float(quantity.to(target).magnitude)
    except (PintError, TokenError, AssertionError, TypeError, ValueError):
        return None


def canonical_reported_quantity(value: ReportedValue) -> tuple[float, str] | None:
    """Put explicit quantities in base units for representation-independent scoring.

    Unlike export conversion this has no destination-field conventions: percentages
    become fractions and absolute temperatures become Kelvin. The caller must first
    check that the raw claim is a plain number, not a range or qualified value.
    """

    if value.value_number is None or value.unit is None:
        return None
    return canonical_quantity(value.value_number, value.unit)


@lru_cache(maxsize=8192)
def canonical_quantity(number: float, unit: str) -> tuple[float, str] | None:
    """Convert an explicit magnitude; callers retain bounds and other qualifiers."""

    from pint.errors import PintError

    unit = unit.strip()
    if not unit:
        return None
    try:
        quantity = _unit_registry().Quantity(number, _pint_unit(unit)).to_base_units()
        magnitude = float(quantity.magnitude)
        return (magnitude, str(quantity.units)) if math.isfinite(magnitude) else None
    except (
        PintError,
        TokenError,
        AssertionError,
        TypeError,
        ValueError,
        OverflowError,
    ):
        return None


@lru_cache(maxsize=4096)
def equivalent_unit_spelling(left: str, right: str) -> bool:
    """Recognize alternate spellings without accepting a changed scale or offset.

    Used for a number's verbatim suffix versus its separate unit field. ``h`` and
    ``hour`` agree; ``h`` and ``s`` do not, even though they have the same dimension.
    Testing both zero and one also distinguishes Celsius from Kelvin.
    """

    from pint.errors import PintError

    if not left.strip() or not right.strip():
        return False
    try:
        registry = _unit_registry()
        source, target = _pint_unit(left), _pint_unit(right)
        return all(
            math.isclose(
                float(registry.Quantity(number, source).to(target).magnitude),
                number,
                rel_tol=1e-12,
                abs_tol=1e-12,
            )
            for number in (0, 1)
        )
    except (
        PintError,
        TokenError,
        AssertionError,
        TypeError,
        ValueError,
        OverflowError,
    ):
        return False


def is_concentration_unit(unit: str | None) -> bool:
    """Recognize explicit amount, mass, or fraction concentrations dimensionally."""

    from pint.errors import PintError

    if unit is None:
        return False
    try:
        source = _pint_unit(unit)
        compact = _unit_key(unit)
        if unit.strip() == "%" or compact in {
            "percent",
            "percentage",
            "wt",
            "wtpercent",
            "vol",
            "volpercent",
            "v",
            "mol",
            "molpercent",
            "at",
            "atpercent",
        } or source in {"wt_percent", "vol_percent", "mol_percent", "at_percent"}:
            return True
        quantity = _unit_registry().Quantity(1, source)
        return any(
            quantity.is_compatible_with(target)
            for target in ("mole / liter", "gram / liter")
        )
    except (PintError, TokenError, AssertionError, TypeError, ValueError):
        return False
