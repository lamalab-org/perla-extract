"""Simplified A/B comparison: workbench ground truth against an extractor output.

A reviewer reads both candidates side by side under the paper, votes on every
subhead, and chooses the better extraction overall with a written justification.
That verdict is then locked, and the reviewer checks a sample of the differences between
both extractions (``study_diffs``) against the paper, without seeing which extraction a
statement is from. These are quick preferences; they complement, and never replace, the
claim-level expert comparison in ``expert_comparison``. Like that study, it is blind
and auditable:

* both candidates are rendered together by one deterministic renderer, with
  publication metadata shared by the comparison, and are frozen with their hashes;
* the A/B mapping is randomized from a seed whose hash alone is stored;
* the reviewer view shows only the rendered text, never the native payloads or origins; and
* submitted votes are immutable, and origins are revealed only to administrators
  after every assigned reviewer has submitted.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from perla_extract.study_extraction.artifacts import write_json_exclusive
from perla_extract.study_extraction.models import EvidenceBlock, StudyExtraction
from review_workbench.comparison_scores import (
    Checked,
    estimated,
    reviewer,
    similarity,
)
from review_workbench.run_sources import RunFolders, Source, payload_digest
from review_workbench.scorers import SCORERS, Scored, Scorer
from review_workbench.study_diffs import (
    Difference,
    Differences,
    Pair,
    Statement,
    Tally,
    choose_questions,
    compile_differences,
)
from review_workbench.study_overview import (
    SUBHEADS,
    PaperInfo,
    ProseDocument,
    StudyView,
    ViewKey,
    render_pair,
)

IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
Label = Literal["A", "B"]
Origin = Literal["ground_truth", "extractor_seed", "extractor_run"]
Vote = Literal["A", "B", "equal", "cannot_judge"]
Split = Literal["calibration", "dev", "test"]
MINIMUM_JUSTIFICATION = 10
DEFAULT_QUESTIONS = 12
MAXIMUM_QUESTIONS = 100
# Answers to a question. "1" and "2" are the statements in the order they are shown.
ANSWERS: dict[str, list[str]] = {
    "value": ["1", "2", "both", "neither", "cannot_judge"],
    "missing": ["correct", "wrong", "not_in_paper", "not_relevant", "cannot_judge"],
    "wording": ["1", "2", "both", "neither", "cannot_judge"],
}
# The first two path parts of every route this study answers.
ROUTES = [
    ["api", "simple-comparisons"],
    ["api", "reviewer-comparisons"],
    ["api", "transparent-comparisons"],
    ["api", "simple-comparison-export"],
]


def _now() -> datetime:
    return datetime.now(timezone.utc)


_digest = payload_digest


class SimpleCandidate(BaseModel):
    """One frozen candidate: its native payload for audit, its text for review."""

    model_config = ConfigDict(extra="forbid")
    origin: Origin
    native_payload: dict[str, Any]
    native_sha256: str
    document_sha256: str
    prose: StudyView | ProseDocument
    prose_sha256: str
    # Never part of the reviewer view.
    source: Source | None = None

    @model_validator(mode="after")
    def validate_hashes(self) -> SimpleCandidate:
        if self.native_sha256 != _digest(self.native_payload):
            raise ValueError("native candidate hash does not match its payload")
        if self.prose_sha256 != _digest(self.prose.model_dump(mode="json")):
            raise ValueError("prose hash does not match the rendered candidate")
        return self


class Question(BaseModel):
    """One difference to check; ``shown`` is the order of its statements."""

    model_config = ConfigDict(extra="forbid")
    difference: Difference
    shown: list[Label] = Field(min_length=1, max_length=2)
    statements: dict[Label, Statement]

    def blinded(self) -> dict[str, Any]:
        """What a reviewer sees: never which extraction says what."""

        return {
            "id": self.difference.id,
            "kind": self.difference.kind,
            "subhead": self.difference.subhead,
            "subject": self.difference.subject,
            "records": self.difference.records,
            "statements": [
                self.statements[label].model_dump(mode="json") for label in self.shown
            ],
            "answers": ANSWERS[self.difference.kind],
        }


class QuestionSet(BaseModel):
    """The questions, and how many differences and agreements they were drawn from."""

    model_config = ConfigDict(extra="forbid")
    questions: list[Question]
    agreed: dict[ViewKey, int]
    available: dict[str, int]
    # Only in comparisons created before the pairs were stored.
    tallies: dict[ViewKey, Tally] = {}
    pairs: list[Pair] = []


class SimpleComparisonSource(BaseModel):
    """Freeze the paper, both candidates, and the reviewers before anyone reviews."""

    model_config = ConfigDict(extra="forbid")
    # Version 1 has one prose per candidate and no votes per subhead; version 2 has
    # votes but no differences to check after the verdict.
    format_version: Literal[1, 2, 3] = 1
    comparison_id: str = Field(pattern=IDENTIFIER_PATTERN)
    paper_id: str = Field(pattern=IDENTIFIER_PATTERN)
    split: Split
    paper: PaperInfo
    source_hashes: dict[str, str] = Field(default_factory=dict)
    ground_truth_revision: int = Field(ge=1)
    randomization_seed_sha256: str
    created_at: datetime
    candidates: dict[Label, SimpleCandidate]
    reviewer_ids: list[str] = Field(min_length=1)
    differences: QuestionSet | None = None
    # Only in older comparisons; the reviewer view never shows results any more.
    show_results: bool = True

    @model_validator(mode="after")
    def validate_design(self) -> SimpleComparisonSource:
        if set(self.candidates) != {"A", "B"}:
            raise ValueError("a comparison must contain candidates A and B")
        origins = sorted(candidate.origin for candidate in self.candidates.values())
        if origins.count("ground_truth") != 1:
            raise ValueError("exactly one candidate must be the ground truth")
        if len(set(self.reviewer_ids)) != len(self.reviewer_ids):
            raise ValueError("reviewers must be unique")
        if any(
            isinstance(candidate.prose, StudyView) != (self.format_version > 1)
            for candidate in self.candidates.values()
        ):
            raise ValueError("the rendered text does not match the format version")
        if (self.differences is not None) != (self.format_version == 3):
            raise ValueError("the questions do not match the format version")
        return self

    @property
    def voted_subheads(self) -> list[ViewKey]:
        """Subheads that need a vote before the overall choice."""

        return [key for key, _ in SUBHEADS] if self.format_version > 1 else []


class SubheadVote(BaseModel):
    """What a reviewer preferred for one subhead; a comment is optional."""

    model_config = ConfigDict(extra="forbid")
    choice: Vote
    comment: str = Field(default="", max_length=5000)
    active_seconds: int = Field(default=0, ge=0)
    # Collapsed parts the reviewer opened, so votes on the visible text alone are known.
    opened_details: list[str] = Field(default_factory=list, max_length=200)


class SimpleEvaluation(BaseModel):
    """The votes and the verdict, given before any difference was shown."""

    model_config = ConfigDict(extra="forbid")
    comparison_id: str = Field(pattern=IDENTIFIER_PATTERN)
    reviewer_id: str = Field(min_length=1, max_length=200)
    candidate_hashes: dict[Label, str]
    subheads: dict[ViewKey, SubheadVote] = Field(default_factory=dict)
    choice: Label
    justification: str = Field(max_length=5000)
    active_seconds: int = Field(default=0, ge=0)
    submitted_at: datetime

    @model_validator(mode="after")
    def require_justification(self) -> SimpleEvaluation:
        if len(self.justification.strip()) < MINIMUM_JUSTIFICATION:
            raise ValueError(
                "explain your choice in at least "
                f"{MINIMUM_JUSTIFICATION} characters before submitting"
            )
        if set(self.candidate_hashes) != {"A", "B"}:
            raise ValueError("a preference requires the hashes of A and B")
        return self


class DifferenceAnswer(BaseModel):
    """What a reviewer found in the paper for one question."""

    model_config = ConfigDict(extra="forbid")
    answer: str = Field(max_length=40)
    comment: str = Field(default="", max_length=5000)


class SimplePreference(SimpleEvaluation):
    """One reviewer's finished comparison: the votes, the verdict and the answers."""

    answers: dict[str, DifferenceAnswer] = Field(default_factory=dict)


