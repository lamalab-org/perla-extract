"""Blinded, auditable comparison of two literature-extraction workflows.

This module is deliberately separate from ground-truth review.  Comparison answers
measure an extractor; they must never silently become scientific labels.  Both
candidates cross the same reduced-schema boundary, receive neutral record names, and
are assigned between reviewers before anybody sees an output.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from perla_extract.pydantic_model_reduced import PerovskiteSolarCells
from perla_extract.study_extraction.artifacts import write_json_exclusive
from perla_extract.study_extraction.compatibility import to_reduced_with_report
from perla_extract.study_extraction.models import EvidenceBlock, StudyExtraction
from review_workbench.ab_overview import render_comparison_overview
from review_workbench.review_storage import StaleRevisionError

Verdict = Literal["correct", "incorrect", "unsupported", "cannot_determine"]
Origin = Literal["historical_database", "new_extractor"]
ComparisonMode = Literal["direct_ab", "staged"]
PreferenceChoice = Literal["A", "B", "tie", "both_inadequate", "cannot_judge"]
PreferenceDimension = Literal[
    "factual_correctness",
    "coverage_completeness",
    "chemical_detail",
    "record_relationships",
    "evidence_traceability",
    "nomad_readiness",
    "curation_effort",
    "overall_preference",
]
IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
NON_CLAIM_FIELDS = {
    "additional_notes",
    "additional_parameters",
    "evidence_blocks",
    "source_step_id",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: object) -> str:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def _discarded_paths(original: Any, validated: Any, path: str = "") -> list[str]:
    """Find input keys omitted by a permissive historical Pydantic model."""

    if isinstance(original, dict) and isinstance(validated, dict):
        discarded = [f"{path}/{key}" for key in original.keys() - validated.keys()]
        for key in original.keys() & validated.keys():
            discarded.extend(
                _discarded_paths(original[key], validated[key], f"{path}/{key}")
            )
        return discarded
    if isinstance(original, list) and isinstance(validated, list):
        return [
            nested
            for index, (left, right) in enumerate(
                zip(original, validated, strict=False)
            )
            for nested in _discarded_paths(left, right, f"{path}/{index}")
        ]
    return []


class SourceReference(BaseModel):
    """Locate evidence for a negative judgment or an omitted fact."""

    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["main", "supplement"]
    page: int = Field(ge=1)
    quote: str = Field(default="", max_length=1000)


class AtomicField(BaseModel):
    """Present one scalar claim without exposing candidate-specific identifiers."""

    model_config = ConfigDict(extra="forbid", strict=True)
    field_key: str
    record_key: str
    path: str
    label: str
    value: bool | int | float | str


class NeutralRecord(BaseModel):
    """Group scalar claims that belong to one reduced-schema solar-cell row."""

    model_config = ConfigDict(extra="forbid", strict=True)
    record_key: str
    summary: str
    fields: list[AtomicField]


class Candidate(BaseModel):
    """Keep origin private while preserving immutable common and native payloads."""

    model_config = ConfigDict(extra="forbid", strict=True)
    origin: Origin
    model_label: str | None = Field(default=None, max_length=128)
    common_payload: dict[str, Any]
    native_payload: dict[str, Any]
    common_sha256: str
    native_sha256: str
    projection_issues: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def identity_label(self) -> str:
        """Human-readable unblinded label for leaderboards and admin exports."""
        return self.model_label or self.origin

    @model_validator(mode="after")
    def validate_hashes(self) -> Candidate:
        """Detect edits to either candidate after the experiment was assembled."""

        if self.common_sha256 != _digest(self.common_payload):
            raise ValueError("common candidate hash does not match its payload")
        if self.native_sha256 != _digest(self.native_payload):
            raise ValueError("native candidate hash does not match its payload")
        return self


class Assignment(BaseModel):
    """Assign one neutral candidate to one reviewer for the primary evaluation."""

    model_config = ConfigDict(extra="forbid", strict=True)
    reviewer_id: str = Field(pattern=IDENTIFIER_PATTERN)
    blind_label: Literal["A", "B"]


class PairwiseRubric(BaseModel):
    """Freeze one comparison criterion and its decision standard with the study."""

    model_config = ConfigDict(extra="forbid", strict=True)
    key: PreferenceDimension
    label: str
    question: str
    minimum_acceptable: str
    preference_rule: str


def _pairwise_rubrics() -> list[PairwiseRubric]:
    """Return fresh rubric objects so one experiment cannot mutate another."""

    definitions = [
        (
            "factual_correctness",
            "Factual correctness",
            "Which output has fewer or less consequential incorrect and unsupported scientific claims?",
            "No material claim contradicts the source, and unsupported claims are uncommon and minor.",
            "Prefer one candidate when its errors are clearly fewer or scientifically less consequential; do not decide by record count alone.",
        ),
        (
            "coverage_completeness",
            "Coverage and completeness",
            "Which captures more schema-relevant information without rewarding repetition or verbosity?",
            "The principal device design and the reported performance, processing, and stability information in scope are represented.",
            "Prefer one candidate when it captures important missing facts or records without adding unsupported duplicates.",
        ),
        (
            "chemical_detail",
            "Chemical detail",
            "Which better preserves material identities, formulas, constituents, layer roles, quantities, and processing chemistry?",
            "The chemistry is specific enough to distinguish the reported absorber and functional layers without invented normalization.",
            "Prefer one candidate when its additional chemical detail is source-supported, structured, and scientifically discriminating.",
        ),
        (
            "record_relationships",
            "Record relationships",
            "Which more coherently links families, devices, measurements, population statistics, and stability tests?",
            "Champion values, individual measurements, aggregates, and stability specimens are not silently treated as one device.",
            "Prefer one candidate when its links preserve the experimental units of analysis and require fewer structural corrections.",
        ),
        (
            "evidence_traceability",
            "Evidence traceability",
            "Which makes its important claims easier to locate and verify in the main paper or supporting information?",
            "A reviewer can trace material scientific claims to sufficiently specific source context without reconstructing the extraction.",
            "Prefer one candidate when verification is consistently faster and less ambiguous, not merely because it contains shorter text.",
        ),
        (
            "nomad_readiness",
            "NOMAD readiness",
            "Which maps more cleanly into a scientifically useful downstream NOMAD record?",
            "Values, units, materials, record types, and relationships are structured well enough for deterministic downstream conversion.",
            "Prefer one candidate when less semantic reconstruction or loss-prone normalization is needed for NOMAD export.",
        ),
        (
            "curation_effort",
            "Required curation effort",
            "Which would require less expert work before it could be accepted into a curated database?",
            "The output needs bounded checking and correction rather than wholesale re-extraction or structural rebuilding.",
            "Prefer the candidate requiring less total expert effort, considering both error correction and recovery of missing information.",
        ),
        (
            "overall_preference",
            "Overall preference",
            "Which is the better starting point for expert curation after considering all trade-offs?",
            "The output is scientifically credible, sufficiently complete, understandable, and practically editable.",
            "Prefer one candidate only when its combined advantages are meaningful for real curation; otherwise use tie or both inadequate.",
        ),
    ]
    return [
        PairwiseRubric(
            key=key,
            label=label,
            question=question,
            minimum_acceptable=minimum,
            preference_rule=rule,
        )
        for key, label, question, minimum, rule in definitions
    ]


class ComparisonSource(BaseModel):
    """Freeze inputs, assignment, and provenance before expert review begins."""

    model_config = ConfigDict(extra="forbid", strict=True)
    mode: ComparisonMode = "direct_ab"
    public: bool = False
    comparison_id: str = Field(pattern=IDENTIFIER_PATTERN)
    paper_id: str = Field(pattern=IDENTIFIER_PATTERN)
    doi: str | None = None
    license: str | None = None
    split: Literal["calibration", "dev", "test"] = "dev"
    title: str
    source_hashes: dict[str, str] = Field(default_factory=dict)
    common_schema: Literal["perla-reduced-v1"] = "perla-reduced-v1"
    randomization_seed_sha256: str
    created_at: datetime
    candidates: dict[Literal["A", "B"], Candidate]
    assignments: list[Assignment] = Field(default_factory=list)
    pairwise_rubrics: list[PairwiseRubric] = Field(default_factory=_pairwise_rubrics)

    @model_validator(mode="after")
    def validate_design(self) -> ComparisonSource:
        """Reject experiments that are not blinded, balanced, or independently assigned."""

        if set(self.candidates) != {"A", "B"}:
            raise ValueError("a comparison must contain candidates A and B")
        origins = {candidate.origin for candidate in self.candidates.values()}
        labels = [candidate.identity_label for candidate in self.candidates.values()]
        if origins != {"historical_database", "new_extractor"}:
            if not (
                self.mode == "direct_ab"
                and origins == {"new_extractor"}
                and len(set(labels)) == 2
                and all(candidate.model_label for candidate in self.candidates.values())
            ):
                raise ValueError(
                    "a comparison must contain one historical and one new candidate "
                    "(or two distinctly labeled new_extractor models in direct_ab mode)"
                )
        reviewers = [assignment.reviewer_id for assignment in self.assignments]
        if len(reviewers) != len(set(reviewers)):
            raise ValueError("reviewers must be unique")
        if not self.public and not reviewers:
            raise ValueError("reviewers must be non-empty and unique")
        if reviewers:
            counts = [
                sum(a.blind_label == label for a in self.assignments)
                for label in ("A", "B")
            ]
            if abs(counts[0] - counts[1]) > 1:
                raise ValueError("candidate assignments must be balanced")
        expected_rubrics = {item.key for item in _pairwise_rubrics()}
        actual_rubrics = [item.key for item in self.pairwise_rubrics]
        if len(actual_rubrics) != len(set(actual_rubrics)) or set(
            actual_rubrics
        ) != expected_rubrics:
            raise ValueError("pairwise rubrics must contain every criterion once")
        return self


class FieldJudgment(BaseModel):
    """Record an expert decision about exactly one presented atomic claim."""

    model_config = ConfigDict(extra="forbid", strict=True)
    field_key: str
    verdict: Verdict
    correction: str = Field(default="", max_length=2000)
    reference: SourceReference | None = None

    @model_validator(mode="after")
    def require_negative_evidence(self) -> FieldJudgment:
        """Make incorrect and unsupported decisions auditable against the paper."""

        if self.verdict in {"incorrect", "unsupported"} and self.reference is None:
            raise ValueError(
                "incorrect or unsupported judgments require a source reference"
            )
        return self


class MissingFact(BaseModel):
    """Capture schema-relevant information absent from the assigned candidate."""

    model_config = ConfigDict(extra="forbid", strict=True)
    description: str = Field(min_length=1, max_length=2000)
    value: str = Field(default="", max_length=1000)
    reference: SourceReference


class UtilityRatings(BaseModel):
    """Measure practical usefulness separately from field-level correctness."""

    model_config = ConfigDict(extra="forbid", strict=True)
    chemical_detail: int = Field(ge=1, le=5)
    relationships: int = Field(ge=1, le=5)
    verification_ease: int = Field(ge=1, le=5)
    nomad_usefulness: int = Field(ge=1, le=5)


class ComparisonReview(BaseModel):
    """Store one reviewer's append-only draft or final assessment."""

    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    comparison_id: str = Field(pattern=IDENTIFIER_PATTERN)
    reviewer_id: str = Field(pattern=IDENTIFIER_PATTERN)
    blind_label: Literal["A", "B"]
    started_at: datetime
    saved_at: datetime
    submitted_at: datetime | None = None
    active_seconds: int = Field(default=0, ge=0)
    judgments: list[FieldJudgment] = Field(default_factory=list)
    missing_facts: list[MissingFact] = Field(default_factory=list)
    extra_records: int = Field(default=0, ge=0)
    missing_records: int = Field(default=0, ge=0)
    wrong_links: int = Field(default=0, ge=0)
    confidence: int | None = Field(default=None, ge=1, le=5)
    notes: str = Field(default="", max_length=5000)

    @property
    def final(self) -> bool:
        return self.submitted_at is not None


