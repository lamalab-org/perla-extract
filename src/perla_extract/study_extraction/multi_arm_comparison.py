"""Paired multi-arm statistical comparison, non-inferiority testing, and Source Data export.

All comparisons operate at the paper level: repeated runs on the same paper are
averaged before resampling so repeated trials never inflate the effective sample
size. Resampling is strictly paired across the shared paper set using deterministic
seeds so every figure, table, and confidence interval is reproducible.
"""

from __future__ import annotations

import csv
import itertools
import math
import random
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from pydantic import Field

from .evaluation import EvaluationReport, FactScoreView
from .models import StrictModel
from .scoring_coverage import FACT_GROUPS, FactGroup
from .scoring_fields import IMPORTANT_FIELDS

CORE_PV_METRIC_KEYS: tuple[str, ...] = (
    "measurement:pce",
    "measurement:voc",
    "measurement:jsc",
    "measurement:ff",
)

# Canonical benchmark important-field specs: (id, label, keys, is_subfield)
# Includes all IMPORTANT_FIELDS (merging processing:spinspeed with processing:speed)
# plus the stability_outcomes subfield for T80 / retention tracking.
IMPORTANT_FIELD_SPECS: tuple[tuple[str, str, tuple[str, ...], bool], ...] = (
    *(
        (
            key,
            label,
            ("processing:spinspeed", "processing:speed")
            if key == "processing:speed"
            else (key,),
            False,
        )
        for key, label in IMPORTANT_FIELDS.items()
    ),
    ("subfield:stability_outcomes", "Stability outcomes", ("stability_outcomes",), True),
)
_IMPORTANT_FIELD_KEYS: tuple[str, ...] = tuple(
    dict.fromkeys(
        k
        for _, _, keys, is_sf in IMPORTANT_FIELD_SPECS
        if not is_sf
        for k in keys
    )
)


class PairedMetricComparison(StrictModel):
    """Paired baseline-vs-candidate summary for one paper-level metric."""

    metric: str
    paper_count: int = Field(ge=0)
    baseline_mean: float | None = None
    candidate_mean: float | None = None
    delta_mean: float | None = None
    ci95_lower: float | None = None
    ci95_upper: float | None = None
    p_value_two_sided: float | None = None
    p_value_holm: float | None = None
    non_inferiority_margin: float | None = None
    non_inferior: bool | None = None


class ErrorDecomposition(StrictModel):
    """Partition reference facts into mutually exclusive match and error buckets.

    Counts are averaged across repeats within each paper and summed across the
    shared paper set (rounded to nearest integer for totals while preserving
    exact repeat-averaged F1 rates), using disjoint truth-path sets so every
    reference fact belongs to exactly one bucket:
    ``strict_matched + attribution_only_errors + missing_or_value_errors == truth_facts``.
    """

    arm_id: str
    paper_count: int = Field(ge=0)
    truth_facts: int = Field(ge=0)
    predicted_facts: int = Field(ge=0)
    strict_matched: int = Field(ge=0)
    attribution_only_errors: int = Field(ge=0)
    missing_or_value_errors: int = Field(ge=0)
    extra_predictions: int = Field(ge=0)
    scoring_issue_count: int = Field(ge=0)
    strict_f1: float | None = None
    recovery_f1: float | None = None


class GroupSummary(StrictModel):
    """Micro and macro P/R/F1 (with paper-level bootstrap 95% CIs) for one scientific fact group."""

    group: FactGroup
    predicted: int = Field(ge=0)
    truth: int = Field(ge=0)
    matched: int = Field(ge=0)
    micro_precision: float | None = None
    micro_recall: float | None = None
    micro_f1: float | None = None
    macro_precision: float | None = None
    macro_precision_ci95_lower: float | None = None
    macro_precision_ci95_upper: float | None = None
    macro_recall: float | None = None
    macro_recall_ci95_lower: float | None = None
    macro_recall_ci95_upper: float | None = None
    macro_f1: float | None = None
    macro_f1_ci95_lower: float | None = None
    macro_f1_ci95_upper: float | None = None


class ImportantFieldSummary(StrictModel):
    """Pooled strict and value-recovery P/R/F1 for one high-priority PV field."""

    field_key: str
    field_label: str
    strict_predicted: int = Field(ge=0)
    strict_truth: int = Field(ge=0)
    strict_matched: int = Field(ge=0)
    strict_precision: float | None = None
    strict_recall: float | None = None
    strict_f1: float | None = None
    recovery_matched: int = Field(ge=0)
    recovery_precision: float | None = None
    recovery_recall: float | None = None
    recovery_f1: float | None = None


class ArmPaperMetrics(StrictModel):
    """Per-paper summary after averaging any repeated runs on the same paper."""

    arm_id: str
    arm_label: str
    paper_id: str
    repeat_count: int = Field(ge=1)
    truth_fact_count: float = 0.0
    predicted_fact_count: float = 0.0
    extra_predictions: float = 0.0
    core_macro_f1: float | None = None
    core_micro_f1: float | None = None
    core_micro_precision: float | None = None
    core_micro_recall: float | None = None
    recovery_macro_f1: float | None = None
    important_fields_strict_f1: float | None = None
    important_fields_recovery_f1: float | None = None
    pv_metrics_strict_f1: float | None = None
    pv_metrics_recovery_f1: float | None = None
    group_f1: dict[FactGroup, float | None] = Field(default_factory=dict)
    group_precision: dict[FactGroup, float | None] = Field(default_factory=dict)
    group_recall: dict[FactGroup, float | None] = Field(default_factory=dict)
    delta_core_macro_f1: float | None = None
    cost_usd: float | None = None
    cost_tracking_complete: bool = False
    token_tracking_complete: bool = False
    total_tokens: float | None = None
    prompt_tokens: float | None = None
    completion_tokens: float | None = None
    elapsed_seconds: float | None = None
    live_calls: float | None = None
    verified_rate: float | None = None
    scoring_issues: float = 0.0


