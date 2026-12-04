"""Closed canonical materials/PV unit registry, deterministic parser, and dimensional checks.

Unlike Pint's default ~1,000-unit kitchen-sink registry (which silently turns
abbreviations like ``at``, ``b``, ``pt``, ``in``, ``c``, or ``R`` into technical
atmospheres, barns, pints, inches, speed of light, or Rankine), this module builds
a closed ``UnitRegistry(None)`` containing only SI units, prefixes, and explicit
photovoltaics / materials-science units. Unknown tokens remain unparsed (``None``)
instead of acquiring accidental dimensions.
"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from tokenize import TokenError
from typing import Literal

from .models import ReportedValue

# Closed registry definition loaded into Pint's empty ``UnitRegistry(None)``.
_CANONICAL_UNIT_DEFINITIONS = """
# SI prefixes
yotta- = 1e24 = Y-
zetta- = 1e21 = Z-
exa- = 1e18 = E-
peta- = 1e15 = P-
tera- = 1e12 = T-
giga- = 1e9 = G-
mega- = 1e6 = M-
kilo- = 1e3 = k-
hecto- = 1e2 = h-
deca- = 1e1 = da-
deci- = 1e-1 = d-
centi- = 1e-2 = c-
milli- = 1e-3 = m-
micro- = 1e-6 = u- = µ- = μ-
nano- = 1e-9 = n-
pico- = 1e-12 = p-
femto- = 1e-15 = f-
atto- = 1e-18 = a-
zepto- = 1e-21 = z-
yocto- = 1e-24 = y-

# Base dimensions and SI base units
meter = [length] = m = metre = meters = metres
gram = [mass] = g = grams
second = [time] = s = sec = secs = seconds
ampere = [current] = A = amp = amps = amperes
kelvin = [temperature] = K
mole = [substance] = mol = moles
candela = [luminosity] = cd
radian = [] = rad = radians
steradian = [] = sr

# Derived SI units
hertz = 1 / second = Hz
newton = kilogram * meter / second ** 2 = N
pascal = newton / meter ** 2 = Pa
joule = newton * meter = J
watt = joule / second = W
coulomb = ampere * second = C
volt = watt / ampere = V
farad = coulomb / volt = F
ohm = volt / ampere = Ω = ohms
siemens = ampere / volt = S
weber = volt * second = Wb
tesla = weber / meter ** 2 = T
henry = weber / ampere = H
lumen = candela * steradian = lm
lux = lumen / meter ** 2 = lx
gray = joule / kilogram = Gy

# Offset temperature and temperature-difference unit (for rates like °C/min)
degree_Celsius = kelvin; offset: 273.15 = degC
delta_degree_Celsius = kelvin = delta_degC
degree_Fahrenheit = 5 / 9 * kelvin; offset: 255.37222222222222 = degF
delta_degree_Fahrenheit = 5 / 9 * kelvin = delta_degF

# Time units
minute = 60 * second = min = mins = minutes
hour = 3600 * second = h = hr = hrs = hours
day = 86400 * second = d = days
week = 7 * day = wk = weeks
month = 30 * day = mo = months
year = 365 * day = yr = yrs = years

# Angle and rotation
degree = 0.017453292519943295 * radian = deg = degrees
revolution = 6.283185307179586 * radian = rev
rpm = revolution / minute
rps = revolution / second

# Volume, length, mass, energy, pressure, concentration, and PV domain units
liter = 1e-3 * meter ** 3 = L = l = litre = liters = litres
angstrom = 1e-10 * meter = Å = angstroms
micron = 1e-6 * meter = microns
electron_volt = 1.602176634e-19 * joule = eV
dalton = 1.66053906660e-27 * kilogram = Da = daltons
molar = mole / liter = M
bar = 1e5 * pascal
atmosphere = 101325 * pascal = atm
torr = 101325 / 760 * pascal
mmHg = torr
psi = 6894.757293168361 * pascal
sun = 1000 * watt / meter ** 2
sccm = 1e-6 * meter ** 3 / minute
dpi = 1 / (0.0254 * meter)

# Dimensionless ratios
percent = 1e-2 = %
permille = 1e-3 = ‰
ppm = 1e-6
ppb = 1e-9