UnblindedStage = Literal["before_verdict", "before_answers"]


class Unblinded(BaseModel):
    """A reviewer opened the transparent view before they had finished."""

    model_config = ConfigDict(extra="forbid")
    comparison_id: str = Field(pattern=IDENTIFIER_PATTERN)
    reviewer_id: str = Field(min_length=1, max_length=200)
    stage: UnblindedStage
    opened_at: datetime


class SimpleComparisonStorage(Protocol):
    """Persist immutable comparison sources and one preference per reviewer."""

    def create(self, source: SimpleComparisonSource) -> None: ...
    def list_ids(self) -> list[str]: ...
    def load_source(self, comparison_id: str) -> SimpleComparisonSource: ...
    def load_preference(
        self, comparison_id: str, reviewer_id: str
    ) -> SimplePreference | None: ...
    def save_preference(self, preference: SimplePreference) -> None: ...
    def load_evaluation(
        self, comparison_id: str, reviewer_id: str
    ) -> SimpleEvaluation | None: ...
    def save_evaluation(self, evaluation: SimpleEvaluation) -> None: ...
    def load_unblinded(
        self, comparison_id: str, reviewer_id: str
    ) -> list[Unblinded]: ...
    def save_unblinded(self, record: Unblinded) -> None: ...


class LocalSimpleComparisonStorage:
    """Write each source and preference once, as JSON files."""

    def __init__(self, root: Path):
        self.root = root.resolve() / "simple_comparison_state"

    def _source(self, comparison_id: str) -> Path:
        return self.root / "sources" / f"{comparison_id}.json"

    def _preference(self, comparison_id: str, reviewer_id: str) -> Path:
        return (
            self.root / "preferences" / comparison_id / f"{_digest(reviewer_id)}.json"
        )

    def _evaluation(self, comparison_id: str, reviewer_id: str) -> Path:
        return (
            self.root / "evaluations" / comparison_id / f"{_digest(reviewer_id)}.json"
        )

    def create(self, source: SimpleComparisonSource) -> None:
        try:
            write_json_exclusive(
                self._source(source.comparison_id), source.model_dump(mode="json")
            )
        except FileExistsError as error:
            raise ValueError("comparison already exists") from error

    def list_ids(self) -> list[str]:
        return sorted(path.stem for path in (self.root / "sources").glob("*.json"))

    def load_source(self, comparison_id: str) -> SimpleComparisonSource:
        path = self._source(comparison_id)
        if not path.exists():
            raise FileNotFoundError(f"simple comparison {comparison_id} not found")
        return SimpleComparisonSource.model_validate_json(
            path.read_text(encoding="utf-8")
        )

    def load_preference(
        self, comparison_id: str, reviewer_id: str
    ) -> SimplePreference | None:
        path = self._preference(comparison_id, reviewer_id)
        return (
            SimplePreference.model_validate_json(path.read_text(encoding="utf-8"))
            if path.exists()
            else None
        )

    def save_preference(self, preference: SimplePreference) -> None:
        try:
            write_json_exclusive(
                self._preference(preference.comparison_id, preference.reviewer_id),
                preference.model_dump(mode="json"),
            )
        except FileExistsError as error:
            raise ValueError(
                "your choice for this comparison is already submitted"
            ) from error

    def load_evaluation(
        self, comparison_id: str, reviewer_id: str
    ) -> SimpleEvaluation | None:
        path = self._evaluation(comparison_id, reviewer_id)
        return (
            SimpleEvaluation.model_validate_json(path.read_text(encoding="utf-8"))
            if path.exists()
            else None
        )

    def save_evaluation(self, evaluation: SimpleEvaluation) -> None:
        try:
            write_json_exclusive(
                self._evaluation(evaluation.comparison_id, evaluation.reviewer_id),
                evaluation.model_dump(mode="json"),
            )
        except FileExistsError as error:
            raise ValueError("your verdict is already submitted") from error

    def _unblinded(self, comparison_id: str, reviewer_id: str, stage: str) -> Path:
        name = f"{_digest(reviewer_id)}-{stage}.json"
        return self.root / "unblinded" / comparison_id / name

    def load_unblinded(self, comparison_id: str, reviewer_id: str) -> list[Unblinded]:
        paths = [
            self._unblinded(comparison_id, reviewer_id, stage)
            for stage in get_args(UnblindedStage)
        ]
        return [
            Unblinded.model_validate_json(path.read_text(encoding="utf-8"))
            for path in paths
            if path.exists()
        ]

    def save_unblinded(self, record: Unblinded) -> None:
        """Keep the first time of every stage; opening again changes nothing."""

        path = self._unblinded(record.comparison_id, record.reviewer_id, record.stage)
        try:
            write_json_exclusive(path, record.model_dump(mode="json"))
        except FileExistsError:
            pass