class ArmComparisonSummary(StrictModel):
    """Aggregate quality, efficiency, Pareto status, and non-inferiority verdict."""

    arm_id: str
    arm_label: str
    is_baseline: bool = False
    paper_count: int = Field(ge=1)
    core_macro_f1: float | None = None
    core_macro_f1_ci95_lower: float | None = None
    core_macro_f1_ci95_upper: float | None = None
    core_micro_precision: float | None = None
    core_micro_recall: float | None = None
    core_micro_f1: float | None = None
    recovery_macro_f1: float | None = None
    important_fields_strict_f1: float | None = None
    important_fields_recovery_f1: float | None = None
    important_fields_mean_strict_f1: float | None = None
    important_fields_strict_f1_ci95_lower: float | None = None
    important_fields_strict_f1_ci95_upper: float | None = None
    important_fields_mean_recovery_f1: float | None = None
    important_fields_recovery_f1_ci95_lower: float | None = None
    important_fields_recovery_f1_ci95_upper: float | None = None
    pv_metrics_strict_f1: float | None = None
    pv_metrics_recovery_f1: float | None = None
    pv_metrics_mean_recovery_f1: float | None = None
    pv_metrics_recovery_f1_ci95_lower: float | None = None
    pv_metrics_recovery_f1_ci95_upper: float | None = None
    mean_cost_usd: float | None = None
    total_cost_usd: float | None = None
    observed_mean_cost_usd: float | None = None
    observed_total_cost_usd: float | None = None
    cost_tracking_complete: bool = False
    token_tracking_complete: bool = False
    mean_total_tokens: float | None = None
    mean_elapsed_seconds: float | None = None
    mean_live_calls: float | None = None
    mean_verified_rate: float | None = None
    extra_prediction_rate: float | None = None
    cost_reduction_pct: float | None = None
    token_reduction_pct: float | None = None
    f1_retention_pct: float | None = None
    pareto_optimal: bool = False
    non_inferiority_verdict: Literal[
        "baseline", "pass", "fail", "inconclusive"
    ] = "inconclusive"
    groups: dict[FactGroup, GroupSummary]
    important_fields: list[ImportantFieldSummary] = Field(default_factory=list)
    error_decomposition: ErrorDecomposition
    paired_deltas: list[PairedMetricComparison] = Field(default_factory=list)


class MultiArmComparisonReport(StrictModel):
    """Complete multi-arm paired benchmark comparison ready for tables and plots."""

    baseline_arm_id: str
    shared_paper_ids: list[str]
    bootstrap_samples: int = Field(ge=0)
    permutation_samples: int = Field(ge=0)
    seed: int
    margin_macro_f1: float = Field(ge=0)
    margin_group_pr: float = Field(ge=0)
    arms: list[ArmComparisonSummary]
    per_paper: list[ArmPaperMetrics]


def _mean(values: Sequence[float | None]) -> float | None:
    defined = [v for v in values if v is not None and math.isfinite(v)]
    return sum(defined) / len(defined) if defined else None


def _view_macro_f1(view: FactScoreView) -> float | None:
    return _mean([score.f1 for score in view.groups.values()])


def _subset_view_micro_f1(
    view: FactScoreView, keys: Sequence[str], *, include_stability_outcomes: bool = False
) -> float | None:
    predicted = 0
    truth = 0
    matched = 0
    for key in keys:
        score = view.fields.get(key)
        if score is not None:
            predicted += score.predicted
            truth += score.truth
            matched += score.matched
    if include_stability_outcomes:
        stab = view.subfields.get("stability_outcomes")
        if stab is not None:
            predicted += stab.predicted
            truth += stab.truth
            matched += stab.matched
    return 2.0 * matched / (predicted + truth) if (predicted + truth) > 0 else None


def _bootstrap_ci95(
    values: Sequence[float], *, n_samples: int, seed: int
) -> tuple[float | None, float | None]:
    if len(values) < 2 or n_samples <= 0:
        return None, None
    rng = random.Random(seed)
    n = len(values)
    means = sorted(
        sum(rng.choice(values) for _ in range(n)) / n for _ in range(n_samples)
    )
    return (
        means[int(0.025 * (n_samples - 1))],
        means[int(0.975 * (n_samples - 1))],
    )


def _paired_sign_flip_pvalue(
    diffs: Sequence[float], *, n_permutations: int, seed: int
) -> float | None:
    """Two-sided paired sign-flip permutation test on paper-level differences."""

    n = len(diffs)
    if n == 0:
        return None
    observed = abs(sum(diffs) / n)
    if observed == 0.0:
        return 1.0
    if n <= 12:
        total = 1 << n
        extreme = 0
        for signs in itertools.product((-1.0, 1.0), repeat=n):
            stat = abs(sum(s * d for s, d in zip(signs, diffs)) / n)
            if stat >= observed - 1e-12:
                extreme += 1
        return extreme / total
    if n_permutations <= 0:
        return None
    rng = random.Random(seed)
    extreme = 0
    for _ in range(n_permutations):
        stat = abs(
            sum((1.0 if rng.random() < 0.5 else -1.0) * d for d in diffs) / n
        )
        if stat >= observed - 1e-12:
            extreme += 1
    return (extreme + 1) / (n_permutations + 1)


def _holm_bonferroni(p_values: Sequence[float | None]) -> list[float | None]:
    """Step-down Holm-Bonferroni family-wise error correction."""

    indexed = [
        (idx, p) for idx, p in enumerate(p_values) if p is not None and math.isfinite(p)
    ]
    if not indexed:
        return [None] * len(p_values)
    indexed.sort(key=lambda item: item[1])
    m = len(indexed)
    adjusted: list[float | None] = [None] * len(p_values)
    running_max = 0.0
    for rank, (idx, p) in enumerate(indexed):
        val = min(1.0, (m - rank) * p)
        running_max = max(running_max, val)
        adjusted[idx] = running_max
    return adjusted


