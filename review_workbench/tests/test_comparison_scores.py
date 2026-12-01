import pytest

from review_workbench.comparison_scores import Checked, estimated, reviewer
from review_workbench.comparison_scores import similarity as score_rows
from review_workbench.scorers import ContentScorer, Scored
from review_workbench.study_diffs import Pair

SIDES = {"first": "A", "second": "B"}


def pair(
    result: str, count: int = 1, subhead: str = "metrics", **changes
) -> list[Pair]:
    texts = {
        "first": None if result == "second" else "stated first",
        "second": None if result == "first" else "stated second",
    }
    fields = {"reason": "{first} and {second}", "weight": 1, **texts, **changes}
    return [
        Pair(subhead=subhead, result=result, subject="scan", **fields)
        for _ in range(count)
    ]


PAIRS = [
    *pair("equal", 6),
    *pair("wording", 2),
    *pair("value"),
    *pair("first"),
    *pair("second", 1, weight=3),
    *pair("repeated", 1, weight=0),
    *pair("second", 4, "stability"),
]


def similarity(pairs: list[Pair], sides: dict) -> list[dict]:
    return score_rows(ContentScorer(), Scored(pairs), sides)["rows"]


def values(scores: dict) -> dict:
    return {
        name: None if score["value"] is None else round(score["value"], 3)
        for name, score in scores.items()
        if isinstance(score, dict)
    }


def row(rows: list[dict], key: str) -> dict:
    return next(item for item in rows if item["key"] == key)


def checked(kind: str, a: str, b: str, stated: str = "AB", subhead: str = "metrics"):
    return Checked(
        subject="the scan",
        texts={label: f"said by {label}" for label in stated},
        subhead=subhead,
        kind=kind,
        stated_by=tuple(stated),
        outcomes={"A": a, "B": b},
    )


def test_similarity_takes_each_extraction_as_true_in_turn():
    metrics = row(similarity(PAIRS, SIDES), "metrics")

    # 8 alike; B states 8 + 1 + 3 values, A states 8 + 1 + 1.
    assert values(metrics["A_true"]) == {
        "precision": round(8 / 12, 3),
        "recall": 0.8,
        "f1": round(2 * 8 / 22, 3),
    }
    assert values(metrics["B_true"])["precision"] == 0.8
    assert metrics["A_true"]["scored"] == "B"
    assert values(metrics["A_true"])["f1"] == values(metrics["B_true"])["f1"]


def test_similarity_follows_which_side_was_compiled_first():
    swapped = row(similarity(PAIRS, {"first": "B", "second": "A"}), "metrics")

    assert values(swapped["A_true"])["recall"] == round(8 / 12, 3)


def test_every_domain_and_the_total_have_explained_scores():
    rows = similarity(PAIRS, SIDES)

    assert [item["key"] for item in rows] == [
        "devices",
        "fabrication",
        "metrics",
        "characterization",
        "stability",
        "total",
    ]
    assert values(row(rows, "devices")["A_true"]) == {
        "precision": None,
        "recall": None,
        "f1": None,
    }
    # Nothing in A to find, and everything in B is extra.
    stability = values(row(rows, "stability")["A_true"])
    assert stability == {"precision": 0.0, "recall": None, "f1": None}
    assert values(row(rows, "total")["A_true"])["precision"] == 0.5


def test_explanations_say_in_words_what_counted_and_what_did_not():
    metrics = row(similarity(PAIRS, SIDES), "metrics")["A_true"]

    assert metrics["precision"]["explanation"] == (
        "Precision of B, with A taken as true: how much of what B states is also in A. "
        "B states 12 values that were compared. 8 count as matched: 6 are equal and 2 "
        "say the same in other words. 4 count against it: 1 differ in A, and 3 are not "
        "in A. Not in A, for example: “stated second”. Different, for example: “stated "
        "first / stated second”. This says only that the extractions differ, not which "
        "one the paper supports. 8 ÷ 12 = 67%"
    )
    assert "Recall of B, with A taken as true" in metrics["recall"]["explanation"]
    assert "whichever extraction is true" in metrics["f1"]["explanation"]