class NativeUtilityReview(BaseModel):
    """Rate an assigned workflow's native output only after accuracy is locked."""

    model_config = ConfigDict(extra="forbid", strict=True)
    comparison_id: str = Field(pattern=IDENTIFIER_PATTERN)
    reviewer_id: str = Field(pattern=IDENTIFIER_PATTERN)
    blind_label: Literal["A", "B"]
    candidate_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    submitted_at: datetime
    active_seconds: int = Field(default=0, ge=0)
    ratings: UtilityRatings
    suitable_as_curation_start: Literal["yes", "no", "unsure"]
    notes: str = Field(default="", max_length=5000)


class PreferenceRatings(BaseModel):
    """Store overall A/B preference plus optional criterion-level preferences."""

    model_config = ConfigDict(extra="forbid", strict=True)
    overall_preference: PreferenceChoice
    factual_correctness: PreferenceChoice | None = None
    coverage_completeness: PreferenceChoice | None = None
    chemical_detail: PreferenceChoice | None = None
    record_relationships: PreferenceChoice | None = None
    evidence_traceability: PreferenceChoice | None = None
    nomad_readiness: PreferenceChoice | None = None
    curation_effort: PreferenceChoice | None = None


class PairwisePreferenceReview(BaseModel):
    """Store one immutable, blinded A/B preference bound to the shown candidate hashes."""

    model_config = ConfigDict(extra="forbid", strict=True)
    comparison_id: str = Field(pattern=IDENTIFIER_PATTERN)
    reviewer_id: str = Field(pattern=IDENTIFIER_PATTERN)
    candidate_hashes: dict[Literal["A", "B"], str]
    opened_at: datetime | None = None
    submitted_at: datetime
    active_seconds: int = Field(default=0, ge=0)
    elapsed_seconds: float | None = Field(default=None, ge=0)
    pdf_page_views: int = Field(default=0, ge=0)
    citation_clicks: int = Field(default=0, ge=0)
    section_toggles: int = Field(default=0, ge=0)
    preferences: PreferenceRatings
    confidence: int | None = Field(default=None, ge=1, le=5)
    rationale: str = Field(default="", max_length=5000)
    participant_background: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def validate_candidate_hashes(self) -> PairwisePreferenceReview:
        """Bind the preference to exactly the two native outputs shown to the expert."""

        if set(self.candidate_hashes) != {"A", "B"}:
            raise ValueError("pairwise preferences require candidate hashes for A and B")
        if any(
            not isinstance(value, str)
            or not re.fullmatch(r"[a-f0-9]{64}", value)
            for value in self.candidate_hashes.values()
        ):
            raise ValueError("pairwise candidate hashes must be SHA-256 values")
        return self


class ComparisonStorage(Protocol):
    """Persist immutable experiment sources and reviewer-scoped revision logs."""

    def create(self, source: ComparisonSource) -> None: ...
    def list_ids(self) -> list[str]: ...
    def load_source(self, comparison_id: str) -> ComparisonSource: ...
    def load_review(
        self, comparison_id: str, reviewer_id: str
    ) -> ComparisonReview | None: ...
    def compare_and_swap(
        self, expected_revision: int, review: ComparisonReview
    ) -> None: ...

    def load_utility(
        self, comparison_id: str, reviewer_id: str
    ) -> NativeUtilityReview | None: ...

    def save_utility(self, review: NativeUtilityReview) -> None: ...

    def load_preference(
        self, comparison_id: str, reviewer_id: str
    ) -> PairwisePreferenceReview | None: ...

    def list_preferences(
        self, comparison_id: str
    ) -> list[PairwisePreferenceReview]: ...

    def save_preference(self, review: PairwisePreferenceReview) -> None: ...