class CandidateInput(BaseModel):
    """One extraction and the evidence blocks its citations refer to."""

    origin: Origin
    extraction: dict[str, Any]
    blocks: list[EvidenceBlock]
    source: Source | None = None


def candidates(
    first: CandidateInput, second: CandidateInput, paper: PaperInfo
) -> tuple[SimpleCandidate, SimpleCandidate]:
    """Validate two extractions against the current schema and render them together."""

    for item in (first, second):
        try:
            StudyExtraction.model_validate(item.extraction)
        except ValueError as error:
            raise ValueError(
                f"the {item.origin.replace('_', ' ')} does not match the current study "
                "schema; use an extraction made with the current schema"
            ) from error
    views = render_pair(
        first.extraction, first.blocks, second.extraction, second.blocks, paper
    )

    def frozen(item: CandidateInput, view: StudyView) -> SimpleCandidate:
        return SimpleCandidate(
            origin=item.origin,
            native_payload=item.extraction,
            native_sha256=_digest(item.extraction),
            document_sha256=_digest(
                [block.model_dump(mode="json") for block in item.blocks]
            ),
            prose=view,
            prose_sha256=_digest(view.model_dump(mode="json")),
            source=item.source,
        )

    return frozen(first, views[0]), frozen(second, views[1])


def build_simple_comparison(
    *,
    comparison_id: str,
    paper_id: str,
    split: Split,
    paper: PaperInfo,
    ground_truth: SimpleCandidate,
    extractor: SimpleCandidate,
    ground_truth_revision: int,
    reviewer_ids: list[str],
    randomization_seed: str,
    differences: Differences,
    question_count: int = DEFAULT_QUESTIONS,
    source_hashes: dict[str, str] | None = None,
) -> SimpleComparisonSource:
    """Randomize A and B and the questions without storing the seed itself.

    ``differences`` states the ground truth first and the extractor second.
    """

    if not randomization_seed.strip():
        raise ValueError("a randomization seed is required")
    if not 0 <= question_count <= MAXIMUM_QUESTIONS:
        raise ValueError(
            f"the number of difference questions must be 0 to {MAXIMUM_QUESTIONS}"
        )
    labels: list[Label] = ["A", "B"]
    random.Random(f"{randomization_seed}:{comparison_id}").shuffle(labels)
    seed = f"{randomization_seed}:{comparison_id}"
    label_of = {"first": labels[0], "second": labels[1]}
    order = random.Random(f"{seed}:statements")
    questions = []
    for difference in choose_questions(differences.differences, question_count, seed):
        statements = {
            label_of[side]: statement
            for side, statement in difference.statements.items()
        }
        shown = sorted(statements)
        order.shuffle(shown)
        questions.append(
            Question(difference=difference, shown=shown, statements=statements)
        )
    available = {kind: 0 for kind in ANSWERS}
    for difference in differences.differences:
        available[difference.kind] += 1
    return SimpleComparisonSource(
        format_version=3,
        comparison_id=comparison_id,
        paper_id=paper_id,
        split=split,
        paper=paper,
        source_hashes=source_hashes or {},
        ground_truth_revision=ground_truth_revision,
        randomization_seed_sha256=hashlib.sha256(
            randomization_seed.encode()
        ).hexdigest(),
        created_at=_now(),
        candidates={labels[0]: ground_truth, labels[1]: extractor},
        reviewer_ids=sorted(
            {reviewer.strip() for reviewer in reviewer_ids if reviewer.strip()}
        ),
        differences=QuestionSet(
            questions=questions,
            agreed=differences.agreed,
            available=available,
            pairs=differences.pairs,
        ),
    )