def _summarize_paper_repeats(
    arm_id: str,
    arm_label: str,
    paper_id: str,
    reports: Sequence[EvaluationReport],
) -> ArmPaperMetrics:
    group_f1: dict[FactGroup, float | None] = {}
    group_precision: dict[FactGroup, float | None] = {}
    group_recall: dict[FactGroup, float | None] = {}
    for group in FACT_GROUPS:
        group_f1[group] = _mean([r.core_facts.groups[group].f1 for r in reports])
        group_precision[group] = _mean(
            [r.core_facts.groups[group].precision for r in reports]
        )
        group_recall[group] = _mean(
            [r.core_facts.groups[group].recall for r in reports]
        )

    eff = [r.run_efficiency for r in reports if r.run_efficiency is not None]
    vals = [
        r.prediction_validation
        for r in reports
        if r.prediction_validation is not None
    ]
    cost_complete = len(eff) == len(reports) and all(
        e.cost_tracking_complete and e.cost_usd is not None for e in eff
    )
    token_complete = len(eff) == len(reports) and all(
        e.token_tracking_complete is not False for e in eff
    )
    valid_token_eff = [e for e in eff if e.token_tracking_complete is not False]
    truth_facts_avg = sum(r.core_facts.micro.truth for r in reports) / len(reports)
    pred_facts_avg = sum(r.core_facts.micro.predicted for r in reports) / len(reports)
    extra_preds_avg = sum(
        max(0, r.core_facts.micro.predicted - r.core_facts.micro.matched)
        for r in reports
    ) / len(reports)
    return ArmPaperMetrics(
        arm_id=arm_id,
        arm_label=arm_label,
        paper_id=paper_id,
        repeat_count=len(reports),
        truth_fact_count=truth_facts_avg,
        predicted_fact_count=pred_facts_avg,
        extra_predictions=extra_preds_avg,
        core_macro_f1=_mean([_view_macro_f1(r.core_facts) for r in reports]),
        core_micro_f1=_mean([r.core_facts.micro.f1 for r in reports]),
        core_micro_precision=_mean([r.core_facts.micro.precision for r in reports]),
        core_micro_recall=_mean([r.core_facts.micro.recall for r in reports]),
        recovery_macro_f1=_mean(
            [_view_macro_f1(r.core_facts.recovery) for r in reports]
        ),
        important_fields_strict_f1=_mean(
            [
                _subset_view_micro_f1(
                    r.core_facts,
                    _IMPORTANT_FIELD_KEYS,
                    include_stability_outcomes=True,
                )
                for r in reports
            ]
        ),
        important_fields_recovery_f1=_mean(
            [
                _subset_view_micro_f1(
                    r.core_facts.recovery,
                    _IMPORTANT_FIELD_KEYS,
                    include_stability_outcomes=True,
                )
                for r in reports
            ]
        ),
        pv_metrics_strict_f1=_mean(
            [_subset_view_micro_f1(r.core_facts, CORE_PV_METRIC_KEYS) for r in reports]
        ),
        pv_metrics_recovery_f1=_mean(
            [
                _subset_view_micro_f1(r.core_facts.recovery, CORE_PV_METRIC_KEYS)
                for r in reports
            ]
        ),
        group_f1=group_f1,
        group_precision=group_precision,
        group_recall=group_recall,
        cost_usd=_mean([e.cost_usd for e in eff]) if eff else None,
        cost_tracking_complete=cost_complete,
        token_tracking_complete=token_complete,
        total_tokens=_mean([float(e.total_tokens) for e in valid_token_eff])
        if valid_token_eff
        else None,
        prompt_tokens=_mean([float(e.prompt_tokens) for e in valid_token_eff])
        if valid_token_eff
        else None,
        completion_tokens=_mean([float(e.completion_tokens) for e in valid_token_eff])
        if valid_token_eff
        else None,
        elapsed_seconds=_mean([e.elapsed_seconds for e in eff]) if eff else None,
        live_calls=_mean([float(e.live_calls) for e in eff]) if eff else None,
        verified_rate=(
            sum(v.status == "verified" for v in vals) / len(vals) if vals else None
        ),
        scoring_issues=sum(len(r.core_facts.issues) for r in reports) / len(reports),
    )


def _round_partition(total: int, parts: Sequence[float]) -> list[int]:
    """Round non-negative ``parts`` to integers summing exactly to ``total``."""

    if total <= 0 or not parts:
        return [0 for _ in parts]
    clamped = [max(0.0, float(p)) for p in parts]
    raw_sum = sum(clamped)
    if raw_sum <= 0:
        out = [0 for _ in parts]
        out[-1] = total
        return out
    scaled = [p * (total / raw_sum) for p in clamped]
    floors = [math.floor(v) for v in scaled]
    remainder = total - sum(floors)
    order = sorted(
        range(len(scaled)),
        key=lambda idx: (scaled[idx] - floors[idx], -idx),
        reverse=True,
    )
    for idx in order[: max(0, remainder)]:
        floors[idx] += 1
    return floors


def _error_decomposition(
    arm_id: str,
    reports_by_paper: Mapping[str, Sequence[EvaluationReport]],
    shared_paper_ids: Sequence[str],
) -> tuple[ErrorDecomposition, float, float, float]:
    """Decompose truth facts into disjoint sets, averaging repeats within each paper.

    Returns ``(decomposition, pred_total, truth_total, strict_total)`` so pooled
    precision/recall/F1 all use the same unrounded counts.
    """

    truth_total = 0.0
    pred_total = 0.0
    strict_total = 0.0
    recovery_total = 0.0
    attr_only_err_total = 0.0
    issue_total = 0.0

    for pid in shared_paper_ids:
        reps = reports_by_paper[pid]
        inv_k = 1.0 / len(reps)
        for rep in reps:
            cf = rep.core_facts
            # Use exact matched-count difference so independent strict vs. recovery
            # assignments on duplicate-value truth facts never fabricate phantom
            # attribution-only errors (consistent_views guarantees recovery >= strict).
            n_strict = cf.micro.matched
            n_attr_err = max(0, cf.recovery.micro.matched - n_strict)

            truth_total += cf.micro.truth * inv_k
            pred_total += cf.micro.predicted * inv_k
            strict_total += n_strict * inv_k
            recovery_total += cf.recovery.micro.matched * inv_k
            attr_only_err_total += n_attr_err * inv_k
            issue_total += len(cf.issues) * inv_k

    def _f1(matched: float) -> float | None:
        denom = pred_total + truth_total
        return (2.0 * matched / denom) if denom > 0 else None

    truth_int = round(truth_total)
    missing_raw = max(0.0, truth_total - strict_total - attr_only_err_total)
    strict_int, attr_err_int, missing_int = _round_partition(
        truth_int, [strict_total, attr_only_err_total, missing_raw]
    )
    pred_int = round(pred_total)

    return (
        ErrorDecomposition(
            arm_id=arm_id,
            paper_count=len(shared_paper_ids),
            truth_facts=truth_int,
            predicted_facts=pred_int,
            strict_matched=strict_int,
            attribution_only_errors=attr_err_int,
            missing_or_value_errors=missing_int,
            extra_predictions=max(0, pred_int - strict_int),
            scoring_issue_count=round(issue_total),
            strict_f1=_f1(strict_total),
            recovery_f1=_f1(recovery_total),
        ),
        pred_total,
        truth_total,
        strict_total,
    )


