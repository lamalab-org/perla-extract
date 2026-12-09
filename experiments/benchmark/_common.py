"""Shared PV metric normalization and Tufte/Doumont plotting utilities for benchmarks.

Single source of truth for ``audit_human_extractions.py``, ``plot_pv_insights.py``,
``plot_fig1_and_ed1.py``, and ``plot.py`` so metric aliases, unit conversions, and
editorial styling never drift across scripts.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

# Restrained Tufte / Doumont ink palette
INK = "#1a1f24"
SUB = "#4b5563"
MUTED = "#8c959f"
LINE = "#d4dce3"
WASH = "#f6f8fa"
BLUE = "#1d5685"
BLUE_LT = "#e8f1f8"
TEAL = "#26798e"
TEAL_LT = "#e6f4f7"
AMBER = "#c47424"
AMBER_LT = "#fbf1e4"
GREEN = "#2b7338"
GREEN_LT = "#eaf4ec"
PLUM = "#66548c"
PLUM_LT = "#f1eef7"
RED = "#b44644"

METRIC_ALIASES: dict[str, str] = {
    "pce": "PCE",
    "powerconversionefficiency": "PCE",
    "efficiency": "PCE",
    "stabilizedpce": "PCE",
    "steadystatepce": "PCE",
    "stabilizedpoweroutput": "PCE",
    "spo": "PCE",
    "voc": "Voc",
    "opencircuitvoltage": "Voc",
    "jsc": "Jsc",
    "shortcircuitcurrentdensity": "Jsc",
    "integratedjsc": "Jsc",
    "eqejsc": "Jsc",
    "ff": "FF",
    "fillfactor": "FF",
}

_NON_DIRECT_METRIC_PHRASES = (
    "difference",
    "threshold",
    "loss",
    "deficit",
    "drop",
    "ratio",
    "ideality factor",
    "enhancement factor",
    "scaling factor",
    "hysteresis factor",
    "mismatch factor",
    "exponential factor",
    "change",
    "delta",
    "retention",
    "retained",
    "remaining",
    "slope",
    "rate",
    "hysteresis",
    "gain",
    "improvement",
    "deviation",
    "discrepancy",
    "mismatch",
    "relative",
    "timing",
    "time",
    "duration",
)

# Tabulated AM1.5G Shockley-Queisser radiative open-circuit voltage limit (Ruhle 2016, Sol. Energy)
# Pairs of (Eg [eV], Voc_SQ [V]) for accurate piecewise-linear interpolation.
SQ_VOC_TABLE: tuple[tuple[float, float], ...] = (
    (1.10, 0.858),
    (1.20, 0.946),
    (1.30, 1.036),
    (1.34, 1.073),
    (1.40, 1.132),
    (1.50, 1.229),
    (1.55, 1.277),
    (1.60, 1.324),
    (1.70, 1.420),
    (1.80, 1.515),
    (1.90, 1.611),
    (2.00, 1.707),
)


def sq_voc_deficit(eg_ev: float) -> float:
    """Return AM1.5G radiative voltage deficit Eg/q - Voc_SQ (V) via Ruhle (2016) table."""

    if eg_ev <= SQ_VOC_TABLE[0][0]:
        return eg_ev - SQ_VOC_TABLE[0][1]
    if eg_ev >= SQ_VOC_TABLE[-1][0]:
        return eg_ev - SQ_VOC_TABLE[-1][1]
    for (e0, v0), (e1, v1) in zip(SQ_VOC_TABLE, SQ_VOC_TABLE[1:], strict=False):
        if e0 <= eg_ev <= e1:
            frac = (eg_ev - e0) / (e1 - e0)
            voc_sq = v0 + frac * (v1 - v0)
            return eg_ev - voc_sq
    return eg_ev - SQ_VOC_TABLE[-1][1]


def norm_key(text: str) -> str:
    """Fold unicode punctuation and case for tolerant metric/label matching."""

    cleaned = (
        text.casefold()
        .replace("µ", "u")
        .replace("μ", "u")
        .replace("²", "2")
        .replace("⁻", "-")
        .replace("−", "-")
    )
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def to_float(val: Any) -> float | None:
    """Parse a finite float safely (preserves thousands commas and scientific notation)."""

    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        s = val.strip()
        # Strip standard thousands separators like "1,240" without breaking decimal commas
        s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", s)
        # Convert European decimal comma like "20,3" when no decimal point is present
        if "," in s and "." not in s:
            s = s.replace(",", ".")
        m = re.search(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", s)
        if m:
            f = float(m.group(0))
            return f if math.isfinite(f) else None
    return None


def match_canonical_metric(raw_name: str) -> str | None:
    """Resolve concise or verbose PV metric names (including snake_case) to PCE|Voc|Jsc|FF."""

    key = norm_key(raw_name)
    if key in METRIC_ALIASES:
        return METRIC_ALIASES[key]
    low = re.sub(r"[_\-]+", " ", raw_name.casefold())
    if any(re.search(rf"\b{re.escape(skip)}\b", low) for skip in _NON_DIRECT_METRIC_PHRASES):
        return None
    if (
        re.search(r"(?<![a-z0-9])pce(?![a-z0-9])", low)
        or "power conversion efficiency" in low
        or "stabilized power output" in low
    ):
        return "PCE"
    if re.search(r"(?<![a-z0-9])voc(?![a-z0-9])", low) or "open circuit voltage" in low:
        return "Voc"
    if (
        re.search(r"(?<![a-z0-9])jsc(?![a-z0-9])", low)
        or "short circuit current" in low
        or "integrated current" in low
        or "integrated photocurrent" in low
        or "jeqe" in key
    ):
        return "Jsc"
    if re.search(r"(?<![a-z0-9])ff(?![a-z0-9])", low) or "fill factor" in low:
        return "FF"
    return None


def normalize_pv_metric(
    canonical: str, val: float | None, unit: str | None
) -> float | None:
    """Convert PV observable values into canonical units (%, V, mA cm^-2, %).

    Crucially never rescales bare low-PCE values (e.g. failed 0.5% cell without '%')
    into 50% PCE, and never rescales explicit-Volt mini-module Voc (> 10 V) into mV.
    """

    if val is None or not math.isfinite(val):
        return None
    u = (unit or "").strip().casefold()
    u_norm = norm_key(u)

    if canonical == "Voc":
        if "%" in u or "percent" in u_norm:
            return None
        if "mv" in u_norm:
            return val / 1000.0
        if "v" in u_norm:
            return val  # Trust explicit Volt unit (preserves multi-cell modules > 10 V)
        # Unitless Voc > 50 is unambiguously millivolts (e.g. 1120 -> 1.12 V)
        return val / 1000.0 if val > 50.0 else val

    if canonical == "FF":
        if "%" in u or "percent" in u_norm:
            return val
        if 0.0 < val <= 1.0:
            return val * 100.0
        return val

    if canonical == "PCE":
        # Reject non-efficiency units (e.g. "h" for "PCE peak timing" or "mW cm-2")
        if u and not (
            "%" in u
            or "percent" in u_norm
            or "pct" in u_norm
            or "frac" in u_norm
            or "ratio" in u_norm
            or "unitless" in u_norm
        ):
            return None
        # Only scale to % if explicitly marked as a fraction/ratio; never multiply bare
        # PCE <= 1.0 by 100 because failed/dead devices legitimately have 0.05-0.9% PCE!
        if ("frac" in u_norm or "ratio" in u_norm) and 0.0 < val <= 1.0:
            return val * 100.0
        return val

    if canonical == "Jsc":
        if "%" in u or "percent" in u_norm:
            return None
        # Microampere per cm^2 (e.g. indoor/low-light or dark current) -> mA cm^-2
        if "uacm" in u_norm or ("ua" in u_norm and "cm" in u_norm):
            return val / 1000.0
        # Ampere per m^2 (1 A m^-2 = 0.1 mA cm^-2)
        if "am2" in u_norm and "cm" not in u_norm and "ma" not in u_norm:
            return val / 10.0
        if "ma" in u_norm:
            # Reject bare mA (short-circuit current Isc of a module) without area denominator
            if u_norm in {"ma", "milliampere", "milliamperes"}:
                return None
            return val
        # A/cm2, A cm-2, A·cm^-2 without milli/micro prefix
        if ("acm2" in u_norm or "acm" in u_norm) and val < 0.2:
            return val * 1000.0
        return val

    return val


def extract_pv_metrics(items: list[dict[str, Any]]) -> dict[str, float]:
    """Extract canonical PV observables from a list of ReportedValue dicts."""

    out: dict[str, float] = {}
    for rv in items or []:
        if not isinstance(rv, dict):
            continue
        cname = match_canonical_metric(str(rv.get("name", "")))
        if cname is None:
            continue
        if rv.get("value_number") is not None:
            raw_v = rv.get("value_number")
        else:
            raw_v = rv.get("raw_value")
            # Skip multi-value summary ranges (e.g. "24.9 to 25.3 mA cm-2") rather than
            # silently truncating to the lower bound.
            if isinstance(raw_v, str) and re.search(
                r"\d\s*(?:to|~|–|—|-)\s*\d", raw_v, re.IGNORECASE
            ):
                continue
        unit = rv.get("unit") if isinstance(rv.get("unit"), str) else None
        norm_v = normalize_pv_metric(cname, to_float(raw_v), unit)
        if norm_v is not None and cname not in out:
            out[cname] = norm_v
    return out


def _hours_from_unit_token(val: float, unit_text: str) -> float | None:
    u = unit_text.strip().casefold()
    if not u:
        return None
    if re.search(r"(?<![a-z])(?:hours?|hrs?|h)(?![a-z])", u):
        return val
    if re.search(r"(?<![a-z])(?:days?|d)(?![a-z])", u):
        return val * 24.0
    if re.search(r"(?<![a-z])(?:weeks?|wks?)(?![a-z])", u):
        return val * 168.0
    if re.search(r"(?<![a-z])(?:months?|mos?)(?![a-z])", u):
        return val * 720.0
    if re.search(r"(?<![a-z])(?:years?|yrs?)(?![a-z])", u):
        return val * 8760.0
    if re.search(r"(?<![a-z])(?:minutes?|mins?)(?![a-z])", u):
        return val / 60.0
    if re.search(r"(?<![a-z])(?:seconds?|secs?|s)(?![a-z])", u):
        return val / 3600.0
    return None


def hours_from_value(rv: dict[str, Any] | None) -> float | None:
    """Parse a positive duration ReportedValue into hours (requires explicit time unit)."""

    if not isinstance(rv, dict):
        return None
    raw_v = (
        rv.get("value_number")
        if rv.get("value_number") is not None
        else rv.get("raw_value")
    )
    val = to_float(raw_v)
    if val is None or val <= 0:
        return None
    # Prefer the structured unit field first; when falling back to prose raw_value,
    # anchor the time unit immediately after a number so tokens like "ISOS-D-1" or
    # "minimum 500 h" never corrupt hours into days or minutes.
    explicit_unit = str(rv.get("unit") or "").strip()
    if explicit_unit:
        parsed = _hours_from_unit_token(val, explicit_unit)
        if parsed is not None:
            return parsed
    raw_str = str(rv.get("raw_value") or "")
    m = re.search(
        r"\d(?:\.\d+)?\s*(hours?|hrs?|h|days?|d|weeks?|wks?|months?|mos?|years?|yrs?|minutes?|mins?|seconds?|secs?|s)(?![a-z])",
        raw_str,
        re.IGNORECASE,
    )
    if m:
        return _hours_from_unit_token(val, m.group(1))
    return None


def minutes_from_value(rv: dict[str, Any] | None) -> float | None:
    """Parse a positive annealing/processing duration ReportedValue into minutes."""

    if not isinstance(rv, dict):
        return None
    name = norm_key(str(rv.get("name") or ""))
    if not any(k in name for k in ("time", "duration")):
        return None
    raw_v = (
        rv.get("value_number")
        if rv.get("value_number") is not None
        else rv.get("raw_value")
    )
    val = to_float(raw_v)
    if val is None or val <= 0:
        return None
    unit = str(rv.get("unit") or rv.get("raw_value") or "").casefold()
    if "hour" in unit or re.search(r"(?<![a-z])hr?s?(?![a-z])", unit):
        return val * 60.0
    if "min" in unit:
        return val
    if "sec" in unit or re.search(r"(?<![a-z])s(?![a-z])", unit):
        return val / 60.0
    return None


def temp_c_from_value(rv: dict[str, Any] | None) -> float | None:
    """Parse a temperature ReportedValue into degrees Celsius (explicit temp unit required)."""

    if not isinstance(rv, dict):
        return None
    name = norm_key(str(rv.get("name") or ""))
    # Never misparse annealing_time / duration / speed as temperature
    if any(bad in name for bad in ("time", "duration", "speed", "rpm", "rate", "pressure", "humidity")):
        return None
    if "temp" not in name and "anneal" not in name:
        return None
    raw_v = (
        rv.get("value_number")
        if rv.get("value_number") is not None
        else rv.get("raw_value")
    )
    val = to_float(raw_v)
    if val is None:
        return None
    unit = str(rv.get("unit") or rv.get("raw_value") or "").casefold()
    # Require an explicit temperature unit indicator (C, degC, K, kelvin)
    if any(k in unit for k in ("°c", "degc", "celsius")) or re.search(r"(?<![a-z])c(?![a-z])", unit):
        return val if 20.0 <= val <= 600.0 else None
    if "kelvin" in unit or re.search(r"(?<![a-z])k(?![a-z])", unit):
        c_val = val - 273.15
        return c_val if 20.0 <= c_val <= 600.0 else None
    return None


def area_cm2_from_value(rv: dict[str, Any] | None) -> float | None:
    """Parse a positive active-area ReportedValue into cm^2 (rejects um^2 / nm^2)."""

    if not isinstance(rv, dict):
        return None
    name = norm_key(str(rv.get("name") or ""))
    if "area" not in name:
        return None
    raw_v = (
        rv.get("value_number")
        if rv.get("value_number") is not None
        else rv.get("raw_value")
    )
    val = to_float(raw_v)
    if val is None or val <= 0:
        return None
    unit = str(rv.get("unit") or rv.get("raw_value") or "").casefold()
    u_norm = norm_key(unit)
    if "cm2" in u_norm or "sqcm" in u_norm:
        return val
    if "mm2" in u_norm or "sqmm" in u_norm:
        return val / 100.0
    if "um2" in u_norm or "nm2" in u_norm:
        return None
    if u_norm in {"m2", "sqm"} or re.search(r"(?<![a-z])m\^?2(?![a-z])", unit) or re.search(r"(?<![a-z])m²", unit):
        return val * 10000.0
    return None


def clean_spines(ax: Any, *, left: bool = True, bottom: bool = True) -> None:
    """Apply open Tufte framing to a matplotlib Axes."""

    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(left)
    ax.spines["bottom"].set_visible(bottom)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color(SUB)
        ax.spines[spine].set_linewidth(0.7)
    ax.tick_params(colors=SUB, width=0.7, length=3.0)


def init_style(style: str = "main") -> None:
    """Apply lama-aesthetics if installed without hard-failing in minimal envs."""

    try:
        import lama_aesthetics

        lama_aesthetics.get_style(style)
    except ImportError:
        pass


def save_figure_all(fig: Any, output_dir: Path, stem: str) -> list[Path]:
    """Save figure in PDF, 300-DPI PNG, and SVG formats and close it."""

    import matplotlib.pyplot as plt

    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for ext in ("pdf", "png", "svg"):
        path = output_dir / f"{stem}.{ext}"
        fig.savefig(
            path,
            dpi=300 if ext == "png" else None,
            bbox_inches="tight",
            facecolor="white",
        )
        written.append(path)
    plt.close(fig)
    return written