class SimpleComparisonService:
    """The two views of a comparison: blinded for reviewers, transparent for admins."""

    def __init__(
        self,
        storage: SimpleComparisonStorage,
        *,
        truth_name: str = "ground truth",
        runs: RunFolders | None = None,
    ):
        self.storage = storage
        self.truth_name = truth_name
        self.runs = runs or RunFolders()
        self._scored: dict[tuple[str, str, str], Scored] = {}

    @staticmethod
    def _require_assigned(source: SimpleComparisonSource, reviewer_id: str) -> None:
        if reviewer_id not in source.reviewer_ids:
            raise PermissionError("this comparison is not assigned to you")

    def _submitted(self, source: SimpleComparisonSource) -> int:
        return sum(
            self.storage.load_preference(source.comparison_id, reviewer) is not None
            for reviewer in source.reviewer_ids
        )

    def list_for(
        self, reviewer_id: str, *, include_unassigned: bool = False
    ) -> list[dict[str, Any]]:
        """List assigned comparisons; administrators also see every comparison's progress."""

        result = []
        for comparison_id in self.storage.list_ids():
            source = self.storage.load_source(comparison_id)
            assigned = reviewer_id in source.reviewer_ids
            if not (assigned or include_unassigned):
                continue
            item: dict[str, Any] = {
                "comparison_id": comparison_id,
                "paper_id": source.paper_id,
                "split": source.split,
                "title": source.paper.title or source.paper_id,
                "assigned": assigned,
                "submitted": assigned
                and self.storage.load_preference(comparison_id, reviewer_id)
                is not None,
            }
            if include_unassigned:
                item["progress"] = {
                    "submitted": self._submitted(source),
                    "assigned": len(source.reviewer_ids),
                }
            result.append(item)
        return result

    def open(self, comparison_id: str, reviewer_id: str) -> dict[str, Any]:
        """The reviewer view: paper, text of A and B, and any own submission.

        It never contains where an extraction is from, or any result.
        """

        source = self.storage.load_source(comparison_id)
        self._require_assigned(source, reviewer_id)
        preference = self.storage.load_preference(comparison_id, reviewer_id)
        evaluation = self.storage.load_evaluation(comparison_id, reviewer_id)
        # Questions would influence the first evaluation, so they follow it.
        questions = (
            [question.blinded() for question in source.differences.questions]
            if source.differences and evaluation
            else []
        )
        return {
            "two_steps": source.differences is not None,
            "view": "reviewer",
            "unblinded": self._stages(comparison_id, reviewer_id),
            "evaluation": evaluation.model_dump(mode="json") if evaluation else None,
            "questions": questions,
            "comparison_id": comparison_id,
            "paper_id": source.paper_id,
            "split": source.split,
            "paper": source.paper.model_dump(mode="json"),
            "sources": sorted(source.source_hashes),
            "candidates": {
                label: {
                    "prose": item.prose.model_dump(mode="json"),
                    "prose_sha256": item.prose_sha256,
                }
                for label, item in sorted(source.candidates.items())
            },
            "voted_subheads": source.voted_subheads,
            "preference": preference.model_dump(mode="json") if preference else None,
        }

    def _stages(self, comparison_id: str, reviewer_id: str) -> list[str]:
        records = self.storage.load_unblinded(comparison_id, reviewer_id)
        return [record.stage for record in records]

    # ---- Transparent view ----

    def sources(self, source: SimpleComparisonSource) -> dict[Label, Source]:
        """Where both sides come from, as far as it is stored or can be found."""

        result: dict[Label, Source] = {}
        for label, item in sorted(source.candidates.items()):
            if item.source:
                result[label] = item.source
            elif item.origin == "ground_truth":
                result[label] = Source(
                    kind="ground_truth",
                    name=self.truth_name,
                    revision=source.ground_truth_revision,
                    found="matched",
                )
            else:
                kind: Any = "seed" if item.origin == "extractor_seed" else "run"
                result[label] = self.runs.find(item.native_sha256) or Source(
                    kind=kind, name="source not recorded", found="unknown"
                )
        return result

    def scores(
        self, source: SimpleComparisonSource, scorers: Sequence[Scorer] = SCORERS
    ) -> list[dict[str, Any]]:
        """Every scorer's result, always with its current version.

        Scoring is deterministic and depends only on the two frozen extractions, so it
        is kept in memory for as long as the server runs.
        """

        sides = _sides(source)
        first, second = (source.candidates[sides[name]] for name in ("first", "second"))
        results = []
        for scorer in scorers:
            key = (scorer.key, first.native_sha256, second.native_sha256)
            if key not in self._scored:
                self._scored[key] = scorer.score(
                    first.native_payload, second.native_payload
                )
            results.append(similarity(scorer, self._scored[key], sides))
        return results

    def list_transparent(self) -> list[dict[str, Any]]:
        """Every comparison with both sources and what each reviewer has done."""

        result = []
        for comparison_id in self.storage.list_ids():
            source = self.storage.load_source(comparison_id)
            result.append(
                {
                    "comparison_id": comparison_id,
                    "paper_id": source.paper_id,
                    "split": source.split,
                    "title": source.paper.title or source.paper_id,
                    "created_at": source.created_at.isoformat(),
                    "candidates": {
                        label: item.model_dump(mode="json")
                        for label, item in self.sources(source).items()
                    },
                    "reviews": [
                        {
                            "reviewer_id": reviewer_id,
                            "status": self._status(comparison_id, reviewer_id),
                            "unblinded": self._stages(comparison_id, reviewer_id),
                        }
                        for reviewer_id in source.reviewer_ids
                    ],
                }
            )
        return sorted(result, key=lambda item: item["created_at"], reverse=True)

    def _status(self, comparison_id: str, reviewer_id: str) -> str:
        if self.storage.load_preference(comparison_id, reviewer_id):
            return "finished"
        if self.storage.load_evaluation(comparison_id, reviewer_id):
            return "verdict given"
        return "open"

    def open_transparent(self, comparison_id: str, user_id: str) -> dict[str, Any]:
        """Everything about one comparison, read-only.

        Whoever is assigned and has not finished is no longer blind afterwards, which is
        recorded once and stays part of the export.
        """

        source = self.storage.load_source(comparison_id)
        status = self._status(comparison_id, user_id)
        if user_id in source.reviewer_ids and status != "finished":
            self.storage.save_unblinded(
                Unblinded(
                    comparison_id=comparison_id,
                    reviewer_id=user_id,
                    stage="before_verdict" if status == "open" else "before_answers",
                    opened_at=_now(),
                )
            )
        reviews = []
        for reviewer_id in source.reviewer_ids:
            evaluation = self.storage.load_evaluation(comparison_id, reviewer_id)
            preference = self.storage.load_preference(comparison_id, reviewer_id)
            reviews.append(
                {
                    "reviewer_id": reviewer_id,
                    "status": self._status(comparison_id, reviewer_id),
                    "unblinded": self._stages(comparison_id, reviewer_id),
                    "evaluation": (
                        evaluation.model_dump(mode="json") if evaluation else None
                    ),
                    "preference": (
                        preference.model_dump(mode="json") if preference else None
                    ),
                    "results": (
                        _reviewer_results(source, preference) if preference else None
                    ),
                }
            )
        described = self.sources(source)
        return {
            "view": "transparent",
            "two_steps": source.differences is not None,
            "comparison_id": comparison_id,
            "paper_id": source.paper_id,
            "split": source.split,
            "paper": source.paper.model_dump(mode="json"),
            "created_at": source.created_at.isoformat(),
            "sources": sorted(source.source_hashes),
            "candidates": {
                label: {
                    "prose": item.prose.model_dump(mode="json"),
                    "prose_sha256": item.prose_sha256,
                    "source": described[label].model_dump(mode="json"),
                }
                for label, item in sorted(source.candidates.items())
            },
            "voted_subheads": source.voted_subheads,
            "questions": [
                {**question.blinded(), "stated_by": question.shown}
                for question in (
                    source.differences.questions if source.differences else []
                )
            ],
            "results": {"scorers": self.scores(source)},
            "reviews": reviews,
        }

    def _submission(
        self, comparison_id: str, reviewer_id: str, payload: object
    ) -> tuple[SimpleComparisonSource, dict[str, Any], dict[str, Any]]:
        """Check what every submission needs, and return its common fields."""

        if not isinstance(payload, dict):
            raise ValueError("the choice must be a JSON object")
        source = self.storage.load_source(comparison_id)
        self._require_assigned(source, reviewer_id)
        if self.storage.load_preference(comparison_id, reviewer_id) is not None:
            raise ValueError("your choice for this comparison is already submitted")
        shown = payload.get("candidate_hashes")
        expected = {
            label: item.prose_sha256 for label, item in source.candidates.items()
        }
        if shown is not None and shown != expected:
            raise ValueError("the comparison changed since you opened it; reload it")
        common = {
            "choice": payload.get("choice"),
            "justification": str(payload.get("justification") or ""),
            "active_seconds": int(payload.get("active_seconds") or 0),
            "comparison_id": comparison_id,
            "reviewer_id": reviewer_id,
            "candidate_hashes": expected,
            "submitted_at": _now(),
        }
        return source, payload, common

    @staticmethod
    def _votes(
        source: SimpleComparisonSource, payload: dict[str, Any]
    ) -> dict[str, Any]:
        votes = payload.get("subheads") or {}
        if not isinstance(votes, dict):
            raise ValueError("the subhead votes must be a JSON object")
        titles = dict(SUBHEADS)
        missing = [titles[key] for key in source.voted_subheads if key not in votes]
        if missing:
            raise ValueError(f"vote on every subhead first: {', '.join(missing)}")
        unexpected = sorted(set(votes) - set(source.voted_subheads))
        if unexpected:
            raise ValueError(f"unexpected subhead votes: {', '.join(unexpected)}")
        return votes

    def evaluate(
        self, comparison_id: str, reviewer_id: str, payload: object
    ) -> dict[str, Any]:
        """Store the votes and the verdict, and return the questions they unlock."""

        source, body, common = self._submission(comparison_id, reviewer_id, payload)
        if source.differences is None:
            raise ValueError("this comparison has no questions after the verdict")
        evaluation = SimpleEvaluation.model_validate(
            {**common, "subheads": self._votes(source, body)}
        )
        self.storage.save_evaluation(evaluation)
        return self.open(comparison_id, reviewer_id)

    def save(
        self, comparison_id: str, reviewer_id: str, payload: object
    ) -> dict[str, Any]:
        """Finish one reviewer's comparison; it cannot be changed afterwards.

        With questions, this stores the answers; the verdict is the one that was given
        before the differences were shown.
        """

        source, body, common = self._submission(comparison_id, reviewer_id, payload)
        if source.differences is None:
            fields: dict[str, Any] = {"subheads": self._votes(source, body)}
        else:
            evaluation = self.storage.load_evaluation(comparison_id, reviewer_id)
            if evaluation is None:
                raise ValueError("submit your verdict before the answers")
            given = evaluation.model_dump(mode="json")
            fields = {
                name: given[name] for name in ("subheads", "choice", "justification")
            }
            fields["answers"] = self._answers(
                source.differences, body.get("answers") or {}
            )
        preference = SimplePreference.model_validate({**common, **fields})
        self.storage.save_preference(preference)
        return self.open(comparison_id, reviewer_id)

    @staticmethod
    def _answers(questions: QuestionSet, answers: object) -> dict[str, Any]:
        if not isinstance(answers, dict):
            raise ValueError("the answers must be a JSON object")
        known = {item.difference.id: item for item in questions.questions}
        missing = len(set(known) - set(answers))
        if missing:
            raise ValueError(f"answer every question first: {missing} open")
        if set(answers) - set(known):
            raise ValueError("unexpected answers")
        for key, question in known.items():
            given = answers[key].get("answer") if isinstance(answers[key], dict) else ""
            if given not in ANSWERS[question.difference.kind]:
                raise ValueError(f"unknown answer to a question: {given!r}")
        return answers

    def export(self, comparison_id: str) -> dict[str, Any]:
        """Reveal origins and every choice once all assigned reviewers submitted."""

        source = self.storage.load_source(comparison_id)
        preferences = [
            self.storage.load_preference(comparison_id, reviewer)
            for reviewer in source.reviewer_ids
        ]
        submitted = [item for item in preferences if item is not None]
        if len(submitted) != len(source.reviewer_ids):
            raise ValueError(
                f"{len(source.reviewer_ids) - len(submitted)} assigned reviewer(s) "
                "have not submitted yet; origins stay hidden until all have"
            )
        origins = {label: item.origin for label, item in source.candidates.items()}
        preferred = {origin: 0 for origin in origins.values()}
        for item in submitted:
            preferred[origins[item.choice]] += 1
        by_subhead: dict[str, dict[str, int]] = {}
        for key in source.voted_subheads:
            counts = dict.fromkeys([*origins.values(), "equal", "cannot_judge"], 0)
            for item in submitted:
                vote = item.subheads[key].choice
                counts[origins.get(vote, vote)] += 1  # type: ignore[call-overload]
            by_subhead[key] = counts
        return {
            "comparison_id": comparison_id,
            "paper_id": source.paper_id,
            "split": source.split,
            "paper": source.paper.model_dump(mode="json"),
            "ground_truth_revision": source.ground_truth_revision,
            "source_hashes": source.source_hashes,
            "randomization_seed_sha256": source.randomization_seed_sha256,
            "origins": origins,
            "sources": {
                label: item.model_dump(mode="json")
                for label, item in self.sources(source).items()
            },
            "scores": [
                {
                    **result,
                    "rows": [
                        {
                            name: row[name]
                            for name in ("key", "title", "A_true", "B_true")
                        }
                        for row in result["rows"]
                    ],
                }
                for result in self.scores(source)
            ],
            "candidate_hashes": {
                label: {
                    "native_sha256": item.native_sha256,
                    "document_sha256": item.document_sha256,
                    "prose_sha256": item.prose_sha256,
                }
                for label, item in source.candidates.items()
            },
            "preferred_by_origin": preferred,
            "subhead_votes_by_origin": by_subhead,
            **self._checked(source, submitted, origins),
            "preferences": [
                {
                    **item.model_dump(mode="json"),
                    "chosen_origin": origins[item.choice],
                    **self._first_choice(source, item, origins),
                    "unblinded": [
                        record.model_dump(mode="json")
                        for record in self.storage.load_unblinded(
                            comparison_id, item.reviewer_id
                        )
                    ],
                    "results": _reviewer_results(source, item),
                    "subhead_origins": {
                        key: origins.get(vote.choice, vote.choice)  # type: ignore[call-overload]
                        for key, vote in item.subheads.items()
                    },
                }
                for item in submitted
            ],
        }

    def _first_choice(
        self,
        source: SimpleComparisonSource,
        item: SimplePreference,
        origins: dict[Label, Origin],
    ) -> dict[str, Any]:
        """The verdict before the questions, where a second one could differ from it.

        Comparisons finished before page 2 lost its own verdict may have two.
        """

        first = self.storage.load_evaluation(source.comparison_id, item.reviewer_id)
        if first is None or (first.choice, first.justification) == (
            item.choice,
            item.justification,
        ):
            return {}
        return {
            "first_evaluation": {
                **first.model_dump(mode="json", exclude={"subheads"}),
                "chosen_origin": origins[first.choice],
            }
        }

    @staticmethod
    def _checked(
        source: SimpleComparisonSource,
        submitted: list[SimplePreference],
        origins: dict[Label, Origin],
    ) -> dict[str, Any]:
        """Answers per origin: what each extraction stated correctly, wrongly or not.

        These counts describe the sampled differences only. ``agreed`` values were not
        checked, and ``available`` says how many differences could have been asked.
        """

        if source.differences is None:
            return {}
        outcomes = (
            "correct",
            "wrong",
            "less_accurate",
            "missed",
            "rightly_absent",
            "undecided",
        )
        results: dict[str, dict[str, dict[str, int]]] = {
            origin: {kind: dict.fromkeys(outcomes, 0) for kind in ANSWERS}
            for origin in origins.values()
        }
        questions = []
        for question in source.differences.questions:
            kind = question.difference.kind
            answers = []
            for item in submitted:
                given = item.answers[question.difference.id]
                outcome = _outcomes(question, given.answer)
                for label, result in outcome.items():
                    results[origins[label]][kind][result] += 1
                answers.append(
                    {
                        "reviewer_id": item.reviewer_id,
                        **given.model_dump(mode="json"),
                        "outcome_by_origin": {
                            origins[label]: result for label, result in outcome.items()
                        },
                    }
                )
            questions.append(
                {
                    "id": question.difference.id,
                    "kind": kind,
                    "subhead": question.difference.subhead,
                    "subject": question.difference.subject,
                    "records": question.difference.records,
                    "shown": [origins[label] for label in question.shown],
                    "statements": {
                        origins[label]: statement.text
                        for label, statement in question.statements.items()
                    },
                    "answers": answers,
                }
            )
        return {
            "checked_differences_by_origin": results,
            "differences_available": source.differences.available,
            "values_agreed": source.differences.agreed,
            "questions": questions,
        }