def _group_summaries(
    reports_by_paper: Mapping[str, Sequence[EvaluationReport]],
    paper_rows: Sequence[ArmPaperMetrics],
    shared_paper_ids: Sequence[str],
    *,
    bootstrap_samples: int = 0,
    seed: int = 42,
) -> dict[FactGroup, GroupSummary]:
    """Pool micro counts across all repeats (weighted equally per paper) + macro 95% CIs."""

    result: dict[FactGroup, GroupSummary] = {}
    for g_idx, group in enumerate(FACT_GROUPS):
        predicted_f = 0.0
        truth_f = 0.0
        matched_f = 0.0
        for pid in shared_paper_ids:
            reps = reports_by_paper[pid]
            inv_k = 1.0 / len(reps)
            for rep in reps:
                g = rep.core_facts.groups[group]
                predicted_f += g.predicted * inv_k
                truth_f += g.truth * inv_k
                matched_f += g.matched * inv_k
        micro_p = matched_f / predicted_f if predicted_f > 0 else None
        micro_r = matched_f / truth_f if truth_f > 0 else None
        micro_f1 = (
            2.0 * matched_f / (predicted_f + truth_f)
            if (predicted_f + truth_f) > 0
            else None
        )
        p_vals = [
            v
            for v in (r.group_precision[group] for r in paper_rows)
            if v is not None and math.isfinite(v)
        ]
        r_vals = [
            v
            for v in (r.group_recall[group] for r in paper_rows)
            if v is not None and math.isfinite(v)
        ]
        f1_vals = [
            v
            for v in (r.group_f1[group] for r in paper_rows)
            if v is not None and math.isfinite(v)
        ]
        p_lo, p_hi = _bootstrap_ci95(
            p_vals, n_samples=bootstrap_samples, seed=seed + g_idx * 17 + 1
        )
        r_lo, r_hi = _bootstrap_ci95(
            r_vals, n_samples=bootstrap_samples, seed=seed + g_idx * 17 + 2
        )
        f1_lo, f1_hi = _bootstrap_ci95(
            f1_vals, n_samples=bootstrap_samples, seed=seed + g_idx * 17 + 3
        )
        result[group] = GroupSummary(
            group=group,
            predicted=round(predicted_f),
            truth=round(truth_f),
            matched=round(matched_f),
            micro_precision=micro_p,
            micro_recall=micro_r,
            micro_f1=micro_f1,
            macro_precision=_mean(p_vals),
            macro_precision_ci95_lower=p_lo,
            macro_precision_ci95_upper=p_hi,
            macro_recall=_mean(r_vals),
            macro_recall_ci95_lower=r_lo,
            macro_recall_ci95_upper=r_hi,
            macro_f1=_mean(f1_vals),
            macro_f1_ci95_lower=f1_lo,
            macro_f1_ci95_upper=f1_hi,
        )
    return result


def _important_field_summaries(
    reports_by_paper: Mapping[str, Sequence[EvaluationReport]],
    shared_paper_ids: Sequence[str],
) -> tuple[
    list[ImportantFieldSummary],
    float | None,
    float | None,
    float | None,
    float | None,
]:
    """Pool strict and recovery P/R/F1 for each high-priority PV field and core PV4."""

    items: list[ImportantFieldSummary] = []
    imp_s = [0.0, 0.0, 0.0]
    imp_r = [0.0, 0.0, 0.0]
    pv_s = [0.0, 0.0, 0.0]
    pv_r = [0.0, 0.0, 0.0]

    def _f1_ratio(pred: float, truth: float, matched: float) -> float | None:
        return 2.0 * matched / (pred + truth) if (pred + truth) > 0 else None

    for field_id, label, keys, is_subfield in IMPORTANT_FIELD_SPECS:
        s_pred = s_truth = s_matched = 0.0
        r_pred = r_truth = r_matched = 0.0
        for pid in shared_paper_ids:
            reps = reports_by_paper[pid]
            inv_k = 1.0 / len(reps)
            for rep in reps:
                strict_map = (
                    {str(k): v for k, v in rep.core_facts.subfields.items()}
                    if is_subfield
                    else rep.core_facts.fields
                )
                rec_map = (
                    {str(k): v for k, v in rep.core_facts.recovery.subfields.items()}
                    if is_subfield
                    else rep.core_facts.recovery.fields
                )
                for key in keys:
                    sv = strict_map.get(key)
                    if sv is not None:
                        s_pred += sv.predicted * inv_k
                        s_truth += sv.truth * inv_k
                        s_matched += sv.matched * inv_k
                    rv = rec_map.get(key)
                    if rv is not None:
                        r_pred += rv.predicted * inv_k
                        r_truth += rv.truth * inv_k
                        r_matched += rv.matched * inv_k
        imp_s[0] += s_pred
        imp_s[1] += s_truth
        imp_s[2] += s_matched
        imp_r[0] += r_pred
        imp_r[1] += r_truth
        imp_r[2] += r_matched
        if field_id in CORE_PV_METRIC_KEYS:
            pv_s[0] += s_pred
            pv_s[1] += s_truth
            pv_s[2] += s_matched
            pv_r[0] += r_pred
            pv_r[1] += r_truth
            pv_r[2] += r_matched
        items.append(
            ImportantFieldSummary(
                field_key=field_id,
                field_label=label,
                strict_predicted=round(s_pred),
                strict_truth=round(s_truth),
                strict_matched=round(s_matched),
                strict_precision=s_matched / s_pred if s_pred > 0 else None,
                strict_recall=s_matched / s_truth if s_truth > 0 else None,
                strict_f1=_f1_ratio(s_pred, s_truth, s_matched),
                recovery_matched=round(r_matched),
                recovery_precision=r_matched / r_pred if r_pred > 0 else None,
                recovery_recall=r_matched / r_truth if r_truth > 0 else None,
                recovery_f1=_f1_ratio(r_pred, r_truth, r_matched),
            )
        )

    return (
        items,
        _f1_ratio(*imp_s),
        _f1_ratio(*imp_r),
        _f1_ratio(*pv_s),
        _f1_ratio(*pv_r),
    )


def _compare_paired_series(
    metric: str,
    baseline_vals: Sequence[float | None],
    candidate_vals: Sequence[float | None],
    *,
    bootstrap_samples: int,
    permutation_samples: int,
    seed: int,
    margin: float | None = None,
) -> PairedMetricComparison:
    pairs = [
        (b, c)
        for b, c in zip(baseline_vals, candidate_vals)
        if b is not None and c is not None and math.isfinite(b) and math.isfinite(c)
    ]
    if not pairs:
        return PairedMetricComparison(
            metric=metric,
            paper_count=0,
            non_inferiority_margin=margin,
        )
    b_list = [b for b, _ in pairs]
    c_list = [c for _, c in pairs]
    diffs = [c - b for b, c in pairs]
    b_mean = sum(b_list) / len(b_list)
    c_mean = sum(c_list) / len(c_list)
    d_mean = sum(diffs) / len(diffs)
    ci_lo, ci_hi = _bootstrap_ci95(diffs, n_samples=bootstrap_samples, seed=seed)
    p_val = _paired_sign_flip_pvalue(
        diffs, n_permutations=permutation_samples, seed=seed + 17
    )
    non_inferior: bool | None = None
    if margin is not None and ci_lo is not None:
        non_inferior = ci_lo >= -margin
    return PairedMetricComparison(
        metric=metric,
        paper_count=len(pairs),
        baseline_mean=b_mean,
        candidate_mean=c_mean,
        delta_mean=d_mean,
        ci95_lower=ci_lo,
        ci95_upper=ci_hi,
        p_value_two_sided=p_val,
        non_inferiority_margin=margin,
        non_inferior=non_inferior,
    )