class LocalComparisonStorage:
    """Use immutable JSON files so drafts and submissions remain recoverable."""

    def __init__(self, root: Path):
        self.root = root.resolve() / "comparison_state"

    def _source(self, comparison_id: str) -> Path:
        return self.root / "sources" / f"{comparison_id}.json"

    def _reviews(self, comparison_id: str, reviewer_id: str) -> Path:
        return self.root / "reviews" / comparison_id / reviewer_id

    def _utility(self, comparison_id: str, reviewer_id: str) -> Path:
        return self.root / "utility" / comparison_id / f"{reviewer_id}.json"

    def _preference(self, comparison_id: str, reviewer_id: str) -> Path:
        return self.root / "preferences" / comparison_id / f"{reviewer_id}.json"

    def create(self, source: ComparisonSource) -> None:
        try:
            write_json_exclusive(
                self._source(source.comparison_id), source.model_dump(mode="json")
            )
        except FileExistsError as error:
            raise ValueError("comparison already exists") from error

    def list_ids(self) -> list[str]:
        return sorted(path.stem for path in (self.root / "sources").glob("*.json"))

    def load_source(self, comparison_id: str) -> ComparisonSource:
        path = self._source(comparison_id)
        if not path.exists():
            raise FileNotFoundError(path)
        return ComparisonSource.model_validate_json(path.read_text(encoding="utf-8"))

    def load_review(
        self, comparison_id: str, reviewer_id: str
    ) -> ComparisonReview | None:
        paths = sorted(self._reviews(comparison_id, reviewer_id).glob("*.json"))
        return (
            ComparisonReview.model_validate_json(paths[-1].read_text(encoding="utf-8"))
            if paths
            else None
        )

    def compare_and_swap(
        self, expected_revision: int, review: ComparisonReview
    ) -> None:
        current = self.load_review(review.comparison_id, review.reviewer_id)
        current_revision = current.revision if current else 0
        if (
            current_revision != expected_revision
            or review.revision != expected_revision + 1
        ):
            raise StaleRevisionError("comparison review changed in another session")
        path = (
            self._reviews(review.comparison_id, review.reviewer_id)
            / f"{review.revision:08d}.json"
        )
        try:
            write_json_exclusive(path, review.model_dump(mode="json"))
        except FileExistsError as error:
            raise StaleRevisionError(
                "comparison review changed in another session"
            ) from error

    def load_utility(
        self, comparison_id: str, reviewer_id: str
    ) -> NativeUtilityReview | None:
        path = self._utility(comparison_id, reviewer_id)
        return (
            NativeUtilityReview.model_validate_json(path.read_text(encoding="utf-8"))
            if path.exists()
            else None
        )

    def save_utility(self, review: NativeUtilityReview) -> None:
        try:
            write_json_exclusive(
                self._utility(review.comparison_id, review.reviewer_id),
                review.model_dump(mode="json"),
            )
        except FileExistsError as error:
            raise ValueError("native utility review is already submitted") from error

    def load_preference(
        self, comparison_id: str, reviewer_id: str
    ) -> PairwisePreferenceReview | None:
        path = self._preference(comparison_id, reviewer_id)
        return (
            PairwisePreferenceReview.model_validate_json(
                path.read_text(encoding="utf-8")
            )
            if path.exists()
            else None
        )

    def list_preferences(self, comparison_id: str) -> list[PairwisePreferenceReview]:
        directory = self.root / "preferences" / comparison_id
        if not directory.is_dir():
            return []
        return [
            PairwisePreferenceReview.model_validate_json(
                path.read_text(encoding="utf-8")
            )
            for path in sorted(directory.glob("*.json"))
        ]

    def save_preference(self, review: PairwisePreferenceReview) -> None:
        try:
            write_json_exclusive(
                self._preference(review.comparison_id, review.reviewer_id),
                review.model_dump(mode="json"),
            )
        except FileExistsError as error:
            raise ValueError("pairwise preference is already submitted") from error


def _label(path: str) -> str:
    name = path.rsplit(".", 1)[-1].replace("_", " ")
    return name[:1].upper() + name[1:]


def neutral_records(payload: dict[str, Any]) -> list[NeutralRecord]:
    """Turn reduced rows into stable scalar claims while omitting empty placeholders.

    Values stay atomic: a number and its unit are separate claims. Provenance IDs and
    free-text compatibility notes are audit material rather than scientific claims,
    so they remain in the frozen native payload but not in the scored field list.
    Identical path/value claims repeated by flat compatibility rows are scored once;
    record-count and linkage questions capture structural duplication separately.
    Lists retain their semantic paths, while record order is canonicalized from content
    rather than copied from either extractor.
    """

    cells = payload.get("cells") or []
    ordered = sorted(cells, key=_digest)
    records: list[NeutralRecord] = []
    seen_claims: set[str] = set()
    for index, cell in enumerate(ordered, 1):
        record_key = f"cell-{index:03d}"
        fields: list[AtomicField] = []

        def visit(value: Any, path: str) -> None:
            if value is None:
                return
            if isinstance(value, dict):
                for key in sorted(value):
                    if key in NON_CLAIM_FIELDS or key.endswith("_id"):
                        continue
                    visit(value[key], f"{path}.{key}" if path else key)
                return
            if isinstance(value, list):
                for item_index, item in enumerate(value, 1):
                    visit(item, f"{path}[{item_index}]")
                return
            if isinstance(value, (str, int, float, bool)):
                signature = _digest({"path": path, "value": value})
                if signature in seen_claims:
                    return
                seen_claims.add(signature)
                field_key = f"claim-{signature[:20]}"
                fields.append(
                    AtomicField(
                        field_key=field_key,
                        record_key=record_key,
                        path=f"/{path.replace('.', '/').replace('[', '/').replace(']', '')}",
                        label=_label(path),
                        value=value,
                    )
                )

        visit(cell, "")
        architecture = cell.get("device_architecture") or "architecture not reported"
        formula = (cell.get("perovskite_composition") or {}).get(
            "formula"
        ) or "composition not reported"
        records.append(
            NeutralRecord(
                record_key=record_key,
                summary=f"{formula} · {architecture}",
                fields=fields,
            )
        )
    return records


def candidate_from_payload(
    origin: Origin,
    payload: dict[str, Any],
    *,
    model_label: str | None = None,
) -> Candidate:
    """Validate historical data or project a rich extraction to the common schema."""

    issues: list[dict[str, Any]] = []
    if origin == "historical_database":
        common = PerovskiteSolarCells.model_validate(payload).model_dump(mode="json")
        issues = [
            {
                "code": "historical_field_not_in_common_schema",
                "source_kind": "historical_database",
                "source_id": path,
                "detail": "The native historical field is not represented in the common comparison schema.",
            }
            for path in _discarded_paths(payload, common)
        ]
    else:
        export = to_reduced_with_report(StudyExtraction.model_validate(payload))
        common = export.cells.model_dump(mode="json")
        issues = [issue.model_dump(mode="json") for issue in export.issues]
    return Candidate(
        origin=origin,
        model_label=model_label.strip() if isinstance(model_label, str) and model_label.strip() else None,
        common_payload=common,
        native_payload=payload,
        common_sha256=_digest(common),
        native_sha256=_digest(payload),
        projection_issues=issues,
    )