def _sides(source: SimpleComparisonSource) -> dict[Any, Label]:
    """The ground truth is always compiled and scored first."""

    truth: Label = next(
        label
        for label, item in source.candidates.items()
        if item.origin == "ground_truth"
    )
    return {"first": truth, "second": "B" if truth == "A" else "A"}


def _pairs(
    source: SimpleComparisonSource,
) -> tuple[list[Pair], dict[Any, Label]]:
    """The pairs the questions were drawn from, for the reviewer's estimate."""

    sides = _sides(source)
    pairs = source.differences.pairs if source.differences else []
    if not pairs:
        # Created before the pairs were stored with the questions.
        pairs = compile_differences(
            source.candidates[sides["first"]].native_payload,
            [],
            source.candidates[sides["second"]].native_payload,
            [],
        ).pairs
    return pairs, sides


def _reviewer_results(
    source: SimpleComparisonSource, preference: SimplePreference
) -> dict[str, Any]:
    """The scores that follow from one reviewer's answers, in terms of A and B."""

    checked = [
        Checked(
            subhead=question.difference.subhead,
            kind=question.difference.kind,
            stated_by=tuple(sorted(question.statements)),
            outcomes=_outcomes(
                question, preference.answers[question.difference.id].answer
            ),
            subject=question.difference.subject,
            texts={label: item.text for label, item in question.statements.items()},
        )
        for question in (source.differences.questions if source.differences else [])
    ]
    return {
        "reviewer": reviewer(checked) if checked else None,
        "estimated": estimated(*_pairs(source), checked) if checked else None,
    }


