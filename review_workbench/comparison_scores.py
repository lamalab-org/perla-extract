"""Scores of a finished comparison: how alike A and B are, and what a reviewer found.

Two kinds of scores answer different questions and are never mixed:

* **Similarity** takes one extraction as true and scores the other against it. It uses
  the pairing of ``study_diffs``, which is lenient: labels and identifiers do not
  matter, and statements in different words count as the same.
* **Reviewer** scores use only the answers to the questions on page 2, so they say
  which extraction is right. They describe the checked differences; the estimate for
  the whole paper extends them to all differences and takes agreeing values as correct.

Every score carries its counts and an explanation of how it was calculated.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from review_workbench.study_diffs import Tally
from review_workbench.study_prose import SUBHEADS, ViewKey

Label = Literal["A", "B"]
LABELS: tuple[Label, Label] = ("A", "B")
OTHER: dict[Label, Label] = {"A": "B", "B": "A"}
TOTAL = "All domains"


@dataclass(frozen=True)
class Checked:
    """The answer to one question, as an outcome for each extraction."""

    subhead: ViewKey
    kind: str
    # Who states it: one label for a missing statement, both otherwise.
    stated_by: tuple[Label, ...]
    outcomes: dict[Label, str]


def _score(numerator: float, denominator: float, explanation: str) -> dict[str, Any]:
    if not denominator:
        return {"value": None, "explanation": f"{explanation} = not defined"}
    value = numerator / denominator
    return {"value": value, "explanation": f"{explanation} = {value:.0%}"}


def _f1(precision: dict[str, Any], recall: dict[str, Any]) -> dict[str, Any]:
    p, r = precision["value"], recall["value"]
    formula = "F1 = 2 × precision × recall ÷ (precision + recall)"
    if p is None or r is None:
        return {"value": None, "explanation": f"{formula} = not defined"}
    if not p + r:
        return {"value": 0.0, "explanation": f"{formula} = 0%"}
    return _score(
        2 * p * r, p + r, f"{formula} = 2 × {p:.0%} × {r:.0%} ÷ ({p:.0%} + {r:.0%})"
    )


# ---- Similarity ----


def _against(tally: Tally, only: dict[Label, int], truth: Label) -> dict[str, Any]:
    """Score the other extraction with ``truth`` taken as true."""

    scored = OTHER[truth]
    alike = tally.agreed + tally.wording
    counts = f"({tally.agreed} equal + {tally.wording} in other words)"

    def part(name: str, extra: int, side: Label, meaning: str) -> dict[str, Any]:
        return _score(
            alike,
            alike + tally.value + extra,
            f"{name} of {scored} if {truth} is true: {meaning}. {counts} ÷ "
            f"({alike} + {tally.value} with another value + {extra} only in {side})",
        )

    precision = part(
        "Precision",
        only[scored],
        scored,
        f"share of what {scored} states that {truth} also states",
    )
    recall = part(
        "Recall",
        only[truth],
        truth,
        f"share of what {truth} states that {scored} also states",
    )
    return {
        "scored": scored,
        "precision": precision,
        "recall": recall,
        "f1": _f1(precision, recall),
    }


def similarity(
    tallies: dict[ViewKey, Tally], sides: dict[Literal["first", "second"], Label]
) -> list[dict[str, Any]]:
    """Both directions per domain; ``sides`` says which extraction was compiled first."""

    rows = [(key, title, tallies.get(key, Tally())) for key, title in SUBHEADS]
    total = sum((tally for _, _, tally in rows), Tally())
    result = []
    for key, title, tally in [*rows, ("total", TOTAL, total)]:
        only = {sides["first"]: tally.first, sides["second"]: tally.second}
        result.append(
            {
                "key": key,
                "title": title,
                **{f"{truth}_true": _against(tally, only, truth) for truth in LABELS},
            }
        )
    return result


# ---- Reviewer ----


def _right(outcome: str) -> bool:
    return outcome in {"correct", "less_accurate"}


def _confirmed(item: Checked) -> bool:
    """A fact of the paper that an extraction should contain."""

    outcomes = item.outcomes.values()
    return any(map(_right, outcomes)) and "rightly_absent" not in outcomes


def _checked_scores(items: list[Checked], label: Label) -> dict[str, Any]:
    stated = [item for item in items if label in item.stated_by]
    judged = [item for item in stated if item.outcomes[label] != "undecided"]
    right = sum(_right(item.outcomes[label]) for item in judged)
    facts = [item for item in items if _confirmed(item)]
    found = sum(_right(item.outcomes[label]) for item in facts)
    return {
        "precision": _score(
            right,
            len(judged),
            f"Precision of {label} on the checked differences: share of its checked "
            f"statements you found correct. {right} correct ÷ {len(judged)} judged",
        ),
        "recall": _score(
            found,
            len(facts),
            f"Recall of {label} on the checked differences: share of the facts you "
            f"confirmed that {label} states correctly. {found} ÷ {len(facts)} confirmed",
        ),
    }


def _share(items: list[Checked], test: Any) -> float | None:
    judged = [item for item in items if "undecided" not in item.outcomes.values()]
    return sum(map(test, judged)) / len(judged) if judged else None


def _estimate(
    total: Tally, only: dict[Label, int], items: list[Checked], label: Label
) -> dict[str, Any]:
    """Extend the checked shares to all differences of the paper."""

    values = [item for item in items if item.kind == "value"]
    words = [item for item in items if item.kind == "wording"]
    alone = {
        side: [i for i in items if i.kind == "missing" and i.stated_by == (side,)]
        for side in LABELS
    }
    shares = {
        "value": _share(values, lambda i: _right(i.outcomes[label])),
        "any value": _share(values, lambda i: any(map(_right, i.outcomes.values()))),
        "wording": _share(words, lambda i: _right(i.outcomes[label])),
        "any wording": _share(words, lambda i: any(map(_right, i.outcomes.values()))),
        "own": _share(alone[label], lambda i: _right(i.outcomes[label])),
        "own fact": _share(alone[label], _confirmed),
        "other fact": _share(alone[OTHER[label]], _confirmed),
    }
    sizes = {
        "value": total.value,
        "any value": total.value,
        "wording": total.wording,
        "any wording": total.wording,
        "own": only[label],
        "own fact": only[label],
        "other fact": only[OTHER[label]],
    }

    def expected(name: str) -> float | None:
        share = shares[name]
        if not sizes[name]:
            return 0.0
        return None if share is None else share * sizes[name]

    def build(
        name: str, intro: str, top: list[str], bottom: list[str], stated: int | None
    ) -> dict[str, Any]:
        parts = {key: expected(key) for key in {*top, *bottom}}
        if any(value is None for value in parts.values()):
            return {
                "value": None,
                "explanation": f"{name}: not enough checked differences of every kind.",
            }
        numerator = total.agreed + sum(parts[key] or 0.0 for key in top)
        denominator = (
            float(stated)
            if stated is not None
            else total.agreed + sum(parts[key] or 0.0 for key in bottom)
        )
        return _score(
            numerator,
            denominator,
            f"{name}: {intro} {numerator:.0f} ÷ {denominator:.0f}, of which "
            f"{total.agreed} agreeing values are taken as correct without a check",
        )

    stated = total.agreed + total.value + total.wording + only[label]
    return {
        "precision": build(
            f"Estimated precision of {label}",
            "expected correct statements ÷ all its statements.",
            ["value", "wording", "own"],
            [],
            stated,
        ),
        "recall": build(
            f"Estimated recall of {label}",
            "expected facts it states correctly ÷ expected facts in A or B.",
            ["value", "wording", "own fact"],
            ["any value", "any wording", "own fact", "other fact"],
            None,
        ),
    }


def _counts(items: list[Checked], label: Label) -> dict[str, int]:
    """What one extraction got right, wrong and missed among the checked differences."""

    outcomes = [item.outcomes[label] for item in items]
    return {
        "correct": sum(map(_right, outcomes)),
        "wrong": outcomes.count("wrong"),
        "missed": outcomes.count("missed"),
    }


def reviewer(items: Iterable[Checked]) -> dict[str, Any]:
    """One reviewer's answers: scores over all domains, and plain counts per domain.

    A domain has only a few questions, too few for a precision or recall of its own.
    """

    checked = list(items)
    rows = [
        (key, title, [item for item in checked if item.subhead == key])
        for key, title in SUBHEADS
    ]
    return {
        "scores": {label: _checked_scores(checked, label) for label in LABELS},
        "counts": [
            {
                "key": key,
                "title": title,
                "questions": len(part),
                "undecided": sum(
                    "undecided" in item.outcomes.values() for item in part
                ),
                **{label: _counts(part, label) for label in LABELS},
            }
            for key, title, part in [*rows, ("total", TOTAL, checked)]
        ],
    }


def estimated(
    tallies: dict[ViewKey, Tally],
    sides: dict[Literal["first", "second"], Label],
    items: Iterable[Checked],
) -> dict[Label, dict[str, Any]]:
    """Precision and recall for the whole paper, extended from the checked sample."""

    checked = list(items)
    total = sum(tallies.values(), Tally())
    only = {sides["first"]: total.first, sides["second"]: total.second}
    return {label: _estimate(total, only, checked, label) for label in LABELS}