def blinded_common_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a clean, origin-free ``PerovskiteSolarCells`` view for side-by-side A/B.

    Strips provenance/compatibility notes (``additional_notes``, ``*_id`` keys) and
    sorts cells canonically by descending PCE then formula so both sides share an
    identical visual layout and neither side leaks its extraction origin.
    """

    def _strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: _strip(v)
                for k, v in node.items()
                if v is not None
                and k not in NON_CLAIM_FIELDS
                and not k.endswith("_id")
            }
        if isinstance(node, list):
            cleaned = [_strip(item) for item in node]
            return [item for item in cleaned if item not in (None, {}, [])]
        return node

    raw_cells = payload.get("cells") or []
    cleaned_cells = [_strip(cell) for cell in raw_cells if isinstance(cell, dict)]

    def _sort_key(cell: dict[str, Any]) -> tuple[int, float, str, str]:
        pce = (cell.get("pce") or {}).get("value")
        has_pce = 0 if isinstance(pce, (int, float)) else 1
        pce_val = -float(pce) if isinstance(pce, (int, float)) else 0.0
        formula = str((cell.get("perovskite_composition") or {}).get("formula") or "")
        return (has_pce, pce_val, formula.casefold(), _digest(cell))

    cleaned_cells.sort(key=_sort_key)
    return {"cells": cleaned_cells}


def build_comparison_source(
    *,
    comparison_id: str,
    paper_id: str,
    title: str,
    split: Literal["calibration", "dev", "test"],
    historical: dict[str, Any] | None = None,
    extracted: dict[str, Any] | None = None,
    historical_label: str | None = None,
    extracted_label: str | None = None,
    left_payload: dict[str, Any] | None = None,
    left_origin: Origin = "historical_database",
    left_label: str | None = None,
    right_payload: dict[str, Any] | None = None,
    right_origin: Origin = "new_extractor",
    right_label: str | None = None,
    reviewer_ids: list[str] | None = None,
    randomization_seed: str,
    source_hashes: dict[str, str] | None = None,
    doi: str | None = None,
    license: str | None = None,
    mode: ComparisonMode = "direct_ab",
    public: bool = False,
) -> ComparisonSource:
    """Freeze a balanced experiment without storing its randomization secret.

    Supports both ``historical`` vs. ``extracted`` pairs (historical Perovskite DB
    against an LLM pipeline) and arbitrary two-model ``direct_ab`` pairs via
    ``left_payload``/``right_payload`` with distinct ``left_label``/``right_label``.
    """

    unique_reviewers = sorted(set(reviewer_ids or []))
    if not public and not unique_reviewers:
        raise ValueError("at least one reviewer is required")
    first_payload = left_payload if left_payload is not None else historical
    second_payload = right_payload if right_payload is not None else extracted
    if first_payload is None or second_payload is None:
        raise ValueError("two candidate payloads are required")
    first_origin: Origin = left_origin if left_payload is not None else "historical_database"
    second_origin: Origin = right_origin if right_payload is not None else "new_extractor"
    first_label = left_label if left_payload is not None else historical_label
    second_label = right_label if right_payload is not None else extracted_label

    labels: list[Literal["A", "B"]] = ["A", "B"]
    rng = random.Random(f"{randomization_seed}:{comparison_id}")
    rng.shuffle(labels)
    candidates = {
        labels[0]: candidate_from_payload(
            first_origin, first_payload, model_label=first_label
        ),
        labels[1]: candidate_from_payload(
            second_origin, second_payload, model_label=second_label
        ),
    }
    shuffled_reviewers = unique_reviewers[:]
    rng.shuffle(shuffled_reviewers)
    assignments = [
        Assignment(reviewer_id=reviewer, blind_label=("A" if index % 2 == 0 else "B"))
        for index, reviewer in enumerate(shuffled_reviewers)
    ]
    inferred_doi = doi
    if inferred_doi is None and "--" in paper_id and paper_id.startswith("10."):
        inferred_doi = paper_id.replace("--", "/", 1)
    return ComparisonSource(
        mode=mode,
        public=public,
        comparison_id=comparison_id,
        paper_id=paper_id,
        doi=inferred_doi,
        license=license,
        split=split,
        title=title,
        source_hashes=source_hashes or {},
        randomization_seed_sha256=hashlib.sha256(
            randomization_seed.encode()
        ).hexdigest(),
        created_at=_now(),
        candidates=candidates,
        assignments=assignments,
    )


class ComparisonService:
    """Expose blinded reviewer views and enforce complete, immutable submissions."""

    def __init__(self, storage: ComparisonStorage):
        self.storage = storage

    @staticmethod
    def _assignment(source: ComparisonSource, reviewer_id: str) -> Assignment:
        assignment = next(
            (item for item in source.assignments if item.reviewer_id == reviewer_id),
            None,
        )
        if assignment is None:
            raise PermissionError("this comparison is not assigned to you")
        return assignment

    def list_for(
        self, reviewer_id: str, *, include_unassigned: bool = False
    ) -> list[dict[str, Any]]:
        """List assigned work and, for administrators, origin-free batch progress."""

        result = []
        for comparison_id in self.storage.list_ids():
            source = self.storage.load_source(comparison_id)
            completed = sum(
                bool(self.storage.load_preference(comparison_id, item.reviewer_id))
                for item in source.assignments
            )
            batch_ready = completed == len(source.assignments)
            try:
                assignment = self._assignment(source, reviewer_id)
            except PermissionError:
                if not include_unassigned:
                    continue
                result.append(
                    {
                        "comparison_id": comparison_id,
                        "paper_id": source.paper_id,
                        "doi": source.doi,
                        "split": source.split,
                        "title": source.title,
                        "mode": source.mode,
                        "blind_label": None,
                        "assigned": False,
                        "batch_ready": batch_ready,
                        "status": (
                            "batch_ready"
                            if batch_ready
                            else f"{completed}_of_{len(source.assignments)}_reviews_complete"
                        ),
                    }
                )
                continue
            review = self.storage.load_review(comparison_id, reviewer_id)
            result.append(
                {
                    "comparison_id": comparison_id,
                    "paper_id": source.paper_id,
                    "doi": source.doi,
                    "split": source.split,
                    "title": source.title,
                    "mode": source.mode,
                    "blind_label": assignment.blind_label,
                    "assigned": True,
                    "batch_ready": batch_ready,
                    "status": self._status(source, reviewer_id, review),
                }
            )
        return result

    def _status(
        self,
        source: ComparisonSource,
        reviewer_id: str,
        review: ComparisonReview | None,
    ) -> str:
        comparison_id = source.comparison_id
        if source.mode == "direct_ab":
            return (
                "complete"
                if self.storage.load_preference(comparison_id, reviewer_id)
                else "not_started"
            )
        if review is None:
            return "not_started"
        if not review.final:
            return "accuracy_in_progress"
        if not self.storage.load_utility(comparison_id, reviewer_id):
            return "native_utility_pending"
        return (
            "complete"
            if self.storage.load_preference(comparison_id, reviewer_id)
            else "pairwise_preference_pending"
        )

    def open(self, comparison_id: str, reviewer_id: str) -> dict[str, Any]:
        source = self.storage.load_source(comparison_id)
        assignment = self._assignment(source, reviewer_id)
        review = self.storage.load_review(comparison_id, reviewer_id)
        if review is None:
            review = ComparisonReview(
                revision=1,
                comparison_id=comparison_id,
                reviewer_id=reviewer_id,
                blind_label=assignment.blind_label,
                started_at=_now(),
                saved_at=_now(),
            )
            try:
                self.storage.compare_and_swap(0, review)
            except StaleRevisionError:
                review = self.storage.load_review(comparison_id, reviewer_id)
                if review is None:
                    raise
        candidate = source.candidates[assignment.blind_label]
        return {
            "comparison_id": comparison_id,
            "paper_id": source.paper_id,
            "split": source.split,
            "title": source.title,
            "blind_label": assignment.blind_label,
            "common_schema": source.common_schema,
            "records": [
                item.model_dump(mode="json")
                for item in neutral_records(candidate.common_payload)
            ],
            "review": review.model_dump(mode="json"),
        }

    def save(
        self, comparison_id: str, reviewer_id: str, payload: object
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("comparison review must be a JSON object")
        source = self.storage.load_source(comparison_id)
        assignment = self._assignment(source, reviewer_id)
        current = self.storage.load_review(comparison_id, reviewer_id)
        if current is None:
            raise ValueError("open the comparison before saving it")
        if current.final:
            raise ValueError("a submitted comparison cannot be changed")
        expected = int(payload.get("revision", 0))
        if expected != current.revision:
            raise StaleRevisionError("comparison review changed in another session")
        submitted = bool(payload.get("submit", False))
        review = ComparisonReview.model_validate(
            {
                **current.model_dump(mode="python"),
                **{
                    key: payload[key]
                    for key in (
                        "active_seconds",
                        "judgments",
                        "missing_facts",
                        "extra_records",
                        "missing_records",
                        "wrong_links",
                        "confidence",
                        "notes",
                    )
                    if key in payload
                },
                "revision": current.revision + 1,
                "blind_label": assignment.blind_label,
                "saved_at": _now(),
                "submitted_at": _now() if submitted else None,
            }
        )
        if submitted:
            field_keys = {
                field.field_key
                for record in neutral_records(
                    source.candidates[assignment.blind_label].common_payload
                )
                for field in record.fields
            }
            judged = [item.field_key for item in review.judgments]
            if len(judged) != len(set(judged)) or set(judged) != field_keys:
                raise ValueError(
                    "final submission requires one judgment for every atomic field"
                )
            if review.confidence is None:
                raise ValueError("final submission requires a confidence rating")
        self.storage.compare_and_swap(expected, review)
        return review.model_dump(mode="json")

    def open_native(self, comparison_id: str, reviewer_id: str) -> dict[str, Any]:
        """Expose the assigned native output only after primary accuracy is immutable."""

        source = self.storage.load_source(comparison_id)
        assignment = self._assignment(source, reviewer_id)
        accuracy = self.storage.load_review(comparison_id, reviewer_id)
        if accuracy is None or not accuracy.final:
            raise ValueError("submit the common-schema accuracy review first")
        candidate = source.candidates[assignment.blind_label]
        utility = self.storage.load_utility(comparison_id, reviewer_id)
        return {
            "comparison_id": comparison_id,
            "blind_label": assignment.blind_label,
            "native_payload": candidate.native_payload,
            "candidate_sha256": candidate.native_sha256,
            "projection_issues": candidate.projection_issues,
            "review": utility.model_dump(mode="json") if utility else None,
        }

    def save_native(
        self, comparison_id: str, reviewer_id: str, payload: object
    ) -> dict[str, Any]:
        """Commit one immutable native-output utility assessment."""

        if not isinstance(payload, dict):
            raise ValueError("native utility review must be a JSON object")
        view = self.open_native(comparison_id, reviewer_id)
        if view["review"] is not None:
            raise ValueError("native utility review is already submitted")
        review = NativeUtilityReview.model_validate(
            {
                **payload,
                "comparison_id": comparison_id,
                "reviewer_id": reviewer_id,
                "blind_label": view["blind_label"],
                "candidate_sha256": view["candidate_sha256"],
                "submitted_at": _now(),
            }
        )
        self.storage.save_utility(review)
        return review.model_dump(mode="json")

    @staticmethod
    def _parse_opened_at(value: object) -> datetime | None:
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        if isinstance(value, str) and value.strip():
            raw = value.strip()
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            try:
                parsed = datetime.fromisoformat(raw)
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                return None
        return None

    @classmethod
    def _telemetry_fields(cls, payload: dict[str, Any]) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        opened = cls._parse_opened_at(payload.get("opened_at"))
        if opened is not None:
            fields["opened_at"] = opened
        if "elapsed_seconds" in payload and payload["elapsed_seconds"] is not None:
            val = payload["elapsed_seconds"]
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val >= 0:
                fields["elapsed_seconds"] = round(float(val), 2)
        for key in ("active_seconds", "pdf_page_views", "citation_clicks", "section_toggles"):
            if key in payload and payload[key] is not None:
                val = payload[key]
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    fields[key] = val
                elif isinstance(val, float) and math.isfinite(val) and val >= 0:
                    fields[key] = int(round(val))
        return fields

    @staticmethod
    def _overview_pair(
        source: ComparisonSource,
        cand_a: Candidate,
        cand_b: Candidate,
        blocks: list[EvidenceBlock] | None,
    ) -> dict[str, Any]:
        view_a, view_b = render_comparison_overview(
            left_origin=cand_a.origin,
            left_common=blinded_common_payload(cand_a.common_payload),
            left_native=cand_a.native_payload,
            right_origin=cand_b.origin,
            right_common=blinded_common_payload(cand_b.common_payload),
            right_native=cand_b.native_payload,
            blocks=blocks,
            title=source.title,
            doi=source.doi,
        )
        return {"A": view_a, "B": view_b}

    def open_pairwise(
        self,
        comparison_id: str,
        reviewer_id: str,
        *,
        blocks: list[EvidenceBlock] | None = None,
    ) -> dict[str, Any]:
        """Show anonymous A and B side-by-side in a common blinded representation."""

        source = self.storage.load_source(comparison_id)
        self._assignment(source, reviewer_id)
        if source.mode == "staged":
            accuracy = self.storage.load_review(comparison_id, reviewer_id)
            utility = self.storage.load_utility(comparison_id, reviewer_id)
            if accuracy is None or not accuracy.final or utility is None:
                raise ValueError(
                    "submit the independent accuracy and native-output reviews first"
                )
        preference = self.storage.load_preference(comparison_id, reviewer_id)
        candidates_view: dict[str, dict[str, Any]] = {}
        for label, candidate in source.candidates.items():
            entry: dict[str, Any] = {
                "common_payload": blinded_common_payload(candidate.common_payload),
                "common_sha256": candidate.common_sha256,
                "candidate_sha256": (
                    candidate.common_sha256
                    if source.mode == "direct_ab"
                    else candidate.native_sha256
                ),
            }
            if source.mode == "staged":
                entry["native_payload"] = candidate.native_payload
            candidates_view[label] = entry
        overview = self._overview_pair(
            source, source.candidates["A"], source.candidates["B"], blocks
        )
        return {
            "comparison_id": comparison_id,
            "paper_id": source.paper_id,
            "doi": source.doi,
            "split": source.split,
            "title": source.title,
            "mode": source.mode,
            "rubrics": [
                rubric.model_dump(mode="json") for rubric in source.pairwise_rubrics
            ],
            "candidates": candidates_view,
            "overview": overview,
            "review": preference.model_dump(mode="json") if preference else None,
        }

    def save_pairwise(
        self, comparison_id: str, reviewer_id: str, payload: object
    ) -> dict[str, Any]:
        """Commit one blinded A/B preference as an immutable response."""

        if not isinstance(payload, dict):
            raise ValueError("pairwise preference must be a JSON object")
        source = self.storage.load_source(comparison_id)
        view = self.open_pairwise(comparison_id, reviewer_id)
        if view["review"] is not None:
            raise ValueError("pairwise preference is already submitted")
        review_data = {
            **payload,
            **self._telemetry_fields(payload),
            "comparison_id": comparison_id,
            "reviewer_id": reviewer_id,
            "candidate_hashes": {
                label: candidate["candidate_sha256"]
                for label, candidate in view["candidates"].items()
            },
            "submitted_at": _now(),
        }
        review = PairwisePreferenceReview.model_validate(review_data)
        if source.mode == "staged":
            missing_dims = [
                key
                for key, val in review.preferences.model_dump().items()
                if val is None
            ]
            if missing_dims:
                raise ValueError(
                    f"staged pairwise preference requires every rubric: {', '.join(missing_dims)}"
                )
            if review.confidence is None:
                raise ValueError("staged pairwise preference requires confidence")
        self.storage.save_preference(review)
        return review.model_dump(mode="json")

    def public_paper_ids(self) -> set[tuple[str, str]]:
        """Return ``(split, paper_id)`` pairs belonging to published public comparisons."""

        allowed: set[tuple[str, str]] = set()
        for comparison_id in self.storage.list_ids():
            source = self.storage.load_source(comparison_id)
            if source.public:
                allowed.add((source.split, source.paper_id))
        return allowed

    @staticmethod
    def _public_label_map(
        source: ComparisonSource, participant_id: str
    ) -> dict[Literal["A", "B"], Literal["A", "B"]]:
        """Deterministically randomize A/B side order per participant to remove position bias."""

        digest = hashlib.sha256(
            f"{source.randomization_seed_sha256}:{source.comparison_id}:{participant_id}".encode(
                "utf-8"
            )
        ).digest()
        if digest[0] & 1:
            return {"A": "B", "B": "A"}
        return {"A": "A", "B": "B"}

    def list_public(self, participant_id: str) -> list[dict[str, Any]]:
        """List public comparisons: unvoted papers first, diversified across papers & models."""

        loaded: list[tuple[ComparisonSource, list[PairwisePreferenceReview], bool]] = []
        voted_papers: set[str] = set()
        for comparison_id in self.storage.list_ids():
            source = self.storage.load_source(comparison_id)
            if not source.public:
                continue
            all_votes = self.storage.list_preferences(comparison_id)
            voted = any(v.reviewer_id == participant_id for v in all_votes)
            if voted:
                voted_papers.add(source.paper_id)
            loaded.append((source, all_votes, voted))

        rows: list[tuple[int, int, int, str, dict[str, Any]]] = []
        for source, all_votes, voted in loaded:
            tiebreak = hashlib.sha256(
                f"{participant_id}:{source.comparison_id}".encode("utf-8")
            ).hexdigest()
            entry = {
                "comparison_id": source.comparison_id,
                "paper_id": source.paper_id,
                "doi": source.doi,
                "license": source.license,
                "split": source.split,
                "title": source.title,
                "mode": "direct_ab",
                "public": True,
                "assigned": True,
                "vote_count": len(all_votes),
                "status": "complete" if voted else "not_started",
            }
            paper_seen = 1 if (not voted and source.paper_id in voted_papers) else 0
            rows.append((1 if voted else 0, paper_seen, len(all_votes), tiebreak, entry))
        rows.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        return [item[4] for item in rows]

    def open_public(
        self,
        comparison_id: str,
        participant_id: str,
        *,
        blocks: list[EvidenceBlock] | None = None,
    ) -> dict[str, Any]:
        """Open a public blinded A/B comparison with per-participant A/B randomization."""

        source = self.storage.load_source(comparison_id)
        if not source.public:
            raise PermissionError("this comparison is not published for public voting")
        preference = self.storage.load_preference(comparison_id, participant_id)
        label_map = self._public_label_map(source, participant_id)
        candidates_view: dict[str, dict[str, Any]] = {}
        shown_candidates: dict[Literal["A", "B"], Candidate] = {}
        for shown_label in ("A", "B"):
            src_label = label_map[shown_label]
            candidate = source.candidates[src_label]
            shown_candidates[shown_label] = candidate
            candidates_view[shown_label] = {
                "common_payload": blinded_common_payload(candidate.common_payload),
                "common_sha256": candidate.common_sha256,
                "candidate_sha256": candidate.common_sha256,
            }
        overview = self._overview_pair(
            source, shown_candidates["A"], shown_candidates["B"], blocks
        )
        return {
            "comparison_id": comparison_id,
            "paper_id": source.paper_id,
            "doi": source.doi,
            "license": source.license,
            "split": source.split,
            "title": source.title,
            "mode": "direct_ab",
            "public": True,
            "rubrics": [
                rubric.model_dump(mode="json") for rubric in source.pairwise_rubrics
            ],
            "candidates": candidates_view,
            "overview": overview,
            "review": preference.model_dump(mode="json") if preference else None,
        }

    def save_public(
        self,
        comparison_id: str,
        participant_id: str,
        payload: object,
        *,
        participant_background: str | None = None,
    ) -> dict[str, Any]:
        """Commit one immutable anonymous vote bound to the participant's A/B mapping."""

        if not isinstance(payload, dict):
            raise ValueError("pairwise preference must be a JSON object")
        view = self.open_public(comparison_id, participant_id)
        if view["review"] is not None:
            raise ValueError("pairwise preference is already submitted")
        review = PairwisePreferenceReview.model_validate(
            {
                **{
                    k: payload[k]
                    for k in ("preferences", "confidence", "rationale")
                    if k in payload
                },
                **self._telemetry_fields(payload),
                "comparison_id": comparison_id,
                "reviewer_id": participant_id,
                "participant_background": participant_background
                or payload.get("participant_background"),
                "candidate_hashes": {
                    label: candidate["candidate_sha256"]
                    for label, candidate in view["candidates"].items()
                },
                "submitted_at": _now(),
            }
        )
        self.storage.save_preference(review)
        return review.model_dump(mode="json")

    def reveal(self, comparison_id: str, *, force: bool = False) -> dict[str, Any]:
        """Reveal origins only after every assigned review stage is immutable."""

        source = self.storage.load_source(comparison_id)
        incomplete = []
        if source.public:
            all_prefs = self.storage.list_preferences(comparison_id)
            if not all_prefs and not force:
                raise ValueError(
                    "cannot reveal a public comparison before at least one vote is submitted"
                )
        else:
            for item in source.assignments:
                has_pref = bool(
                    self.storage.load_preference(comparison_id, item.reviewer_id)
                )
                if source.mode == "direct_ab":
                    done = has_pref
                else:
                    review = self.storage.load_review(comparison_id, item.reviewer_id)
                    done = bool(
                        review
                        and review.final
                        and self.storage.load_utility(comparison_id, item.reviewer_id)
                        and has_pref
                    )
                if not done:
                    incomplete.append(item.reviewer_id)
            if incomplete and not force:
                raise ValueError(
                    "cannot reveal before every assigned review stage is submitted"
                )
        return {
            "comparison_id": comparison_id,
            "mapping": {
                label: candidate.origin
                for label, candidate in source.candidates.items()
            },
            "model_labels": {
                label: candidate.identity_label
                for label, candidate in source.candidates.items()
            },
            "candidate_hashes": {
                label: {
                    "common": candidate.common_sha256,
                    "native": candidate.native_sha256,
                }
                for label, candidate in source.candidates.items()
            },
            "incomplete_reviewers": incomplete,
        }

    @staticmethod
    def _resolve_choice_identity(
        source: ComparisonSource,
        preference: PairwisePreferenceReview,
        choice: str,
        *,
        use_model_label: bool = False,
    ) -> str:
        if choice not in {"A", "B"}:
            return choice
        chosen_hash = preference.candidate_hashes.get(choice)
        for candidate in source.candidates.values():
            if chosen_hash in {candidate.common_sha256, candidate.native_sha256}:
                return candidate.identity_label if use_model_label else candidate.origin
        fallback = source.candidates[choice]
        return fallback.identity_label if use_model_label else fallback.origin

    def export(self, comparison_id: str) -> dict[str, Any]:
        """Return a frozen, identified analysis artifact only after batch completion."""

        source = self.storage.load_source(comparison_id)
        reveal = self.reveal(comparison_id)
        reviews = [
            self.storage.load_review(comparison_id, assignment.reviewer_id)
            for assignment in source.assignments
        ]
        utility_reviews = [
            self.storage.load_utility(comparison_id, assignment.reviewer_id)
            for assignment in source.assignments
        ]
        if source.public:
            preference_reviews: list[PairwisePreferenceReview | None] = list(
                self.storage.list_preferences(comparison_id)
            )
        else:
            preference_reviews = [
                self.storage.load_preference(comparison_id, assignment.reviewer_id)
                for assignment in source.assignments
            ]
        has_custom_labels = any(
            candidate.model_label for candidate in source.candidates.values()
        )
        by_origin: dict[str, dict[str, Any]] = {}
        for review in reviews:
            if review is None:
                continue
            origin = source.candidates[review.blind_label].origin
            summary = by_origin.setdefault(
                origin,
                {
                    "review_count": 0,
                    "verdicts": {
                        "correct": 0,
                        "incorrect": 0,
                        "unsupported": 0,
                        "cannot_determine": 0,
                    },
                    "missing_facts": 0,
                    "extra_records": 0,
                    "missing_records": 0,
                    "wrong_links": 0,
                    "active_seconds": 0,
                },
            )
            summary["review_count"] += 1
            summary["missing_facts"] += len(review.missing_facts)
            summary["extra_records"] += review.extra_records
            summary["missing_records"] += review.missing_records
            summary["wrong_links"] += review.wrong_links
            summary["active_seconds"] += review.active_seconds
            for judgment in review.judgments:
                summary["verdicts"][judgment.verdict] += 1
        for summary in by_origin.values():
            decided = sum(
                summary["verdicts"][key]
                for key in ("correct", "incorrect", "unsupported")
            )
            summary["supported_atomic_precision"] = (
                summary["verdicts"]["correct"] / decided if decided else None
            )
            summary["native_utility_review_count"] = 0
            summary["native_rating_means"] = {}
            summary["curation_start_suitability_counts"] = {
                "yes": 0,
                "no": 0,
                "unsure": 0,
            }
        rating_values: dict[str, dict[str, list[int]]] = {}
        for utility in utility_reviews:
            if utility is None:
                continue
            origin = source.candidates[utility.blind_label].origin
            if origin not in by_origin:
                continue
            summary = by_origin[origin]
            summary["native_utility_review_count"] += 1
            summary["curation_start_suitability_counts"][
                utility.suitable_as_curation_start
            ] += 1
            values = rating_values.setdefault(origin, {})
            for name, value in utility.ratings.model_dump().items():
                values.setdefault(name, []).append(value)
        for origin_key, dimensions in rating_values.items():
            by_origin[origin_key]["native_rating_means"] = {
                name: sum(values) / len(values) for name, values in dimensions.items()
            }
        preference_counts: dict[str, dict[str, int]] = {}
        base_keys = (
            [c.identity_label for c in source.candidates.values()]
            if has_custom_labels
            else ["historical_database", "new_extractor"]
        )
        for preference in preference_reviews:
            assert preference is not None  # reveal already proved completeness
            for dimension, choice in preference.preferences.model_dump().items():
                if choice is None:
                    continue
                resolved_choice = self._resolve_choice_identity(
                    source, preference, choice, use_model_label=has_custom_labels
                )
                counts = preference_counts.setdefault(
                    dimension,
                    {
                        **{key: 0 for key in base_keys},
                        "tie": 0,
                        "both_inadequate": 0,
                        "cannot_judge": 0,
                    },
                )
                counts[resolved_choice] = counts.get(resolved_choice, 0) + 1
        return {
            "mode": source.mode,
            "comparison_id": comparison_id,
            "paper_id": source.paper_id,
            "doi": source.doi,
            "common_schema": source.common_schema,
            "source_hashes": source.source_hashes,
            "pairwise_rubrics": [
                rubric.model_dump(mode="json") for rubric in source.pairwise_rubrics
            ],
            "candidate_mapping": reveal["mapping"],
            "candidate_model_labels": reveal["model_labels"],
            "candidate_hashes": reveal["candidate_hashes"],
            "projection_issues": {
                label: candidate.projection_issues
                for label, candidate in source.candidates.items()
            },
            "reviews": [review.model_dump(mode="json") for review in reviews if review],
            "native_utility_reviews": [
                review.model_dump(mode="json") for review in utility_reviews if review
            ],
            "pairwise_preference_reviews": [
                review.model_dump(mode="json")
                for review in preference_reviews
                if review
            ],
            "summary_by_origin": by_origin,
            "pairwise_preference_counts": preference_counts,
        }

    def export_all_completed(self) -> dict[str, Any]:
        """Aggregate unblinded win/tie/loss totals across all completed comparisons."""

        completed: list[dict[str, Any]] = []
        pending_ids: list[str] = []
        aggregate: dict[str, dict[str, int]] = {}
        for comparison_id in self.storage.list_ids():
            try:
                item = self.export(comparison_id)
            except ValueError:
                pending_ids.append(comparison_id)
                continue
            completed.append(item)
            for dim, counts in item["pairwise_preference_counts"].items():
                bucket = aggregate.setdefault(
                    dim,
                    {
                        "tie": 0,
                        "both_inadequate": 0,
                        "cannot_judge": 0,
                    },
                )
                for key, count in counts.items():
                    bucket[key] = bucket.get(key, 0) + int(count)
        return {
            "completed_count": len(completed),
            "pending_count": len(pending_ids),
            "pending_ids": pending_ids,
            "aggregate_preference_counts": aggregate,
            "comparisons": completed,
        }

    @staticmethod
    def _bradley_terry_scores(
        models: list[str], pair_wins: dict[tuple[str, str], float]
    ) -> dict[str, float]:
        """Compute regularized Bradley-Terry Elo-scale ratings (centered at 1000)."""

        if not models:
            return {}
        if len(models) == 1:
            return {models[0]: 1000.0}
        # Mild Laplace prior (0.25 virtual tie per observed pair) prevents +/-inf on 100% wins.
        strengths = {m: 1.0 for m in models}
        totals: dict[tuple[str, str], float] = {}
        for i in models:
            for j in models:
                if i < j:
                    wij = pair_wins.get((i, j), 0.0)
                    wji = pair_wins.get((j, i), 0.0)
                    if wij + wji > 0:
                        totals[(i, j)] = wij + wji + 0.5
        if not totals:
            return {m: 1000.0 for m in models}
        for _ in range(60):
            next_s: dict[str, float] = {}
            for m in models:
                wins = 0.0
                denom = 0.0
                for (i, j), n_ij in totals.items():
                    if m not in (i, j):
                        continue
                    other = j if m == i else i
                    wins += pair_wins.get((m, other), 0.0) + 0.25
                    denom += n_ij / (strengths[m] + strengths[other])
                next_s[m] = (wins / denom) if denom > 0 else 1.0
            geo_mean = math.exp(
                sum(math.log(max(v, 1e-9)) for v in next_s.values()) / len(next_s)
            )
            strengths = {m: v / geo_mean for m, v in next_s.items()}
        return {
            m: round(1000.0 + 400.0 * math.log10(max(v, 1e-9)), 1)
            for m, v in strengths.items()
        }

    @staticmethod
    def _wilson_ci(
        successes: float, total: float, z: float = 1.959963984540054
    ) -> list[float] | None:
        """Compute a 95% Wilson score interval for a binomial proportion."""

        if total <= 0:
            return None
        p = max(0.0, min(1.0, successes / total))
        z2 = z * z
        denom = 1.0 + z2 / total
        center = (p + z2 / (2.0 * total)) / denom
        half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
        return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]

    @staticmethod
    def _exact_binomial_two_sided_p(k: int, n: int) -> float | None:
        """Exact two-sided binomial p-value for H0: P(left) = 0.5 (no SciPy needed)."""

        if n <= 0:
            return None
        tail = min(k, n - k)
        if tail * 2 == n:
            return 1.0
        # For large n (>1000) fall back to normal approximation with continuity correction.
        if n > 1000:
            z = (abs(k - 0.5 * n) - 0.5) / math.sqrt(0.25 * n)
            return round(min(1.0, math.erfc(max(0.0, z) / math.sqrt(2.0))), 4)
        prob = sum(math.comb(n, i) for i in range(tail + 1)) * (0.5**n)
        return round(min(1.0, 2.0 * prob), 4)

    @classmethod
    def _bradley_terry_bootstrap_ci(
        cls,
        models: list[str],
        outcomes: list[tuple[str, str, float]],
        *,
        n_boot: int = 300,
        seed: int = 42,
    ) -> dict[str, list[float] | None]:
        """Percentile 95% bootstrap CIs on Bradley-Terry ratings via seeded resampling."""

        if len(models) < 2 or len(outcomes) < 2:
            return {m: None for m in models}
        rng = random.Random(seed)
        n = len(outcomes)
        samples: dict[str, list[float]] = {m: [] for m in models}
        for _ in range(n_boot):
            boot_wins: dict[tuple[str, str], float] = {}
            for _ in range(n):
                a, b, score_a = outcomes[rng.randrange(n)]
                boot_wins[(a, b)] = boot_wins.get((a, b), 0.0) + score_a
                boot_wins[(b, a)] = boot_wins.get((b, a), 0.0) + (1.0 - score_a)
            bt = cls._bradley_terry_scores(models, boot_wins)
            for m in models:
                samples[m].append(bt.get(m, 1000.0))
        lo_idx = max(0, int(0.025 * (n_boot - 1)))
        hi_idx = min(n_boot - 1, int(0.975 * (n_boot - 1)))
        result: dict[str, list[float] | None] = {}
        for m in models:
            vals = sorted(samples[m])
            result[m] = [round(vals[lo_idx], 1), round(vals[hi_idx], 1)]
        return result

    def admin_summary(self, *, min_seconds: float | None = None) -> dict[str, Any]:
        """Return live unblinded study state, leaderboard, matrix, CIs, and bias diagnostics.

        Intended strictly for authenticated administrators; never exposed to blinded
        public or assigned reviewers. Optional ``min_seconds`` excludes fast clicks from
        leaderboard/matrix/position-bias estimates for sensitivity analysis.
        """

        all_ids = self.storage.list_ids()
        model_stats: dict[str, dict[str, int]] = {}
        pair_matrix: dict[tuple[str, str], dict[str, Any]] = {}
        pair_wins_bt: dict[tuple[str, str], float] = {}
        bt_outcomes: list[tuple[str, str, float]] = []
        dimension_counts: dict[str, dict[str, int]] = {}
        participants: set[str] = set()
        background_counts: dict[str, int] = {}
        all_timings: list[float] = []
        fast_votes = 0
        excluded_fast_votes = 0
        total_votes = 0
        included_votes = 0
        displayed_a_picks = 0
        displayed_b_picks = 0
        public_count = 0
        comparison_rows: list[dict[str, Any]] = []

        for comparison_id in all_ids:
            source = self.storage.load_source(comparison_id)
            if source.public:
                public_count += 1
            label_a = source.candidates["A"].identity_label
            label_b = source.candidates["B"].identity_label
            for lbl in (label_a, label_b):
                model_stats.setdefault(
                    lbl,
                    {
                        "wins": 0,
                        "losses": 0,
                        "ties": 0,
                        "both_inadequate": 0,
                        "cannot_judge": 0,
                        "appearances": 0,
                    },
                )
            prefs = self.storage.list_preferences(comparison_id)
            comp_wins = {label_a: 0, label_b: 0, "tie": 0, "both_inadequate": 0, "cannot_judge": 0}
            comp_timings: list[float] = []
            comp_included = 0
            last_voted: datetime | None = None

            for pref in prefs:
                total_votes += 1
                dur: float | None = (
                    float(pref.elapsed_seconds)
                    if pref.elapsed_seconds is not None
                    else float(pref.active_seconds)
                    if pref.active_seconds is not None
                    else None
                )
                if dur is not None and dur >= 0.0:
                    all_timings.append(dur)
                    if dur < 15.0:
                        fast_votes += 1
                if (
                    min_seconds is not None
                    and min_seconds > 0.0
                    and (dur is None or dur < min_seconds)
                ):
                    excluded_fast_votes += 1
                    continue

                included_votes += 1
                comp_included += 1
                participants.add(pref.reviewer_id)
                bg = pref.participant_background or "unspecified"
                background_counts[bg] = background_counts.get(bg, 0) + 1
                if dur is not None and dur >= 0.0:
                    comp_timings.append(dur)
                if last_voted is None or pref.submitted_at > last_voted:
                    last_voted = pref.submitted_at

                raw_overall = pref.preferences.overall_preference
                if raw_overall == "A":
                    displayed_a_picks += 1
                elif raw_overall == "B":
                    displayed_b_picks += 1

                for dim, raw_choice in pref.preferences.model_dump().items():
                    if raw_choice is None:
                        continue
                    resolved = self._resolve_choice_identity(
                        source, pref, raw_choice, use_model_label=True
                    )
                    dim_bucket = dimension_counts.setdefault(dim, {})
                    dim_bucket[resolved] = dim_bucket.get(resolved, 0) + 1

                overall = self._resolve_choice_identity(
                    source,
                    pref,
                    pref.preferences.overall_preference,
                    use_model_label=True,
                )
                comp_wins[overall] = comp_wins.get(overall, 0) + 1
                model_stats[label_a]["appearances"] += 1
                model_stats[label_b]["appearances"] += 1

                p_key = (min(label_a, label_b), max(label_a, label_b))
                mat = pair_matrix.setdefault(
                    p_key,
                    {
                        "left_model": p_key[0],
                        "right_model": p_key[1],
                        "left_wins": 0,
                        "right_wins": 0,
                        "ties": 0,
                        "both_inadequate": 0,
                        "cannot_judge": 0,
                        "total_votes": 0,
                    },
                )
                mat["total_votes"] += 1

                if overall == label_a:
                    model_stats[label_a]["wins"] += 1
                    model_stats[label_b]["losses"] += 1
                    pair_wins_bt[(label_a, label_b)] = (
                        pair_wins_bt.get((label_a, label_b), 0.0) + 1.0
                    )
                    bt_outcomes.append((label_a, label_b, 1.0))
                    if label_a == p_key[0]:
                        mat["left_wins"] += 1
                    else:
                        mat["right_wins"] += 1
                elif overall == label_b:
                    model_stats[label_b]["wins"] += 1
                    model_stats[label_a]["losses"] += 1
                    pair_wins_bt[(label_b, label_a)] = (
                        pair_wins_bt.get((label_b, label_a), 0.0) + 1.0
                    )
                    bt_outcomes.append((label_a, label_b, 0.0))
                    if label_b == p_key[0]:
                        mat["left_wins"] += 1
                    else:
                        mat["right_wins"] += 1
                elif overall == "tie":
                    model_stats[label_a]["ties"] += 1
                    model_stats[label_b]["ties"] += 1
                    pair_wins_bt[(label_a, label_b)] = (
                        pair_wins_bt.get((label_a, label_b), 0.0) + 0.5
                    )
                    pair_wins_bt[(label_b, label_a)] = (
                        pair_wins_bt.get((label_b, label_a), 0.0) + 0.5
                    )
                    bt_outcomes.append((label_a, label_b, 0.5))
                    mat["ties"] += 1
                elif overall == "both_inadequate":
                    model_stats[label_a]["both_inadequate"] += 1
                    model_stats[label_b]["both_inadequate"] += 1
                    mat["both_inadequate"] += 1
                elif overall == "cannot_judge":
                    model_stats[label_a]["cannot_judge"] += 1
                    model_stats[label_b]["cannot_judge"] += 1
                    mat["cannot_judge"] += 1

            comparison_rows.append(
                {
                    "comparison_id": comparison_id,
                    "paper_id": source.paper_id,
                    "doi": source.doi,
                    "title": source.title,
                    "split": source.split,
                    "public": source.public,
                    "mode": source.mode,
                    "model_a": label_a,
                    "model_b": label_b,
                    "origin_a": source.candidates["A"].origin,
                    "origin_b": source.candidates["B"].origin,
                    "vote_count": comp_included,
                    "wins_a": comp_wins.get(label_a, 0),
                    "wins_b": comp_wins.get(label_b, 0),
                    "ties": comp_wins.get("tie", 0),
                    "both_inadequate": comp_wins.get("both_inadequate", 0),
                    "cannot_judge": comp_wins.get("cannot_judge", 0),
                    "median_seconds": round(median(comp_timings), 1)
                    if comp_timings
                    else None,
                    "last_voted_at": last_voted.isoformat() if last_voted else None,
                }
            )

        models = sorted(model_stats)
        bt_scores = self._bradley_terry_scores(models, pair_wins_bt)
        bt_cis = self._bradley_terry_bootstrap_ci(models, bt_outcomes)
        leaderboard: list[dict[str, Any]] = []
        for m in models:
            st = model_stats[m]
            decided = st["wins"] + st["losses"]
            win_rate = round(st["wins"] / decided, 4) if decided > 0 else None
            win_rate_ci = self._wilson_ci(st["wins"], decided)
            non_loss_denom = decided + st["ties"]
            score_rate = (
                round((st["wins"] + 0.5 * st["ties"]) / non_loss_denom, 4)
                if non_loss_denom > 0
                else None
            )
            leaderboard.append(
                {
                    "model": m,
                    **st,
                    "decided": decided,
                    "win_rate": win_rate,
                    "win_rate_ci": win_rate_ci,
                    "score_rate": score_rate,
                    "bradley_terry": bt_scores.get(m, 1000.0),
                    "bradley_terry_ci": bt_cis.get(m),
                }
            )
        leaderboard.sort(
            key=lambda row: (
                -(row["bradley_terry"] or 0.0),
                -(row["wins"] or 0),
                row["model"],
            )
        )

        matrix_rows: list[dict[str, Any]] = []
        for mat in pair_matrix.values():
            decided_pair = mat["left_wins"] + mat["right_wins"]
            mat["left_win_rate"] = (
                round(mat["left_wins"] / decided_pair, 4) if decided_pair > 0 else None
            )
            mat["left_win_rate_ci"] = self._wilson_ci(mat["left_wins"], decided_pair)
            matrix_rows.append(mat)
        matrix_rows.sort(
            key=lambda row: (-row["total_votes"], row["left_model"], row["right_model"])
        )

        pos_decided = displayed_a_picks + displayed_b_picks
        position_bias = {
            "a_picks": displayed_a_picks,
            "b_picks": displayed_b_picks,
            "decided": pos_decided,
            "a_rate": round(displayed_a_picks / pos_decided, 4)
            if pos_decided > 0
            else None,
            "a_rate_ci": self._wilson_ci(displayed_a_picks, pos_decided),
            "binomial_p": self._exact_binomial_two_sided_p(
                displayed_a_picks, pos_decided
            ),
        }

        return {
            "generated_at": _now().isoformat(),
            "totals": {
                "total_comparisons": len(all_ids),
                "public_comparisons": public_count,
                "voted_comparisons": sum(1 for r in comparison_rows if r["vote_count"] > 0),
                "total_votes": included_votes,
                "raw_total_votes": total_votes,
                "excluded_fast_votes": excluded_fast_votes,
                "min_seconds_filter": min_seconds,
                "unique_participants": len(participants),
                "median_elapsed_seconds": round(median(all_timings), 1)
                if all_timings
                else None,
                "mean_elapsed_seconds": round(sum(all_timings) / len(all_timings), 1)
                if all_timings
                else None,
                "fast_votes_under_15s": fast_votes,
            },
            "position_bias": position_bias,
            "background_counts": background_counts,
            "leaderboard": leaderboard,
            "pairwise_matrix": matrix_rows,
            "dimension_counts": dimension_counts,
            "comparisons": sorted(
                comparison_rows,
                key=lambda row: (-row["vote_count"], row["paper_id"], row["comparison_id"]),
            ),
        }

    def admin_detail(
        self,
        comparison_id: str,
        *,
        blocks: list[EvidenceBlock] | None = None,
    ) -> dict[str, Any]:
        """Return unblinded side-by-side overview and every individual vote & timing."""

        source = self.storage.load_source(comparison_id)
        cand_a = source.candidates["A"]
        cand_b = source.candidates["B"]
        overview = self._overview_pair(source, cand_a, cand_b, blocks)
        prefs = self.storage.list_preferences(comparison_id)
        votes: list[dict[str, Any]] = []
        for pref in prefs:
            resolved_dims = {
                dim: self._resolve_choice_identity(
                    source, pref, choice, use_model_label=True
                )
                for dim, choice in pref.preferences.model_dump().items()
                if choice is not None
            }
            votes.append(
                {
                    "reviewer_id": pref.reviewer_id,
                    "participant_background": pref.participant_background,
                    "opened_at": pref.opened_at.isoformat() if pref.opened_at else None,
                    "submitted_at": pref.submitted_at.isoformat(),
                    "active_seconds": pref.active_seconds,
                    "elapsed_seconds": pref.elapsed_seconds,
                    "pdf_page_views": pref.pdf_page_views,
                    "citation_clicks": pref.citation_clicks,
                    "section_toggles": pref.section_toggles,
                    "confidence": pref.confidence,
                    "rationale": pref.rationale,
                    "resolved_preferences": resolved_dims,
                    "raw_preferences": pref.preferences.model_dump(exclude_none=True),
                }
            )
        return {
            "comparison_id": comparison_id,
            "paper_id": source.paper_id,
            "doi": source.doi,
            "license": source.license,
            "split": source.split,
            "title": source.title,
            "public": source.public,
            "mode": source.mode,
            "candidates": {
                "A": {
                    "origin": cand_a.origin,
                    "model_label": cand_a.identity_label,
                    "common_sha256": cand_a.common_sha256,
                },
                "B": {
                    "origin": cand_b.origin,
                    "model_label": cand_b.identity_label,
                    "common_sha256": cand_b.common_sha256,
                },
            },
            "overview": overview,
            "votes": votes,
        }