def test_a_domain_lists_its_pairs_with_what_lowers_the_score_first():
    rows = similarity(PAIRS, {"first": "B", "second": "A"})
    metrics = row(rows, "metrics")

    assert [item["result"] for item in metrics["pairs"]][:3] == [
        "value",
        "only_A",
        "only_B",
    ]
    assert metrics["pairs"][-1]["result"] == "repeated"
    first = metrics["pairs"][0]
    assert (first["A"], first["B"]) == ("stated second", "stated first")
    assert first["reason"] == "B and A"
    assert set(metrics["about"]) == {"compared", "equal", "words", "unequal"}
    assert row(rows, "total")["pairs"] == []
    assert all(item["about"]["compared"] for item in rows)


def test_reviewer_scores_cover_all_domains_and_domains_have_counts():
    result = reviewer(
        [
            checked("value", "correct", "wrong"),
            checked("wording", "less_accurate", "correct"),
            checked("missing", "missed", "correct", stated="B"),
            checked("missing", "rightly_absent", "wrong", stated="B"),
            checked("value", "undecided", "undecided", subhead="stability"),
        ]
    )

    # A states two checked things, both right; it misses one of three facts.
    assert values(result["scores"]["A"]) == {
        "precision": 1.0,
        "recall": round(2 / 3, 3),
    }
    assert values(result["scores"]["B"]) == {
        "precision": 0.5,
        "recall": round(2 / 3, 3),
    }
    wrong = result["scores"]["B"]["precision"]["explanation"]
    assert (
        "The reviewer could judge 4 of 5 statements of B and found 2 correct" in wrong
    )
    assert "Wrong, for example: “said by B (the scan)”" in wrong
    assert "Not in A, for example" in result["scores"]["A"]["recall"]["explanation"]
    assert row(result["counts"], "metrics") == {
        "key": "metrics",
        "title": "Device metrics",
        "questions": 4,
        "undecided": 0,
        "A": {"correct": 2, "wrong": 0, "missed": 1},
        "B": {"correct": 2, "wrong": 2, "missed": 0},
    }
    stability = row(result["counts"], "stability")
    assert (stability["questions"], stability["undecided"]) == (1, 1)
    assert stability["A"] == {"correct": 0, "wrong": 0, "missed": 0}
    assert row(result["counts"], "devices")["questions"] == 0
    assert row(result["counts"], "total")["questions"] == 5


@pytest.mark.parametrize(
    "a, b, stated, precision, recall",
    [
        ("wrong", "wrong", "AB", 0.0, None),  # neither: the fact itself is unknown
        ("correct", "correct", "AB", 1.0, 1.0),
        ("correct", "rightly_absent", "A", 1.0, None),  # correct, but not relevant
        ("correct", "missed", "A", 1.0, 1.0),
    ],
)
def test_what_counts_as_a_fact_to_find(a, b, stated, precision, recall):
    scores = reviewer([checked("value", a, b, stated)])["scores"]["A"]

    assert values(scores) == {"precision": precision, "recall": recall}


def test_the_estimate_extends_the_answers_to_all_differences():
    answers = [
        checked("value", "correct", "wrong"),
        checked("wording", "correct", "less_accurate"),
        checked("missing", "correct", "missed", stated="A"),
        checked("missing", "missed", "correct", stated="B"),
        checked("missing", "rightly_absent", "wrong", stated="B"),
    ]

    scores = estimated(PAIRS, SIDES, answers)

    # A: 6 agreed + 2 wording + 1 value + 1 own, all right, of 10 stated.
    # Facts: those 10 and half of the 7 values only B states.
    assert values(scores["A"]) == {"precision": 1.0, "recall": round(10 / 13.5, 3)}
    # B: 6 + 2 + 0 + 3.5 of 16 stated.
    assert values(scores["B"]) == {
        "precision": round(11.5 / 16, 3),
        "recall": round(11.5 / 13.5, 3),
    }


def test_there_is_no_estimate_for_a_kind_that_was_not_checked():
    scores = estimated(PAIRS, SIDES, [checked("value", "correct", "wrong")])

    assert scores["A"]["precision"]["value"] is None
    assert scores["A"]["precision"]["explanation"] == (
        "Estimated precision of A: cannot be estimated, because the reviewer judged no question "
        "about different wordings or statements only in A."
    )
    alone = [*pair("equal", 3), *pair("value")]
    complete = estimated(alone, SIDES, [checked("value", "correct", "wrong")])
    assert values(complete["A"]) == {"precision": 1.0, "recall": 1.0}
    assert values(complete["B"]) == {"precision": 0.75, "recall": 0.75}