# Distinct composition-basis, humidity, and sheet-resistance dimensions so
# wt%, vol%, mol%, at%, % RH, and Ω/sq never collapse into each other or bulk Ω.
wt_percent = [mass_fraction]
vol_percent = [volume_fraction]
mol_percent = [mole_fraction]
at_percent = [atomic_fraction]
rh_percent = [relative_humidity]
ohm_per_square = [sheet_resistance]

@system SI
    meter
    kilogram
    second
    ampere
    kelvin
    mole
    candela
    radian
    steradian
    wt_percent
    vol_percent
    mol_percent
    at_percent
    rh_percent
    ohm_per_square
@end
"""

# Countable nouns normalized to a dedicated count space ``count:<singular>``.
_COUNTABLE_UNITS: dict[str, str] = {
    "time": "time",
    "times": "time",
    "device": "device",
    "devices": "device",
    "cell": "cell",
    "cells": "cell",
    "subcell": "subcell",
    "subcells": "subcell",
    "pulse": "pulse",
    "pulses": "pulse",
    "cycle": "cycle",
    "cycles": "cycle",
    "measurement": "measurement",
    "measurements": "measurement",
    "filter": "filter",
    "filters": "filter",
    "pixel": "pixel",
    "pixels": "pixel",
    "sample": "sample",
    "samples": "sample",
    "substrate": "substrate",
    "substrates": "substrate",
    "layer": "layer",
    "layers": "layer",
    "step": "step",
    "steps": "step",
    "scan": "scan",
    "scans": "scan",
    "run": "run",
    "runs": "run",
    "batch": "batch",
    "batches": "batch",
    "pass": "pass",
    "passes": "pass",
    "drop": "drop",
    "drops": "drop",
}

_QUALIFIED_PERCENT_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"(?:%\s*(?:r\.?\s*h\.?|relative\s+humidity|humidity)|r\.?\s*h\.?\s*%)", "rh_percent"),
    (r"(?:wt\.?\s*%|w\s*/\s*w\s*%|%\s*wt\.?)", "wt_percent"),
    (r"(?:vol\.?\s*%|v\s*/\s*v\s*%|v\s*%|%\s*volume\s+ratio|%\s*vol\.?)", "vol_percent"),
    (r"(?:mol\.?\s*%|%\s*mol\.?)", "mol_percent"),
    (r"(?:at\.?\s*%|%\s*at\.?)", "at_percent"),
)

_SUPERSCRIPT_TABLE = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(?P<LPAREN>\()|"
    r"(?P<RPAREN>\))|"
    r"(?P<SLASH>/)|"
    r"(?P<POW>\*\*|\^)|"
    r"(?P<STAR>\*)|"
    r"(?P<INT>[+-]?\d+)|"
    r"(?P<IDENT>[A-Za-z_µμΩÅ%‰]+)|"
    r"(?P<BAD>\S)"
    r")"
)


def _unit_key(unit: str) -> str:
    """Normalize a simple unit label key without altering semantics."""

    return re.sub(r"[^a-z0-9]+", "", unit.casefold())


@lru_cache(maxsize=1)
def _unit_registry():
    """Build the closed canonical materials/PV Pint registry lazily."""

    from pint import UnitRegistry

    registry = UnitRegistry(None)
    registry.load_definitions(_CANONICAL_UNIT_DEFINITIONS.splitlines())
    registry.default_system = "SI"
    return registry


def _countable_unit(unit: str) -> str | None:
    """Return canonical ``count:<singular>`` when ``unit`` is a known countable noun."""

    cleaned = " ".join(unit.strip().casefold().split())
    singular = _COUNTABLE_UNITS.get(cleaned)
    return f"count:{singular}" if singular else None


def _preprocess_typography(unit: str) -> str:
    """Normalize PDF/OCR typography only, never guessing missing units or meaning."""

    printable_unit = "".join(
        " " if ord(character) < 32 else character for character in unit
    )
    value = (
        printable_unit.strip()
        .replace("\uf06d", "u")
        .replace("\uf02d", "-")
        .replace("Ω", "Ω")
        .replace("℃", "degC")
        .replace("°C", "degC")
        .replace("° C", "degC")
        .replace("℉", "degF")
        .replace("°F", "degF")
        .replace("° F", "degF")
        .replace("‰", "permille")
        .replace("·", " * ")
        .replace("•", " * ")
        .replace("−", "-")
        .replace("–", "-")
        .replace("\u2012", "-")
    )
    for pattern, replacement in _QUALIFIED_PERCENT_PATTERNS:
        if re.fullmatch(pattern, value, flags=re.IGNORECASE):
            return replacement

    # OCR often renders °C as "o C" / "º C" / "◦ C" and rpm as "r.p.m." / "r/min".
    value = re.sub(r"[°º◦]\s*C\b", "degC", value)
    value = re.sub(r"(?<!\w)o\s*C\b", "degC", value)
    value = re.sub(r"\br\.?\s*p\.?\s*m\.?(?!\w)", "rpm", value, flags=re.IGNORECASE)
    value = re.sub(r"\br\s*/\s*min\b", "rpm", value, flags=re.IGNORECASE)
    value = re.sub(r"\bT\s+orr\b", "torr", value)
    value = re.sub(r"\bTorr\b", "torr", value)
    value = re.sub(r"\bsuns?\b", "sun", value, flags=re.IGNORECASE)
    value = re.sub(r"\bsccm\b", "sccm", value, flags=re.IGNORECASE)
    value = re.sub(r"\bOhms?\b", "ohm", value)
    value = re.sub(r"\bCm\b", "cm", value)
    value = re.sub(r"\bKV\b", "kV", value)
    value = re.sub(r"\bKDa\b", "kDa", value)
    value = re.sub(r"\bMl\b", "mL", value)
    # Rejoin PDF-split prefix + base unit (e.g. "µ m", "μ l", "m L", "m A", "m M").
    value = re.sub(r"\b([µμu])\s+([LlmgsA])\b", r"\1\2", value)
    value = re.sub(r"\bm\s+([LMAl])\b", r"m\1", value)
    # Carrier mobility shorthand "cm2/Vs" -> "cm2 / (V * s)".
    value = re.sub(r"/\s*Vs\b", "/ (V * s)", value)
    # Convert Unicode superscripts to explicit caret exponents.
    value = re.sub(
        r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+",
        lambda match: "^" + match.group(0).translate(_SUPERSCRIPT_TABLE),
        value,
    )
    if value.casefold() in {"percent", "percentage"}:
        value = "%"
    # Rejoin split sign + digit ("cm - 2" -> "cm -2").
    value = re.sub(r"([+-])\s+(?=\d)", r"\1", value)
    # Sheet resistance uses a dedicated dimension (ohm_per_square) with SI prefixes.
    sheet = re.fullmatch(
        r"([kMmµμu]?)(?:Ω|ohms?)\s*"
        r"(?:(?:/|per)\s*(?:sq|square|□)|(?:sq|square)\s*(?:\*\*|\^)?\s*-1)",
        value,
    )
    if sheet:
        return f"{sheet[1]}ohm_per_square"
    return value


class _UnitParser:
    """Recursive-descent parser for scientific unit expressions.

    Grammar (scientific solidus precedence):
        expr    := product ('/' product)*
        product := factor (('*')? factor)*
        factor  := atom (('**' | '^') INT | INT)?
        atom    := '(' expr ')' | IDENT

    Because ``product`` binds tighter than ``/``, ``cm2/V*s`` and ``W/m K`` parse
    naturally as ``cm**2 / (V * s)`` and ``W / (m * K)`` without regex hacks.
    """

    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self, expected: str | None = None) -> tuple[str, str]:
        tok = self.peek()
        if tok is None or (expected is not None and tok[0] != expected):
            raise ValueError("Invalid unit expression")
        self.pos += 1
        return tok

    def parse(self) -> tuple[str, bool]:
        expr, is_compound = self._expr()
        if self.peek() is not None:
            raise ValueError("Unexpected trailing tokens in unit expression")
        return expr, is_compound

    def _expr(self) -> tuple[str, bool]:
        left, compound = self._product()
        while (tok := self.peek()) is not None and tok[0] == "SLASH":
            self.take("SLASH")
            right, _ = self._product()
            left = f"({left}) / ({right})"
            compound = True
        return left, compound

    def _product(self) -> tuple[str, bool]:
        parts = [self._factor()]
        while (tok := self.peek()) is not None:
            if tok[0] == "STAR":
                self.take("STAR")
                parts.append(self._factor())
            elif tok[0] in {"IDENT", "LPAREN"}:
                parts.append(self._factor())
            else:
                break
        if len(parts) == 1:
            return parts[0], False
        return " * ".join(parts), True

    def _factor(self) -> str:
        base = self._atom()
        tok = self.peek()
        if tok is not None and tok[0] == "POW":
            self.take("POW")
            exp_tok = self.take("INT")
            return f"({base})**({exp_tok[1]})"
        if tok is not None and tok[0] == "INT":
            exp_tok = self.take("INT")
            return f"({base})**({exp_tok[1]})"
        return base

    def _atom(self) -> str:
        tok = self.peek()
        if tok is None:
            raise ValueError("Incomplete unit expression")
        if tok[0] == "LPAREN":
            self.take("LPAREN")
            inner, _ = self._expr()
            self.take("RPAREN")
            return f"({inner})"
        if tok[0] == "IDENT":
            ident = self.take("IDENT")[1]
            # Map °C symbol if passed bare inside an expression, and '%' -> 'percent'
            if ident == "%":
                return "percent"
            if ident == "‰":
                return "permille"
            return ident
        raise ValueError(f"Unexpected token {tok[1]!r} in unit expression")


def _tokenize_unit(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    length = len(text)
    while pos < length:
        if text[pos].isspace():
            pos += 1
            continue
        match = _TOKEN_RE.match(text, pos)
        if match is None or match.lastgroup == "BAD":
            raise ValueError("Unsupported unit notation")
        kind = match.lastgroup
        assert kind is not None
        lexeme = match.group(kind)
        tokens.append((kind, lexeme))
        pos = match.end()
    if not tokens:
        raise ValueError("Empty unit expression")
    return tokens


def _pint_unit(unit: str) -> str:
    """Parse a unit string into a canonical Pint expression for the closed registry."""

    cleaned = _preprocess_typography(unit)
    if not cleaned:
        raise ValueError("Empty unit")
    tokens = _tokenize_unit(cleaned)
    expr, is_compound = _UnitParser(tokens).parse()
    # Offset units (degC) cannot participate in products/quotients such as °C/min;
    # in compound expressions °C denotes a temperature interval (delta_degC = K).
    if is_compound and "degC" in expr:
        expr = re.sub(r"\bdegC\b", "delta_degC", expr)
    return expr


def convert_reported_value(value: ReportedValue, target_unit: str) -> float | None:
    """Convert only an explicit number carrying an explicit compatible unit."""

    from pint.errors import PintError

    if value.value_number is None or value.unit is None:
        return None
    unit = value.unit.strip()
    if not unit or not target_unit.strip():
        return None
    if _countable_unit(unit) is not None or _countable_unit(target_unit) is not None:
        return (
            float(value.value_number)
            if _countable_unit(unit) == _countable_unit(target_unit)
            else None
        )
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
    except (
        PintError,
        TokenError,
        AssertionError,
        TypeError,
        ValueError,
        ZeroDivisionError,
    ):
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
    if (countable := _countable_unit(unit)) is not None:
        return (float(number), countable) if math.isfinite(number) else None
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
        ZeroDivisionError,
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
    left_count, right_count = _countable_unit(left), _countable_unit(right)
    if left_count is not None or right_count is not None:
        return left_count == right_count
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
        ZeroDivisionError,
    ):
        return False


def is_concentration_unit(unit: str | None) -> bool:
    """Recognize explicit amount, mass, or fraction concentrations dimensionally."""

    from pint.errors import PintError

    if unit is None:
        return False
    if _countable_unit(unit) is not None:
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
    except (
        PintError,
        TokenError,
        AssertionError,
        TypeError,
        ValueError,
        ZeroDivisionError,
    ):
        return False


# --- Deterministic property-dimension validation ---

# Canonical expected Pint reference units for unambiguous PV & process properties.
# Only exact normalized property names are checked so compound phrases such as
# "Voc loss", "PCE retention", or "temperature ramp rate" are never misflagged.
_PROPERTY_DIMENSION_TARGETS: dict[str, tuple[str, ...]] = {
    "voc": ("V",),
    "open_circuit_voltage": ("V",),
    "jsc": ("mA / cm ** 2",),
    "short_circuit_current_density": ("mA / cm ** 2",),
    "eqe_integrated_jsc": ("mA / cm ** 2",),
    "pce": ("%",),
    "power_conversion_efficiency": ("%",),
    "ff": ("%",),
    "fill_factor": ("%",),
    "eqe": ("%",),
    "iqe": ("%",),
    "bandgap": ("eV",),
    "band_gap": ("eV",),
    "optical_bandgap": ("eV",),
    "active_area": ("cm ** 2",),
    "aperture_area": ("cm ** 2",),
    "mask_area": ("cm ** 2",),
    "cell_area": ("cm ** 2",),
    "device_area": ("cm ** 2",),
    "thickness": ("nm",),
    "film_thickness": ("nm",),
    "layer_thickness": ("nm",),
    "annealing_temperature": ("K",),
    "substrate_temperature": ("K",),
    "deposition_temperature": ("K",),
    "storage_temperature": ("K",),
    "test_temperature": ("K",),
    "temperature": ("K",),
    "annealing_time": ("s",),
    "t80": ("h",),
    "t90": ("h",),
    "t95": ("h",),
    "spin_speed": ("rpm", "Hz"),
    "rotation_speed": ("rpm", "Hz"),
    "sheet_resistance": ("ohm_per_square",),
    "light_intensity": ("mW / cm ** 2",),
    "illumination_intensity": ("mW / cm ** 2",),
    "irradiance": ("mW / cm ** 2",),
    "relative_humidity": ("rh_percent", "%"),
    "humidity": ("rh_percent", "%"),
    "carrier_mobility": ("cm ** 2 / (V * s)",),
    "electron_mobility": ("cm ** 2 / (V * s)",),
    "hole_mobility": ("cm ** 2 / (V * s)",),
    "scan_rate": ("V / s",),
    "scan_speed": ("V / s",),
}

_PROPERTY_DISQUALIFIERS = (
    "loss",
    "drop",
    "change",
    "delta",
    "shift",
    "difference",
    "ratio",
    "retention",
    "rate",
    "ramp",
    "gradient",
    "index",
    "error",
    "offset",
    "deficit",
    "gain",
    "increase",
    "decrease",
    "variation",
    "stability",
    "decay",
    "degradation",
    "per ",
    "/",
)

DimensionCheckStatus = Literal["compatible", "incompatible", "unchecked"]


def expected_units_for_property(name: str) -> tuple[str, ...] | None:
    """Return reference target units if ``name`` is an unambiguous physical property."""

    raw = name.strip().casefold()
    if not raw:
        return None
    if raw not in {"scan_rate", "scan_speed", "scan rate", "scan speed"} and any(
        token in raw for token in _PROPERTY_DISQUALIFIERS
    ):
        return None
    normalized = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    # Strip leading scan-direction or aggregation prefixes when unambiguous.
    for prefix in (
        "reverse_scan_",
        "forward_scan_",
        "stabilized_",
        "stabilised_",
        "champion_",
        "average_",
        "mean_",
        "median_",
        "initial_",
        "final_",
    ):
        if normalized.startswith(prefix):
            normalized = normalized.removeprefix(prefix)
            break
    return _PROPERTY_DIMENSION_TARGETS.get(normalized)


def check_property_unit_dimension(
    property_name: str, unit: str | None
) -> DimensionCheckStatus:
    """Check whether an explicit parseable unit matches a known property's dimension.

    Returns ``"unchecked"`` when either the property is not in the curated physical
    dimension map or the unit string is absent/unparseable (keeping behavior strictly
    conservative with zero false positives on free-form names or ratios).
    """

    try:
        from pint.errors import PintError
    except ImportError:
        return "unchecked"

    if not unit or not unit.strip():
        return "unchecked"
    targets = expected_units_for_property(property_name)
    if targets is None:
        return "unchecked"
    if _countable_unit(unit) is not None:
        return "incompatible"
    try:
        registry = _unit_registry()
        source = _pint_unit(unit)
        # Use delta_degC for dimensional checks so offset degC compares cleanly with K.
        source_for_dim = re.sub(r"\bdegC\b", "delta_degC", source)
        quantity = registry.Quantity(1.0, source_for_dim)
        for target in targets:
            if quantity.is_compatible_with(target):
                return "compatible"
        return "incompatible"
    except (PintError, TokenError, AssertionError, TypeError, ValueError):
        return "unchecked"
