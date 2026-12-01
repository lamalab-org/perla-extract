"""Find the differences between two extractions of one paper, and choose questions.

The compiler pairs records of both extractions by their content, because identifiers
and labels are chosen freely by every extractor, and then compares their values:

* ``value``: both state the same thing, with different values or assignments;
* ``missing``: only one extraction states it; and
* ``wording``: both state it, in different words.

Pairing is deterministic and treats both extractions alike: swapping them swaps the
statements and changes nothing else. Values that agree are only counted. The same
difference repeated over several records, such as a condition of every scan, is one
difference that names how many records it concerns.

Pairing is approximate. It decides which question a reviewer is asked, never what is
correct, so every question can be answered "both" or "cannot judge".
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from perla_extract.study_extraction.models import EvidenceBlock, StudyExtraction
from review_workbench.study_prose import (
    MEASUREMENTS,
    Reference,
    ViewKey,
    _Candidate,
    _compact,
    _metric,
    _quantity,
    _reported,
    _split_quantity,
    _squashed,
)

Kind = Literal["value", "missing", "wording"]
Side = Literal["first", "second"]
SIDES: tuple[Side, Side] = ("first", "second")
KINDS: list[Kind] = ["value", "missing", "wording"]
# Share of the questions per kind; unused places go to the other kinds in this order.
QUOTA: dict[Kind, float] = {"value": 0.45, "missing": 0.4, "wording": 0.15}

# Words that name a kind of quantity rather than what it belongs to.
GENERIC = set(
    "temperature duration time speed volume thickness concentration value amount of "
    "the a an and or for to in on at by as with from per during".split()
)
# Other spellings of a unit, squashed as in ``_item``.
UNIT_ALIASES = {
    spelling: unit
    for unit, spellings in {
        "h": "hr hrs hour hours",
        "min": "mins minute minutes",
        "s": "sec secs second seconds",
        "d": "day days",
        "c": "oc degc",
        "ω": "ohm ohms",
        "ωsq": "ohmsq ohmssq ohmsquare ωsquare",
        "rpm": "rmin",
        "%": "percent",
        "%rh": "rh rh% %humidity %relativehumidity",
        "times": "time",
        "cycles": "cycle",
        "devices": "device",
        "cells": "cell",
    }.items()
    for spelling in spellings.split()
}
# Shorter units are symbols, and one symbol inside another is another unit (V, mV).
UNIT_WORD = 5
NEGATIONS = {"no", "not", "non", "without", "never", "neither", "unencapsulated", "un"}
SMALL = set("of the a an and or for to in on at by as with from per".split())
# Share of the shorter text's words that the other must contain.
MOST_WORDS = 0.6
# How alike two names must be to mean the same thing.
SAME_NAME = 0.5
QUALIFIER = (
    r"(?:over|about|approximately|around|nearly|almost|up to|at least|more than|"
    r"less than|below|above|ca\.?|[~≈<>≤≥±(]|\s)*"
)
MAX_STATEMENT = 600
T = TypeVar("T")


class Statement(BaseModel):
    """What one extraction says, with the quotes it cites for it."""

    model_config = ConfigDict(extra="forbid")
    text: str
    references: list[Reference] = []


class Difference(BaseModel):
    """One disagreement; ``statements`` has one side when the other says nothing."""

    model_config = ConfigDict(extra="forbid")
    id: str
    kind: Kind
    subhead: ViewKey
    subject: str
    records: int = Field(default=1, ge=1)
    statements: dict[Side, Statement]


class Tally(BaseModel):
    """How many statements of a subhead agree or differ, counted one by one.

    A difference that is asked once may concern several records, and a missing record
    may hold several values; the tally counts every one of them.
    """

    model_config = ConfigDict(extra="forbid")
    agreed: int = 0
    wording: int = 0
    value: int = 0
    first: int = 0
    second: int = 0

    def __add__(self, other: Tally) -> Tally:
        return Tally(
            agreed=self.agreed + other.agreed,
            wording=self.wording + other.wording,
            value=self.value + other.value,
            first=self.first + other.first,
            second=self.second + other.second,
        )


class Pair(BaseModel):
    """One tested pair of statements, how it was evaluated, and why.

    ``reason`` names the extractions as ``{first}`` and ``{second}``. ``repeated`` pairs
    restate a value that is already counted, so they do not count again.

    ``paths`` are the places of the statements in each extraction, as JSON pointers. They
    join the pairs of different scorers and are not stored with a comparison.
    """

    model_config = ConfigDict(extra="forbid")
    subhead: ViewKey
    result: Literal["equal", "repeated", "wording", "value", "first", "second"]
    subject: str
    first: str | None = None
    second: str | None = None
    reason: str
    weight: int = Field(default=1, ge=0)
    paths: dict[Side, list[str]] = Field(default_factory=dict, exclude=True, repr=False)


class Differences(BaseModel):
    """Every difference of two extractions, and how many values agree."""

    model_config = ConfigDict(extra="forbid")
    differences: list[Difference]
    agreed: dict[ViewKey, int]
    pairs: list[Pair] = []

    @property
    def tallies(self) -> dict[ViewKey, Tally]:
        return tally(self.pairs)


def tally(pairs: Sequence[Pair]) -> dict[ViewKey, Tally]:
    """Counts per subhead; every count can be traced to the pairs it adds up."""

    result: dict[ViewKey, Tally] = defaultdict(Tally)
    for pair in pairs:
        if pair.result != "repeated":
            name = "agreed" if pair.result == "equal" else pair.result
            result[pair.subhead] += Tally(**{name: pair.weight})
    return dict(sorted(result.items()))


# ---- Comparing values ----


@dataclass
class _Item:
    """One stated value with everything needed to find its counterpart."""

    name: str
    text: str
    numbers: tuple[float, ...]
    unit: str
    evidence: list[dict[str, Any]]
    context: str = ""
    # The value itself, to find its place in the extraction.
    source: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def shown(self) -> str:
        return f"{self.name} {self.text}".strip()


def _numbers(value: dict[str, Any]) -> tuple[float, ...]:
    """The numbers of a value; none when its wording does not start with a number."""

    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", _split_quantity(value)[0])
    if not re.match(QUALIFIER + r"[-−–]?\d", text, re.IGNORECASE):
        return ()
    if value.get("value_number") is not None:
        return (float(value["value_number"]),)
    found = re.findall(r"\d+(?:\.\d+)?(?:[eE][-+−–]?\d+)?", text)
    return tuple(float(re.sub("[−–]", "-", number)) for number in found)


def _item(value: dict[str, Any], context: str = "") -> _Item:
    unit = re.sub(r"1$", "", _squashed(value.get("unit")))
    return _Item(
        name=_metric(value.get("name")),
        text=_quantity(value),
        numbers=_numbers(value),
        unit=UNIT_ALIASES.get(unit, unit),
        evidence=list(value.get("evidence") or []),
        context=context,
        source=value,
    )


def _items(values: Sequence[dict[str, Any]] | None, context: str = "") -> list[_Item]:
    return [_item(value, context) for value in values or []]


def _amounts(record: dict[str, Any]) -> list[_Item]:
    """Amounts of the constituents of a layer or an absorber."""

    items = []
    for constituent in record.get("constituents") or []:
        if constituent.get("amount"):
            item = _item(constituent["amount"])
            item.name = f"{constituent.get('name')} {item.name}"
            items.append(item)
    return items


def _treatments(subjects: Sequence[dict[str, Any] | None]) -> list[_Item]:
    """What distinguishes a device or population, such as its treatment."""

    return [
        item
        for subject in subjects
        if subject
        for item in _items(
            subject.get("conditions"), str(subject.get("treated_material") or "")
        )
    ]


def _same_unit(a: _Item, b: _Item) -> bool:
    """Units are compatible unless both are readable and name different units."""

    if not a.unit or not b.unit or "�" in a.text + b.text:
        return True
    short, long = sorted((a.unit, b.unit), key=len)
    if short == long:
        return True
    if short == "%":  # "%" may stand for "% RH" or "wt%", but those two differ.
        return "%" in long
    # Units in words may be more or less precise: "devices", "devices per type".
    return len(short) >= UNIT_WORD and short.isalpha() and short in long


def _qualifier(item: _Item) -> str:
    """ "over" or "~" before a number; such a bound is part of the statement."""

    match = re.match(QUALIFIER, item.text, re.IGNORECASE)
    return re.sub(r"[\s(]", "", match.group(0)).casefold() if match else ""


def _central(item: _Item) -> float | None:
    """The value without its uncertainty; ± is often lost when a PDF is parsed."""

    uncertain = "±" in item.text or "\ufffd" in item.text
    return item.numbers[0] if item.numbers and uncertain else None


def _same_central(a: _Item, b: _Item) -> bool:
    if not a.numbers or not b.numbers or _central(a) is _central(b) is None:
        return False
    return abs(a.numbers[0] - b.numbers[0]) <= 1e-6 * max(abs(a.numbers[0]), 1e-12)


def _contained(a: _Item, b: _Item) -> bool:
    """One value combines several numbers, such as "5000 rpm for 30 s"."""

    first, second = set(a.numbers), set(b.numbers)
    return bool(first and second) and (first < second or second < first)


def _same_numbers(a: _Item, b: _Item) -> bool:
    return (
        bool(a.numbers)
        and len(a.numbers) == len(b.numbers)
        and all(
            abs(x - y) <= 1e-6 * max(abs(x), abs(y), 1e-12)
            for x, y in zip(a.numbers, b.numbers)
        )
    )


def _same_value(a: _Item, b: _Item) -> float:
    if a.numbers or b.numbers:
        return float(_same_numbers(a, b) and _same_unit(a, b))
    return float(_squashed(a.text) == _squashed(b.text))


def _stem(word: str) -> str:
    """Without a common ending, so "annealing" and "annealed" are the same word."""

    if not word.isalpha() or len(word) < 6:
        return word
    return re.sub(r"(?:ations?|ing|ed|es|s)$", "", word)


def _words(text: object, *, generic: bool = False) -> set[str]:
    """Word stems; a formula such as Cs0.05FA0.95PbI3 stays one word."""

    words = re.findall(r"[^\W_]+(?:\.\d[^\W_]*)*", _compact(str(text or "")).casefold())
    return {_stem(word) for word in words if generic or word not in GENERIC}


def _other_words(a: str, b: str) -> bool:
    """Whether two texts plausibly say the same thing in different words.

    All words of the shorter text, or most of them, occur in the other one. A negation
    in only one of them, or different numbers or formulas, make them different.
    """

    first, second = _words(a, generic=True), _words(b, generic=True)
    if bool(first & NEGATIONS) != bool(second & NEGATIONS):
        return False
    numbers = [
        {word for word in words if any(c.isdigit() for c in word)}
        for words in (first, second)
    ]
    if all(numbers) and not (numbers[0] <= numbers[1] or numbers[1] <= numbers[0]):
        return False
    ignored = SMALL | NEGATIONS
    return _overlap(first - ignored, second - ignored) >= MOST_WORDS


def _overlap(a: set[str], b: set[str]) -> float:
    """Shared words relative to the shorter text."""

    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def _likeness(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _same_name(a: _Item, b: _Item) -> float:
    if _squashed(a.name) == _squashed(b.name):
        return 1.0
    own = _overlap(_words(a.name), _words(b.name))
    if not _words(a.name) or not _words(b.name):
        # "temperature" may be any temperature of the same record.
        shared = _words(a.name, generic=True) & _words(b.name, generic=True)
        own = SAME_NAME if shared else 0.0
    wide = _overlap(_words(f"{a.name} {a.context}"), _words(f"{b.name} {b.context}"))
    return max(own, 0.9 * wide if a.context and b.context else 0.0)


def _greedy(
    first: Sequence[T], second: Sequence[T], score: Callable[[T, T], float]
) -> list[tuple[int, int]]:
    """Pair the most similar items first; ties do not depend on the order of sides."""

    scored = [
        (-value, i + j, abs(i - j), min(i, j), i, j)
        for i, a in enumerate(first)
        for j, b in enumerate(second)
        if (value := score(a, b)) > 0
    ]
    used: tuple[set[int], set[int]] = (set(), set())
    pairs = []
    for *_, i, j in sorted(scored):
        if i not in used[0] and j not in used[1]:
            used[0].add(i)
            used[1].add(j)
            pairs.append((i, j))
    return sorted(pairs)


def _left(items: Sequence[T], used: set[int]) -> list[T]:
    return [item for index, item in enumerate(items) if index not in used]


SAME_TEXT = "The same text, apart from capitals, spaces and punctuation."


def _quoted(a: str, b: str) -> str:
    """The words of ``a`` that also occur in ``b``, as they are written in ``a``."""

    known = _words(b, generic=True)
    words = re.findall(r"[^\W_]+", a)
    shared = [word for word in words if _words(word, generic=True) & known]
    return ", ".join(f"“{word}”" for word in dict.fromkeys(shared))


def _why_other_text(a: str, b: str) -> str:
    first, second = _words(a, generic=True), _words(b, generic=True)
    if bool(first & NEGATIONS) != bool(second & NEGATIONS):
        return "Only one of the two texts has a negation."
    if first & second:
        return "The texts share words, but too few of them, or they have different numbers."
    return "Both state this property, but their texts share no word."


def _names(a: _Item, b: _Item) -> str:
    if _squashed(a.name) == _squashed(b.name):
        return ""
    return f" It is called “{a.name}” and “{b.name}”; names may differ."


def _why_equal(a: _Item, b: _Item) -> str:
    if not a.numbers:
        return f"{SAME_TEXT}{_names(a, b)}"
    texts = [item.text.replace(" ", "").casefold() for item in (a, b)]
    raw = "" if texts[0] == texts[1] else ", written differently"
    unit = "the same unit" if a.unit and b.unit else "no conflicting unit"
    return f"The same number{raw}, and {unit}.{_names(a, b)}"


def _why_different(a: _Item, b: _Item) -> str:
    """Why two values of the same thing are not equal."""

    if not a.numbers:
        if _other_words(a.text, b.text):
            return f"Not the same text, but both contain {_quoted(a.text, b.text)}."
        return _why_other_text(a.text, b.text)
    if _same_numbers(a, b) and not _same_unit(a, b):
        return f"The same number, but in different units ({a.unit} and {b.unit})."
    if _same_numbers(a, b):
        return "The same number, but only one has a bound or “about”."
    if _same_central(a, b):
        return (
            "The same main value; one also gives an uncertainty, or has a character "
            "that could not be read in its place."
        )
    if _contained(a, b):
        return "One value combines several numbers, including all of the other's."
    return f"Both state this property, but with different numbers.{_names(a, b)}"


@dataclass
class _Found:
    """One difference before equal ones are merged."""

    kind: Kind
    subhead: ViewKey
    subject: str
    topic: str
    texts: dict[Side, str]
    evidence: dict[Side, list[dict[str, Any]]]
    places: list[str] = field(default_factory=list)
    item: _Item | None = None
    # How many values a missing record holds.
    weight: int = 1
    reason: str = ""
    paths: dict[Side, list[str]] = field(default_factory=dict)


# Properties that are facts of their own, besides reported values.
NAMED = {"material", "role", "polarity", "operation", "name", "champion_status"}


def _places(value: object, path: str = "") -> dict[int, str]:
    """The JSON pointer of every object of an extraction, by its identity."""

    found: dict[int, str] = {}
    if isinstance(value, dict):
        found[id(value)] = path
        children: Iterable[tuple[object, object]] = value.items()
    else:
        children = enumerate(value) if isinstance(value, list) else ()
    for key, child in children:
        found.update(_places(child, f"{path}/{key}"))
    return found


def _facts(value: object, path: str, skip: Collection[str] = ()) -> list[str]:
    """The places of all values and named properties of a record."""

    if isinstance(value, dict):
        if "raw_value" in value:
            return [path]
        return [
            found
            for key, child in value.items()
            if key not in {"evidence", *skip}
            for found in (
                [f"{path}/{key}"] * bool(child)
                if key in NAMED
                else _facts(child, f"{path}/{key}", skip)
            )
        ]
    if isinstance(value, list):
        return [
            found
            for index, child in enumerate(value)
            for found in (
                [f"{path}/{index}"]
                if isinstance(child, str) and path.endswith("/materials")
                else _facts(child, f"{path}/{index}", skip)
            )
        ]
    return []


class _Compiler:
    def __init__(self, first: _Candidate, second: _Candidate) -> None:
        self.sides = (first, second)
        self.found: list[_Found] = []
        self.agreed: Counter[ViewKey] = Counter()
        # Pairs that need no question: equal, repeated, or part of a missing record.
        self.settled: list[Pair] = []
        self.mentioned = tuple(
            _squashed(json.dumps(_stated(side.study), ensure_ascii=False))
            for side in self.sides
        )
        self.places = [_places(side.study) for side in self.sides]
        self.families = self._pair_families()
        self.devices = self._pair_devices()

    # ---- Places ----

    def at(self, index: int, record: dict[str, Any], key: str = "") -> list[str]:
        """Where a record, or one property of it, is in its extraction."""

        path = self.places[index].get(id(record))
        return [] if path is None else [f"{path}/{key}" if key else path]

    def both(self, records: Sequence[dict[str, Any]], key: str) -> list[list[str]]:
        return [self.at(index, record, key) for index, record in enumerate(records)]

    def within(
        self, index: int, record: dict[str, Any], skip: Collection[str] = ()
    ) -> list[str]:
        """Where everything a record states is in its extraction."""

        return [
            f for path in self.at(index, record) for f in _facts(record, path, skip)
        ]

    def _of(self, a: _Item, b: _Item) -> list[list[str]]:
        return [self.at(0, a.source), self.at(1, b.source)]

    # ---- Reporting ----

    def add(
        self,
        kind: Kind,
        subhead: ViewKey,
        subject: str,
        topic: str,
        texts: Sequence[str | None],
        evidence: Sequence[list[dict[str, Any]]],
        item: _Item | None = None,
        weight: int = 1,
        reason: str = "",
        paths: Sequence[list[str]] = (),
    ) -> None:
        stated = {side: text for side, text in zip(SIDES, texts) if text}
        if stated:
            self.found.append(
                _Found(
                    kind=kind,
                    subhead=subhead,
                    subject=subject,
                    topic=topic,
                    texts=stated,
                    evidence=dict(zip(SIDES, evidence)),
                    item=item,
                    weight=weight,
                    reason=reason,
                    paths=dict(zip(SIDES, paths)),
                )
            )

    def settle(
        self,
        result: Literal["equal", "repeated"],
        subhead: ViewKey,
        subject: str,
        texts: Sequence[str | None],
        reason: str,
        paths: Sequence[list[str]] = (),
    ) -> None:
        if result == "equal":
            self.agreed[subhead] += 1
        self.settled.append(
            Pair(
                subhead=subhead,
                result=result,
                subject=subject,
                first=texts[0],
                second=texts[1],
                reason=reason,
                weight=1 if result == "equal" else 0,
                paths=dict(zip(SIDES, paths)),
            )
        )

    def compare_text(
        self,
        subhead: ViewKey,
        subject: str,
        topic: str,
        texts: Sequence[object],
        evidence: Sequence[list[dict[str, Any]]],
        *,
        missing: bool = True,
        naming: bool = False,
        exact: bool = False,
        paths: Sequence[list[str]] = (),
    ) -> None:
        """Compare one textual property that each record has at most once."""

        a, b = (_compact(str(text or "")) for text in texts)
        if not a and not b:
            return
        if not a or not b:
            if missing:
                stated = [f"{topic}: {text}" if text else "" for text in (a, b)]
                given, other = ("{first}", "{second}") if a else ("{second}", "{first}")
                self.add(
                    "missing",
                    subhead,
                    subject,
                    topic,
                    stated,
                    evidence,
                    reason=f"{given} gives the {topic} of this record, {other} does not.",
                    paths=paths,
                )
            return
        if _squashed(a) == _squashed(b):
            shown = [f"{topic}: {text}" for text in (a, b)]
            self.settle("equal", subhead, subject, shown, SAME_TEXT, paths)
            return
        shared = not exact and _other_words(a, b)
        kind: Kind = "wording" if naming or shared else "value"
        if naming:
            reason = (
                "Labels and free descriptions are chosen by each extractor, so a "
                "different one is only a difference in wording. The records were "
                "matched by their content."
            )
        elif shared:
            reason = f"Not the same text, but both contain {_quoted(a, b)}."
        elif exact:
            reason = f"The {topic} has fixed values, and these differ."
        else:
            reason = _why_other_text(a, b)
        self.add(
            kind, subhead, subject, topic, (a, b), evidence, reason=reason, paths=paths
        )

    def compare_items(
        self,
        subhead: ViewKey,
        subject: str,
        first: list[_Item],
        second: list[_Item],
    ) -> tuple[list[_Item], list[_Item]]:
        """Compare the values of two paired records; return what has no counterpart."""

        def equal(a: _Item, b: _Item) -> float:
            likeness = _same_name(a, b)
            if a.numbers and b.numbers:
                if not _same_numbers(a, b) or not _same_unit(a, b):
                    return 0
                if _qualifier(a) != _qualifier(b):
                    return 0
                # A bare number can mean anything, so it needs a related name.
                return 1 + likeness if likeness or (a.unit and b.unit) else 0
            if a.numbers or b.numbers:
                return 0
            return 1 + likeness if _squashed(a.text) == _squashed(b.text) else 0

        pairs = _greedy(first, second, equal)
        for i, j in pairs:
            a, b = first[i], second[j]
            self.settle(
                "equal",
                subhead,
                subject,
                (a.shown, b.shown),
                _why_equal(a, b),
                self._of(a, b),
            )
        agreed = ([first[i] for i, _ in pairs], [second[j] for _, j in pairs])
        first, second = (
            _left(first, {i for i, _ in pairs}),
            _left(second, {j for _, j in pairs}),
        )

        def restated(index: int, item: _Item) -> bool:
            """One extraction may split what the other states once."""

            for other in agreed[1 - index]:
                if equal(item, other) >= 1 + SAME_NAME:
                    texts = [other.shown, other.shown]
                    texts[index] = item.shown
                    reason = (
                        f"{{{SIDES[1 - index]}}} states this value once, and it is "
                        f"already counted as equal. {{{SIDES[index]}}} repeats it or "
                        "splits it over several steps, so it does not count again."
                    )
                    both = (other, item) if index else (item, other)
                    self.settle(
                        "repeated", subhead, subject, texts, reason, self._of(*both)
                    )
                    return True
            return False

        first, second = (
            [item for item in first if not restated(0, item)],
            [item for item in second if not restated(1, item)],
        )

        def related(a: _Item, b: _Item) -> float:
            if bool(a.numbers) != bool(b.numbers):
                return 0
            likeness = _same_name(a, b)
            if a.numbers and (_same_numbers(a, b) or _same_central(a, b)):
                # Equal numbers in different units are still the same statement.
                return likeness if likeness >= SAME_NAME else 0
            if a.numbers and not _same_unit(a, b) and likeness < 1:
                return 0
            if not a.numbers and _overlap(_words(a.text), _words(b.text)) >= SAME_NAME:
                return max(likeness, SAME_NAME)
            return likeness if likeness >= SAME_NAME else 0

        pairs = _greedy(first, second, related)
        for i, j in pairs:
            a, b = first[i], second[j]
            if a.numbers:
                worded = (
                    _same_central(a, b)
                    or _contained(a, b)
                    or (_same_numbers(a, b) and _same_unit(a, b))
                )
            else:
                worded = _other_words(a.text, b.text)
            same = _squashed(a.name) == _squashed(b.name)
            self.add(
                "wording" if worded else "value",
                subhead,
                subject,
                _shortest(a.name, b.name),
                (a.text, b.text) if same else (a.shown, b.shown),
                (a.evidence, b.evidence),
                reason=_why_different(a, b),
                paths=self._of(a, b),
            )
        return (
            _left(first, {i for i, _ in pairs}),
            _left(second, {j for _, j in pairs}),
        )

    def missing_items(
        self, subhead: ViewKey, subject: str, rest: Sequence[list[_Item]]
    ) -> None:
        for index, items in enumerate(rest):
            for item in items:
                sides: list[str | None] = [None, None]
                sides[index] = item.shown
                evidence: list[list[dict[str, Any]]] = [[], []]
                evidence[index] = item.evidence
                paths: list[list[str]] = [[], []]
                paths[index] = self.at(index, item.source)
                self.add(
                    "missing",
                    subhead,
                    subject,
                    item.name,
                    sides,
                    evidence,
                    item,
                    reason=(
                        f"{{{SIDES[1 - index]}}} has the matching record, but no value "
                        "in it has this number and unit, or text, and no other value "
                        "of it that is still unmatched has a similar name."
                    ),
                    paths=paths,
                )

    def compare(
        self, subhead: ViewKey, subject: str, first: list[_Item], second: list[_Item]
    ) -> None:
        self.missing_items(
            subhead, subject, self.compare_items(subhead, subject, first, second)
        )

    def missing_record(
        self,
        index: int,
        subhead: ViewKey,
        subject: str,
        text: str,
        evidence: list[dict[str, Any]],
        weight: int = 1,
        reason: str = "",
        paths: Sequence[str] = (),
    ) -> None:
        sides: list[str | None] = [None, None]
        sides[index] = text
        all_paths: list[list[str]] = [[], []]
        all_paths[index] = list(paths)
        all_evidence: list[list[dict[str, Any]]] = [[], []]
        all_evidence[index] = evidence
        self.add(
            "missing",
            subhead,
            subject,
            text,
            sides,
            all_evidence,
            weight=max(1, weight),
            reason=reason
            or (
                f"No record of {{{SIDES[1 - index]}}} matches this one by its values, "
                "family and label, so all its values count as stated by "
                f"{{{SIDES[index]}}} only."
            ),
            paths=all_paths,
        )

    # ---- Pairing records ----

    def _pair_families(self) -> list[tuple[int, int]]:
        def described(side: _Candidate, family: dict[str, Any]) -> tuple[Any, ...]:
            layers = [
                _words(layer.get("material"), generic=True)
                for layer in family.get("layers") or []
            ]
            label = _words(
                f"{family.get('label')} {family.get('variant') or ''}", generic=True
            )
            values = {
                number
                for step in family.get("processing_steps") or []
                for value in step.get("conditions") or []
                for number in _numbers(value)
            }
            return layers, label, values

        def score(a: tuple[Any, ...], b: tuple[Any, ...]) -> float:
            layers = _greedy(a[0], b[0], _overlap)
            count = max(len(a[0]), len(b[0]))
            shared = len(layers) / count if count else 0
            return (
                0.01 + 3 * shared + 1.5 * _likeness(a[1], b[1]) + _likeness(a[2], b[2])
            )

        sides = [
            [described(side, family) for family in side.families] for side in self.sides
        ]
        return _greedy(sides[0], sides[1], score)

    def _family_match(self, a: dict[str, Any], b: dict[str, Any]) -> bool:
        """Whether two records belong to paired families."""

        numbers = tuple(
            side.number.get(record.get("family_id"))
            for side, record in zip(self.sides, (a, b))
        )
        return None not in numbers and (numbers[0] - 1, numbers[1] - 1) in self.families  # type: ignore[operator]

    def _measured(
        self, side: _Candidate, device: dict[str, Any]
    ) -> list[dict[str, Any]]:
        return [
            item
            for item in side.study["performance_observations"]
            if item.get("device_id") == device["device_id"]
        ]

    def _pair_devices(self) -> list[tuple[int, int]]:
        def described(side: _Candidate, device: dict[str, Any]) -> tuple[Any, ...]:
            # Names vary between extractors, so a device is known by its numbers.
            values = {
                number
                for item in self._measured(side, device)
                for value in item.get("metrics") or []
                for number in _numbers(value)
            }
            return device, values, _words(device.get("label"), generic=True)

        def score(a: tuple[Any, ...], b: tuple[Any, ...]) -> float:
            fewest = min(len(a[1]), len(b[1]))
            total = 3 * len(a[1] & b[1]) / fewest if fewest else 0
            total += _likeness(a[2], b[2])
            if not a[1] and not b[1] and a[2] == b[2]:
                total += 1
            if self._family_match(a[0], b[0]):
                total += 0.5
            if a[0]["champion_status"] == b[0]["champion_status"] == "yes":
                total += 0.25
            return total if total >= 1 else 0

        sides = [
            [described(side, device) for device in side.devices] for side in self.sides
        ]
        return _greedy(sides[0], sides[1], score)

    @staticmethod
    def _names(*records: dict[str, Any]) -> str:
        """One name for a record that both extractions label in their own way."""

        return _shorter([record.get("label") for record in records])

    # ---- Families ----

    def compile_families(self) -> None:
        for i, j in self.families:
            pair = (self.sides[0].families[i], self.sides[1].families[j])
            name = f"device family {self._names(*pair)}"
            evidence = [family.get("evidence") or [] for family in pair]
            self.compare_text(
                "devices",
                name,
                "polarity",
                [
                    family["polarity"] if _reported(family.get("polarity")) else ""
                    for family in pair
                ],
                evidence,
                exact=True,
                paths=self.both(pair, "polarity"),
            )
            self.compare_text(
                "devices",
                name,
                "architecture",
                [family.get("architecture") for family in pair],
                evidence,
                missing=False,
                paths=self.both(pair, "architecture"),
            )
            self.compare_text(
                "devices",
                "device family",
                "label",
                [family.get("label") for family in pair],
                evidence,
                missing=False,
                naming=True,
                paths=self.both(pair, "label"),
            )
            # A stack that is already given as layers is not missing.
            self.compare_text(
                "devices",
                name,
                "stack as written",
                [family.get("full_stack_raw") for family in pair],
                evidence,
                missing=not all(family.get("layers") for family in pair),
                naming=True,
                paths=self.both(pair, "full_stack_raw"),
            )
            self._compare_layers(name, pair)
            self._compare_absorbers(name, pair)
            self._compare_steps(pair)
        paired = ({i for i, _ in self.families}, {j for _, j in self.families})
        for index, side in enumerate(self.sides):
            for family in _left(side.families, paired[index]):
                stack = " | ".join(
                    str(layer.get("material")) for layer in family.get("layers") or []
                )
                variant = f" ({family['variant']})" if family.get("variant") else ""
                text = f"There is a device family “{family.get('label')}”{variant}"
                self.missing_record(
                    index,
                    "devices",
                    "device family",
                    f"{text}: {stack}" if stack else text,
                    family.get("evidence") or [],
                    weight=len(family.get("layers") or []),
                    paths=self.within(index, family, {"processing_steps"}),
                )
                # Its steps are part of the missing family, not further questions.
                count = sum(
                    len(step.get("conditions") or [])
                    for step in family.get("processing_steps") or []
                )
                if count:
                    side = SIDES[index]
                    self.settled.append(
                        Pair(
                            subhead="fabrication",
                            result=side,
                            subject=f"fabrication of device family “{family.get('label')}”",
                            **{side: f"{count} fabrication conditions"},
                            reason=(
                                f"{{{SIDES[1 - index]}}} has no matching device family, "
                                "so its fabrication was not compared."
                            ),
                            weight=count,
                            paths={
                                side: [
                                    path
                                    for step in family["processing_steps"]
                                    for path in self.within(index, step)
                                ]
                            },
                        )
                    )

    def _pair_layers(
        self, pair: tuple[dict[str, Any], dict[str, Any]]
    ) -> tuple[list[list[dict[str, Any]]], list[tuple[int, int]]]:
        layers = [list(family.get("layers") or []) for family in pair]

        def score(a: dict[str, Any], b: dict[str, Any]) -> float:
            total = 2 * _overlap(
                _words(a.get("material"), generic=True),
                _words(b.get("material"), generic=True),
            )
            if _squashed(a.get("material")) == _squashed(b.get("material")):
                total += 1
            if _reported(a.get("role")) and a.get("role") == b.get("role"):
                total += 1
            return total if total >= 1 else 0

        return layers, _greedy(layers[0], layers[1], score)

    def _compare_layers(
        self, name: str, pair: tuple[dict[str, Any], dict[str, Any]]
    ) -> None:
        layers, matched = self._pair_layers(pair)
        for i, j in matched:
            a, b = layers[0][i], layers[1][j]
            evidence = (a.get("evidence") or [], b.get("evidence") or [])
            subject = f"layer stack of {name}"
            self.compare_text(
                "devices",
                subject,
                "layer material",
                [a.get("material"), b.get("material")],
                evidence,
                paths=self.both((a, b), "material"),
            )
            material = _shortest(str(a.get("material")), str(b.get("material")))
            where = f"{material} layer of {name}"
            roles = [
                str(layer.get("role")).replace("_", " ")
                if _reported(layer.get("role"))
                else ""
                for layer in (a, b)
            ]
            self.compare_text(
                "devices",
                where,
                "role",
                roles,
                evidence,
                missing=False,
                exact=True,
                paths=self.both((a, b), "role"),
            )
            self.compare(
                "devices",
                where,
                [*_items(a.get("reported_properties")), *_amounts(a)],
                [*_items(b.get("reported_properties")), *_amounts(b)],
            )
        used = ({i for i, _ in matched}, {j for _, j in matched})
        for index, side_layers in enumerate(layers):
            for layer in _left(side_layers, used[index]):
                self.missing_record(
                    index,
                    "devices",
                    f"layer stack of {name}",
                    f"The stack contains a layer of {layer.get('material')}",
                    layer.get("evidence") or [],
                    paths=self.within(index, layer),
                )

    def _compare_absorbers(
        self, name: str, pair: tuple[dict[str, Any], dict[str, Any]]
    ) -> None:
        sides: list[list[_Item]] = []
        for family in pair:
            items = []
            for absorber in family.get("absorbers") or []:
                values = [absorber.get("formula"), *(absorber.get("properties") or [])]
                items += _items([value for value in values if value])
                items += _amounts(absorber)
            sides.append(items)
        self.compare("devices", f"absorber of {name}", *sides)

    def _compare_steps(self, pair: tuple[dict[str, Any], dict[str, Any]]) -> None:
        rows = [side._layer_rows(family)[0] for side, family in zip(self.sides, pair)]
        name = self._names(*pair)

        def score(a: Any, b: Any) -> float:
            if a.key == b.key:
                return 2.0
            if "general" in (a.key, b.key):
                return 0
            return _overlap(
                _words(a.label, generic=True), _words(b.label, generic=True)
            )

        def items(row: Any) -> list[_Item]:
            return [
                item
                for step, _ in row.steps
                for item in _items(step.get("conditions"), str(step.get("operation")))
            ]

        matched = _greedy(rows[0], rows[1], score)
        rest: list[list[tuple[str, _Item]]] = [[], []]
        for i, j in matched:
            a, b = rows[0][i], rows[1][j]
            label = _shortest(a.label, b.label)
            subject = (
                f"general fabrication in {name}"
                if a.key == "general"
                else f"fabrication of {label} in {name}"
            )
            for index, left in enumerate(
                self.compare_items("fabrication", subject, items(a), items(b))
            ):
                rest[index] += [(subject, item) for item in left]
            operations = [
                " → ".join(
                    _compact(str(step.get("operation"))) for step, _ in row.steps
                )
                for row in (a, b)
            ]
            evidence = [
                [c for step, _ in row.steps for c in step.get("evidence") or []]
                for row in (a, b)
            ]
            paths = [
                [p for step, _ in row.steps for p in self.at(index, step, "operation")]
                for index, row in enumerate((a, b))
            ]
            self._compare_operations(subject, operations, evidence, paths)
            self._missing_materials(subject, (a, b))
        used = ({i for i, _ in matched}, {j for _, j in matched})
        for index, side_rows in enumerate(rows):
            for row in _left(side_rows, used[index]):
                if not row.steps:
                    continue
                subject = (
                    f"general fabrication in {name}"
                    if row.key == "general"
                    else f"fabrication of {row.label} in {name}"
                )
                operations_only = [s for s, _ in row.steps if not s.get("conditions")]
                rest[index] += [(subject, item) for item in items(row)]
                for step in operations_only:
                    self._missing_step(index, subject, step)
        # An extraction may put the same value under another layer.
        pairs = _greedy(
            rest[0],
            rest[1],
            lambda a, b: (
                _same_name(a[1], b[1])
                if _same_numbers(a[1], b[1]) and _same_unit(a[1], b[1])
                else 0
            ),
        )
        for i, j in pairs:
            (place, a), (other, b) = rest[0][i], rest[1][j]
            self.settle(
                "equal",
                "fabrication",
                place,
                (a.shown, b.shown),
                f"{_why_equal(a, b)} {{first}} gives it for {place}, {{second}} for "
                f"{other}; the layer of a step is not scored.",
                self._of(a, b),
            )
        for index in (0, 1):
            for subject, item in _left(rest[index], {p[index] for p in pairs}):
                sides: list[list[_Item]] = [[], []]
                shown = f"{item.context}: {item.name}" if item.context else item.name
                sides[index] = [replace(item, name=shown, context="")]
                self.missing_items("fabrication", subject, sides)

    def _compare_operations(
        self,
        subject: str,
        texts: list[str],
        evidence: list[list[dict[str, Any]]],
        paths: list[list[str]],
    ) -> None:
        if not all(texts):
            self.compare_text(
                "fabrication", subject, "steps", texts, evidence, paths=paths
            )
        elif _squashed(texts[0]) == _squashed(texts[1]):
            self.settle(
                "equal",
                "fabrication",
                subject,
                [f"steps: {text}" for text in texts],
                SAME_TEXT,
                paths,
            )
        else:
            self.add(
                "wording",
                "fabrication",
                subject,
                "steps",
                texts,
                evidence,
                reason=(
                    "Both describe the steps of the same layer. How steps are named or "
                    "split is a difference in wording; their conditions are compared "
                    "one by one."
                ),
                paths=paths,
            )

    def _missing_step(self, index: int, subject: str, step: dict[str, Any]) -> None:
        operation = _compact(str(step.get("operation")))
        if not _words(operation) or _squashed(operation) in self.mentioned[1 - index]:
            return
        self.missing_record(
            index,
            "fabrication",
            subject,
            f"Step: {operation}",
            step.get("evidence") or [],
            reason=f"{{{SIDES[1 - index]}}} does not mention this step anywhere.",
            paths=self.at(index, step, "operation"),
        )

    def _missing_materials(self, subject: str, rows: Sequence[Any]) -> None:
        """Materials that the other extraction does not mention anywhere."""

        used = [
            [
                _words(m, generic=True)
                for step, _ in row.steps
                for m in step["materials"]
            ]
            for row in rows
        ]
        for index, row in enumerate(rows):
            for step, _ in row.steps:
                for number, material in enumerate(step.get("materials") or []):
                    words = _words(material, generic=True)
                    if _squashed(material) in self.mentioned[1 - index] or any(
                        _overlap(words, other) >= SAME_NAME for other in used[1 - index]
                    ):
                        continue
                    self.missing_record(
                        index,
                        "fabrication",
                        subject,
                        f"{material} is used in: {step.get('operation')}",
                        step.get("evidence") or [],
                        reason=(
                            f"{{{SIDES[1 - index]}}} does not mention this material "
                            "anywhere, and none of its materials for this layer has a "
                            "similar name."
                        ),
                        paths=self.at(index, step, f"materials/{number}"),
                    )

    # ---- Devices and measurements ----

    def compile_devices(self) -> None:
        unpaired: list[list[tuple[str, dict[str, Any]]]] = [[], []]
        for i, j in self.devices:
            pair = (self.sides[0].devices[i], self.sides[1].devices[j])
            name = f"device {self._names(*pair)}"
            evidence = [device.get("evidence") or [] for device in pair]
            self.compare_text(
                "devices",
                "device",
                "label",
                [device.get("label") for device in pair],
                evidence,
                missing=False,
                naming=True,
                paths=self.both(pair, "label"),
            )
            champion = [
                {"yes": "champion", "no": "not the champion"}.get(
                    str(device.get("champion_status")), ""
                )
                for device in pair
            ]
            if all(champion) and champion[0] != champion[1]:
                self.add(
                    "value",
                    "devices",
                    name,
                    "champion",
                    champion,
                    evidence,
                    reason="One calls this device the champion, the other does not.",
                    paths=self.both(pair, "champion_status"),
                )
            families = [
                side.families[side.number[device["family_id"]] - 1]
                if device.get("family_id") in side.number
                else None
                for side, device in zip(self.sides, pair)
            ]
            if all(families) and not self._family_match(*pair):
                self.add(
                    "value",
                    "devices",
                    name,
                    "device family",
                    [f"belongs to “{f['label']}”" for f in families if f],
                    evidence,
                    reason=(
                        "The device was matched by its measured values, but the two "
                        "families it belongs to do not correspond to each other."
                    ),
                    paths=self.both(pair, "family_id"),
                )
            self.compare(
                "devices",
                name,
                *(
                    [
                        *_items(device.get("reported_properties")),
                        *_treatments([device.get("subject_context")]),
                    ]
                    for device in pair
                ),
            )
            rest = self._compare_observations(name, pair)
            for index in (0, 1):
                unpaired[index] += [
                    (_compact(str(pair[index].get("label"))), item)
                    for item in rest[index]
                ]
        used = ({i for i, _ in self.devices}, {j for _, j in self.devices})
        alone: list[list[dict[str, Any]]] = [[], []]
        for index, side in enumerate(self.sides):
            for device in _left(side.devices, used[index]):
                measured = self._measured(side, device)
                if not measured:
                    alone[index].append(device)
                unpaired[index] += [
                    (_compact(str(device.get("label"))), item) for item in measured
                ]
        # The same measurement of another device is an assignment difference.
        pairs = _greedy(unpaired[0], unpaired[1], self._same_measurement)
        for i, j in pairs:
            (label_a, a), (label_b, b) = unpaired[0][i], unpaired[1][j]
            subject = f"{self._observation(a)}: {self._values(a)}"
            self.add(
                "value",
                self._subhead(a),
                subject,
                "measured device",
                [f"measured on “{label_a}”", f"measured on “{label_b}”"],
                [a.get("evidence") or [], b.get("evidence") or []],
                reason=(
                    "The same measured values, but for devices that do not correspond "
                    "to each other."
                ),
                paths=[self.within(0, a), self.within(1, b)],
            )
        for index in (0, 1):
            for label, item in _left(unpaired[index], {p[index] for p in pairs}):
                self.missing_record(
                    index,
                    self._subhead(item),
                    f"{self._observation(item)} of device “{label}”",
                    self._values(item),
                    item.get("evidence") or [],
                    weight=_size(item),
                    paths=self.within(index, item),
                )
            for device in alone[index]:
                self.missing_record(
                    index,
                    "devices",
                    "device",
                    f"There is a device “{device.get('label')}”",
                    device.get("evidence") or [],
                    paths=self.within(index, device),
                )

    @staticmethod
    def _observation(item: dict[str, Any]) -> str:
        kind = MEASUREMENTS[str(item.get("measurement_type"))].removesuffix("s")
        direction = item.get("scan_direction")
        scan = f" ({direction})" if direction in {"forward", "reverse"} else ""
        return f"{kind}{scan}"

    @staticmethod
    def _values(item: dict[str, Any]) -> str:
        return ", ".join(
            f"{_metric(value.get('name'))} {_quantity(value)}"
            for value in item.get("metrics") or []
        )

    @staticmethod
    def _subhead(item: dict[str, Any]) -> ViewKey:
        kind = item.get("measurement_type")
        core = {"PCE", "Voc", "Jsc", "FF"}
        named = {_metric(value.get("name")) for value in item.get("metrics") or []}
        if kind == "eqe_integrated_current":
            return "characterization"
        if kind in {"jv_scan", "stabilized_power_output", "certified_measurement"}:
            return "metrics"
        return "metrics" if core & named else "characterization"

    @staticmethod
    def _shared_metrics(a: dict[str, Any], b: dict[str, Any]) -> float:
        first, second = _items(a.get("metrics")), _items(b.get("metrics"))
        pairs = _greedy(first, second, _same_value)
        return len(pairs) / min(len(first), len(second))

    def _same_measurement(
        self, a: tuple[str, dict[str, Any]], b: tuple[str, dict[str, Any]]
    ) -> float:
        shared = self._shared_metrics(a[1], b[1])
        alike = a[1].get("measurement_type") == b[1].get("measurement_type")
        return shared if shared >= 0.75 and alike else 0

    def _compare_observations(
        self, name: str, devices: tuple[dict[str, Any], dict[str, Any]]
    ) -> list[list[dict[str, Any]]]:
        measured = [
            self._measured(side, device) for side, device in zip(self.sides, devices)
        ]

        def score(a: dict[str, Any], b: dict[str, Any]) -> float:
            alike = a.get("measurement_type") == b.get("measurement_type")
            directions = {a.get("scan_direction"), b.get("scan_direction")}
            if directions == {"forward", "reverse"}:
                return 0
            shared = self._shared_metrics(a, b)
            if not alike and shared < SAME_NAME:
                return 0
            return 2 * shared + alike + (len(directions) == 1)

        pairs = _greedy(measured[0], measured[1], score)
        for i, j in pairs:
            a, b = measured[0][i], measured[1][j]
            lead = min(a, b, key=lambda item: str(item.get("measurement_type")))
            subhead = self._subhead(lead)
            evidence = (a.get("evidence") or [], b.get("evidence") or [])
            subject = f"{self._observation(lead)} of {name}"
            kinds = [
                MEASUREMENTS[str(item.get("measurement_type"))].removesuffix("s")
                if _reported(item.get("measurement_type"))
                else ""
                for item in (a, b)
            ]
            if all(kinds) and kinds[0] != kinds[1]:
                self.add(
                    "value",
                    subhead,
                    subject,
                    "measurement type",
                    kinds,
                    evidence,
                    reason="The measurements share values but have different types.",
                    paths=self.both((a, b), "measurement_type"),
                )
            self.compare(
                subhead, subject, _items(a.get("metrics")), _items(b.get("metrics"))
            )
            self.compare(
                subhead,
                f"conditions of {self._observation(lead)} of {name}",
                _items(a.get("measurement_conditions")),
                _items(b.get("measurement_conditions")),
            )
        return [
            _left(measured[0], {i for i, _ in pairs}),
            _left(measured[1], {j for _, j in pairs}),
        ]

    # ---- Populations and stability ----

    def compile_populations(self) -> None:
        records = [side.study["population_statistics"] for side in self.sides]

        def score(a: dict[str, Any], b: dict[str, Any]) -> float:
            total = 2 * self._shared_metrics(a, b)
            total += _likeness(_words(a.get("label")), _words(b.get("label")))
            total += 0.5 * self._family_match(a, b)
            return total if total >= 1 else 0

        pairs = _greedy(records[0], records[1], score)
        for i, j in pairs:
            a, b = records[0][i], records[1][j]
            name = f"population {self._names(a, b)}"
            evidence = (a.get("evidence") or [], b.get("evidence") or [])
            sizes = [
                f"n = {r['sample_size']}" if r.get("sample_size") else ""
                for r in (a, b)
            ]
            if sizes[0] and sizes[0] == sizes[1]:
                self.settle(
                    "equal",
                    "metrics",
                    name,
                    sizes,
                    "The same number of devices.",
                    self.both((a, b), "sample_size"),
                )
            elif any(sizes):
                kind: Kind = "value" if all(sizes) else "missing"
                self.add(
                    kind,
                    "metrics",
                    name,
                    "sample size",
                    sizes,
                    evidence,
                    reason=(
                        "Different numbers of devices."
                        if all(sizes)
                        else "Only one of them gives a number of devices."
                    ),
                    paths=self.both((a, b), "sample_size"),
                )
            kinds = [
                str(r["statistic_type"]).replace("_", " ")
                if _reported(r.get("statistic_type"))
                else ""
                for r in (a, b)
            ]
            self.compare_text(
                "metrics",
                name,
                "statistic",
                kinds,
                evidence,
                exact=True,
                paths=self.both((a, b), "statistic_type"),
            )
            for field_name in ("metrics", "measurement_conditions"):
                self.compare(
                    "metrics",
                    name,
                    _items(a.get(field_name)),
                    _items(b.get(field_name)),
                )
            self.compare(
                "metrics",
                f"treatment of {name}",
                _treatments(a.get("subjects") or []),
                _treatments(b.get("subjects") or []),
            )
        used = ({i for i, _ in pairs}, {j for _, j in pairs})
        for index in (0, 1):
            for item in _left(records[index], used[index]):
                numeric = any(_numbers(value) for value in item.get("metrics") or [])
                size = (
                    f" (n = {item['sample_size']})" if item.get("sample_size") else ""
                )
                self.missing_record(
                    index,
                    "metrics" if numeric else "characterization",
                    f"population “{item.get('label')}”{size}",
                    self._values(item),
                    item.get("evidence") or [],
                    weight=_size(item),
                    paths=self.within(index, item),
                )

    def compile_stability(self) -> None:
        records = [side.study["stability_tests"] for side in self.sides]

        def owner(index: int, test: dict[str, Any]) -> dict[str, Any]:
            return self.sides[index].device.get(test.get("device_id")) or test

        def numbers(test: dict[str, Any]) -> set[float]:
            points = test.get("checkpoints") or []
            values = [
                *(test.get("conditions") or []),
                *(point["time"] for point in points if point.get("time")),
                *(value for point in points for value in point.get("outcomes") or []),
            ]
            return {number for value in values for number in _numbers(value)}

        def score(a: dict[str, Any], b: dict[str, Any]) -> float:
            shared = _overlap_numbers(numbers(a), numbers(b))
            labels = [_words(t.get("specimen_label"), generic=True) for t in (a, b)]
            total = 2 * shared + self._family_match(owner(0, a), owner(1, b))
            return (
                total + 0.9 * _likeness(*labels)
                if total or labels[0] == labels[1]
                else 0
            )

        pairs = _greedy(records[0], records[1], score)
        for i, j in pairs:
            a, b = records[0][i], records[1][j]
            name = f"stability test of {_specimens(a, b)}"
            self.compare(
                "stability",
                f"conditions of {name}",
                _items(a.get("conditions")),
                _items(b.get("conditions")),
            )
            self._compare_checkpoints(name, a, b)
        used = ({i for i, _ in pairs}, {j for _, j in pairs})
        for index in (0, 1):
            for test in _left(records[index], used[index]):
                conditions = ", ".join(
                    _item(value).shown for value in test.get("conditions") or []
                )
                points = "; ".join(
                    _checkpoint(p) for p in test.get("checkpoints") or []
                )
                self.missing_record(
                    index,
                    "stability",
                    f"stability test of “{test.get('specimen_label')}”",
                    f"{conditions}: {points}" if conditions else points,
                    test.get("evidence") or [],
                    weight=len(test.get("conditions") or [])
                    + sum(_size(point) for point in test.get("checkpoints") or []),
                    paths=self.within(index, test),
                )

    def _compare_checkpoints(
        self, name: str, a: dict[str, Any], b: dict[str, Any]
    ) -> None:
        points = [list(test.get("checkpoints") or []) for test in (a, b)]

        def score(x: dict[str, Any], y: dict[str, Any]) -> float:
            times = [_item(p["time"]) if p.get("time") else None for p in (x, y)]
            outcomes = [_items(p.get("outcomes")) for p in (x, y)]
            shared = _greedy(*outcomes, _same_value)
            total = 2.0 * bool(
                times[0] and times[1] and _same_numbers(times[0], times[1])
            )
            return total + len(shared) / min(len(outcomes[0]), len(outcomes[1]))

        pairs = _greedy(points[0], points[1], score)
        for i, j in pairs:
            x, y = points[0][i], points[1][j]
            times = [_items([p["time"]]) if p.get("time") else [] for p in (x, y)]
            for item in (*times[0], *times[1]):
                item.name = "time"
            self.compare("stability", f"checkpoint of {name}", times[0], times[1])
            stated = [item.text for item in (*times[0], *times[1])]
            subject = f"{name} after {_shortest(*stated)}" if stated else name
            self.compare(
                "stability",
                subject,
                _items(x.get("outcomes")),
                _items(y.get("outcomes")),
            )
            self.compare(
                "stability",
                subject,
                _items(x.get("conditions")),
                _items(y.get("conditions")),
            )
        used = ({i for i, _ in pairs}, {j for _, j in pairs})
        for index in (0, 1):
            for point in _left(points[index], used[index]):
                self.missing_record(
                    index,
                    "stability",
                    name,
                    _checkpoint(point),
                    point.get("evidence") or [],
                    weight=_size(point),
                    paths=self.within(index, point),
                )

    # ---- Result ----

    def _moved_values(self) -> None:
        """Join a value that each extraction states for a different record."""

        single = [f for f in self.found if f.kind == "missing" and f.item]
        sides = [
            sorted(
                (f for f in single if side in f.texts),
                key=lambda f: (f.subject, f.topic, sorted(f.texts.values())),
            )
            for side in SIDES
        ]

        def score(a: _Found, b: _Found) -> float:
            x, y = a.item, b.item
            if x is None or y is None or a.subject == b.subject or not x.unit:
                return 0
            if not _same_numbers(x, y) or not _same_unit(x, y):
                return 0
            likeness = _overlap(_words(x.name), _words(y.name))
            return likeness if likeness >= SAME_NAME else 0

        for i, j in _greedy(sides[0], sides[1], score):
            pair = (sides[0][i], sides[1][j])
            self.found = [f for f in self.found if not any(f is p for p in pair)]
            self.add(
                "value",
                min(f.subhead for f in pair),
                "a value that applies to different records",
                "",
                [f"{f.subject}: {f.item.shown}" for f in pair if f.item],
                [pair[0].evidence["first"], pair[1].evidence["second"]],
                reason=(
                    "Both state this value, but for records that do not correspond to "
                    "each other."
                ),
                paths=[pair[0].paths["first"], pair[1].paths["second"]],
            )

    def pairs(self) -> list[Pair]:
        pairs = list(self.settled)
        for item in self.found:
            missing = item.kind == "missing"
            named = item.topic and not missing
            pairs.append(
                Pair(
                    subhead=item.subhead,
                    result=next(iter(item.texts)) if missing else item.kind,  # type: ignore[arg-type]
                    subject=f"{item.subject}: {item.topic}" if named else item.subject,
                    first=item.texts.get("first"),
                    second=item.texts.get("second"),
                    reason=item.reason,
                    weight=item.weight,
                    paths={
                        side: item.paths[side]
                        for side in SIDES
                        if side in item.texts and item.paths.get(side)
                    },
                )
            )
        return sorted(
            pairs,
            key=lambda p: (
                p.subhead,
                p.subject,
                p.first or "",
                p.second or "",
                p.reason,
            ),
        )

    def result(self) -> Differences:
        self._moved_values()
        merged: dict[tuple[Any, ...], _Found] = {}
        for item in self.found:
            texts = tuple(_squashed(item.texts.get(side)) for side in SIDES)
            key = (item.kind, item.subhead, _squashed(item.topic), texts)
            kept = merged.setdefault(key, item)
            if item.subject not in kept.places:
                kept.places.append(item.subject)
            for side in SIDES:
                known = kept.evidence[side]
                known += [c for c in item.evidence[side] if c not in known]
        differences = []
        for item in merged.values():
            places = sorted(item.places)
            more = f" (and {len(places) - 1} more)" if len(places) > 1 else ""
            named = item.topic and item.kind != "missing"
            topic = f": {item.topic}" if named else ""
            statements = {
                side: Statement(
                    text=text
                    if len(text) <= MAX_STATEMENT
                    else f"{text[:MAX_STATEMENT]} …",
                    references=_references(self.sides[index], item.evidence[side]),
                )
                for index, side in enumerate(SIDES)
                if (text := item.texts.get(side))
            }
            subject = f"{places[0]}{more}{topic}"
            identity = [
                item.kind,
                item.subhead,
                subject,
                *(f"{side}: {statements[side].text}" for side in sorted(statements)),
            ]
            differences.append(
                Difference(
                    id=hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:12],
                    kind=item.kind,
                    subhead=item.subhead,
                    subject=subject[:1].upper() + subject[1:],
                    records=len(places),
                    statements=statements,
                )
            )
        unique = {difference.id: difference for difference in differences}
        return Differences(
            differences=sorted(
                unique.values(), key=lambda d: (KINDS.index(d.kind), d.subhead, d.id)
            ),
            agreed={key: count for key, count in sorted(self.agreed.items())},
            pairs=self.pairs(),
        )


def _stated(value: object, key: str = "") -> object:
    """Everything an extraction states, without its quotes and identifiers."""

    if isinstance(value, dict):
        return [
            _stated(item, name)
            for name, item in value.items()
            if name not in {"evidence", "unresolved_notes", "paper"}
            and not name.endswith(("_id", "_ids"))
        ]
    if isinstance(value, list):
        return [_stated(item, key) for item in value]
    return value


def _size(record: dict[str, Any]) -> int:
    """How many values a measurement, population or checkpoint holds."""

    return sum(
        len(record.get(name) or [])
        for name in ("metrics", "measurement_conditions", "outcomes", "conditions")
    ) + bool(record.get("time"))


def _overlap_numbers(a: set[float], b: set[float]) -> float:
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def _shorter(labels: Sequence[object]) -> str:
    texts = [_compact(str(label or "")) for label in labels]
    return f"“{_shortest(*texts)}”"


def _shortest(*texts: str) -> str:
    """One text for both extractions that does not depend on their order."""

    return min(texts, key=lambda text: (len(text), text))


def _specimens(a: dict[str, Any], b: dict[str, Any]) -> str:
    return _shorter([test.get("specimen_label") for test in (a, b)])


def _checkpoint(point: dict[str, Any]) -> str:
    when = f"after {_quantity(point['time'])}" if point.get("time") else "at some time"
    return f"{when}: " + ", ".join(
        _item(value).shown for value in point.get("outcomes") or []
    )


def _references(side: _Candidate, evidence: list[dict[str, Any]]) -> list[Reference]:
    numbers = side.writer.cite(evidence)
    by_number = {reference.number: reference for reference in side.writer.references}
    return [by_number[number] for number in numbers]


def compile_differences(
    first: StudyExtraction | dict[str, Any],
    first_blocks: list[EvidenceBlock],
    second: StudyExtraction | dict[str, Any],
    second_blocks: list[EvidenceBlock],
) -> Differences:
    """All differences between two extractions, with the quotes of each side."""

    compiler = _Compiler(
        _Candidate(first, first_blocks), _Candidate(second, second_blocks)
    )
    compiler.compile_families()
    compiler.compile_devices()
    compiler.compile_populations()
    compiler.compile_stability()
    return compiler.result()


def choose_questions(
    differences: list[Difference], count: int, seed: str
) -> list[Difference]:
    """Draw up to ``count`` differences at random, balanced over what they concern.

    Values and missing statements come first; wording gets a small share. Within a
    kind, subheads take turns, and missing statements also alternate between the
    extractions, so a long list of one sort cannot fill all questions.
    """

    draw = random.Random(f"{seed}:questions")
    queues: dict[Kind, list[Difference]] = {}
    for kind in KINDS:
        groups: dict[tuple[str, ...], list[Difference]] = defaultdict(list)
        for difference in sorted(differences, key=lambda item: item.id):
            if difference.kind == kind:
                sides = sorted(difference.statements) if kind == "missing" else []
                groups[(difference.subhead, *sides)].append(difference)
        keys = sorted(groups)
        for key in keys:
            draw.shuffle(groups[key])
        draw.shuffle(keys)
        queue: list[Difference] = []
        while any(groups[key] for key in keys):
            queue += [groups[key].pop() for key in keys if groups[key]]
        queues[kind] = queue
    taken = {kind: min(len(queues[kind]), int(count * QUOTA[kind])) for kind in KINDS}
    while sum(taken.values()) < count:
        free = [kind for kind in KINDS if taken[kind] < len(queues[kind])]
        if not free:
            break
        taken[free[0]] += 1
    chosen = [item for kind in KINDS for item in queues[kind][: taken[kind]]]
    draw.shuffle(chosen)
    return chosen