def _outcomes(question: Question, answer: str) -> dict[Label, str]:
    """What one answer says about each extraction."""

    labels: tuple[Label, Label] = ("A", "B")
    if answer == "cannot_judge":
        return {label: "undecided" for label in labels}
    if question.difference.kind == "missing":
        stating = question.shown[0]
        stated, absent = {
            "correct": ("correct", "missed"),
            "not_relevant": ("correct", "rightly_absent"),
        }.get(answer, ("wrong", "rightly_absent"))
        return {label: stated if label == stating else absent for label in labels}
    if answer in {"both", "neither"}:
        result = "correct" if answer == "both" else "wrong"
        return {label: result for label in labels}
    chosen = question.shown[int(answer) - 1]
    # The other wording may still be right, only less accurate.
    other = "less_accurate" if question.difference.kind == "wording" else "wrong"
    return {label: "correct" if label == chosen else other for label in labels}


def _blocks(document: object, what: str) -> list[EvidenceBlock]:
    raw = document.get("blocks") if isinstance(document, dict) else document
    if not isinstance(raw, list):
        raise ValueError(f"the {what} needs its document.json with evidence blocks")
    return [EvidenceBlock.model_validate(block) for block in raw]


def _question_count(value: object) -> int:
    if value is None or value == "":
        return DEFAULT_QUESTIONS
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("question_count must be a whole number")
    return value


