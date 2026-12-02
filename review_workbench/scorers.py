"""Interchangeable ways to score one extraction against another.

A scorer turns two extractions into tested pairs, each with a result and a reason. All
scores, explanations and lists follow from those pairs in the same way, so results of
different scorers can be read side by side. To add a scorer, implement ``Scorer`` and
append it to ``SCORERS``.

Scorers use the same five domains. ``perla-evaluate`` groups facts differently, so its
facts are regrouped by the record they belong to; nothing is added or left out.
"""

from __future__ import annotations

import importlib.metadata
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from perla_extract.study_extraction.evaluation import EvaluationReport, evaluate_study
from perla_extract.study_extraction.models import StudyExtraction
from review_workbench.study_diffs import Pair, compile_differences
from review_workbench.study_overview import MEASUREMENTS, ViewKey, _quantity

# Change it whenever a rule of the content matching changes a score.
CONTENT_VERSION = "2.1"


@dataclass(frozen=True)
class Rules:
    """What a scorer compares in each domain, and what it counts as equal."""

    compared: dict[str, str]
    equal: list[str]
    words: list[str] = field(default_factory=list)
    unequal: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Scored:
    """The tested pairs of one run of a scorer, and remarks about that run."""

    pairs: list[Pair]
    notes: list[str] = field(default_factory=list)


class Scorer(Protocol):
    key: str
    title: str
    version: str
    summary: str
    rules: Rules
    # Names of pair results where they differ from the usual ones.
    result_titles: dict[str, str]

    def score(self, first: dict[str, Any], second: dict[str, Any]) -> Scored: ...


# ---- Content matching ----


CONTENT_RULES = Rules(
    compared={
        "devices": "Compared: layers with their materials, roles and properties; "
        "absorber formulas, amounts and properties; polarity and architecture; devices "
        "with their labels, families, champion status, properties and treatments. Roles "
        "and labels count only if both extractions give them. Constituents are compared "
        "only with an amount.",
        "fabrication": "Compared: every condition of every step within the same layer, "
        "and the sequence of operations per layer. A value given for another layer of "
        "the same family still counts as equal, because extractions assign steps "
        "differently. A material counts only if the other extraction mentions it "
        "nowhere.",
        "metrics": "Compared: every metric and measurement condition of J–V scans, "
        "stabilized output and certified measurements, for the same device and scan "
        "direction; and the values, statistic, sample size and treatment of device "
        "populations.",
        "characterization": "Compared: EQE, impedance and other measurements with their "
        "conditions, and populations without a number. Findings in words of a matched "
        "J–V measurement are counted under device metrics.",
        "stability": "Compared: every aging condition, every time and every outcome of "
        "tests that belong to matching families and share values.",
        "total": "All domains together. Open a domain to see every pair that was tested.",
    },
    equal=[
        "The same number, however it is written (19 and 19.00, 4,000 and 4000), with the "
        "same or no conflicting unit, for the same record.",
        "The same text, apart from capitals, spaces and punctuation.",
        "The names of the values may differ. Labels and identifiers of records do not "
        "matter: records are matched by their values, family, layers and similar labels.",
    ],
    words=[
        "The same thing in other words: most words of the shorter text occur in the other "
        "one, with the same negations and no conflicting numbers or formulas. Other "
        "labels, and other names or splitting of the same steps.",
        "The same main value with and without an uncertainty, a bound such as “over”, or "
        "further numbers in the same value.",
    ],
    unequal=[
        "Another number, another unit, another formula, or another text for the same "
        "thing. Polarity, roles and kinds of statistics have fixed values and must be "
        "equal.",
        "The same value or measurement for records that do not correspond to each other.",
        "Something only one extraction states. If a whole record has no counterpart, "
        "every value in it counts.",
    ],
)


class ContentScorer:
    """Pair records by their content and compare every value; see ``study_diffs``."""

    key = "content"
    title = "Content matching"
    version = CONTENT_VERSION
    summary = (
        "Lenient. Records are paired by what they contain, whatever they are called, and "
        "the same statement in other words counts as correct."
    )
    rules = CONTENT_RULES
    result_titles: dict[str, str] = {}

    def score(self, first: dict[str, Any], second: dict[str, Any]) -> Scored:
        return Scored(compile_differences(first, [], second, []).pairs)


# ---- perla-evaluate ----


