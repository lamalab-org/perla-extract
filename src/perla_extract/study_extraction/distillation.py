"""Lossless structural back-matter distillation and physics-aware adaptive gating.

This module implements two zero-API-cost levers for cost-effective extraction:
1. ``distill_evidence_blocks`` removes non-scientific scholarly back-matter
   (References, Acknowledgements, Author Contributions, Competing Interests,
   Funding, Data/Code Availability) strictly by document structure and heading
   hierarchy — never by domain-property keyword regexes — while preserving
   Nature-style ``Methods`` and ``Extended Data`` sections that follow
   ``References``.
2. ``audit_jv_consistency`` and ``should_run_refinement`` perform deterministic
   local quality and photovoltaic J–V self-consistency checks so the expensive
   global refinement call runs only when the initial assembly draft shows real
   validation, coverage, or physical consistency risks.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import Field

from .models import EvidenceBlock, ReportedValue, StrictModel, StudyExtraction
from .scoring_claims import is_plain_number
from .scoring_vocabulary import property_name
from .units import convert_reported_value

# Pure scholarly back-matter headings that never contain primary experimental results.
_BACKMATTER_HEADING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:\d+\.?\s+)?references?(?:\s+and\s+notes)?$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?bibliography$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?notes\s+and\s+references$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?acknowledg(?:e)?ments?$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?author\s+contributions?$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?contributions?$", re.IGNORECASE),
    re.compile(
        r"^(?:\d+\.?\s+)?competing(?:\s+financial)?\s+interests?$", re.IGNORECASE
    ),
    re.compile(r"^(?:\d+\.?\s+)?conflicts?\s+of\s+interest$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?declaration\s+of\s+(?:competing\s+)?interests?$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?funding(?:\s+information)?$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?data\s+availability$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?code\s+availability$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?data\s+and\s+(?:code|materials?)\s+availability$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?reporting\s+summary$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?ethics\s+(?:declarations?|statements?)$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?peer\s+review\s+information$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?publisher['’]?s\s+note$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?additional\s+information$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?correspondence(?:\s+and\s+requests.*)?$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?online\s+content$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?open\s+access$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?reprints\s+and\s+permissions.*$", re.IGNORECASE),
)

# Scientific sections that frequently follow References (especially in Nature journals).
_SCIENTIFIC_HEADING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:\d+\.?\s+)?methods$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?materials?\s+and\s+methods$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?experimental(?:\s+(?:section|procedures?|methods?|details?))?$", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?extended\s+data\b", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?supplementary\b", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?supporting\s+information\b", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?appendix\b", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?device\s+fabrication\b", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?characterization\b", re.IGNORECASE),
    re.compile(r"^(?:\d+\.?\s+)?results(?:\s+and\s+discussion)?$", re.IGNORECASE),
)

# Standalone numbered reference lines (e.g. "[12] Smith, J. et al. Nature 600, 123 (2024).")
_NUMBERED_CITATION_LINE_RE = re.compile(
    r"^(?:\[\d{1,3}\]|\d{1,3}\.)\s+[A-Z][^\n]{15,}\(\d{4}\)|doi:\s*10\.\d{4,9}/",
    re.IGNORECASE,
)


class DistillationReport(StrictModel):
    """Auditable accounting of structural back-matter removal."""

    total_blocks: int = Field(ge=0)
    kept_blocks: int = Field(ge=0)
    dropped_blocks: int = Field(ge=0)
    total_characters: int = Field(ge=0)
    kept_characters: int = Field(ge=0)
    dropped_characters: int = Field(ge=0)
    character_reduction_pct: float = Field(ge=0.0, le=100.0)
    approx_tokens_saved: int = Field(ge=0)
    dropped_by_section: dict[str, int] = Field(default_factory=dict)
    dropped_block_ids: list[str] = Field(default_factory=list)
    fallback_used: bool = False


class JVConsistencyIssue(StrictModel):
    """One deterministic photovoltaic J–V self-consistency or physical bound flag."""

    record_kind: Literal["performance_observations", "population_statistics"]
    record_id: str
    reason: str
    reported_pce_pct: float | None = None
    implied_pce_pct: float | None = None
    discrepancy_pct_points: float | None = None
    voc_v: float | None = None
    jsc_ma_cm2: float | None = None
    ff_fraction: float | None = None


class JVConsistencyAudit(StrictModel):
    """Summary of physics-based J–V checks across a StudyExtraction."""

    checked_records: int = Field(ge=0)
    consistent_records: int = Field(ge=0)
    issues: list[JVConsistencyIssue] = Field(default_factory=list)


class AdaptiveRefinementDecision(StrictModel):
    """Deterministic local decision on whether to invoke global refinement."""

    run_refinement: bool
    reasons: list[str] = Field(default_factory=list)
    validation_issue_count: int = Field(ge=0)
    jv_issue_count: int = Field(ge=0)
    claim_coverage_rate: float | None = None
    coverage_threshold: float = Field(ge=0.0, le=1.0)
    device_family_count: int = Field(ge=0)
    jv_audit: JVConsistencyAudit


def _clean_heading(text: str) -> str:
    return " ".join(text.strip().strip("#:*•-–—").split())


def _is_backmatter_heading(text: str) -> bool:
    cleaned = _clean_heading(text)
    if not cleaned or len(cleaned) > 90:
        return False
    return any(pattern.match(cleaned) for pattern in _BACKMATTER_HEADING_PATTERNS)


def _is_scientific_heading(text: str) -> bool:
    cleaned = _clean_heading(text)
    if not cleaned or len(cleaned) > 120:
        return False
    return any(pattern.match(cleaned) for pattern in _SCIENTIFIC_HEADING_PATTERNS)


def _is_heading_block(block: EvidenceBlock) -> bool:
    if block.kind.casefold() in {"heading", "section_header", "title"}:
        return True
    lines = [line.strip() for line in block.text.splitlines() if line.strip()]
    return len(lines) == 1 and len(lines[0]) <= 80


def _classify_section_path(section_path: Sequence[str]) -> tuple[str | None, str | None]:
    """Return ``('scientific', label)`` or ``('backmatter', label)`` from section_path.

    Checks deepest heading first so a ``Methods`` subsection nested beneath any
    wrapper is always kept, and ``References`` inside ``Methods`` is dropped.
    """

    for segment in reversed(section_path):
        if _is_scientific_heading(segment):
            return ("scientific", _clean_heading(segment))
        if _is_backmatter_heading(segment):
            return ("backmatter", _clean_heading(segment))
    return (None, None)


def _looks_like_bibliography_block(block: EvidenceBlock) -> bool:
    """Detect dense bibliography blocks when parser section paths are missing."""

    if block.kind.casefold() in {"table", "caption", "figure"}:
        return False
    lines = [line.strip() for line in block.text.splitlines() if line.strip()]
    if len(lines) < 3:
        return False
    citation_lines = sum(bool(_NUMBERED_CITATION_LINE_RE.search(line)) for line in lines)
    return citation_lines >= max(3, int(0.6 * len(lines)))


def distill_evidence_blocks(
    blocks: Sequence[EvidenceBlock],
) -> tuple[list[EvidenceBlock], DistillationReport]:
    """Remove scholarly back-matter blocks losslessly using document structure.

    Tracks state independently per document source (``main`` vs ``supplement``)
    and resumes keeping blocks immediately when a scientific section such as
    ``Methods`` or ``Extended Data`` follows ``References``.
    """

    total_blocks = len(blocks)
    total_chars = sum(block.character_count for block in blocks)
    if not blocks:
        return [], DistillationReport(
            total_blocks=0,
            kept_blocks=0,
            dropped_blocks=0,
            total_characters=0,
            kept_characters=0,
            dropped_characters=0,
            character_reduction_pct=0.0,
            approx_tokens_saved=0,
        )

    kept: list[EvidenceBlock] = []
    dropped_ids: list[str] = []
    dropped_sections: Counter[str] = Counter()
    active_backmatter_by_source: dict[str, str | None] = {}

    for block in blocks:
        source = block.source
        current_backmatter = active_backmatter_by_source.get(source)

        # 1. Explicit parser section_path takes precedence when present.
        path_kind, path_label = _classify_section_path(block.section_path)
        if path_kind == "scientific":
            active_backmatter_by_source[source] = None
            kept.append(block)
            continue
        if path_kind == "backmatter":
            active_backmatter_by_source[source] = path_label
            # Never drop a scientific table unless explicitly inside references/contributions.
            if block.kind.casefold() == "table" and path_label and "reference" not in path_label.casefold() and "contribution" not in path_label.casefold():
                kept.append(block)
            else:
                dropped_ids.append(block.block_id)
                dropped_sections[path_label or "backmatter"] += 1
            continue

        # If the block carries an explicit non-empty section_path that is no longer
        # nested under a back-matter section, clear inherited back-matter state.
        if block.section_path and current_backmatter is not None:
            active_backmatter_by_source[source] = None
            current_backmatter = None

        # Native typography blocks carry page-local formulas/subscripts and often
        # have an empty section_path; never drop them due to trailing back-matter state.
        if not block.section_path and (
            block.kind.casefold() == "typography"
            or bool(block.metadata.get("native_typography"))
            or str(block.metadata.get("source_kind", "")).casefold() == "native_typography"
        ):
            kept.append(block)
            continue

        # 2. Standalone heading blocks update per-source state (important for PyMuPDF).
        if _is_heading_block(block):
            first_line = block.text.strip()
            if _is_scientific_heading(first_line):
                active_backmatter_by_source[source] = None
                kept.append(block)
                continue
            if _is_backmatter_heading(first_line):
                label = _clean_heading(first_line)
                active_backmatter_by_source[source] = label
                dropped_ids.append(block.block_id)
                dropped_sections[label] += 1
                continue

        # 3. Check for multi-line blocks starting with a scientific or backmatter heading.
        lines = [line.strip() for line in block.text.splitlines() if line.strip()]
        if lines and _is_scientific_heading(lines[0]):
            active_backmatter_by_source[source] = None
            kept.append(block)
            continue
        if lines and _is_backmatter_heading(lines[0]) and len(lines[0]) <= 60:
            label = _clean_heading(lines[0])
            active_backmatter_by_source[source] = label
            dropped_ids.append(block.block_id)
            dropped_sections[label] += 1
            continue

        # 4. If currently inside an active back-matter section, drop non-table blocks.
        if current_backmatter is not None:
            if block.kind.casefold() == "table" and "reference" not in current_backmatter.casefold():
                kept.append(block)
            else:
                dropped_ids.append(block.block_id)
                dropped_sections[current_backmatter] += 1
            continue

        # 5. Drop explicit bibliography/reference blocks even without a heading.
        if (
            str(block.metadata.get("docling_label", "")).casefold() == "reference"
            or _looks_like_bibliography_block(block)
        ):
            dropped_ids.append(block.block_id)
            dropped_sections["References (unheaded)"] += 1
            continue

        kept.append(block)

    # Safety fallback: never return an empty document when input was non-empty.
    if not kept:
        return list(blocks), DistillationReport(
            total_blocks=total_blocks,
            kept_blocks=total_blocks,
            dropped_blocks=0,
            total_characters=total_chars,
            kept_characters=total_chars,
            dropped_characters=0,
            character_reduction_pct=0.0,
            approx_tokens_saved=0,
            fallback_used=True,
        )

    kept_chars = sum(block.character_count for block in kept)
    dropped_chars = total_chars - kept_chars
    reduction_pct = (dropped_chars / total_chars * 100.0) if total_chars else 0.0
    return kept, DistillationReport(
        total_blocks=total_blocks,
        kept_blocks=len(kept),
        dropped_blocks=len(dropped_ids),
        total_characters=total_chars,
        kept_characters=kept_chars,
        dropped_characters=dropped_chars,
        character_reduction_pct=round(reduction_pct, 2),
        approx_tokens_saved=dropped_chars // 4,
        dropped_by_section=dict(dropped_sections),
        dropped_block_ids=dropped_ids,
    )


def _extract_jv_quad(
    metrics: Sequence[ReportedValue], *, group: Literal["performance", "population"]
) -> tuple[float | None, float | None, float | None, float | None, float]:
    """Convert plain numeric PCE (%), Voc (V), Jsc (mA/cm²), FF (0–1), and P_in (mW/cm²)."""

    pce_pct: float | None = None
    voc_v: float | None = None
    jsc_ma: float | None = None
    ff_frac: float | None = None
    irradiance_mw_cm2 = 100.0

    for item in metrics:
        if not is_plain_number(item) or item.unit is None:
            continue
        canonical_name = property_name(item.name)
        if canonical_name == "pce" and pce_pct is None:
            pct = convert_reported_value(item, "percent")
            if pct is not None:
                pce_pct = pct
            else:
                frac = convert_reported_value(item, "dimensionless")
                if frac is not None and 0.0 < frac <= 1.0:
                    pce_pct = frac * 100.0
        elif canonical_name == "voc" and voc_v is None:
            voc_v = convert_reported_value(item, "volt")
        elif canonical_name == "jsc" and jsc_ma is None:
            jsc_ma = convert_reported_value(item, "milliampere / centimeter ** 2")
        elif canonical_name == "ff" and ff_frac is None:
            pct = convert_reported_value(item, "percent")
            if pct is not None:
                ff_frac = pct / 100.0
            else:
                frac = convert_reported_value(item, "dimensionless")
                if frac is not None:
                    ff_frac = frac / 100.0 if frac > 1.0 else frac
        elif any(
            token in canonical_name
            for token in ("illumination", "irradiance", "lightintensity", "intensity")
        ):
            converted = convert_reported_value(item, "milliwatt / centimeter ** 2")
            if converted is not None and converted > 0:
                irradiance_mw_cm2 = converted

    return pce_pct, voc_v, jsc_ma, ff_frac, irradiance_mw_cm2


def audit_jv_consistency(
    study: StudyExtraction, *, abs_tol_pct: float = 1.5
) -> JVConsistencyAudit:
    """Verify photovoltaic J–V product consistency and physical bounds locally.

    Checks ``PCE ≈ Jsc * Voc * FF * (100 / P_in)`` on every performance
    observation and population statistic that reports all four plain numeric
    parameters, catching cross-device attribution swaps at zero API cost.
    """

    device_info = {
        dev.device_id: (
            next(
                (
                    fam.polarity
                    for fam in study.device_families
                    if fam.family_id == dev.family_id
                ),
                "not_reported",
            ),
            " ".join(
                part
                for part in (
                    dev.device_id,
                    dev.label,
                    dev.variant or "",
                    next(
                        (
                            fam.label
                            for fam in study.device_families
                            if fam.family_id == dev.family_id
                        ),
                        "",
                    ),
                )
                if part
            ).casefold(),
        )
        for dev in study.individual_devices
    }
    family_info = {
        fam.family_id: (fam.polarity, f"{fam.family_id} {fam.label} {fam.variant or ''}".casefold())
        for fam in study.device_families
    }
    _module_re = re.compile(r"\b(?:mini[-\s]?module|module|sub[-\s]?cell|series|large[-\s]?area)\b")

    checked = 0
    consistent = 0
    issues: list[JVConsistencyIssue] = []

    def _check(
        record_kind: Literal["performance_observations", "population_statistics"],
        record_id: str,
        metrics: Sequence[ReportedValue],
        polarity: str,
        context_text: str,
    ) -> None:
        nonlocal checked, consistent
        group: Literal["performance", "population"] = (
            "performance" if record_kind == "performance_observations" else "population"
        )
        pce, voc, jsc, ff, irradiance = _extract_jv_quad(metrics, group=group)
        is_module = bool(_module_re.search(f"{record_id.casefold()} {context_text}")) or (
            voc is not None and voc > 3.5
        )
        max_pce = 70.0 if polarity == "tandem" else 50.0
        max_voc = 100.0 if is_module else 5.0
        # Always check single-parameter physical bounds when present.
        bound_errors: list[str] = []
        if pce is not None and not (0.0 < pce <= max_pce):
            bound_errors.append(f"PCE={pce:.3g}% outside physical bounds (0, {max_pce}]")
        if ff is not None and not (0.0 < ff <= 1.0):
            bound_errors.append(f"FF={ff * 100:.3g}% outside physical bounds (0, 100%]")
        if voc is not None and not (0.0 < voc <= max_voc):
            bound_errors.append(
                f"Voc={voc:.3g} V outside physical bounds (0, {max_voc:g}] V"
            )
        if jsc is not None and not (0.0 < jsc <= 60.0):
            bound_errors.append(f"Jsc={jsc:.3g} mA/cm2 outside physical bounds (0, 60]")

        if pce is not None and voc is not None and jsc is not None and ff is not None:
            checked += 1
            implied = jsc * voc * ff * (100.0 / irradiance)
            diff = abs(pce - implied)
            # For series-connected modules where Voc is total module voltage (> 2.2 V,
            # impossible for a single-junction cell) and Jsc is per-subcell current
            # density, implied / pce ≈ N_subcells (integer >= 2).
            module_subcell_consistent = False
            if is_module and voc > 2.2 and pce > 0 and implied > pce * 1.5:
                ratio = implied / pce
                nearest_n = round(ratio)
                if 2 <= nearest_n <= 40 and abs(ratio - nearest_n) / nearest_n <= 0.08:
                    module_subcell_consistent = True
            if bound_errors or (diff > abs_tol_pct and not module_subcell_consistent):
                reason_parts = list(bound_errors)
                if diff > abs_tol_pct and not module_subcell_consistent:
                    reason_parts.append(
                        f"J-V mismatch: reported PCE={pce:.2f}% vs implied {implied:.2f}% "
                        f"(|Δ|={diff:.2f} pp > {abs_tol_pct:.2f} pp)"
                    )
                issues.append(
                    JVConsistencyIssue(
                        record_kind=record_kind,
                        record_id=record_id,
                        reason="; ".join(reason_parts),
                        reported_pce_pct=round(pce, 4),
                        implied_pce_pct=round(implied, 4),
                        discrepancy_pct_points=round(diff, 4),
                        voc_v=round(voc, 4),
                        jsc_ma_cm2=round(jsc, 4),
                        ff_fraction=round(ff, 4),
                    )
                )
            else:
                consistent += 1
        elif bound_errors:
            checked += 1
            issues.append(
                JVConsistencyIssue(
                    record_kind=record_kind,
                    record_id=record_id,
                    reason="; ".join(bound_errors),
                    reported_pce_pct=pce,
                    voc_v=voc,
                    jsc_ma_cm2=jsc,
                    ff_fraction=ff,
                )
            )

    for obs in study.performance_observations:
        if obs.measurement_type in {"jv_scan", "certified_measurement", "not_reported"}:
            polarity, ctx = device_info.get(obs.device_id, ("not_reported", ""))
            _check(
                "performance_observations", obs.observation_id, obs.metrics, polarity, ctx
            )

    for pop in study.population_statistics:
        if pop.statistic_type in {"mean", "median", "maximum"}:
            polarity, ctx = (
                family_info.get(pop.family_id, ("not_reported", ""))
                if pop.family_id is not None
                else ("not_reported", "")
            )
            _check(
                "population_statistics",
                pop.population_id,
                pop.metrics,
                polarity,
                f"{ctx} {pop.label.casefold()}",
            )

    return JVConsistencyAudit(
        checked_records=checked,
        consistent_records=consistent,
        issues=issues,
    )


def should_run_refinement(
    study: StudyExtraction,
    validation: Mapping[str, object],
    coverage: Mapping[str, object] | None,
    *,
    coverage_threshold: float = 0.95,
    jv_abs_tol_pct: float = 1.5,
    require_coverage: bool = False,
) -> AdaptiveRefinementDecision:
    """Decide locally whether the expensive global refinement call is justified.

    Skips global refinement only when the assembled draft has zero validation
    issues, zero J–V physics inconsistencies, at least one extracted device
    family, and target claim coverage at or above ``coverage_threshold``.
    When ``require_coverage`` is true (claim reading was requested), a missing
    coverage audit keeps global refinement enabled rather than treating it as
    a passed gate.
    """

    raw_issues = validation.get("issues", [])
    validation_issue_count = len(raw_issues) if isinstance(raw_issues, list) else 0
    jv_audit = audit_jv_consistency(study, abs_tol_pct=jv_abs_tol_pct)
    jv_issue_count = len(jv_audit.issues)
    family_count = len(study.device_families)

    coverage_rate: float | None = None
    if coverage is not None:
        counts = coverage.get("counts", {})
        if isinstance(counts, Mapping):
            if any(k in counts for k in ("covered", "possible_match", "unmatched")):
                covered = int(counts.get("covered", 0) or 0)
                possible = int(counts.get("possible_match", 0) or 0)
                unmatched = int(counts.get("unmatched", 0) or 0)
                total = covered + possible + unmatched
            else:
                total = int(counts.get("target_claims", 0) or 0)
                covered = int(counts.get("covered_target_claims", 0) or 0)
            coverage_rate = (covered / total) if total > 0 else 1.0

    reasons: list[str] = []
    if family_count == 0:
        reasons.append("assembly draft extracted zero device families")
    if validation_issue_count > 0:
        reasons.append(f"assembly draft has {validation_issue_count} validation issue(s)")
    if jv_issue_count > 0:
        reasons.append(f"assembly draft has {jv_issue_count} J-V consistency issue(s)")
    if require_coverage and coverage is None:
        reasons.append("requested claim reading produced no coverage audit")
    elif coverage_rate is not None and coverage_rate < coverage_threshold:
        reasons.append(
            f"target claim coverage {coverage_rate:.1%} is below threshold {coverage_threshold:.1%}"
        )

    return AdaptiveRefinementDecision(
        run_refinement=bool(reasons),
        reasons=reasons or ["draft passed validation, J-V physics, and coverage gates"],
        validation_issue_count=validation_issue_count,
        jv_issue_count=jv_issue_count,
        claim_coverage_rate=coverage_rate,
        coverage_threshold=coverage_threshold,
        device_family_count=family_count,
        jv_audit=jv_audit,
    )