def _mark_pareto_frontier(arms: list[ArmComparisonSummary]) -> None:
    """Flag arms that are non-dominated in (minimize cost, maximize core_macro_f1).

    Only arms with complete cost accounting participate so missing provider
    charges can never falsely appear as zero-cost Pareto winners.
    """

    eligible = [
        arm
        for arm in arms
        if arm.cost_tracking_complete
        and arm.mean_cost_usd is not None
        and arm.core_macro_f1 is not None
    ]
    for arm in eligible:
        assert arm.mean_cost_usd is not None and arm.core_macro_f1 is not None
        dominated = any(
            other.arm_id != arm.arm_id
            and other.mean_cost_usd is not None
            and other.core_macro_f1 is not None
            and other.mean_cost_usd <= arm.mean_cost_usd + 1e-12
            and other.core_macro_f1 >= arm.core_macro_f1 - 1e-12
            and (
                other.mean_cost_usd < arm.mean_cost_usd - 1e-12
                or other.core_macro_f1 > arm.core_macro_f1 + 1e-12
            )
            for other in eligible
        )
        arm.pareto_optimal = not dominated


def _validate_report_compatibility(
    arm_reports: Mapping[str, Mapping[str, Sequence[EvaluationReport]]],
    shared_paper_ids: Sequence[str],
) -> None:
    """Ensure paired comparisons share the same scoring config and per-paper truth."""

    reference_config = None
    truth_by_paper: dict[str, str] = {}
    for arm_id, papers in arm_reports.items():
        for pid in shared_paper_ids:
            reps = papers[pid]
            if not reps:
                raise ValueError(f"arm {arm_id!r} has an empty report list for {pid!r}")
            for rep in reps:
                if reference_config is None:
                    reference_config = rep.config
                elif rep.config != reference_config:
                    raise ValueError(
                        f"incompatible evaluation config in arm {arm_id!r}, paper {pid!r}"
                    )
                expected_truth = truth_by_paper.setdefault(pid, rep.truth_content_sha256)
                if rep.truth_content_sha256 != expected_truth:
                    raise ValueError(
                        f"paper {pid!r} was scored against different truth_content_sha256 in arm {arm_id!r}"
                    )


