"""Public API for source-linked study records, extraction and evaluation.

Exports are loaded on first access so lightweight consumers of a single schema or
artifact helper do not import model providers, parsers, or optional export stacks.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "AdaptiveRefinementDecision": ("distillation", "AdaptiveRefinementDecision"),
    "DistillationReport": ("distillation", "DistillationReport"),
    "EvidenceBlock": ("models", "EvidenceBlock"),
    "EnrichmentAudit": ("enrichment", "EnrichmentAudit"),
    "EvidenceWindow": ("partitioning", "EvidenceWindow"),
    "EvidenceWindowPlan": ("partitioning", "EvidenceWindowPlan"),
    "EvaluationConfig": ("evaluation", "EvaluationConfig"),
    "BenchmarkProvenance": ("evaluation", "BenchmarkProvenance"),
    "EvaluationReport": ("evaluation", "EvaluationReport"),
    "JVConsistencyAudit": ("distillation", "JVConsistencyAudit"),
    "MultiArmComparisonReport": ("multi_arm_comparison", "MultiArmComparisonReport"),
    "PredictionValidation": ("evaluation", "PredictionValidation"),
    "RunEfficiency": ("evaluation", "RunEfficiency"),
    "DatasetEvaluationReport": ("evaluation", "DatasetEvaluationReport"),
    "ClaimLedger": ("claims", "ClaimLedger"),
    "NOMADExport": ("nomad", "NOMADExport"),
    "ReducedExport": ("compatibility", "ReducedExport"),
    "StudyExtraction": ("models", "StudyExtraction"),
    "audit_claim_coverage": ("claims", "audit_claim_coverage"),
    "audit_jv_consistency": ("distillation", "audit_jv_consistency"),
    "compare_arms": ("multi_arm_comparison", "compare_arms"),
    "distill_evidence_blocks": ("distillation", "distill_evidence_blocks"),
    "evaluate_study": ("evaluation", "evaluate_study"),
    "aggregate_evaluations": ("evaluation", "aggregate_evaluations"),
    "export_source_data": ("multi_arm_comparison", "export_source_data"),
    "plan_evidence_windows": ("partitioning", "plan_evidence_windows"),
    "prepare_benchmark": ("benchmark", "prepare_benchmark"),
    "promote_teacher_runs": ("benchmark", "promote_teacher_runs"),
    "run_benchmark": ("benchmark", "run_benchmark"),
    "run_enrichment": ("enrichment", "run_enrichment"),
    "should_run_refinement": ("distillation", "should_run_refinement"),
    "to_nomad_with_report": ("nomad", "to_nomad_with_report"),
    "to_reduced": ("compatibility", "to_reduced"),
    "to_reduced_with_report": ("compatibility", "to_reduced_with_report"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    """Load one public export without imposing unrelated optional dependencies."""

    try:
        module_name, attribute_name = _EXPORTS[name]
    except KeyError as error:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
        ) from error
    value = getattr(import_module(f".{module_name}", __name__), attribute_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """Expose lazy names to documentation and interactive discovery tools."""

    return sorted(set(globals()) | set(__all__))