BLOCKERS = {
    "no_candidate": "the other extraction has no fact of this property",
    "wrong_value": "facts of this property have another value",
    "missing_owner": "its record has no counterpart",
    "ambiguous_owner": "several records could be its counterpart, so none is credited",
    "missing_defining_context": "a condition that defines it is missing on one side",
    "conflicting_context": "its conditions differ",
    "one_to_one_competition": "another fact was paired with the only match",
}
REGROUPED = (
    " perla-evaluate groups its facts into performance, device and material identity, "
    "processing and stability; here they are shown by the record they belong to."
)
PIPELINE_COMPARED = {
    "devices": "Scored: facts of device families outside their fabrication steps, such "
    "as layer materials and roles, absorbers and polarity, and properties of devices."
    + REGROUPED,
    "fabrication": "Scored: operations, materials and conditions of fabrication steps."
    + REGROUPED,
    "metrics": "Scored: metrics and conditions of J–V scans, stabilized output and "
    "certified measurements, and of device populations." + REGROUPED,
    "characterization": "Scored: metrics and conditions of EQE and other measurements."
    + REGROUPED,
    "stability": "Scored: aging conditions, times and outcomes." + REGROUPED,
    "total": "All facts that perla-evaluate scores. Open a domain to see them.",
}


def _record(study: dict[str, Any], path: str) -> dict[str, Any]:
    container, index = path.strip("/").split("/")[:2]
    return study[container][int(index)]


def _at(study: Any, path: str) -> Any:
    for part in path.strip("/").split("/"):
        study = study[int(part)] if isinstance(study, list) else study[part]
    return study


def pipeline_domain(study: dict[str, Any], path: str) -> ViewKey:
    """The domain of a scored fact, by the record it belongs to."""

    parts = path.strip("/").split("/")
    if parts[0] == "device_families":
        return "fabrication" if parts[2:3] == ["processing_steps"] else "devices"
    if parts[0] == "individual_devices":
        return "devices"
    if parts[0] == "stability_tests":
        return "stability"
    if parts[0] == "population_statistics":
        return "metrics"
    kind = _record(study, path).get("measurement_type")
    other = {"eqe_integrated_current", "other", "not_reported"}
    return "characterization" if kind in other else "metrics"


def _shown(study: dict[str, Any], path: str) -> str:
    """A fact as text: its property and value."""

    value = _at(study, path)
    name = re.sub(r"_", " ", path.rsplit("/", 1)[-1])
    if isinstance(value, dict):
        if "raw_value" in value:
            return f"{value.get('name')} {_quantity(value)}"
        value = value.get("name") or value.get("material") or value.get("label") or ""
        return str(value)
    if name.isdigit():
        name = re.sub(r"_", " ", path.rsplit("/", 2)[-2])
    return f"{name}: {value}"


def _place(study: dict[str, Any], path: str) -> str:
    """The record a fact belongs to, in words."""

    parts = path.strip("/").split("/")
    record = _record(study, path)
    if parts[0] == "performance_observations":
        device = next(
            (
                item
                for item in study["individual_devices"]
                if item["device_id"] == record.get("device_id")
            ),
            {},
        )
        kind = MEASUREMENTS[str(record.get("measurement_type"))].removesuffix("s")
        direction = record.get("scan_direction")
        scan = f" ({direction})" if direction in {"forward", "reverse"} else ""
        return f"{kind}{scan} of “{device.get('label', 'unnamed device')}”"
    label = f"“{record.get('label') or record.get('specimen_label')}”"
    if parts[0] == "device_families" and len(parts) > 3:
        item = record[parts[2]][int(parts[3])] if parts[3].isdigit() else {}
        detail = item.get("operation") or item.get("material") or item.get("label")
        return f"{detail} of family {label}" if detail else f"family {label}"
    kinds = {
        "device_families": "family",
        "individual_devices": "device",
        "population_statistics": "population",
        "stability_tests": "stability test",
    }
    return f"{kinds[parts[0]]} {label}"


def evaluator_version(report: EvaluationReport) -> str:
    """Name the perla-evaluate version that produced ``report``.

    Older reports state their matcher and fact profile; newer ones state no version,
    so the installed package version identifies the scorer instead.
    """

    stated = [
        getattr(report, "matcher_version", None),
        getattr(report.core_facts, "profile", None),
    ]
    if any(stated):
        return ", ".join(str(value) for value in stated if value)
    try:
        return f"perla-extract {importlib.metadata.version('perla-extract')}"
    except importlib.metadata.PackageNotFoundError:
        return "perla-extract (version unknown)"