def compare_arms(
    arm_reports: Mapping[str, Mapping[str, Sequence[EvaluationReport]]],
    *,
    baseline_arm_id: str,
    arm_labels: Mapping[str, str] | None = None,
    margin_macro_f1: float = 0.01,
    margin_group_pr: float = 0.02,
    bootstrap_samples: int = 5_000,
    permutation_samples: int = 10_000,
    seed: int = 42,
) -> MultiArmComparisonReport:
    """Compare one or more extraction arms against a baseline on shared papers.

    Parameters
    ----------
    arm_reports:
        Nested mapping ``arm_id -> paper_id -> list[EvaluationReport]``.
        Accepts single or repeated reports per paper.
    baseline_arm_id:
        The reference arm (e.g. frontier teacher pipeline) used for paired deltas,
        cost reduction ratios, and non-inferiority screening.
    """

    if baseline_arm_id not in arm_reports:
        raise ValueError(
            f"baseline_arm_id {baseline_arm_id!r} not found in arm_reports"
        )
    if not arm_reports:
        raise ValueError("arm_reports must not be empty")

    labels = dict(arm_labels or {})
    shared_sets = [set(papers.keys()) for papers in arm_reports.values()]
    shared_paper_ids = sorted(set.intersection(*shared_sets))
    if not shared_paper_ids:
        raise ValueError("arms share zero common paper_ids for paired comparison")
    _validate_report_compatibility(arm_reports, shared_paper_ids)

    paper_metrics_by_arm: dict[str, list[ArmPaperMetrics]] = {}
    cost_complete_by_arm: dict[str, bool] = {}
    token_complete_by_arm: dict[str, bool] = {}
    for arm_id, papers in arm_reports.items():
        label = labels.get(arm_id, arm_id)
        rows = [
            _summarize_paper_repeats(arm_id, label, pid, papers[pid])
            for pid in shared_paper_ids
        ]
        paper_metrics_by_arm[arm_id] = rows
        cost_complete_by_arm[arm_id] = all(
            rep.run_efficiency is not None
            and rep.run_efficiency.cost_tracking_complete is True
            for pid in shared_paper_ids
            for rep in papers[pid]
        )
        token_complete_by_arm[arm_id] = all(
            rep.run_efficiency is not None
            and rep.run_efficiency.token_tracking_complete is not False
            for pid in shared_paper_ids
            for rep in papers[pid]
        )

    baseline_rows = paper_metrics_by_arm[baseline_arm_id]
    baseline_by_pid = {row.paper_id: row for row in baseline_rows}
    baseline_cost_complete = cost_complete_by_arm[baseline_arm_id]
    baseline_token_complete = token_complete_by_arm[baseline_arm_id]
    baseline_mean_f1 = _mean([r.core_macro_f1 for r in baseline_rows])
    baseline_mean_cost = (
        _mean([r.cost_usd for r in baseline_rows]) if baseline_cost_complete else None
    )
    baseline_mean_tokens = (
        _mean([r.total_tokens for r in baseline_rows])
        if baseline_token_complete
        else None
    )

    all_per_paper: list[ArmPaperMetrics] = []
    summaries: list[ArmComparisonSummary] = []

    for arm_index, (arm_id, rows) in enumerate(paper_metrics_by_arm.items()):
        is_baseline = arm_id == baseline_arm_id
        for row in rows:
            b_row = baseline_by_pid[row.paper_id]
            if row.core_macro_f1 is not None and b_row.core_macro_f1 is not None:
                row.delta_core_macro_f1 = row.core_macro_f1 - b_row.core_macro_f1
            all_per_paper.append(row)

        f1_vals = [r.core_macro_f1 for r in rows if r.core_macro_f1 is not None]
        f1_ci_lo, f1_ci_hi = _bootstrap_ci95(
            f1_vals, n_samples=bootstrap_samples, seed=seed + arm_index * 101
        )
        mean_f1 = _mean([r.core_macro_f1 for r in rows])
        arm_cost_complete = cost_complete_by_arm[arm_id]
        arm_token_complete = token_complete_by_arm[arm_id]
        # Exclude $0.00 incomplete/untracked runs so they never dilute observed cost
        observed_costs = [
            r.cost_usd
            for r in rows
            if r.cost_usd is not None and (r.cost_tracking_complete or r.cost_usd > 0.0)
        ]
        observed_mean_cost = _mean(observed_costs) if observed_costs else None
        observed_total_cost = sum(observed_costs) if observed_costs else None
        mean_cost = observed_mean_cost if arm_cost_complete else None
        total_cost = observed_total_cost if arm_cost_complete else None
        mean_tokens = (
            _mean([r.total_tokens for r in rows]) if arm_token_complete else None
        )
        mean_elapsed = _mean([r.elapsed_seconds for r in rows])
        mean_calls = _mean([r.live_calls for r in rows])

        (
            important_fields,
            imp_strict_f1,
            imp_rec_f1,
            pv_strict_f1,
            pv_rec_f1,
        ) = _important_field_summaries(arm_reports[arm_id], shared_paper_ids)
        imp_s_vals = [
            r.important_fields_strict_f1
            for r in rows
            if r.important_fields_strict_f1 is not None
        ]
        imp_r_vals = [
            r.important_fields_recovery_f1
            for r in rows
            if r.important_fields_recovery_f1 is not None
        ]
        pv_r_vals = [
            r.pv_metrics_recovery_f1
            for r in rows
            if r.pv_metrics_recovery_f1 is not None
        ]
        imp_s_lo, imp_s_hi = _bootstrap_ci95(
            imp_s_vals, n_samples=bootstrap_samples, seed=seed + arm_index * 101 + 11
        )
        imp_r_lo, imp_r_hi = _bootstrap_ci95(
            imp_r_vals, n_samples=bootstrap_samples, seed=seed + arm_index * 101 + 13
        )
        pv_r_lo, pv_r_hi = _bootstrap_ci95(
            pv_r_vals, n_samples=bootstrap_samples, seed=seed + arm_index * 101 + 17
        )

        cost_reduction_pct = (
            (1.0 - mean_cost / baseline_mean_cost) * 100.0
            if (
                mean_cost is not None
                and baseline_mean_cost is not None
                and baseline_mean_cost > 0
            )
            else None
        )
        token_reduction_pct = (
            (1.0 - mean_tokens / baseline_mean_tokens) * 100.0
            if (
                mean_tokens is not None
                and baseline_mean_tokens is not None
                and baseline_mean_tokens > 0
            )
            else None
        )
        f1_retention_pct = (
            (mean_f1 / baseline_mean_f1) * 100.0
            if (
                mean_f1 is not None
                and baseline_mean_f1 is not None
                and baseline_mean_f1 > 0
            )
            else None
        )

        error_decomp, micro_pred, micro_truth, micro_matched = _error_decomposition(
            arm_id, arm_reports[arm_id], shared_paper_ids
        )
        groups = _group_summaries(
            arm_reports[arm_id],
            rows,
            shared_paper_ids,
            bootstrap_samples=bootstrap_samples,
            seed=seed + arm_index * 313,
        )
        mean_verified_rate = _mean([r.verified_rate for r in rows])
        extra_prediction_rate = (
            error_decomp.extra_predictions / error_decomp.predicted_facts
            if error_decomp.predicted_facts > 0
            else None
        )

        paired_deltas: list[PairedMetricComparison] = []
        verdict: Literal["baseline", "pass", "fail", "inconclusive"] = (
            "baseline" if is_baseline else "inconclusive"
        )
        if not is_baseline:
            metric_specs: list[
                tuple[str, list[float | None], list[float | None], float | None]
            ] = [
                (
                    "core_macro_f1",
                    [r.core_macro_f1 for r in baseline_rows],
                    [r.core_macro_f1 for r in rows],
                    margin_macro_f1,
                ),
                (
                    "core_micro_f1",
                    [r.core_micro_f1 for r in baseline_rows],
                    [r.core_micro_f1 for r in rows],
                    margin_macro_f1,
                ),
                (
                    "recovery_macro_f1",
                    [r.recovery_macro_f1 for r in baseline_rows],
                    [r.recovery_macro_f1 for r in rows],
                    margin_macro_f1,
                ),
                (
                    "important_fields_strict_f1",
                    [r.important_fields_strict_f1 for r in baseline_rows],
                    [r.important_fields_strict_f1 for r in rows],
                    margin_macro_f1,
                ),
                (
                    "important_fields_recovery_f1",
                    [r.important_fields_recovery_f1 for r in baseline_rows],
                    [r.important_fields_recovery_f1 for r in rows],
                    margin_macro_f1,
                ),
                (
                    "pv_metrics_strict_f1",
                    [r.pv_metrics_strict_f1 for r in baseline_rows],
                    [r.pv_metrics_strict_f1 for r in rows],
                    margin_macro_f1,
                ),
                (
                    "pv_metrics_recovery_f1",
                    [r.pv_metrics_recovery_f1 for r in baseline_rows],
                    [r.pv_metrics_recovery_f1 for r in rows],
                    margin_macro_f1,
                ),
                (
                    "cost_usd",
                    [
                        r.cost_usd if r.cost_tracking_complete else None
                        for r in baseline_rows
                    ],
                    [r.cost_usd if r.cost_tracking_complete else None for r in rows],
                    None,
                ),
                (
                    "total_tokens",
                    [
                        r.total_tokens if r.token_tracking_complete else None
                        for r in baseline_rows
                    ],
                    [
                        r.total_tokens if r.token_tracking_complete else None
                        for r in rows
                    ],
                    None,
                ),
                (
                    "elapsed_seconds",
                    [r.elapsed_seconds for r in baseline_rows],
                    [r.elapsed_seconds for r in rows],
                    None,
                ),
            ]
            for group in FACT_GROUPS:
                metric_specs.append(
                    (
                        f"group:{group}:f1",
                        [r.group_f1[group] for r in baseline_rows],
                        [r.group_f1[group] for r in rows],
                        margin_group_pr,
                    )
                )
                metric_specs.append(
                    (
                        f"group:{group}:precision",
                        [r.group_precision[group] for r in baseline_rows],
                        [r.group_precision[group] for r in rows],
                        margin_group_pr,
                    )
                )
                metric_specs.append(
                    (
                        f"group:{group}:recall",
                        [r.group_recall[group] for r in baseline_rows],
                        [r.group_recall[group] for r in rows],
                        margin_group_pr,
                    )
                )

            for m_idx, (m_name, b_vals, c_vals, margin) in enumerate(metric_specs):
                paired_deltas.append(
                    _compare_paired_series(
                        m_name,
                        b_vals,
                        c_vals,
                        bootstrap_samples=bootstrap_samples,
                        permutation_samples=permutation_samples,
                        seed=seed + arm_index * 1000 + m_idx * 31,
                        margin=margin,
                    )
                )

            # Holm-Bonferroni correction across the group F1 comparisons
            group_f1_indices = [
                i
                for i, item in enumerate(paired_deltas)
                if item.metric.startswith("group:") and item.metric.endswith(":f1")
            ]
            group_adjusted = _holm_bonferroni(
                [paired_deltas[i].p_value_two_sided for i in group_f1_indices]
            )
            for idx, adj in zip(group_f1_indices, group_adjusted):
                paired_deltas[idx].p_value_holm = adj

            macro_cmp = paired_deltas[0]
            group_pr_checks = [
                item.non_inferior
                for item in paired_deltas
                if item.metric.startswith("group:")
                and (
                    item.metric.endswith(":precision")
                    or item.metric.endswith(":recall")
                )
                and item.paper_count >= 2
            ]
            if macro_cmp.non_inferior is None:
                verdict = "inconclusive"
            elif macro_cmp.non_inferior and all(
                chk is not False for chk in group_pr_checks
            ):
                verdict = "pass"
            else:
                verdict = "fail"

        summaries.append(
            ArmComparisonSummary(
                arm_id=arm_id,
                arm_label=labels.get(arm_id, arm_id),
                is_baseline=is_baseline,
                paper_count=len(shared_paper_ids),
                core_macro_f1=mean_f1,
                core_macro_f1_ci95_lower=f1_ci_lo,
                core_macro_f1_ci95_upper=f1_ci_hi,
                core_micro_precision=(
                    micro_matched / micro_pred if micro_pred else None
                ),
                core_micro_recall=(
                    micro_matched / micro_truth if micro_truth else None
                ),
                core_micro_f1=error_decomp.strict_f1,
                recovery_macro_f1=_mean([r.recovery_macro_f1 for r in rows]),
                important_fields_strict_f1=imp_strict_f1,
                important_fields_recovery_f1=imp_rec_f1,
                important_fields_mean_strict_f1=_mean(imp_s_vals),
                important_fields_strict_f1_ci95_lower=imp_s_lo,
                important_fields_strict_f1_ci95_upper=imp_s_hi,
                important_fields_mean_recovery_f1=_mean(imp_r_vals),
                important_fields_recovery_f1_ci95_lower=imp_r_lo,
                important_fields_recovery_f1_ci95_upper=imp_r_hi,
                pv_metrics_strict_f1=pv_strict_f1,
                pv_metrics_recovery_f1=pv_rec_f1,
                pv_metrics_mean_recovery_f1=_mean(pv_r_vals),
                pv_metrics_recovery_f1_ci95_lower=pv_r_lo,
                pv_metrics_recovery_f1_ci95_upper=pv_r_hi,
                mean_cost_usd=mean_cost,
                total_cost_usd=total_cost,
                observed_mean_cost_usd=observed_mean_cost,
                observed_total_cost_usd=observed_total_cost,
                cost_tracking_complete=arm_cost_complete,
                token_tracking_complete=arm_token_complete,
                mean_total_tokens=mean_tokens,
                mean_elapsed_seconds=mean_elapsed,
                mean_live_calls=mean_calls,
                mean_verified_rate=mean_verified_rate,
                extra_prediction_rate=extra_prediction_rate,
                cost_reduction_pct=cost_reduction_pct,
                token_reduction_pct=token_reduction_pct,
                f1_retention_pct=f1_retention_pct,
                non_inferiority_verdict=verdict,
                groups=groups,
                important_fields=important_fields,
                error_decomposition=error_decomp,
                paired_deltas=paired_deltas,
            )
        )

    # Holm-Bonferroni correction on primary core_macro_f1 across non-baseline arms
    candidate_indices = [i for i, a in enumerate(summaries) if not a.is_baseline]
    primary_pvals = [
        summaries[i].paired_deltas[0].p_value_two_sided
        if summaries[i].paired_deltas
        else None
        for i in candidate_indices
    ]
    for arm_idx, adj in zip(candidate_indices, _holm_bonferroni(primary_pvals)):
        if summaries[arm_idx].paired_deltas:
            summaries[arm_idx].paired_deltas[0].p_value_holm = adj

    _mark_pareto_frontier(summaries)

    return MultiArmComparisonReport(
        baseline_arm_id=baseline_arm_id,
        shared_paper_ids=shared_paper_ids,
        bootstrap_samples=bootstrap_samples,
        permutation_samples=permutation_samples,
        seed=seed,
        margin_macro_f1=margin_macro_f1,
        margin_group_pr=margin_group_pr,
        arms=summaries,
        per_paper=all_per_paper,
    )


