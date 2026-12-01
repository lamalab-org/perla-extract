"""Scores of a finished comparison: how alike A and B are, and what a reviewer found.

Two kinds of scores answer different questions and are never mixed:

* **Similarity** takes one extraction as true and scores the other against it. It uses
  the pairing of ``study_diffs``, which is lenient: labels and identifiers do not
  matter, and statements in different words count as the same.
* **Reviewer** scores use only the answers to the questions on page 2, so they say
  which extraction is right. They describe the checked differences; the estimate for
  the whole paper extends them to all differences and takes agreeing values as correct.

Every score carries an explanation in words with its counts, and every similarity count
can be traced to the pairs of statements it adds up.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from review_workbench.study_diffs import Pair, Tally, tally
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
    subject: str = ""
    texts: dict[Label, str] = field(default_factory=dict)


# What is compared in each domain, and what counts as equal or not.
EQUAL = [
    "The same number, however it is written (19 and 19.00, 4,000 and 4000), with the "
    "same or no conflicting unit, for the same record.",
    "The same text, apart from capitals, spaces and punctuation.",
    "The names of the values may differ. Labels and identifiers of records do not "
    "matter: records are matched by their values, family, layers and similar labels.",
]
WORDS = [
    "The same thing in other words: texts that share a word, other labels, other names "
    "or splitting of the same steps.",
    "The same main value with and without an uncertainty, a bound such as “over”, or "
    "further numbers in the same value.",
]
UNEQUAL = [
    "Another number, another unit, or texts without a common word for the same thing.",
    "The same value or measurement for records that do not correspond to each other.",
    "Something only one extraction states. If a whole record has no counterpart, every "
    "value in it counts.",
]
COMPARED: dict[str, str] = {
    "devices": "Compared: layers with their materials, roles and properties; absorber "
    "formulas, amounts and properties; polarity and architecture; devices with their "
    "labels, families, champion status and properties. Roles and labels count only if "
    "both extractions give them. Constituents are compared only for absorbers and only "
    "with an amount.",
    "fabrication": "Compared: every condition of every step within the same layer, and "
    "the sequence of operations per layer. A value given for another layer of the same "
    "family still counts as equal, because extractions assign steps differently. A "
    "material counts only if the other extraction mentions it nowhere.",
    "metrics": "Compared: every metric and measurement condition of J–V scans, "
    "stabilized output and certified measurements, for the same device and scan "
    "direction; and the values, statistic and sample size of device populations.",
    "characterization": "Compared: EQE, impedance and other measurements with their "
    "conditions, and populations without a number. Findings in words of a matched J–V "
    "measurement are counted under device metrics.",
    "stability": "Compared: every aging condition, every time and every outcome of "
    "tests that belong to matching families and share values.",
    "total": "All domains together. Open a domain to see every pair that was tested.",
}


def _score(numerator: float, denominator: float, explanation: str) -> dict[str, Any]:
    if not denominator:
        return {"value": None, "explanation": f"{explanation} = not defined"}
    value = numerator / denominator
    return {"value": value, "explanation": f"{explanation} = {value:.0%}"}


def _f1(precision: dict[str, Any], recall: dict[str, Any]) -> dict[str, Any]:
    p, r = precision["value"], recall["value"]
    intro = (
        "F1 combines precision and recall and is low if either is low. It is the same "
        "whichever extraction is true, because precision and recall only swap. "
    )
    if p is None or r is None:
        return {"value": None, "explanation": f"{intro}One of them is not defined."}
    if not p + r:
        return {"value": 0.0, "explanation": f"{intro}Both are 0%."}
    return _score(
        2 * p * r,
        p + r,
        f"{intro}2 × {p:.0%} × {r:.0%} ÷ ({p:.0%} + {r:.0%})",
    )


def _shorten(text: str, length: int = 90) -> str:
    return text if len(text) <= length else f"{text[:length].rstrip()}…"


def _examples(texts: Sequence[str], count: int = 2) -> str:
    return "; ".join(
        f"“{_shorten(text)}”" for text in list(dict.fromkeys(texts))[:count]
    )


# ---- Similarity ----


def _labelled(pair: Pair, sides: dict[Any, Label]) -> dict[str, Any]:
    """One pair in terms of A and B."""

    result = (
        f"only_{sides[pair.result]}"
        if pair.result in {"first", "second"}
        else pair.result
    )
    return {
        "result": result,
        "subject": pair.subject[:1].upper() + pair.subject[1:],
        sides["first"]: pair.first,
        sides["second"]: pair.second,
        "reason": pair.reason.replace("{first}", sides["first"]).replace(
            "{second}", sides["second"]
        ),
        "weight": pair.weight,
    }


def _against(
    counts: Tally,
    only: dict[Label, int],
    pairs: list[dict[str, Any]],
    truth: Label,
) -> dict[str, Any]:
    """Score the other extraction with ``truth`` taken as true."""

    scored = OTHER[truth]
    alike = counts.agreed + counts.wording

    def part(name: str, owner: Label, meaning: str) -> dict[str, Any]:
        other = OTHER[owner]
        stated = alike + counts.value + only[owner]
        bad = counts.value + only[owner]
        text = (
            f"{name} of {scored}, with {truth} taken as true: {meaning} "
            f"{owner} states {stated} values that were compared. {alike} count as "
            f"matched: {counts.agreed} are equal and {counts.wording} say the same in "
            f"other words. {bad} count against it: {counts.value} differ in {other}, "
            f"and {only[owner]} are not in {other}. "
        )
        missing = [p[owner] for p in pairs if p["result"] == f"only_{owner}"]
        different = [f"{p['A']} / {p['B']}" for p in pairs if p["result"] == "value"]
        if missing:
            text += f"Not in {other}, for example: {_examples(missing)}. "
        if different:
            text += f"Different, for example: {_examples(different, 1)}. "
        if bad:
            text += (
                "This says only that the extractions differ, not which one the paper "
                "supports. "
            )
        return _score(alike, stated, f"{text}{alike} ÷ {stated}")

    precision = part(
        "Precision", scored, f"how much of what {scored} states is also in {truth}."
    )
    recall = part(
        "Recall", truth, f"how much of what {truth} states was found by {scored}."
    )
    return {
        "scored": scored,
        "precision": precision,
        "recall": recall,
        "f1": _f1(precision, recall),
    }


# What lowers a score is listed first.
ORDER = ["value", "only_A", "only_B", "wording", "equal", "repeated"]


def similarity(
    pairs: Sequence[Pair], sides: dict[Literal["first", "second"], Label]
) -> list[dict[str, Any]]:
    """Both directions per domain, with every pair that was tested.

    ``sides`` says which extraction was compiled first.
    """

    tallies = tally(pairs)
    rows = [(key, title, tallies.get(key, Tally())) for key, title in SUBHEADS]
    total = sum((counts for _, _, counts in rows), Tally())
    result = []
    for key, title, counts in [*rows, ("total", TOTAL, total)]:
        only = {sides["first"]: counts.first, sides["second"]: counts.second}
        shown = [
            _labelled(pair, sides) for pair in pairs if key in {"total", pair.subhead}
        ]
        shown.sort(
            key=lambda p: (
                ORDER.index(p["result"]),
                p["subject"],
                p["A"] or "",
                p["B"] or "",
            )
        )
        result.append(
            {
                "key": key,
                "title": title,
                "about": {
                    "compared": COMPARED[key],
                    "equal": EQUAL,
                    "words": WORDS,
                    "unequal": UNEQUAL,
                },
                "pairs": [] if key == "total" else shown,
                **{
                    f"{truth}_true": _against(counts, only, shown, truth)
                    for truth in LABELS
                },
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

    def named(chosen: list[Checked], side: Label) -> str:
        return _examples([f"{i.texts.get(side, '')} ({i.subject})" for i in chosen], 3)

    wrong = [item for item in judged if not _right(item.outcomes[label])]
    precision = (
        f"Precision of {label}, from the answers: how many of its checked statements "
        f"are correct. The reviewer could judge {len(judged)} of {len(stated)} statements of "
        f"{label} and found {right} correct, where less accurate wording counts as "
        f"correct, and {len(wrong)} wrong or not in the paper. "
    )
    if wrong:
        precision += f"Wrong, for example: {named(wrong, label)}. "
    missed = [item for item in facts if not _right(item.outcomes[label])]
    recall = (
        f"Recall of {label}, from the answers: how many of the confirmed facts it "
        f"states correctly. {len(facts)} facts were confirmed; {label} states {found} of "
        f"them, and {len(missed)} are missing or wrong in it. Statements found "
        "correct but not relevant, and questions where neither side was right, are not "
        "facts to find. "
    )
    if missed:
        recall += f"Not in {label}, for example: {named(missed, OTHER[label])}. "
    return {
        "precision": _score(right, len(judged), f"{precision}{right} ÷ {len(judged)}"),
        "recall": _score(found, len(facts), f"{recall}{found} ÷ {len(facts)}"),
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

    names = {
        "value": "different values",
        "any value": "different values",
        "wording": "different wordings",
        "any wording": "different wordings",
        "own": f"statements only in {label}",
        "own fact": f"statements only in {label}",
        "other fact": f"statements only in {OTHER[label]}",
    }

    def build(
        name: str, intro: str, top: list[str], bottom: list[str], stated: int | None
    ) -> dict[str, Any]:
        parts = {key: expected(key) for key in {*top, *bottom}}
        unknown = sorted({names[key] for key, value in parts.items() if value is None})
        if unknown:
            return {
                "value": None,
                "explanation": f"{name}: cannot be estimated, because the reviewer judged no "
                f"question about {' or '.join(unknown)}.",
            }
        numerator = total.agreed + sum(parts[key] or 0.0 for key in top)
        denominator = (
            float(stated)
            if stated is not None
            else total.agreed + sum(parts[key] or 0.0 for key in bottom)
        )
        extended = "; ".join(
            f"{shares[key]:.0%} of {sizes[key]} {names[key]}"
            for key in top
            if sizes[key]
        )
        return _score(
            numerator,
            denominator,
            f"{name}: {intro} The {total.agreed} agreeing values are taken as correct "
            f"without a check. The answers are extended to all differences: "
            f"{extended or 'there are none'} count as correct. With few questions this "
            f"is rough. {numerator:.0f} ÷ {denominator:.0f}",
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
    pairs: Sequence[Pair],
    sides: dict[Literal["first", "second"], Label],
    items: Iterable[Checked],
) -> dict[Label, dict[str, Any]]:
    """Precision and recall for the whole paper, extended from the checked sample."""

    checked = list(items)
    total = sum(tally(pairs).values(), Tally())
    only = {sides["first"]: total.first, sides["second"]: total.second}
    return {label: _estimate(total, only, checked, label) for label in LABELS}