def create_from_workbench(
    store: Any,
    payload: object,
    *,
    source_hashes: dict[str, str],
    truth_name: str = "ground truth",
) -> SimpleComparisonSource:
    """Freeze finalized ground truth against the seed run or an uploaded run.

    ``payload`` holds ``comparison_id``, ``paper_id``, ``split``, ``reviewer_ids``,
    ``randomization_seed``, optional ``paper`` metadata and ``question_count`` (how many
    differences to ask about, as far as that many exist), and ``extractor``: either
    ``{"kind": "seed"}`` for the run the paper was imported from, or
    ``{"kind": "run", "extraction": {...}, "document": {...}}`` for another run, whose
    optional ``source`` says where it comes from. ``truth_name`` names the ground truth.
    """

    from review_workbench.ground_truth_export import build_ground_truth_export

    if not isinstance(payload, dict):
        raise ValueError("the comparison must be a JSON object")
    required = ("comparison_id", "paper_id", "reviewer_ids", "randomization_seed")
    missing = [key for key in required if not payload.get(key)]
    if missing:
        raise ValueError(f"missing comparison fields: {', '.join(missing)}")
    paper_id = str(payload["paper_id"])
    split = str(payload.get("split") or "dev")
    store.validate_identity(split, paper_id)
    if "main" not in source_hashes:
        raise ValueError("the comparison paper must have a main PDF in the review app")
    reviewers = payload["reviewer_ids"]
    if not isinstance(reviewers, list):
        raise ValueError("reviewer_ids must be a list")

    try:
        export = build_ground_truth_export(store, split, paper_id)
    except ValueError as error:
        raise ValueError(
            f"only finalized ground truth can be compared: {error}"
        ) from error
    revision = store.storage.load_revision(split, paper_id)
    truth = export.ground_truth.model_dump(mode="json")
    paper = PaperInfo.model_validate(
        payload.get("paper")
        or {"title": truth["paper"].get("title"), "doi": truth["paper"].get("doi")}
    )
    truth_blocks = _blocks(
        store.storage.load_evidence(split, paper_id, revision.evidence_version),
        "ground truth",
    )

    extractor = payload.get("extractor") or {"kind": "seed"}
    if not isinstance(extractor, dict):
        raise ValueError("extractor must be a JSON object")
    if extractor.get("kind") == "seed":
        source = store.storage.load_source(split, paper_id)
        origin: Origin = "extractor_seed"
        described: Source | None = Source(
            kind="seed", name=f"Imported run of {paper_id}"
        )
        extraction = source.seed_extraction
        extractor_blocks = _blocks(source.document, "imported seed run")
    elif extractor.get("kind") == "run":
        origin = "extractor_run"
        given = extractor.get("source")
        described = Source.model_validate({"kind": "run", **given}) if given else None
        extraction = extractor.get("extraction")
        if not isinstance(extraction, dict):
            raise ValueError("the uploaded run needs its extraction.json")
        extractor_blocks = _blocks(extractor.get("document"), "uploaded run")
    else:
        raise ValueError('extractor kind must be "seed" or "run"')

    truth_candidate, extractor_candidate = candidates(
        CandidateInput(
            origin="ground_truth",
            extraction=truth,
            blocks=truth_blocks,
            source=Source(
                kind="ground_truth", name=truth_name, revision=revision.revision
            ),
        ),
        CandidateInput(
            origin=origin,
            extraction=extraction,
            blocks=extractor_blocks,
            source=described,
        ),
        paper,
    )
    return build_simple_comparison(
        comparison_id=str(payload["comparison_id"]),
        paper_id=paper_id,
        split=split,  # type: ignore[arg-type]
        paper=paper,
        ground_truth=truth_candidate,
        extractor=extractor_candidate,
        ground_truth_revision=revision.revision,
        reviewer_ids=[str(reviewer) for reviewer in reviewers],
        randomization_seed=str(payload["randomization_seed"]),
        differences=compile_differences(
            truth, truth_blocks, extraction, extractor_blocks
        ),
        question_count=_question_count(payload.get("question_count")),
        source_hashes=source_hashes,
    )