class PipelineScorer:
    """The pipeline's own evaluation, in its attributed or its recovery view."""

    result_titles: dict[str, str]

    def __init__(self, view: str) -> None:
        self.view = view
        self.key = f"pipeline-{view}"
        self.attributed = view == "attributed"
        self.version = ""
        if self.attributed:
            self.title = "perla-evaluate, attributed"
            self.summary = (
                "Strict. A fact counts only if its value, its record and the conditions "
                "that define it match. This is the main score of the pipeline."
            )
            self.result_titles = {"value": "Right value, not credited"}
            equal = [
                "The same property and value, for records that were paired without "
                "ambiguity, with the same defining conditions. Numbers may differ by 1% "
                "after unit conversion.",
            ]
            unequal = [
                "A value that also occurs in the other extraction but belongs to another "
                "or unpaired record, or lacks a defining condition. It is listed as “right "
                "value, not credited”.",
                "A property or value the other extraction does not have.",
            ]
        else:
            self.title = "perla-evaluate, recovery"
            self.summary = (
                "A fact counts if the same property has the same value anywhere in the "
                "other extraction, whatever record it belongs to."
            )
            self.result_titles = {}
            equal = [
                "The same property and value anywhere in the other extraction; each fact "
                "is used once. Numbers may differ by 1% after unit conversion.",
            ]
            unequal = ["A property or value the other extraction does not have."]
        self.rules = Rules(
            compared=PIPELINE_COMPARED,
            equal=[
                *equal,
                "Property names must be the same after a small list of known synonyms.",
            ],
            unequal=unequal,
        )

    def score(self, first: dict[str, Any], second: dict[str, Any]) -> Scored:
        truth = StudyExtraction.model_validate(first)
        prediction = StudyExtraction.model_validate(second)
        report = evaluate_study(truth, prediction)
        self.version = evaluator_version(report)
        studies = (
            truth.model_dump(mode="json"),
            prediction.model_dump(mode="json"),
        )
        return Scored(self._pairs(report, studies), self._notes(report))

    def _notes(self, report: EvaluationReport) -> list[str]:
        notes = [
            "perla-evaluate was run on the two extractions alone, without the benchmark "
            "manifest."
        ]
        issues = len(report.core_facts.issues)
        if issues and self.attributed:
            notes.append(
                f"It reports {issues} scoring issue(s), such as records it could not pair; "
                "zero credit there does not mean the facts are missing."
            )
        return notes

    def _pairs(
        self, report: EvaluationReport, studies: tuple[dict[str, Any], dict[str, Any]]
    ) -> list[Pair]:
        core = report.core_facts
        credited = {m.truth_path: m.predicted_path for m in core.matches}
        recovered = {m.truth_path: m.predicted_path for m in core.recovery.matches}
        facts = core.diagnostics.facts
        pairs: list[Pair] = []
        used: set[str] = set()
        taken = set(credited.values())

        def add(result: Any, path: str | None, other: str | None, reason: str) -> None:
            side, place = (0, path) if path else (1, other)
            pairs.append(
                Pair(
                    subhead=pipeline_domain(studies[side], place or ""),
                    result=result,
                    subject=_place(studies[side], place or ""),
                    first=_shown(studies[0], path) if path else None,
                    second=_shown(studies[1], other) if other else None,
                    reason=reason,
                    paths={
                        **({"first": [path]} if path else {}),
                        **({"second": [other]} if other else {}),
                    },
                )
            )
            if other:
                used.add(other)

        def why(blockers: Sequence[str]) -> str:
            return "; ".join(BLOCKERS.get(name, name) for name in blockers)

        for fact in facts["truth"]:
            path = fact.path
            if self.attributed and path in credited:
                add(
                    "equal",
                    path,
                    credited[path],
                    "The value, the record and the conditions that define it match.",
                )
            elif not self.attributed and path in recovered:
                other = recovered[path]
                place = _place(studies[1], other)
                add(
                    "equal",
                    path,
                    other,
                    f"The same property and value; {{second}} gives it for {place}."
                    + (
                        ""
                        if credited.get(path) == other
                        else " The attributed view does not credit this pair."
                    ),
                )
            elif self.attributed and path in recovered and recovered[path] not in taken:
                other = recovered[path]
                place = _place(studies[1], other)
                add(
                    "value",
                    path,
                    other,
                    f"{{second}} has the value for {place}, but it is not credited: "
                    f"{why(fact.blockers)}.",
                )
            else:
                add(
                    "first",
                    path,
                    None,
                    f"Not found: {why(fact.blockers) or 'no match'}."
                    if self.attributed
                    else "{second} has no unused fact with this property and value.",
                )
        for fact in facts["prediction"]:
            if fact.path not in used:
                add(
                    "second",
                    None,
                    fact.path,
                    f"Not found: {why(fact.blockers) or 'no match'}."
                    if self.attributed
                    else "{first} has no unused fact with this property and value.",
                )
        return sorted(
            pairs, key=lambda p: (p.subhead, p.subject, p.first or "", p.second or "")
        )


SCORERS: list[Scorer] = [
    ContentScorer(),
    PipelineScorer("attributed"),
    PipelineScorer("recovery"),
]