def _write_csv(
    path: Path, fieldnames: Sequence[str], rows: Sequence[dict[str, object]]
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {k: ("" if row.get(k) is None else row.get(k)) for k in fieldnames}
            )
    return path


def export_source_data(
    report: MultiArmComparisonReport, output_dir: Path | str
) -> dict[str, Path]:
    """Export tidy Source Data CSVs and full JSON report for plotting and tables."""

    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}

    json_path = root / "comparison_report.json"
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    written["comparison_report"] = json_path

    # 1. Arm summary table (Pareto frontier + headline numbers)
    arm_rows = []
    for arm in report.arms:
        macro_delta = next(
            (d for d in arm.paired_deltas if d.metric == "core_macro_f1"), None
        )
        arm_rows.append(
            {
                "arm_id": arm.arm_id,
                "arm_label": arm.arm_label,
                "is_baseline": arm.is_baseline,
                "paper_count": arm.paper_count,
                "core_macro_f1": arm.core_macro_f1,
                "core_macro_f1_ci95_lower": arm.core_macro_f1_ci95_lower,
                "core_macro_f1_ci95_upper": arm.core_macro_f1_ci95_upper,
                "delta_macro_f1": 0.0
                if arm.is_baseline
                else (macro_delta.delta_mean if macro_delta else None),
                "delta_macro_f1_ci95_lower": 0.0
                if arm.is_baseline
                else (macro_delta.ci95_lower if macro_delta else None),
                "delta_macro_f1_ci95_upper": 0.0
                if arm.is_baseline
                else (macro_delta.ci95_upper if macro_delta else None),
                "delta_macro_f1_p_value": 1.0
                if arm.is_baseline
                else (macro_delta.p_value_two_sided if macro_delta else None),
                "delta_macro_f1_p_holm": 1.0
                if arm.is_baseline
                else (macro_delta.p_value_holm if macro_delta else None),
                "core_micro_precision": arm.core_micro_precision,
                "core_micro_recall": arm.core_micro_recall,
                "core_micro_f1": arm.core_micro_f1,
                "recovery_macro_f1": arm.recovery_macro_f1,
                "important_fields_strict_f1": arm.important_fields_strict_f1,
                "important_fields_recovery_f1": arm.important_fields_recovery_f1,
                "important_fields_mean_strict_f1": arm.important_fields_mean_strict_f1,
                "important_fields_strict_f1_ci95_lower": arm.important_fields_strict_f1_ci95_lower,
                "important_fields_strict_f1_ci95_upper": arm.important_fields_strict_f1_ci95_upper,
                "important_fields_mean_recovery_f1": arm.important_fields_mean_recovery_f1,
                "important_fields_recovery_f1_ci95_lower": arm.important_fields_recovery_f1_ci95_lower,
                "important_fields_recovery_f1_ci95_upper": arm.important_fields_recovery_f1_ci95_upper,
                "pv_metrics_strict_f1": arm.pv_metrics_strict_f1,
                "pv_metrics_recovery_f1": arm.pv_metrics_recovery_f1,
                "pv_metrics_mean_recovery_f1": arm.pv_metrics_mean_recovery_f1,
                "pv_metrics_recovery_f1_ci95_lower": arm.pv_metrics_recovery_f1_ci95_lower,
                "pv_metrics_recovery_f1_ci95_upper": arm.pv_metrics_recovery_f1_ci95_upper,
                "mean_cost_usd": arm.mean_cost_usd,
                "total_cost_usd": arm.total_cost_usd,
                "observed_mean_cost_usd": arm.observed_mean_cost_usd,
                "observed_total_cost_usd": arm.observed_total_cost_usd,
                "cost_tracking_complete": arm.cost_tracking_complete,
                "token_tracking_complete": arm.token_tracking_complete,
                "mean_total_tokens": arm.mean_total_tokens,
                "mean_elapsed_seconds": arm.mean_elapsed_seconds,
                "mean_live_calls": arm.mean_live_calls,
                "mean_verified_rate": arm.mean_verified_rate,
                "extra_prediction_rate": arm.extra_prediction_rate,
                "cost_reduction_pct": arm.cost_reduction_pct,
                "token_reduction_pct": arm.token_reduction_pct,
                "f1_retention_pct": arm.f1_retention_pct,
                "pareto_optimal": arm.pareto_optimal,
                "non_inferiority_verdict": arm.non_inferiority_verdict,
            }
        )
    written["arm_summary"] = _write_csv(
        root / "arm_summary.csv", list(arm_rows[0].keys()), arm_rows
    )

    # 2. Group-level radar metrics
    radar_rows = []
    for arm in report.arms:
        for group in FACT_GROUPS:
            g = arm.groups[group]
            radar_rows.append(
                {
                    "arm_id": arm.arm_id,
                    "arm_label": arm.arm_label,
                    "is_baseline": arm.is_baseline,
                    "group": group,
                    "predicted": g.predicted,
                    "truth": g.truth,
                    "matched": g.matched,
                    "micro_precision": g.micro_precision,
                    "micro_recall": g.micro_recall,
                    "micro_f1": g.micro_f1,
                    "macro_precision": g.macro_precision,
                    "macro_precision_ci95_lower": g.macro_precision_ci95_lower,
                    "macro_precision_ci95_upper": g.macro_precision_ci95_upper,
                    "macro_recall": g.macro_recall,
                    "macro_recall_ci95_lower": g.macro_recall_ci95_lower,
                    "macro_recall_ci95_upper": g.macro_recall_ci95_upper,
                    "macro_f1": g.macro_f1,
                    "macro_f1_ci95_lower": g.macro_f1_ci95_lower,
                    "macro_f1_ci95_upper": g.macro_f1_ci95_upper,
                }
            )
    written["group_radar_metrics"] = _write_csv(
        root / "group_radar_metrics.csv", list(radar_rows[0].keys()), radar_rows
    )

    # 3. Per-paper scores (violin + jittered strip distributions)
    paper_rows = []
    for row in report.per_paper:
        record: dict[str, object] = {
            "arm_id": row.arm_id,
            "arm_label": row.arm_label,
            "paper_id": row.paper_id,
            "repeat_count": row.repeat_count,
            "truth_fact_count": row.truth_fact_count,
            "predicted_fact_count": row.predicted_fact_count,
            "extra_predictions": row.extra_predictions,
            "core_macro_f1": row.core_macro_f1,
            "delta_core_macro_f1": row.delta_core_macro_f1,
            "core_micro_f1": row.core_micro_f1,
            "recovery_macro_f1": row.recovery_macro_f1,
            "important_fields_strict_f1": row.important_fields_strict_f1,
            "important_fields_recovery_f1": row.important_fields_recovery_f1,
            "pv_metrics_strict_f1": row.pv_metrics_strict_f1,
            "pv_metrics_recovery_f1": row.pv_metrics_recovery_f1,
            "cost_usd": row.cost_usd,
            "total_tokens": row.total_tokens,
            "elapsed_seconds": row.elapsed_seconds,
            "live_calls": row.live_calls,
            "verified_rate": row.verified_rate,
            "scoring_issues": row.scoring_issues,
        }
        for group in FACT_GROUPS:
            record[f"f1_{group}"] = row.group_f1.get(group)
            record[f"precision_{group}"] = row.group_precision.get(group)
            record[f"recall_{group}"] = row.group_recall.get(group)
        paper_rows.append(record)
    written["per_paper_scores"] = _write_csv(
        root / "per_paper_scores.csv", list(paper_rows[0].keys()), paper_rows
    )

    # 4. Paired statistical deltas (all metrics x treatment arms)
    delta_rows = []
    for arm in report.arms:
        for delta in arm.paired_deltas:
            delta_rows.append(
                {
                    "arm_id": arm.arm_id,
                    "arm_label": arm.arm_label,
                    "metric": delta.metric,
                    "paper_count": delta.paper_count,
                    "baseline_mean": delta.baseline_mean,
                    "candidate_mean": delta.candidate_mean,
                    "delta_mean": delta.delta_mean,
                    "ci95_lower": delta.ci95_lower,
                    "ci95_upper": delta.ci95_upper,
                    "p_value_two_sided": delta.p_value_two_sided,
                    "p_value_holm": delta.p_value_holm,
                    "non_inferiority_margin": delta.non_inferiority_margin,
                    "non_inferior": delta.non_inferior,
                }
            )
    if delta_rows:
        written["paired_deltas"] = _write_csv(
            root / "paired_deltas.csv", list(delta_rows[0].keys()), delta_rows
        )

    # 5. Error decomposition table
    error_rows = [arm.error_decomposition.model_dump() for arm in report.arms]
    written["error_decomposition"] = _write_csv(
        root / "error_decomposition.csv", list(error_rows[0].keys()), error_rows
    )

    # 6. Per-important-field strict & recovery metrics (PCE, Voc, Jsc, FF, stack, area, ...)
    imp_rows = []
    for arm in report.arms:
        for item in arm.important_fields:
            imp_rows.append(
                {
                    "arm_id": arm.arm_id,
                    "arm_label": arm.arm_label,
                    "is_baseline": arm.is_baseline,
                    **item.model_dump(),
                }
            )
    if imp_rows:
        written["important_field_scores"] = _write_csv(
            root / "important_field_scores.csv", list(imp_rows[0].keys()), imp_rows
        )

    return written
