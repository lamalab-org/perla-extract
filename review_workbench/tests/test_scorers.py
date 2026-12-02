import copy

import pytest

from perla_extract.study_extraction.evaluation import evaluate_study
from perla_extract.study_extraction.models import StudyExtraction
from review_workbench.comparison_scores import similarity
from review_workbench.scorers import (
    SCORERS,
    PipelineScorer,
    evaluator_version,
    pipeline_domain,
)
from review_workbench.study_overview import SUBHEADS
from review_workbench.tests.test_study_diffs import study, value

SIDES = {"first": "A", "second": "B"}


def other_study() -> dict:
    """The same study with one changed, one missing and one added value."""

    other = study("y")
    other["performance_observations"][0]["metrics"][0] = value("PCE", "23.0", "%")
    other["stability_tests"] = []
    step = other["device_families"][0]["processing_steps"][0]
    step["conditions"].append(value("drying duration", "7", "min"))
    return other


@pytest.mark.parametrize("scorer", SCORERS, ids=lambda scorer: scorer.key)
def test_every_scorer_gives_full_marks_to_the_same_content(scorer):
    result = similarity(scorer, scorer.score(study(), study("y")), SIDES)

    total = result["rows"][-1]
    assert total["key"] == "total"
    for truth in ("A", "B"):
        assert total[f"{truth}_true"]["f1"]["value"] == 1.0
    assert result["version"] and result["summary"]


@pytest.mark.parametrize("scorer", SCORERS, ids=lambda scorer: scorer.key)
def test_every_scorer_explains_its_pairs_in_the_same_domains(scorer):
    scored = scorer.score(study(), other_study())
    result = similarity(scorer, scored, SIDES)

    assert [row["key"] for row in result["rows"]] == [
        *(key for key, _ in SUBHEADS),
        "total",
    ]
    assert all(pair.reason for pair in scored.pairs)
    assert {pair.result for pair in scored.pairs} > {"equal"}
    assert all(row["about"]["compared"] for row in result["rows"])
    stability = next(row for row in result["rows"] if row["key"] == "stability")
    assert stability["A_true"]["recall"]["value"] == 0.0


def test_scorers_have_different_keys():
    assert len({scorer.key for scorer in SCORERS}) == len(SCORERS)


@pytest.mark.parametrize("view", ["attributed", "recovery"])
def test_the_pipeline_scorer_reproduces_the_pipeline(view):
    first, second = study(), other_study()
    report = evaluate_study(
        StudyExtraction.model_validate(first), StudyExtraction.model_validate(second)
    )
    core = report.core_facts
    expected = core.micro if view == "attributed" else core.recovery.micro
    scorer = PipelineScorer(view)

    result = similarity(scorer, scorer.score(first, second), SIDES)

    total = result["rows"][-1]
    for truth, precision, recall in (
        ("A", expected.precision, expected.recall),
        ("B", expected.recall, expected.precision),
    ):
        scores = total[f"{truth}_true"]
        assert scores["precision"]["value"] == pytest.approx(precision)
        assert scores["recall"]["value"] == pytest.approx(recall)
    assert result["version"] == evaluator_version(report)


def test_the_version_falls_back_to_the_package_when_the_report_states_none():
    from types import SimpleNamespace

    stated = SimpleNamespace(
        matcher_version="matcher-v1", core_facts=SimpleNamespace(profile="facts-v1")
    )
    unstated = SimpleNamespace(core_facts=SimpleNamespace())

    assert evaluator_version(stated) == "matcher-v1, facts-v1"
    assert evaluator_version(unstated).startswith("perla-extract ")


def test_a_value_of_another_record_is_recovered_but_not_attributed():
    first, second = study(), study("y")
    # Two different devices exchange their scans.
    scans = second["performance_observations"]
    scans[0]["device_id"], scans[1]["device_id"] = (
        scans[1]["device_id"],
        scans[0]["device_id"],
    )
    strict = PipelineScorer("attributed").score(first, second).pairs
    lenient = PipelineScorer("recovery").score(first, second).pairs

    misplaced = [pair for pair in strict if pair.result == "value"]
    assert {pair.first for pair in misplaced} >= {"PCE 20.1%", "Voc 1.10 V"}
    assert all("not credited" in pair.reason for pair in misplaced)
    assert {pair.result for pair in lenient} == {"equal"}
    assert any("attributed view does not credit" in pair.reason for pair in lenient)


def test_pipeline_facts_are_regrouped_by_their_record():
    payload = study()
    payload["performance_observations"][1]["measurement_type"] = (
        "eqe_integrated_current"
    )

    domains = {
        path: pipeline_domain(payload, path)
        for path in (
            "/device_families/0/polarity",
            "/device_families/0/layers/1/material",
            "/device_families/0/processing_steps/0/operation",
            "/individual_devices/0/reported_properties/0",
            "/performance_observations/0/metrics/0",
            "/performance_observations/1/metrics/0",
            "/population_statistics/0/metrics/0",
            "/stability_tests/0/conditions/0",
        )
    }

    assert list(domains.values()) == [
        "devices",
        "devices",
        "fabrication",
        "devices",
        "metrics",
        "characterization",
        "metrics",
        "stability",
    ]


@pytest.mark.parametrize("scorer", SCORERS, ids=lambda scorer: scorer.key)
def test_scoring_changes_neither_extraction(scorer):
    first, second = study(), other_study()
    before = copy.deepcopy((first, second))

    scorer.score(first, second)

    assert (first, second) == before