def _require_admin(user: dict[str, Any]) -> None:
    if user.get("role") != "admin":
        raise PermissionError("administrator access is required")


def get_route(
    service: SimpleComparisonService, parts: list[str], user: dict[str, Any]
) -> dict[str, Any] | None:
    """Answer the GET routes of this study; None when the path is not one of them.

    * ``/api/reviewer-comparisons``: comparisons assigned to the user (all for admins)
    * ``/api/reviewer-comparisons/<id>``: the blinded reviewer view
    * ``/api/transparent-comparisons``: all comparisons with their sources (admins only)
    * ``/api/transparent-comparisons/<id>``: the transparent view (admins only)
    * ``/api/simple-comparison-export/<id>``: origins and choices (admins only)

    ``/api/simple-comparisons`` is the earlier name of the reviewer view.
    """

    if len(parts) not in {2, 3} or parts[:2] not in ROUTES:
        return None
    comparison_id = parts[2] if len(parts) == 3 else None
    if parts[1] in {"simple-comparisons", "reviewer-comparisons"}:
        if comparison_id:
            return service.open(comparison_id, user["id"])
        return {
            "comparisons": service.list_for(
                user["id"], include_unassigned=user.get("role") == "admin"
            )
        }
    _require_admin(user)
    if parts[1] == "transparent-comparisons":
        if comparison_id:
            return service.open_transparent(comparison_id, user["id"])
        return {"comparisons": service.list_transparent()}
    return service.export(comparison_id) if comparison_id else None


def post_route(
    application: Any,
    parts: list[str],
    user: dict[str, Any],
    read_json: Any,
) -> dict[str, Any] | None:
    """Answer the POST routes of this study; None when the path is not one of them.

    * ``/api/simple-comparisons``: create a comparison (admins only)
    * ``/api/simple-comparisons/<id>/evaluation``: lock the user's votes and verdict
    * ``/api/simple-comparisons/<id>/preference``: submit the answers and finish
    """

    if parts == ["api", "simple-comparisons"]:
        _require_admin(user)
        return application.create_simple_comparison(read_json())
    if (
        len(parts) == 4
        and parts[:2] == ["api", "simple-comparisons"]
        and parts[3] in {"evaluation", "preference"}
    ):
        service = application.simple_comparisons
        submit = service.save if parts[3] == "preference" else service.evaluate
        return submit(parts[2], user["id"], read_json())
    return None
